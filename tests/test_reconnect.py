"""Reconnect screen: Scan QR / Enter code, changed laptop IP, photo-of-QR fallback,
live camera scanning, and what happens when the computer is off."""

import struct
import zlib

import pytest

from conftest import Harness, launched_browser

pw = pytest.importorskip("playwright.async_api")

CONNECTED = "window.__boardpad && window.__boardpad.state().connected"


def qr_matrix(text):
    import qrcode

    qr = qrcode.QRCode(border=4, error_correction=qrcode.constants.ERROR_CORRECT_M)
    qr.add_data(text)
    qr.make(fit=True)
    return qr.get_matrix()


def photo_png(text, size=(1800, 1400), module=22, offset=(400, 260)):
    """A big grey 'photo' with the QR somewhere in it (exercises down-scaling)."""
    m = qr_matrix(text)
    w, h = size
    bg = 170
    rows = []
    blank = bytes([0]) + bytes([bg]) * w
    for y in range(h):
        my = (y - offset[1]) // module
        if 0 <= y - offset[1] and my < len(m):
            line = bytearray([bg]) * w
            for mx, dark in enumerate(m[my]):
                x0 = offset[0] + mx * module
                line[x0:x0 + module] = bytes([20 if dark else 245]) * module
            rows.append(bytes([0]) + bytes(line))
        else:
            rows.append(blank)

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"".join(rows), 6)) + chunk(b"IEND", b""))


