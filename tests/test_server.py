import asyncio
import json

import aiohttp

from boardpad import crypto
from boardpad.netutil import host_is_allowed, is_lan_address, split_host_port
from conftest import Harness


def test_lan_address_rules():
    for ip in ["192.168.1.20", "10.0.0.5", "172.16.3.4", "127.0.0.1", "169.254.1.1", "::1", "fe80::1%12",
               "fd12::1", "::ffff:192.168.1.9"]:
        assert is_lan_address(ip), ip
    for ip in ["8.8.8.8", "100.64.1.1", "172.32.0.1", "2001:4860::1", "", "nonsense"]:
        assert not is_lan_address(ip), ip
    assert host_is_allowed("boardpad-ab12.local", "boardpad-ab12.local")
    assert host_is_allowed("192.168.1.5", "x.local")
    assert not host_is_allowed("evil.example", "x.local")
    assert split_host_port("[::1]:8765") == ("[::1]", 8765)
    assert split_host_port("a.local:80") == ("a.local", 80)


def test_static_info_and_host_check(tmp_path, run):
    async def go():
        async with Harness(tmp_path) as h:
            r = await h.http.get(h.base + "/")
            body = await r.text()
            assert r.status == 200 and "__VERSION__" not in body and "boardpad" in body
            assert "script-src 'self'" in r.headers["Content-Security-Policy"]
            assert r.headers["X-Frame-Options"] == "DENY"
            for path in ["/app.js", "/proto.js", "/nacl-fast.min.js", "/app.css", "/manifest.webmanifest",
                         "/icon-180.png"]:
                assert (await h.http.get(h.base + path)).status == 200, path
            info = await (await h.http.get(h.base + "/info")).json()
            assert info["spk"] == crypto.b64e(h.cfg.server_pk) and info["mdns"] == h.cfg.mdns_host
            # DNS rebinding: a foreign Host header is refused
            r = await h.http.get(h.base + "/", headers={"Host": f"evil.example:{h.port}"})
            assert r.status == 421
            r = await h.http.get(h.base + "/", headers={"Host": f"{h.cfg.mdns_host}:{h.port}"})
            assert r.status == 200
            assert (await h.http.get(h.base + "/boardpad-ca.crt")).status == 404  # HTTP mode
            assert (await h.http.get(h.base + "/../config.json")).status == 404
    run(go())


def test_pairing_then_input_then_code_is_single_use(tmp_path, run):
    async def go():
        async with Harness(tmp_path) as h:
            ws, ch, creds = await h.pair()
            assert ch is not None
            dev = h.store.devices[0]
            assert dev["name"] == "phone" and dev["info"].startswith("iPhone")
            await ws.send_bytes(ch.seal(["m", 3.6, -1.2]))
            await ws.send_bytes(ch.seal(["c", "left", 1]))
            await ws.send_bytes(ch.seal(["k", "H", []]))
            await ws.send_bytes(ch.seal(["k", "c", ["ctrl"]]))
            await ws.send_bytes(ch.seal(["t", "héllo 👍"]))  # from the phone's own keyboard
            await ws.send_bytes(ch.seal(["t", "x" * 5000]))  # too long: ignored
            await ws.send_bytes(ch.seal(["t", 42]))  # malformed: ignored
            await ws.send_bytes(ch.seal(["s", 0, -240]))
            await ws.send_bytes(ch.seal(["p", 123.4]))
            pong = ch.open((await ws.receive()).data)
            assert pong == ["p", 123.4]
            assert h.backend.events == [
                ("move", 3, -1), ("click", "left", 1), ("text", "H"),
                ("key", "ctrl", True), ("key", "c", True), ("key", "c", False), ("key", "ctrl", False),
                ("text", "héllo 👍"),
                ("scroll", 0, -240),
            ]
            # settings round trip, clamped server-side
            await ws.send_bytes(ch.seal(["set", {"sensitivity": 50, "natural_scroll": False}]))
            s = ch.open((await ws.receive()).data)
            assert s[0] == "settings" and s[1]["sensitivity"] == 6.0 and s[1]["natural_scroll"] is False
            await ws.close()
            # the code was consumed
            ws2, ch2, code = await h.pair()
            assert ch2 is None and code == 4004
            # but the paired phone can reconnect with its own key
            ws3, ch3, ok = await h.connect(creds)
            assert ok[0] == "ok" and ok[1]["name"] == "phone" and ok[1]["settings"]["sensitivity"] == 6.0
            await ws3.close()
    run(go())


