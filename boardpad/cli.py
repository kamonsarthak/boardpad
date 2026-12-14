"""boardpad command line."""

from __future__ import annotations

import argparse
import asyncio
import ctypes
import json
import os
import socket
import sys
import tempfile
import time
import urllib.request
import webbrowser
from datetime import datetime

from . import __version__
from .config import DEFAULT_SETTINGS, Config, DeviceStore, clean_settings
from .crypto import format_code
from .netutil import lan_ips
from .platform_info import detect_os, os_pretty, permission_report

# ----------------------------------------------------------------- output


def _enable_vt():
    if sys.platform == "win32":
        try:
            k = ctypes.windll.kernel32
            h = k.GetStdHandle(-11)
            mode = ctypes.c_uint32()
            if k.GetConsoleMode(h, ctypes.byref(mode)):
                k.SetConsoleMode(h, mode.value | 0x0004)  # ENABLE_VIRTUAL_TERMINAL_PROCESSING
        except Exception:
            pass
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _color() -> bool:
    return sys.stdout.isatty() and not os.environ.get("NO_COLOR")


def style(text, code):
    return f"\x1b[{code}m{text}\x1b[0m" if _color() else text


def bold(t):
    return style(t, "1")


def dim(t):
    return style(t, "2")


def green(t):
    return style(t, "32")


def yellow(t):
    return style(t, "33")


def red(t):
    return style(t, "31")


def log(msg):
    print(f"{dim(datetime.now().strftime('%H:%M:%S'))}  {msg}", flush=True)


def qr_text(data: str) -> str:
    """A QR code drawn with half blocks: two modules per character cell."""
    import qrcode

    qr = qrcode.QRCode(border=2, error_correction=qrcode.constants.ERROR_CORRECT_L)
    qr.add_data(data)
    qr.make(fit=True)
    m = qr.get_matrix()  # True = dark module
    if len(m) % 2:
        m.append([False] * len(m[0]))
    out = []
    for y in range(0, len(m), 2):
        cells = []
        for top, bot in zip(m[y], m[y + 1]):
            if _color():  # black on white, whatever the terminal theme
                cells.append({(False, False): " ", (True, False): "▀",
                              (False, True): "▄", (True, True): "█"}[(top, bot)])
            else:  # assume a dark terminal: draw the light modules
                cells.append({(False, False): "█", (True, False): "▄",
                              (False, True): "▀", (True, True): " "}[(top, bot)])
        line = "".join(cells)
        out.append("  " + (f"\x1b[38;5;16;48;5;231m{line}\x1b[0m" if _color() else line))
    return "\n".join(out)


def open_qr_image(data: str):
    import qrcode
    import qrcode.image.svg

    img = qrcode.make(data, image_factory=qrcode.image.svg.SvgPathFillImage, box_size=20, border=3)
    path = os.path.join(tempfile.gettempdir(), "boardpad-pair.svg")
    with open(path, "wb") as f:
        img.save(f)
    webbrowser.open("file:///" + path.replace("\\", "/"))
    return path


# ----------------------------------------------------------------- server


def _running_instance(port: int):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/info", timeout=1.5) as r:
            data = json.loads(r.read())
            return data if data.get("app") == "boardpad" else None
    except Exception:
        try:  # maybe it runs with HTTPS
            import ssl

            ctx = ssl._create_unverified_context()
            with urllib.request.urlopen(f"https://127.0.0.1:{port}/info", timeout=1.5, context=ctx) as r:
                data = json.loads(r.read())
                return data if data.get("app") == "boardpad" else None
        except Exception:
            return None


def _print_permission_problems(include_network=True):
    rep = permission_report(include_network=include_network)
    for c in rep.blocking:
        print(yellow("! " + c.title))
        if c.detail:
            print("  " + c.detail)
    return rep


def _stdin_lines(loop, callback):
    """Call callback() on the event loop whenever Enter is pressed (daemon thread)."""
    import threading

    if not sys.stdin or not sys.stdin.isatty():
        return False

    def reader():
        while True:
            try:
                line = sys.stdin.readline()
            except Exception:
                return
            if not line:
                return
            loop.call_soon_threadsafe(callback)

    threading.Thread(target=reader, name="boardpad-stdin", daemon=True).start()
    return True


