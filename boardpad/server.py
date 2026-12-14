"""HTTP + WebSocket server: serves the phone app, pairs phones, injects input."""

from __future__ import annotations

import asyncio
import json
import math
import socket
import time
from collections import defaultdict, deque
from importlib import resources
from pathlib import Path

from aiohttp import WSMsgType, web

from . import __version__
from .config import Config, DeviceStore
from .crypto import HandshakeError, PAIR_CODE_LEN, b64d, b64e, new_pairing_code, server_handshake
from .input import BUTTONS, MODIFIERS, InputBackend, InputSession
from .netutil import host_is_allowed, is_lan_address, split_host_port
from .platform_info import detect_os
from .smoothing import MotionSmoother

HANDSHAKE_TIMEOUT = 6.0
IDLE_TIMEOUT = 20.0  # the phone pings every 2 s
MAX_PAIR_FAILURES = 5
RATE_WINDOW, RATE_MAX_FAILURES = 60.0, 10
MAX_PENDING = 16
HICCUP_REPORT_S = 60.0  # how often Wi-Fi hiccups are summarized in the terminal
MAX_TEXT = 2000  # characters in one "t" (typed text) message, e.g. a paste

# close codes understood by the phone app
CLOSE_BAD_REQUEST = 4000
CLOSE_UNAUTHORIZED = 4001   # unknown or revoked phone -> it must pair again
CLOSE_BAD_CODE = 4003
CLOSE_NO_PAIRING = 4004     # no active / expired pairing code
CLOSE_RATE_LIMIT = 4008
CLOSE_REPLACED = 4009       # same phone connected again from another window

STATIC_FILES = {
    "/": ("index.html", "text/html"),
    "/app.js": ("app.js", "text/javascript"),
    "/proto.js": ("proto.js", "text/javascript"),
    "/nacl-fast.min.js": ("nacl-fast.min.js", "text/javascript"),
    "/app.css": ("app.css", "text/css"),
    "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
    "/icon-180.png": ("icon-180.png", "image/png"),
    "/icon-512.png": ("icon-512.png", "image/png"),
    "/jsQR.js": ("jsQR.js", "text/javascript"),
    "/sw.js": ("sw.js", "text/javascript"),
}


def static_dir() -> Path:
    return Path(str(resources.files("boardpad") / "static"))


class PairingWindow:
    """A one-time pairing code that expires."""

    def __init__(self, name, ttl: float, code: str = None, ip: str = None):
        """name=None: the phone's name comes from the phone (used by `boardpad start`)."""
        self.name = name
        self.code = code or new_pairing_code(ip)
        assert len(self.code) == PAIR_CODE_LEN
        self.expires_at = time.monotonic() + ttl
        self.failures = 0
        self.used = False
        self.announced_end = False

    @property
    def expired(self) -> bool:
        return time.monotonic() >= self.expires_at

    @property
    def active(self) -> bool:
        return not self.used and not self.expired and self.failures < MAX_PAIR_FAILURES

    def seconds_left(self) -> int:
        return max(0, int(self.expires_at - time.monotonic()))


class RateLimiter:
    def __init__(self):
        self._fails = defaultdict(deque)

    def _prune(self, ip):
        q, now = self._fails[ip], time.monotonic()
        while q and now - q[0] > RATE_WINDOW:
            q.popleft()
        return q

    def blocked(self, ip) -> bool:
        return len(self._prune(ip)) >= RATE_MAX_FAILURES

    def fail(self, ip):
        self._prune(ip).append(time.monotonic())


class Session:
    def __init__(self, ws, device, channel, backend, ip):
        self.ws = ws
        self.device = device
        self.channel = channel
        self.input = InputSession(backend)
        self.ip = ip
        self.last_rx = time.monotonic()
        self.lock = asyncio.Lock()
        self.inject_error_logged = False
        self.settings = None
        self.motion = MotionSmoother(self.input.move)
        self._motion_task = None

    @property
    def id(self):
        return self.device["id"]

    def move(self, dx, dy, t=None):
        """Pointer motion, smoothed over Wi-Fi hiccups (see smoothing.py)."""
        self.motion.move(dx, dy, t)
        if self.motion.replaying and (self._motion_task is None or self._motion_task.done()):
            self._motion_task = asyncio.ensure_future(self._replay())

    async def _replay(self):
        while True:
            try:
                wait = self.motion.pump()
            except Exception:  # injection failure (e.g. an elevated window): drop the backlog
                self.motion.clear()
                return
            if wait is None:
                return
            await asyncio.sleep(max(wait, 1.0) / 1000.0)

    def stop_motion(self):
        self.motion.clear()
        if self._motion_task is not None:
            self._motion_task.cancel()

    async def send(self, obj):
        async with self.lock:
            if not self.ws.closed:
                await self.ws.send_bytes(self.channel.seal(obj))