def qr_y4m(text, path, w=640, h=480):
    """A fake camera feed (Y4M) showing the QR code."""
    m = qr_matrix(text)
    mod = min(w, h) * 3 // 4 // len(m)
    ox, oy = (w - mod * len(m)) // 2, (h - mod * len(m)) // 2
    y_plane = bytearray([200]) * (w * h)
    for my, row in enumerate(m):
        for mx, dark in enumerate(row):
            v = 16 if dark else 235
            for yy in range(oy + my * mod, oy + (my + 1) * mod):
                start = yy * w + ox + mx * mod
                y_plane[start:start + mod] = bytes([v]) * mod
    uv = bytes([128]) * ((w // 2) * (h // 2))
    frame = b"FRAME\n" + bytes(y_plane) + uv + uv
    with open(path, "wb") as f:
        f.write(f"YUV4MPEG2 W{w} H{h} F10:1 Ip A1:1 C420jpeg\n".encode() + frame * 3)


async def phone(browser, p, **extra):
    ctx = await browser.new_context(**p.devices["iPhone 13"], bypass_csp=True, **extra)
    page = await ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    return ctx, page, errors


def test_connect_screen_and_changed_ip(tmp_path, run):
    async def go():
        async with Harness(tmp_path) as h1, pw.async_playwright() as p:
            async with launched_browser(p) as browser:
                ctx, page, errors = await phone(browser, p)
                await page.goto(f"{h1.base}/#p=ABCDEFGH")
                await page.wait_for_function(CONNECTED, timeout=10000)
                await page.click("#tipOk")
                dev_id = h1.store.devices[0]["id"]

                # --- the computer goes away: the reconnect screen appears (never a blank page)
                await h1.stop_site()
                await page.wait_for_selector("#choices:not(.hidden)", timeout=15000)
                assert await page.is_visible("#scanBtn") and await page.is_visible("#codeBtn")
                assert "Can’t reach" in await page.text_content("#connectMsg")
                # ...and disappears by itself when it is back
                await h1.start_site()
                await page.wait_for_function(CONNECTED, timeout=10000)
                assert await page.is_hidden("#connect")

                # --- the laptop gets a new IP (127.0.0.1 -> 127.0.0.2), no .local name available
                await h1.stop_site()
                await page.wait_for_selector("#choices:not(.hidden)", timeout=15000)
                async with Harness(tmp_path, pair_name=None, host="127.0.0.2", port=h1.port) as h2:
                    from boardpad.crypto import decode_ip_hint
                    from boardpad.server import PairingWindow

                    pw_ = PairingWindow(None, 60, ip="127.0.0.2")  # what `boardpad start` shows
                    assert decode_ip_hint(pw_.code) == 2
                    h2.srv.pairing = pw_
                    await page.click("#codeBtn")
                    await page.fill("#codeInput", pw_.code)
                    await page.click("#codeGo")
                    await page.wait_for_function(f"location.host === '127.0.0.2:{h1.port}'", timeout=15000)
                    await page.wait_for_function(CONNECTED, timeout=10000)
                    # still the same paired phone: it reconnected with its own key, the code is unused
                    h2.store.reload()
                    assert [d["id"] for d in h2.store.devices] == [dev_id]
                    assert not pw_.used
                    assert "#c=" in page.url
                    # the moved page keeps working: a tap reaches the new server
                    box = await page.evaluate("(() => { const r = document.querySelector('#pad').getBoundingClientRect();"
                                              " return [r.x + r.width / 2, r.y + r.height / 2]; })()")
                    await page.touchscreen.tap(*box)
                    assert await h2.wait_for(lambda: ("click", "left", 1) in h2.backend.events)

                    # --- a wrong code is refused and counted
                    await h2.stop_site()
                    await page.wait_for_selector("#choices:not(.hidden)", timeout=15000)
                    await h2.start_site()
                    await page.wait_for_function(CONNECTED, timeout=10000)
                assert not errors, errors
                await ctx.close()

    run(go(), timeout=150)


def test_wrong_code_and_attempt_limit_on_phone(tmp_path, run):
    async def go():
        async with Harness(tmp_path, pair_name=None, code="K7QM3XPD") as h, pw.async_playwright() as p:
            async with launched_browser(p) as browser:
                ctx, page, errors = await phone(browser, p)
                await page.goto(h.base + "/")
                await page.wait_for_selector("#choices:not(.hidden)", timeout=5000)
                for i in range(5):
                    await page.click("#codeBtn")
                    await page.fill("#codeInput", "K7QM3XPF")
                    await page.click("#codeGo")
                    await page.wait_for_selector("#connectMsg.error", timeout=8000)
                    msg = await page.text_content("#connectMsg")
                    assert "Wrong code" in msg, msg
                    await page.evaluate("document.querySelector('#connectMsg').classList.remove('error')")
                assert "code disabled" in msg
                # the right code no longer works: the terminal must issue a new one
                await page.click("#codeBtn")
                await page.fill("#codeInput", "K7QM3XPD")
                await page.click("#codeGo")
                await page.wait_for_selector("#connectMsg.error", timeout=8000)
                assert "new code" in await page.text_content("#connectMsg")
                assert h.store.devices == []
                await ctx.close()

    run(go(), timeout=120)


def test_scan_qr_photo_fallback(tmp_path, run):
    """On plain HTTP the camera API is hidden; Scan QR takes a photo and decodes it."""
    async def go():
        async with Harness(tmp_path, pair_name=None, code="K7QM3XPD") as h, pw.async_playwright() as p:
            async with launched_browser(p) as browser:
                ctx, page, errors = await phone(browser, p)
                # simulate a non-secure (HTTP) page: browsers don't expose the camera there
                await ctx.add_init_script("Object.defineProperty(navigator, 'mediaDevices', { value: undefined });")
                await page.goto(h.base + "/")
                await page.wait_for_selector("#choices:not(.hidden)", timeout=5000)

                async def scan(png_bytes, name):
                    path = tmp_path / name
                    path.write_bytes(png_bytes)
                    async with page.expect_file_chooser() as fc:
                        await page.click("#scanBtn")
                    chooser = await fc.value
                    assert chooser.element and await chooser.element.get_attribute("capture") == "environment"
                    await chooser.set_files(str(path))

                # a photo without a QR code
                await scan(photo_png("x", size=(600, 400), module=1, offset=(0, 9999)), "blank.png")
                await page.wait_for_selector("#connectMsg.error", timeout=8000)
                assert "No QR code" in await page.text_content("#connectMsg")
                # a QR code that points somewhere else (not a local boardpad address)
                await scan(photo_png("http://evil.example/#p=K7QM3XPD"), "evil.png")
                await page.wait_for_function("document.querySelector('#connectMsg').textContent.includes('isn’t from boardpad')",
                                             timeout=8000)
                assert h.store.devices == []
                # the real QR from the terminal
                await scan(photo_png(f"{h.base}/#p=K7QM3XPD"), "qr.png")
                await page.wait_for_function(CONNECTED, timeout=15000)
                assert [d["name"] for d in h.store.devices] == ["iPhone"]  # named from the phone
                assert not errors, errors
                await ctx.close()

    run(go(), timeout=120)


def test_scan_qr_live_camera(tmp_path, run):
    """On HTTPS (and localhost) Scan QR uses the live camera. Fed a fake camera showing the QR."""
    async def go():
        async with Harness(tmp_path, pair_name=None, code="K7QM3XPD") as h, pw.async_playwright() as p:
            y4m = tmp_path / "cam.y4m"
            qr_y4m(f"{h.base}/#p=K7QM3XPD", y4m)
            args = ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
                    f"--use-file-for-fake-video-capture={y4m}"]
            async with launched_browser(p, args) as browser:
                ctx, page, errors = await phone(browser, p, permissions=["camera"])
                await page.goto(h.base + "/")  # 127.0.0.1 counts as a secure page
                await page.wait_for_selector("#choices:not(.hidden)", timeout=5000)
                await page.click("#scanBtn")
                await page.wait_for_selector("#scanner:not(.hidden)", timeout=5000)
                await page.wait_for_function(CONNECTED, timeout=20000)
                assert await page.is_hidden("#scanner")
                assert len(h.store.devices) == 1
                assert not errors, errors
                await ctx.close()

    run(go(), timeout=120)


def test_computer_off_limits(tmp_path, run):
    """Plain HTTP: with the computer off the page cannot load at all (the browser shows its
    own error). Secure pages (HTTPS mode; localhost here) keep a cached copy via the service
    worker and open on the reconnect screen."""
    async def go():
        async with Harness(tmp_path) as h, pw.async_playwright() as p:
            async with launched_browser(p) as browser:
                # pair once and get the saved address
                ctx, page, _ = await phone(browser, p, service_workers="block")
                await page.goto(f"{h.base}/#p=ABCDEFGH")
                await page.wait_for_function(CONNECTED, timeout=10000)
                url_ip = page.url
                await ctx.close()

                # secure page (stands in for HTTPS mode): cache, then turn the computer off
                ctx, page, errors = await phone(browser, p)
                secure_url = url_ip.replace("127.0.0.1", "localhost")
                await page.goto(secure_url)
                await page.wait_for_function(CONNECTED, timeout=10000)
                await page.wait_for_function("navigator.serviceWorker && navigator.serviceWorker.controller !== null",
                                             timeout=10000)
                await page.wait_for_timeout(500)
                await h.stop_site()
                await page.reload()
                await page.wait_for_selector("#choices:not(.hidden)", timeout=15000)
                assert await page.is_visible("#scanBtn") and await page.is_visible("#codeBtn")
                await h.start_site()
                await page.wait_for_function(CONNECTED, timeout=15000)
                assert not errors, errors
                await ctx.close()

                # plain HTTP without a service worker: nothing can load while the computer is off
                await h.stop_site()
                ctx, page, _ = await phone(browser, p, service_workers="block")
                with pytest.raises(pw.Error):
                    await page.goto(url_ip, timeout=8000)
                await ctx.close()
                await h.start_site()

    run(go(), timeout=150)