async def _serve(args, cfg: Config, store: DeviceStore, pair_name=None, offer_code=True) -> int:
    """Run the server. pair_name: `register NAME`; offer_code: show a QR + short code
    (on `start` it lets a phone reconnect after losing its pairing or the address)."""
    from aiohttp import web

    from .input import get_backend
    from .mdns import MdnsAdvertiser
    from .server import MAX_PAIR_FAILURES, BoardpadServer, PairingWindow

    port = cfg.port
    https = cfg.data.get("https", False)
    scheme = "https" if https else "http"
    try:
        backend = get_backend(dry_run=args.dry_run)
    except Exception as e:
        print(red(f"Cannot control input on this computer: {e}"))
        return 1
    if args.dry_run:
        from .input import RecordingBackend

        if isinstance(backend, RecordingBackend):
            backend._echo = lambda ev: log(dim(f"(dry run) {ev}"))

    ips = lan_ips()
    ssl_ctx = None
    if https:
        from .tlsutil import ensure_server_cert, ssl_context

        ssl_ctx = ssl_context(cfg.dir, [cfg.mdns_host, "localhost"], ips + ["127.0.0.1"])

    print(f"{bold('boardpad')} {__version__}  ·  {os_pretty()}  ·  input: {backend.name}")
    _print_permission_problems()

    def on_paired(dev):
        log(green(f"'{dev['name']}' is now a trackpad and keyboard for this computer."))
        log("Tip: add boardpad to the phone's Home Screen for the full-screen app.")

    from .wifi import LowLatencyWifi

    wifi = LowLatencyWifi(log=lambda m: log(dim(m)))
    srv = BoardpadServer(cfg, store, backend, log=log, on_paired=on_paired, https=https, port=port, wifi=wifi)
    srv.ips = ips
    runner = web.AppRunner(srv.make_app(), access_log=None, handle_signals=False)
    await runner.setup()
    site = web.TCPSite(runner, host=args.bind, port=port, ssl_context=ssl_ctx)
    try:
        await site.start()
    except OSError as e:
        await runner.cleanup()
        if _running_instance(port):
            print(red(f"boardpad is already running (port {port}), probably in another terminal."))
            print("Stop it with Ctrl+C there, then run this command again.")
        else:
            print(red(f"Cannot listen on port {port}: {e}"))
            print("Choose another port with --port, e.g. `boardpad start --port 8780` (it is remembered).")
        return 1

    mdns = MdnsAdvertiser(cfg.data["mdns_name"], port)
    mdns_ok = False
    if ips:
        try:
            await asyncio.wait_for(mdns.start(ips), 10)
            mdns_ok = True
        except Exception as e:
            log(yellow(f"mDNS (.local name) unavailable: {e}. The phone will use the IP address."))

    if not ips:
        print(red("No local network address found. Connect this computer to Wi-Fi/Ethernet."))
    else:
        print(f"Listening on the local network: {bold(f'{scheme}://{ips[0]}:{port}')}"
              + (f"  ·  {cfg.mdns_host}:{port}" if mdns_ok else ""))
        if len(ips) > 1:
            print(dim("Other addresses: " + ", ".join(ips[1:])))
    if pair_name is None and store.devices:
        print(f"Paired phones: {', '.join(d['name'] for d in store.devices)}. "
              "Open boardpad on the phone (Home Screen icon).")

    loop = asyncio.get_running_loop()
    interactive = False

    def show_code(reason=None):
        """Open a new one-time code and print the QR with the code under it."""
        if not ips:
            return
        pw = PairingWindow(pair_name, args.expires, ip=ips[0])
        srv.pairing = pw
        url = f"{scheme}://{ips[0]}:{port}/#p={pw.code}"
        print()
        if reason:
            log(reason)
        if pair_name:
            print(bold(f'Pair a phone as "{pair_name}"'))
            if any(d["name"].lower() == pair_name.lower() for d in store.devices):
                print(yellow(f'  ("{pair_name}" is already registered; pairing again replaces its old key.)'))
        else:
            print(bold("Connect a phone") + dim("  (new, or reconnecting after it lost its pairing or the address)"))
        print(qr_text(url))
        expiry = datetime.fromtimestamp(time.time() + pw.seconds_left()).strftime("%H:%M")
        print(f"  Code: {bold(format_code(pw.code))}   "
              + dim(f"one-time · expires {expiry} · {MAX_PAIR_FAILURES} wrong tries"))
        print(f"  Scan the QR with the phone camera (same Wi-Fi), or tap {bold('Enter code')} in the app.")
        print(dim(f"  Address: {scheme}://{ips[0]}:{port}" + ("   ·   Press Enter here for a new code." if interactive else "")))
        if https:
            print(dim(f"  HTTPS mode: install and trust the certificate on the phone first: "
                      f"{scheme}://{ips[0]}:{port}/boardpad-ca.crt (see README)."))
        if args.qr_image:
            print(dim(f"  QR image: {open_qr_image(url)}"))
        print()

    if offer_code or pair_name:
        interactive = _stdin_lines(loop, lambda: show_code("New code:"))
        show_code()
        log("Waiting for the phone…  (Ctrl+C to stop)" if pair_name else "Ready.  (Ctrl+C to stop)")
    else:
        log("Ready.  (Ctrl+C to stop)")

    housekeeping = asyncio.ensure_future(srv.housekeeping())

    async def watch_ips():
        nonlocal ips
        while True:
            await asyncio.sleep(5)
            new = lan_ips()
            if new != ips and new:
                ips = new
                srv.ips = new
                if mdns_ok:
                    try:
                        await mdns.update(new)
                    except Exception as e:
                        log(yellow(f"mDNS update failed: {e}"))
                if ssl_ctx is not None:  # the certificate must name the new address
                    try:
                        crt, key = ensure_server_cert(cfg.dir, [cfg.mdns_host, "localhost"], new + ["127.0.0.1"])
                        ssl_ctx.load_cert_chain(str(crt), str(key))
                    except Exception as e:
                        log(yellow(f"Could not renew the HTTPS certificate: {e}"))
                if offer_code or pair_name:
                    show_code(f"This computer's address changed to {', '.join(new)}. New code:")
                else:
                    log(f"This computer's address changed to {', '.join(new)}.")

    watcher = asyncio.ensure_future(watch_ips())
    try:
        while True:
            await asyncio.sleep(0.5)
            pw = srv.pairing
            if pair_name and pw and not pw.active and not pw.used and not store.devices and not interactive:
                log("No phone was paired. Exiting.")
                return 1
    except (asyncio.CancelledError, KeyboardInterrupt):
        pass
    finally:
        housekeeping.cancel()
        watcher.cancel()
        await srv.close_all()
        wifi.set(False)
        try:
            await asyncio.wait_for(mdns.stop(), 3)
        except Exception:
            pass
        await runner.cleanup()
        log("Stopped.")
    return 0