_bg_tasks = set()


def _close_soon(ws, code, message):
    """Close without waiting for a peer that may be suspended (iOS background)."""
    t = asyncio.ensure_future(ws.close(code=code, message=message))
    _bg_tasks.add(t)
    t.add_done_callback(_bg_tasks.discard)


def _num(v, lim=5000.0) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise ValueError("bad number")
    return max(-lim, min(lim, float(v)))


class BoardpadServer:
    def __init__(self, config: Config, store: DeviceStore, backend: InputBackend, *,
                 pairing: PairingWindow = None, log=print, on_paired=None, https: bool = False,
                 port: int = None, wifi=None):
        self.config = config
        self.store = store
        self.backend = backend
        self.pairing = pairing
        self.log = log
        self.on_paired = on_paired
        self.https = https
        self.port = port or config.port
        self.os_name = detect_os()
        self.sessions: dict = {}
        self.limiter = RateLimiter()
        self.pending = 0
        self._static = static_dir()
        self._ca_der = None
        self.ips: list = []  # LAN addresses, kept current by the CLI
        self.wifi = wifi  # LowLatencyWifi, held while a phone is connected
        self._hiccup_report_at = time.monotonic()

    def _sync_wifi(self):
        if self.wifi is not None:
            self.wifi.set(bool(self.sessions))

    # ---------------------------------------------------------------- app
    def make_app(self) -> web.Application:
        app = web.Application(middlewares=[self._guard], client_max_size=64 * 1024)
        app.router.add_get("/ws", self._ws)
        app.router.add_get("/info", self._info)
        app.router.add_get("/boardpad-ca.crt", self._ca)
        for path in STATIC_FILES:
            app.router.add_get(path, self._file)
        return app

    @web.middleware
    async def _guard(self, request: web.Request, handler):
        ip = request.remote or ""
        if not is_lan_address(ip):
            self.log(f"Blocked request from non-local address {ip}")
            raise web.HTTPForbidden(text="boardpad only accepts connections from the local network")
        host, port = split_host_port(request.host)
        if not host_is_allowed(host, self.config.mdns_host) or (port is not None and port != self.port):
            raise web.HTTPMisdirectedRequest(text="unknown host")
        resp = await handler(request)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        return resp

    def _csp(self, request) -> str:
        host = request.host
        mdns = f"{self.config.mdns_host}:{self.port}"
        return ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; "
                f"manifest-src 'self'; worker-src 'self'; connect-src 'self' ws://{host} wss://{host} "
                f"http://{mdns} https://{mdns} ws://{mdns} wss://{mdns} "
                f"http://*:{self.port} https://*:{self.port} ws://*:{self.port} wss://*:{self.port}; "
                "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")

    async def _file(self, request: web.Request):
        name, ctype = STATIC_FILES[request.path]
        path = self._static / name
        if not path.is_file():
            raise web.HTTPNotFound()
        body = path.read_bytes()
        headers = {"Cache-Control": "no-cache"}
        if name in ("index.html", "sw.js"):
            body = body.replace(b"__VERSION__", __version__.encode())
        if name == "index.html":
            headers["Content-Security-Policy"] = self._csp(request)
            headers["Cache-Control"] = "no-store"
        return web.Response(body=body, content_type=ctype, headers=headers,
                            charset="utf-8" if ctype.startswith("text") or "json" in ctype else None)

    async def _info(self, request):
        # Public, non-secret facts (used by the phone to find the .local address).
        data = {"app": "boardpad", "v": 1, "version": __version__, "os": self.os_name,
                "mdns": self.config.mdns_host, "port": self.port, "https": self.https,
                "spk": b64e(self.config.server_pk), "ips": list(self.ips)}
        return web.json_response(data, headers={"Access-Control-Allow-Origin": "*", "Cache-Control": "no-store"})

    async def _ca(self, request):
        if not self.https:
            raise web.HTTPNotFound()
        if self._ca_der is None:
            from .tlsutil import ca_der

            self._ca_der = ca_der(self.config.dir)
        return web.Response(body=self._ca_der, content_type="application/x-x509-ca-cert",
                            headers={"Content-Disposition": 'attachment; filename="boardpad-ca.crt"'})

    def server_info(self, device) -> dict:
        return {"name": device["name"], "computer": socket.gethostname(), "os": self.os_name,
                "settings": self.store.settings_for(device["id"]), "mdns": self.config.mdns_host,
                "port": self.port, "https": self.https, "version": __version__, "ips": list(self.ips)}

    def _name_for(self, hint, info: str) -> str:
        """Name for a phone paired from the reconnect screen (no name on the command line)."""
        names = {d["name"].lower() for d in self.store.devices}
        if isinstance(hint, str) and 0 < len(hint.strip()) <= 40 and hint.isprintable()                 and hint.strip().lower() in names:
            return hint.strip()  # the same phone pairing again: replaces its old entry
        base = (info.split("·")[0].strip() if info else "") or "phone"
        base = "".join(ch for ch in base if ch.isprintable())[:30] or "phone"
        name, n = base, 2
        while name.lower() in names:
            name, n = f"{base} {n}", n + 1
        return name

    # ---------------------------------------------------------- websocket
    async def _ws(self, request: web.Request):
        ip = request.remote or ""
        origin = request.headers.get("Origin")
        if origin:
            scheme, _, rest = origin.partition("://")
            ohost, oport = split_host_port(rest)
            if scheme not in ("http", "https") or not host_is_allowed(ohost, self.config.mdns_host) \
                    or (oport or (443 if scheme == "https" else 80)) != self.port:
                self.log(f"Rejected WebSocket from {ip}: foreign origin {origin!r}")
                raise web.HTTPForbidden()
        if self.limiter.blocked(ip):
            raise web.HTTPTooManyRequests()
        if self.pending >= MAX_PENDING:
            raise web.HTTPServiceUnavailable()

        ws = web.WebSocketResponse(max_msg_size=16 * 1024, autoping=True, compress=False)
        await ws.prepare(request)
        sock = request.transport.get_extra_info("socket") if request.transport else None
        if sock is not None:
            try:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass

        session = None
        self.pending += 1
        try:
            session = await self._handshake(ws, ip)
        except asyncio.TimeoutError:
            await ws.close(code=CLOSE_BAD_REQUEST, message=b"timeout")
        finally:
            self.pending -= 1
        if session is None:
            if not ws.closed:
                await ws.close(code=CLOSE_BAD_REQUEST)
            return ws

        try:
            await self._session_loop(session)
        finally:
            session.stop_motion()
            session.input.release_all()
            if self.sessions.get(session.id) is session:
                del self.sessions[session.id]
            self._sync_wifi()
            self.log(f"'{session.device['name']}' disconnected")
        return ws

    async def _reject(self, ws, ip, code, why, count=True):
        if count:
            self.limiter.fail(ip)
        self.log(f"Rejected {ip}: {why}")
        await ws.close(code=code, message=why.encode()[:120])
        return None

    async def _handshake(self, ws, ip):
        msg = await asyncio.wait_for(ws.receive(), HANDSHAKE_TIMEOUT)
        if msg.type != WSMsgType.TEXT or len(msg.data) > 1024:
            return await self._reject(ws, ip, CLOSE_BAD_REQUEST, "bad hello")
        try:
            hello = json.loads(msg.data)
            assert isinstance(hello, dict)
        except Exception:
            return await self._reject(ws, ip, CLOSE_BAD_REQUEST, "bad hello")
        mode = hello.get("t")
        pw = None
        try:
            if mode == "pair":
                pw = self.pairing
                if pw is None or not pw.active:
                    why = "pairing code expired" if pw and pw.expired else "no pairing in progress"
                    return await self._reject(ws, ip, CLOSE_NO_PAIRING, why)
                client_pk = b64d(hello.get("pub", ""))
                reply, channel = server_handshake(hello, self.config.server_sk, self.config.server_pk,
                                                  client_pk, pw.code.encode())
                device = None
            elif mode == "conn":
                self.store.reload()
                device = self.store.get(str(hello.get("id", ""))[:64])
                if device is None:
                    return await self._reject(ws, ip, CLOSE_UNAUTHORIZED, "unknown or removed phone")
                client_pk = b64d(device["pub"])
                reply, channel = server_handshake(hello, self.config.server_sk, self.config.server_pk, client_pk)
            else:
                return await self._reject(ws, ip, CLOSE_BAD_REQUEST, "bad hello")
        except HandshakeError as e:
            return await self._reject(ws, ip, CLOSE_BAD_REQUEST, f"handshake failed ({e})")

        await ws.send_str(json.dumps(reply))
        msg = await asyncio.wait_for(ws.receive(), HANDSHAKE_TIMEOUT)
        if msg.type in (WSMsgType.CLOSE, WSMsgType.CLOSING, WSMsgType.CLOSED):
            # The phone refused us, e.g. this computer's key differs from the one it paired with.
            self.log(f"{ip} hung up during the handshake (if this keeps happening, re-pair the phone)")
            return None
        if msg.type != WSMsgType.BINARY:
            return await self._reject(ws, ip, CLOSE_BAD_REQUEST, "expected encrypted frame")
        try:
            first = channel.open(msg.data)
        except (HandshakeError, ValueError):
            if mode == "pair":
                pw.failures += 1
                left = MAX_PAIR_FAILURES - pw.failures
                note = f"{left} attempts left" if left > 0 else "code disabled: run register again"
                return await self._reject(ws, ip, CLOSE_BAD_CODE, f"wrong pairing code ({note})")
            return await self._reject(ws, ip, CLOSE_UNAUTHORIZED, f"bad credentials for '{device['name']}'")

        if mode == "pair":
            if not (isinstance(first, list) and first and first[0] == "pair"):
                return await self._reject(ws, ip, CLOSE_BAD_REQUEST, "bad pairing message")
            if not pw.active:  # another phone won the race
                return await self._reject(ws, ip, CLOSE_NO_PAIRING, "pairing code already used", count=False)
            meta = first[1] if len(first) > 1 and isinstance(first[1], dict) else {}
            pw.used = True
            info = str(meta.get("ua", ""))[:120]
            device = self.store.add(pw.name or self._name_for(meta.get("name"), info), client_pk, info)
            session = Session(ws, device, channel, self.backend, ip)
            await session.send(["paired", {"id": device["id"], "name": device["name"]}])
            self.log(f"Paired '{device['name']}' ({device['info'] or 'unknown device'}) from {ip}")
            if self.on_paired:
                self.on_paired(device)
        else:
            if not (isinstance(first, list) and first and first[0] == "auth"):
                return await self._reject(ws, ip, CLOSE_BAD_REQUEST, "bad auth message")
            session = Session(ws, device, channel, self.backend, ip)

        old = self.sessions.get(device["id"])
        if old is not None:
            old.stop_motion()
            old.input.release_all()
            _close_soon(old.ws, CLOSE_REPLACED, b"connected elsewhere")
        self.sessions[device["id"]] = session
        self._sync_wifi()
        self.store.touch(device["id"], ip)
        info = self.server_info(device)
        session.settings = info["settings"]
        await session.send(["ok", info])
        self.log(f"'{device['name']}' connected from {ip}")
        return session

    async def _session_loop(self, s: Session):
        async for msg in s.ws:
            if msg.type != WSMsgType.BINARY:
                await s.ws.close(code=CLOSE_BAD_REQUEST, message=b"plaintext frame")
                break
            try:
                data = s.channel.open(msg.data)
            except (HandshakeError, ValueError):
                self.log(f"Dropped connection of '{s.device['name']}': corrupt or forged frame")
                await s.ws.close(code=CLOSE_UNAUTHORIZED, message=b"bad frame")
                break
            s.last_rx = time.monotonic()
            try:
                await self._dispatch(s, data)
            except (ValueError, TypeError, KeyError, IndexError):
                pass  # malformed command from an authenticated phone: ignore it
            except Exception as e:  # injection failure, e.g. an elevated window has focus
                if not s.inject_error_logged:
                    self.log(f"Input error: {e}")
                    s.inject_error_logged = True

    async def _dispatch(self, s: Session, m):
        if not isinstance(m, list) or not m:
            return
        t = m[0]
        inp = s.input
        if t == "m":
            s.move(_num(m[1]), _num(m[2]), m[3] if len(m) > 3 else None)
            return
        if t != "p":
            s.motion.flush()  # clicks, keys and scrolls land where the pointer was sent
        if t == "s":
            inp.scroll(_num(m[1], 20000), _num(m[2], 20000))
        elif t == "c":
            btn = m[1]
            if btn not in BUTTONS:
                raise ValueError(btn)
            count = int(m[2]) if len(m) > 2 else 1
            inp.click(btn, max(1, min(3, count)))
        elif t in ("d", "u"):
            if m[1] not in BUTTONS:
                raise ValueError(m[1])
            inp.button(m[1], t == "d")
        elif t == "k":
            key = m[1]
            mods = m[2] if len(m) > 2 and isinstance(m[2], list) else []
            if not isinstance(key, str):
                raise ValueError("key")
            inp.tap(key, [x for x in mods if x in MODIFIERS])
        elif t == "t":  # text typed on the phone's own keyboard
            text = m[1]
            if not isinstance(text, str) or not 0 < len(text) <= MAX_TEXT:
                raise ValueError("text")
            inp.type_text(text)
        elif t in ("kd", "ku"):
            inp.modifier(m[1], t == "kd")
        elif t == "p":
            await s.send(["p", m[1] if len(m) > 1 and isinstance(m[1], (int, float)) else 0])
        elif t == "set":
            settings = self.store.update_settings(s.id, m[1])
            s.settings = settings
            await s.send(["settings", settings])
        elif t == "rel":
            inp.release_all()
        elif t == "forget":
            self.store.remove(s.id)
            self.log(f"'{s.device['name']}' unpaired itself")
            await s.ws.close(code=CLOSE_UNAUTHORIZED, message=b"forgotten")

    # ------------------------------------------------------ housekeeping
    async def housekeeping(self):
        """Kick revoked phones, time out idle connections, announce code expiry."""
        while True:
            await asyncio.sleep(1.0)
            try:
                changed = self.store.reload()
            except RuntimeError as e:
                self.log(str(e))
                continue
            now = time.monotonic()
            for s in list(self.sessions.values()):
                if changed and self.store.get(s.id) is not None:
                    settings = self.store.settings_for(s.id)
                    if settings != s.settings:  # e.g. `boardpad settings --sensitivity 3`
                        s.settings = settings
                        try:
                            await s.send(["settings", settings])
                        except Exception:
                            pass
                if self.store.get(s.id) is None:
                    self.log(f"'{s.device['name']}' was removed: disconnecting it")
                    s.stop_motion()
                    s.input.release_all()
                    del self.sessions[s.id]
                    _close_soon(s.ws, CLOSE_UNAUTHORIZED, b"removed")
                elif now - s.last_rx > IDLE_TIMEOUT:
                    s.stop_motion()
                    s.input.release_all()
                    del self.sessions[s.id]
                    _close_soon(s.ws, 1001, b"idle")
            self._sync_wifi()
            if now - self._hiccup_report_at >= HICCUP_REPORT_S:
                self._hiccup_report_at = now
                for s in self.sessions.values():
                    n, worst = s.motion.take_stats()
                    if n:
                        self.log(f"Wi-Fi hiccups from '{s.device['name']}': {n} in the last minute, up to "
                                 f"{worst:.0f} ms late (smoothed over)")
            pw = self.pairing
            if pw and not pw.active and not pw.used and not pw.announced_end:
                pw.announced_end = True
                if pw.expired:
                    self.log("The code expired. Press Enter in this terminal for a new one.")
                else:
                    self.log("Too many wrong code attempts: the code is disabled. Press Enter for a new one.")

    async def close_all(self):
        for s in list(self.sessions.values()):
            s.stop_motion()
            s.input.release_all()
            await s.ws.close(code=1001, message=b"server stopping")