def test_wrong_code_limits_attempts(tmp_path, run):
    async def go():
        async with Harness(tmp_path) as h:
            for i in range(5):
                _, ch, code = await h.pair("ABCDEFGJ")
                assert ch is None and code == 4003
            _, ch, code = await h.pair("ABCDEFGH")  # right code, but it was disabled
            assert ch is None and code == 4004
            assert h.store.devices == []
            assert any("wrong pairing code" in line for line in h.logs)
    run(go())


def test_expired_code(tmp_path, run):
    async def go():
        async with Harness(tmp_path, ttl=0.2) as h:
            await asyncio.sleep(0.3)
            _, ch, code = await h.pair()
            assert ch is None and code == 4004
    run(go())


def test_unpaired_and_forged_connections_rejected(tmp_path, run):
    async def go():
        async with Harness(tmp_path) as h:
            ws, ch, creds = await h.pair()
            await ws.close()
            # unknown device id
            fake = dict(creds, id="0123456789abcdef")
            _, ch2, code = await h.connect(fake)
            assert ch2 is None and code == 4001
            # right id, wrong key (e.g. a stolen id without the phone's secret)
            sk, pk = crypto.new_keypair()
            _, ch3, code = await h.connect(dict(creds, sk=sk, pk=pk))
            assert ch3 is None and code == 4001
            # plaintext command instead of the handshake
            ws4 = await h.ws()
            await ws4.send_str(json.dumps(["m", 100, 100]))
            msg = await ws4.receive()
            assert msg.type == aiohttp.WSMsgType.CLOSE and msg.data == 4000
            # tampered frame after a valid login
            ws5, ch5, ok = await h.connect(creds)
            frame = bytearray(ch5.seal(["m", 1, 1]))
            frame[-1] ^= 1
            await ws5.send_bytes(bytes(frame))
            msg = await ws5.receive()
            assert msg.type == aiohttp.WSMsgType.CLOSE and msg.data == 4001
            assert h.backend.events == []
    run(go())


def test_foreign_origin_rejected(tmp_path, run):
    async def go():
        async with Harness(tmp_path) as h:
            try:
                await h.ws(headers={"Origin": "http://evil.example"})
                raise AssertionError("should have been refused")
            except aiohttp.WSServerHandshakeError as e:
                assert e.status == 403
            ws = await h.ws(headers={"Origin": f"http://{h.cfg.mdns_host}:{h.port}"})
            await ws.close()
    run(go())


def test_disconnect_releases_held_input(tmp_path, run):
    async def go():
        async with Harness(tmp_path) as h:
            ws, ch, _ = await h.pair()
            await ws.send_bytes(ch.seal(["kd", "shift"]))
            await ws.send_bytes(ch.seal(["d", "left"]))
            assert await h.wait_for(lambda: ("button", "left", True) in h.backend.events)
            await ws.close()
            assert await h.wait_for(lambda: ("button", "left", False) in h.backend.events)
            assert ("key", "shift", False) in h.backend.events
    run(go())


def test_remove_kicks_connected_phone_and_replacement(tmp_path, run):
    async def go():
        async with Harness(tmp_path) as h:
            ws, ch, creds = await h.pair()
            # same phone opens a second window: the first is closed with 4009
            ws2, ch2, ok = await h.connect(creds)
            msg = await ws.receive()
            assert msg.type == aiohttp.WSMsgType.CLOSE and msg.data == 4009
            # `boardpad remove phone` from another process
            from boardpad.config import DeviceStore

            DeviceStore(h.cfg.dir).remove(creds["id"])
            msg = await ws2.receive(timeout=5)
            assert msg.type == aiohttp.WSMsgType.CLOSE and msg.data == 4001
            _, ch3, code = await h.connect(creds)
            assert ch3 is None and code == 4001
    run(go())