def _apply_server_flags(args, cfg: Config):
    changed = False
    if getattr(args, "port", None):
        cfg.data["port"] = args.port
        changed = True
    if getattr(args, "https", None) is not None:
        cfg.data["https"] = args.https
        changed = True
    if changed:
        cfg.save()


def _run(coro) -> int:
    try:
        return asyncio.run(coro)
    except KeyboardInterrupt:
        log("Stopped.")
        return 0


# ----------------------------------------------------------------- commands


def cmd_register(args) -> int:
    name = " ".join(args.name).strip() if args.name else "phone"
    if not (1 <= len(name) <= 40) or not name.isprintable():
        print(red("Give the device a short name, e.g. `boardpad register phone`."))
        return 2
    cfg = Config()
    _apply_server_flags(args, cfg)
    store = DeviceStore()
    return _run(_serve(args, cfg, store, pair_name=name))


def cmd_start(args) -> int:
    cfg = Config()
    _apply_server_flags(args, cfg)
    store = DeviceStore()
    if not store.devices:
        print("No phones are registered yet. Run:  " + bold("boardpad register phone"))
        return 1
    return _run(_serve(args, cfg, store, offer_code=not args.no_code))


def _fmt_time(ts):
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M") if ts else "never"


def cmd_list(args) -> int:
    store = DeviceStore()
    if not store.devices:
        print("No phones registered. Pair one with:  " + bold("boardpad register phone"))
        return 0
    rows = [("NAME", "ID", "PAIRED", "LAST SEEN", "DEVICE")]
    for d in store.devices:
        seen = _fmt_time(d.get("last_seen"))
        if d.get("last_ip"):
            seen += f" ({d['last_ip']})"
        rows.append((d["name"], d["id"], _fmt_time(d.get("created")), seen, d.get("info") or ""))
    widths = [max(len(r[i]) for r in rows) for i in range(5)]
    for i, r in enumerate(rows):
        line = "  ".join(c.ljust(widths[j]) for j, c in enumerate(r)).rstrip()
        print(bold(line) if i == 0 else line)
    return 0


