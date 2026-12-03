import asyncio
import json
import socket

import aiohttp
import pytest
from aiohttp import web

from boardpad import crypto
from boardpad.config import Config, DeviceStore
from boardpad.input import RecordingBackend
from boardpad.server import BoardpadServer, PairingWindow


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class Harness:
    """A real boardpad server on 127.0.0.1 with a recording input backend."""

    def __init__(self, tmp_path, pair_name="phone", ttl=60, code="ABCDEFGH", host="127.0.0.1", port=None):
        self.cfg = Config(tmp_path)
        self.store = DeviceStore(tmp_path)
        self.backend = RecordingBackend()
        self.logs = []
        self.host = host
        self.port = port or free_port()
        self.pairing = PairingWindow(pair_name, ttl, code=code) if code else None  # pair_name=None: like `boardpad start`
        self.srv = BoardpadServer(self.cfg, self.store, self.backend, pairing=self.pairing,
                                  log=self.logs.append, port=self.port)
        self.base = f"http://{host}:{self.port}"

    async def __aenter__(self):
        self.runner = web.AppRunner(self.srv.make_app())
        await self.runner.setup()
        await web.TCPSite(self.runner, self.host, self.port).start()
        self.hk = asyncio.ensure_future(self.srv.housekeeping())
        self.http = aiohttp.ClientSession()
        return self

    async def __aexit__(self, *exc):
        self.hk.cancel()
        await self.http.close()
        await self.srv.close_all()
        await self.runner.cleanup()

    async def stop_site(self):
        await self.srv.close_all()
        await self.runner.cleanup()

    async def start_site(self):
        self.runner = web.AppRunner(self.srv.make_app())
        await self.runner.setup()
        await web.TCPSite(self.runner, self.host, self.port).start()

    async def ws(self, **kw):
        return await self.http.ws_connect(self.base + "/ws", **kw)

    async def pair(self, code="ABCDEFGH"):
        """Pair like the phone does. Returns (ws, channel, creds) or (ws, None, close_code)."""
        csk, cpk = crypto.new_keypair()
        ws = await self.ws()
        hello, complete = crypto.client_handshake_start("pair", csk, cpk)
        await ws.send_str(json.dumps(hello))
        msg = await ws.receive()
        if msg.type != aiohttp.WSMsgType.TEXT:
            return ws, None, msg.data
        ch = complete(json.loads(msg.data), code.encode())
        await ws.send_bytes(ch.seal(["pair", {"ua": "iPhone · iOS 18.1"}]))
        msg = await ws.receive()
        if msg.type != aiohttp.WSMsgType.BINARY:
            return ws, None, msg.data
        paired = ch.open(msg.data)
        assert paired[0] == "paired"
        ok = ch.open((await ws.receive()).data)
        assert ok[0] == "ok"
        return ws, ch, {"id": paired[1]["id"], "sk": csk, "pk": cpk, "spk": crypto.b64d(json.loads(json.dumps(
            crypto.b64e(self.cfg.server_pk))))}

    async def connect(self, creds):
        ws = await self.ws()
        hello, complete = crypto.client_handshake_start("conn", creds["sk"], creds["pk"], creds["id"])
        await ws.send_str(json.dumps(hello))
        msg = await ws.receive()
        if msg.type != aiohttp.WSMsgType.TEXT:
            return ws, None, msg.data
        ch = complete(json.loads(msg.data), pinned_spk=creds["spk"])
        await ws.send_bytes(ch.seal(["auth"]))
        msg = await ws.receive()
        if msg.type != aiohttp.WSMsgType.BINARY:
            return ws, None, msg.data
        return ws, ch, ch.open(msg.data)

    async def wait_for(self, pred, timeout=3.0):
        end = asyncio.get_event_loop().time() + timeout
        while asyncio.get_event_loop().time() < end:
            if pred():
                return True
            await asyncio.sleep(0.02)
        return False


@pytest.fixture
def run():
    def _run(coro, timeout=30):
        return asyncio.run(asyncio.wait_for(coro, timeout))
    return _run


# ---------------------------------------------------------------- browser for UI tests
_BROWSERS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser",
]


def browser_exe():
    import os

    env = os.environ.get("BOARDPAD_TEST_BROWSER_EXE")
    if env:
        return env
    return next((b for b in _BROWSERS if os.path.exists(b)), None)


class launched_browser:
    """Start Chrome/Edge ourselves and attach over CDP; kill the process tree on exit.

    Playwright's browser.close() can hang for a long time on Windows; killing is
    instant and leaves nothing behind."""

    def __init__(self, p, args=()):
        self.p, self.args = p, list(args)

    async def __aenter__(self):
        import os
        import shutil
        import subprocess
        import tempfile
        import urllib.request

        exe = browser_exe()
        if not exe:
            pytest.skip("Chrome or Edge not installed")
        self.port = free_port()
        self.udd = tempfile.mkdtemp(prefix="boardpad-test-browser-")
        self.proc = subprocess.Popen(
            [exe, "--headless=new", f"--remote-debugging-port={self.port}", f"--user-data-dir={self.udd}",
             "--no-first-run", "--no-default-browser-check", "--disable-background-networking",
             "--disable-component-update", "--disable-sync", *self.args, "about:blank"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(150):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{self.port}/json/version", timeout=1).read()
                break
            except Exception:
                await asyncio.sleep(0.1)
        self.browser = await self.p.chromium.connect_over_cdp(f"http://127.0.0.1:{self.port}")
        self._shutil, self._os = shutil, os
        return self.browser

    async def __aexit__(self, *exc):
        import subprocess

        if os_name() == "nt":
            subprocess.run(["taskkill", "/PID", str(self.proc.pid), "/T", "/F"], capture_output=True)
        else:
            self.proc.kill()
        try:
            self.proc.wait(timeout=10)
        except Exception:
            pass
        await asyncio.sleep(0.3)
        self._shutil.rmtree(self.udd, ignore_errors=True)


def os_name():
    import os

    return os.name