def test_forget_from_phone(tmp_path, run):
    async def go():
        async with Harness(tmp_path) as h:
            ws, ch, creds = await h.pair()
            await ws.send_bytes(ch.seal(["forget"]))
            msg = await ws.receive()
            assert msg.type == aiohttp.WSMsgType.CLOSE and msg.data == 4001
            assert h.store.devices == []
    run(go())


def test_cli_settings_change_is_pushed_to_connected_phone(tmp_path, run):
    async def go():
        async with Harness(tmp_path) as h:
            ws, ch, creds = await h.pair()
            from boardpad.config import DeviceStore

            DeviceStore(h.cfg.dir).update_settings(creds["id"], {"sensitivity": 3.3})
            msg = await ws.receive(timeout=5)
            s = ch.open(msg.data)
            assert s[0] == "settings" and s[1]["sensitivity"] == 3.3
    run(go())


def test_start_mode_pairing_names_and_info(tmp_path, run):
    """`boardpad start` codes have no name: the phone's own name (or its model) is used."""
    async def go():
        async with Harness(tmp_path, pair_name=None) as h:
            h.srv.ips = ["192.168.1.37"]
            info = await (await h.http.get(h.base + "/info")).json()
            assert info["ips"] == ["192.168.1.37"]
            csp = (await h.http.get(h.base + "/")).headers["Content-Security-Policy"]
            assert f"ws://*:{h.port}" in csp and "blob:" in csp and "worker-src 'self'" in csp
            for path in ["/sw.js", "/jsQR.js"]:
                r = await h.http.get(h.base + path)
                assert r.status == 200 and "__VERSION__" not in await r.text()

            def names():
                h.store.reload()
                return sorted(d["name"] for d in h.store.devices)

            from boardpad.server import PairingWindow

            ws, ch, creds = await h.pair()  # ua "iPhone · iOS 18.1", no name hint
            assert names() == ["iPhone"]
            await ws.close()
            h.srv.pairing = PairingWindow(None, 60, code="ABCDEFGH")
            ws, ch, creds = await h.pair()
            assert names() == ["iPhone", "iPhone 2"]
            await ws.close()
    run(go())


def test_name_hint_replaces_same_phone(tmp_path):
    from boardpad.config import Config, DeviceStore
    from boardpad.input import RecordingBackend
    from boardpad.server import BoardpadServer

    store = DeviceStore(tmp_path)
    store.add("phone", b"\x01" * 32, "iPhone · iOS 18.1")
    srv = BoardpadServer(Config(tmp_path), store, RecordingBackend(), log=lambda m: None)
    assert srv._name_for("phone", "iPhone · iOS 18.1") == "phone"   # same phone re-pairing
    assert srv._name_for("tablet", "iPad · iOS 18.1") == "iPad"     # unknown hint: model name
    assert srv._name_for(None, "") == "phone 2"
    assert srv._name_for("x" * 99, "Android phone") == "Android phone"


def test_late_motion_is_smoothed_but_clicks_land_after_it(tmp_path, run):
    async def go():
        async with Harness(tmp_path) as h:
            ws, ch, creds = await h.pair()
            await ws.send_bytes(ch.seal(["m", 1, 0, 10000.0]))  # on time: sets the baseline
            await ws.send_bytes(ch.seal(["m", 2, 0, 9800.0]))   # stamped 200 ms "earlier": arrived late
            await ws.send_bytes(ch.seal(["m", 3, 0, 9816.0]))
            await ws.send_bytes(ch.seal(["c", "left", 1]))
            assert await h.wait_for(lambda: ("click", "left", 1) in h.backend.events)
            assert h.backend.events == [("move", 1, 0), ("move", 2, 0), ("move", 3, 0), ("click", "left", 1)]
            await ws.close()

    run(go())