def cmd_remove(args) -> int:
    store = DeviceStore()
    if args.all:
        targets = list(store.devices)
    elif args.device:
        targets = store.find(" ".join(args.device))
    else:
        print("Say which phone: `boardpad remove phone` (see `boardpad list`), or --all.")
        return 2
    if not targets:
        print(red("No such phone. Registered: " + (", ".join(d["name"] for d in store.devices) or "none")))
        return 1
    if len(targets) > 1 and not args.all:
        print(red("Several phones match; use the ID from `boardpad list`."))
        return 1
    for d in targets:
        store.remove(d["id"])
        print(f"Removed '{d['name']}' ({d['id']}). Its key is revoked; if it is connected it is "
              "disconnected within a second.")
    return 0


def cmd_settings(args) -> int:
    store = DeviceStore()
    targets = store.find(" ".join(args.device)) if args.device else list(store.devices)
    if not targets:
        print(red("No matching phones."))
        return 1
    new = {}
    for key in ("sensitivity", "acceleration", "scroll_speed"):
        v = getattr(args, key)
        if v is not None:
            new[key] = v
    if args.natural is not None:
        new["natural_scroll"] = args.natural
    cleaned = clean_settings(new)
    for d in targets:
        s = store.update_settings(d["id"], cleaned) if cleaned else store.settings_for(d["id"])
        print(bold(d["name"]) + ":  " + "  ".join(f"{k}={v}" for k, v in s.items()))
    if cleaned:
        print(dim("Saved. A running boardpad sends it to connected phones right away. You can also change "
                  "these in the phone's ⚙ settings."))
    return 0


def cmd_doctor(args) -> int:
    from .input import get_backend

    cfg = Config()
    print(bold("boardpad doctor"))
    print(f"  version     {__version__}")
    print(f"  os          {os_pretty()}  (detected: {detect_os()})")
    print(f"  python      {sys.version.split()[0]}  {sys.executable}")
    print(f"  config      {cfg.dir}")
    try:
        b = get_backend()
        print(f"  input       {green(b.name)}")
    except Exception as e:
        print(f"  input       {red(str(e))}")
    ips = lan_ips()
    print(f"  addresses   {', '.join(ips) if ips else red('none (not connected to a network?)')}")
    print(f"  port        {cfg.port}  ({'HTTPS' if cfg.data.get('https') else 'HTTP + end-to-end encryption'})")
    inst = _running_instance(cfg.port)
    print(f"  server      {'running' if inst else 'not running'}")
    print(f"  mdns name   {cfg.mdns_host}")
    print()
    print(bold("Permissions and network"))
    rep = permission_report(include_network=True)
    for c in rep.checks:
        mark = green("ok") if c.ok else yellow("!!")
        print(f"  [{mark}] {c.title}")
        if c.detail:
            print(f"        {c.detail}")
    if ips and not inst and not args.quick:
        print()
        print(bold("mDNS self-test"))
        ok = asyncio.run(_mdns_selftest(cfg, ips))
        print("  " + (green(f"{cfg.mdns_host} resolves on this computer.") if ok else
                      yellow(f"{cfg.mdns_host} did not resolve locally (the phone may still manage; it falls "
                             "back to the IP address).")))
    return 0 if not rep.blocking else 1


async def _mdns_selftest(cfg, ips) -> bool:
    from .mdns import MdnsAdvertiser

    adv = MdnsAdvertiser(cfg.data["mdns_name"], cfg.port)
    try:
        await asyncio.wait_for(adv.start(ips), 10)
    except Exception as e:
        print(f"  {red('could not advertise: ' + str(e))}")
        return False
    try:
        loop = asyncio.get_running_loop()
        for _ in range(3):
            try:
                res = await asyncio.wait_for(loop.getaddrinfo(cfg.mdns_host, cfg.port, family=socket.AF_INET), 4)
                if any(r[4][0] in ips for r in res):
                    return True
            except Exception:
                await asyncio.sleep(0.5)
        return False
    finally:
        await adv.stop()


# ----------------------------------------------------------------- argparse


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="boardpad", description="Use your phone as a trackpad and keyboard for this computer.")
    p.add_argument("--version", action="version", version=f"boardpad {__version__}")
    sub = p.add_subparsers(dest="cmd", metavar="COMMAND")

    def server_opts(sp):
        sp.add_argument("--port", type=int, help="port to listen on (remembered)")
        g = sp.add_mutually_exclusive_group()
        g.add_argument("--https", dest="https", action="store_true", default=None,
                       help="serve over HTTPS with a local certificate (remembered; see README)")
        g.add_argument("--http", dest="https", action="store_false", help="back to plain HTTP (default)")
        sp.add_argument("--bind", default="0.0.0.0", help=argparse.SUPPRESS)
        sp.add_argument("--dry-run", action="store_true", help="log input events instead of performing them")

    r = sub.add_parser("register", help="pair a new phone (shows a QR code), then keep serving it")
    r.add_argument("name", nargs="*", help="a name for the phone (default: phone)")
    r.add_argument("--expires", type=int, default=300, help="seconds until the pairing code expires (default 300)")
    r.add_argument("--qr-image", action="store_true", help="also open the QR code as an image")
    server_opts(r)
    r.set_defaults(func=cmd_register)

    s = sub.add_parser("start", help="start the server for already paired phones (shows a reconnect QR + code)")
    s.add_argument("--no-code", action="store_true", help="don't show a QR/code (no pairing possible)")
    s.add_argument("--expires", type=int, default=300, help="seconds until the code expires (default 300)")
    s.add_argument("--qr-image", action="store_true", help="also open the QR code as an image")
    server_opts(s)
    s.set_defaults(func=cmd_start)

    sub.add_parser("list", help="list paired phones").set_defaults(func=cmd_list)

    rm = sub.add_parser("remove", help="revoke a paired phone")
    rm.add_argument("device", nargs="*", help="name or id (see `boardpad list`)")
    rm.add_argument("--all", action="store_true", help="remove every phone")
    rm.set_defaults(func=cmd_remove)

    st = sub.add_parser("settings", help="show or change pointer settings")
    st.add_argument("device", nargs="*", help="name or id (default: all phones)")
    st.add_argument("--sensitivity", type=float, help=f"pointer speed (default {DEFAULT_SETTINGS['sensitivity']})")
    st.add_argument("--acceleration", type=float, help=f"0 = none (default {DEFAULT_SETTINGS['acceleration']})")
    st.add_argument("--scroll-speed", dest="scroll_speed", type=float, help="scroll multiplier (default 1.0)")
    g = st.add_mutually_exclusive_group()
    g.add_argument("--natural", dest="natural", action="store_true", default=None, help="natural scrolling")
    g.add_argument("--no-natural", dest="natural", action="store_false", help="traditional scrolling")
    st.set_defaults(func=cmd_settings)

    d = sub.add_parser("doctor", help="check OS support, permissions and network")
    d.add_argument("--quick", action="store_true", help="skip the mDNS self-test")
    d.set_defaults(func=cmd_doctor)
    return p


def main(argv=None) -> int:
    _enable_vt()
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 0
    try:
        return args.func(args) or 0
    except RuntimeError as e:
        print(red(str(e)))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
