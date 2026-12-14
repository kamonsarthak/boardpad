"""The phone web app in a real browser (Chrome/Edge emulating an iPhone) against
the real server, with genuine multi-touch via the DevTools protocol.

Needs `pip install playwright` and Chrome or Edge installed. Skipped otherwise.
"""

import asyncio
import os
from pathlib import Path

import pytest

from conftest import Harness, launched_browser

pw = pytest.importorskip("playwright.async_api")

SHOTS = Path(os.environ.get("BOARDPAD_SHOTS", Path(__file__).parent / "_screenshots"))


class Fingers:
    def __init__(self, cdp):
        self.cdp = cdp
        self.pts = {}

    async def _ev(self, kind, ids):
        await self.cdp.send("Input.dispatchTouchEvent", {
            "type": kind,
            "touchPoints": [{"x": self.pts[i][0], "y": self.pts[i][1], "id": i, "radiusX": 8, "radiusY": 8,
                             "force": 1} for i in ids]})

    async def down(self, i, x, y):
        self.pts[i] = (x, y)
        await self._ev("touchStart", list(self.pts))

    async def move(self, i, x, y):
        self.pts[i] = (x, y)
        await self._ev("touchMove", [i])

    async def move_many(self, moves):
        for i, (x, y) in moves.items():
            self.pts[i] = (x, y)
        await self._ev("touchMove", list(moves))

    async def up(self, i):
        await self._ev("touchEnd", [i])
        del self.pts[i]

    async def tap(self, x, y, i=9, hold=0.04):
        await self.down(i, x, y)
        await asyncio.sleep(hold)
        await self.up(i)

    async def swipe(self, i, x, y, dx, dy, steps=6, dt=0.016):
        await self.down(i, x, y)
        for s in range(1, steps + 1):
            await asyncio.sleep(dt)
            await self.move(i, x + dx * s / steps, y + dy * s / steps)
        await self.up(i)


KEY_JS = """(label) => {
  const el = [...document.querySelectorAll('.key')].find(k => k.textContent === label && k.offsetParent !== null);
  if (!el) return null;
  const r = el.getBoundingClientRect();
  return [r.x + r.width / 2, r.y + r.height / 2];
}"""


async def key(page, label):
    c = await page.evaluate(KEY_JS, label)
    assert c, f"key {label!r} not visible"
    return c


def ev(h):
    return list(h.backend.events)


def test_phone_ui_end_to_end(tmp_path, run):
    async def go():
        SHOTS.mkdir(exist_ok=True)
        async with Harness(tmp_path) as h, pw.async_playwright() as p:
            async with launched_browser(p) as browser:
                await scenario(p, browser, h)

    async def scenario(p, browser, h):
        iphone = dict(p.devices["iPhone 13"], bypass_csp=True)  # lets the test use wait_for_function; the app keeps its CSP
        ctx = await browser.new_context(**iphone)
        page = await ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        await page.goto(f"{h.base}/#p=ABCDEFGH")

        # ---- pairing from the QR link
        await page.wait_for_function("window.__boardpad && window.__boardpad.state().connected", timeout=10000)
        assert len(h.store.devices) == 1
        assert "#c=" in page.url and "ABCDEFGH" not in page.url  # creds kept, one-time code dropped
        await page.wait_for_selector("#tip:not(.hidden)", timeout=6000)  # no mDNS here -> IP tip
        assert await page.is_visible("#tipIp")
        await page.click("#tipOk")
        assert await page.is_hidden("#connect")
        await page.screenshot(path=str(SHOTS / "portrait.png"))

        cdp = await ctx.new_cdp_session(page)
        f = Fingers(cdp)
        box = await page.evaluate("(() => { const r = document.querySelector('#pad').getBoundingClientRect(); return [r.x, r.y, r.width, r.height]; })()")
        cx, cy = box[0] + box[2] / 2, box[1] + box[3] / 2 + 20

        # ---- one finger moves the pointer (with sensitivity/acceleration gain), no click
        h.backend.events.clear()
        await f.swipe(1, cx - 60, cy, 60, 20)
        await asyncio.sleep(0.35)
        moves = [e for e in ev(h) if e[0] == "move"]
        assert sum(e[1] for e in moves) > 60 and sum(e[2] for e in moves) > 15, moves
        assert not [e for e in ev(h) if e[0] in ("click", "button")]

        # ---- tap = left click (after the double-tap window)
        h.backend.events.clear()
        await f.tap(cx, cy)
        assert await h.wait_for(lambda: ("click", "left", 1) in ev(h))

        # ---- double tap = double click (no extra single click)
        await asyncio.sleep(0.3)
        h.backend.events.clear()
        await f.tap(cx, cy)
        await asyncio.sleep(0.08)
        await f.tap(cx, cy)
        assert await h.wait_for(lambda: ("click", "left", 2) in ev(h))
        await asyncio.sleep(0.3)
        assert ("click", "left", 1) not in ev(h)

        # ---- double-tap and hold = drag
        await asyncio.sleep(0.3)
        h.backend.events.clear()
        await f.tap(cx, cy)
        await asyncio.sleep(0.08)
        await f.down(1, cx, cy)
        await asyncio.sleep(0.3)
        assert ("button", "left", True) in ev(h)
        for s in range(1, 6):
            await asyncio.sleep(0.016)
            await f.move(1, cx + 8 * s, cy)
        await f.up(1)
        assert await h.wait_for(lambda: ("button", "left", False) in ev(h))
        e = ev(h)
        down_i, up_i = e.index(("button", "left", True)), e.index(("button", "left", False))
        assert any(x[0] == "move" for x in e[down_i:up_i]), e
        assert not [x for x in e if x[0] == "click"]
        assert not await page.evaluate("document.querySelector('#pad').classList.contains('dragging')")

        # ---- two-finger tap = right click
        await asyncio.sleep(0.3)
        h.backend.events.clear()
        await f.down(1, cx - 30, cy)
        await f.down(2, cx + 30, cy)
        await asyncio.sleep(0.05)
        await f.up(1)
        await f.up(2)
        assert await h.wait_for(lambda: ("click", "right", 1) in ev(h))
        await asyncio.sleep(0.3)
        assert ("click", "left", 1) not in ev(h)

        # ---- two-finger drag up = scroll down (natural), then inertia
        h.backend.events.clear()
        await f.down(1, cx - 30, cy + 40)
        await f.down(2, cx + 30, cy + 40)
        for s in range(1, 9):
            await asyncio.sleep(0.016)
            await f.move_many({1: (cx - 30, cy + 40 - 10 * s), 2: (cx + 30, cy + 40 - 10 * s)})
        await f.up(1)
        await f.up(2)
        await asyncio.sleep(0.6)
        scrolls = [x for x in ev(h) if x[0] == "scroll"]
        assert scrolls and sum(x[2] for x in scrolls) < -150, scrolls
        assert not [x for x in ev(h) if x[0] in ("click", "move")]

        # ---- the strip of computer keys: this computer's modifiers in its own order
        labels = await page.evaluate("[...document.querySelectorAll('#kbd .row.main .key')].map(k => k.textContent)")
        assert labels == ["esc", "tab", "⇧", "ctrl", "win", "alt", "fn", "←", "↑", "↓", "→"], labels
        strip = await page.evaluate("(() => { const r = document.querySelector('#kbd').getBoundingClientRect();"
                                    " return [r.top, r.height]; })()")
        assert strip[0] > box[1] + box[3] - 1 and strip[1] < 80, strip  # right under the trackpad, slim

        # ---- ⌨ brings up the phone's own keyboard; what it types goes to the computer
        await page.tap("#kbdToggle")
        await page.wait_for_function("window.__boardpad.state().keyboard")
        assert await page.evaluate("document.activeElement.id") == "typer"
        h.backend.events.clear()
        await page.keyboard.type("hi")
        await page.keyboard.press("Enter")
        await page.keyboard.press("Backspace")
        await page.keyboard.press("Backspace")  # the field never runs out of things to delete
        assert await h.wait_for(lambda: ev(h).count(("key", "backspace", False)) == 2)
        assert ev(h) == [("text", "h"), ("text", "i"),
                         ("key", "enter", True), ("key", "enter", False),
                         ("key", "backspace", True), ("key", "backspace", False),
                         ("key", "backspace", True), ("key", "backspace", False)], ev(h)

        # whole words (swipe typing / suggestions), emoji, IME composition and autocorrect
        h.backend.events.clear()
        await cdp.send("Input.insertText", {"text": "hello "})
        await cdp.send("Input.insertText", {"text": "👍🏽"})
        for part in ("t", "te", "teh"):
            await cdp.send("Input.imeSetComposition", {"text": part, "selectionStart": len(part), "selectionEnd": len(part)})
        await cdp.send("Input.insertText", {"text": "the"})  # the keyboard corrects the word as it commits it
        await page.keyboard.press("Backspace")
        await page.keyboard.press("Backspace")
        assert await h.wait_for(lambda: ev(h).count(("key", "backspace", False)) == 4)
        assert ev(h) == [("text", "hello "), ("text", "👍🏽"),
                         ("text", "t"), ("text", "e"), ("text", "h"),
                         ("key", "backspace", True), ("key", "backspace", False),
                         ("key", "backspace", True), ("key", "backspace", False),
                         ("text", "he"),
                         ("key", "backspace", True), ("key", "backspace", False),
                         ("key", "backspace", True), ("key", "backspace", False)], ev(h)
        assert len(await page.input_value("#typer")) <= 16  # the field is kept short

        # strip modifiers apply to native typing: ctrl (one-shot) + c, shift + a, fn + arrows / backspace
        h.backend.events.clear()
        await f.tap(*await key(page, "ctrl"))
        await page.keyboard.type("c")
        await page.keyboard.type("v")  # ctrl was one-shot
        await f.tap(*await key(page, "⇧"))
        await page.keyboard.type("a")
        await f.tap(*await key(page, "fn"))
        assert await page.evaluate("document.querySelector('#kbd .row[data-fn=\"1\"]').offsetParent !== null")
        await f.tap(*await key(page, "home"))
        assert not await page.evaluate("window.__boardpad.state().fn.state !== 'off'")  # fn was one-shot
        await f.tap(*await key(page, "fn"))
        await f.tap(*await key(page, "F5"))
        await f.tap(*await key(page, "esc"))
        await f.tap(*await key(page, "fn"))
        await page.keyboard.press("Backspace")  # fn + backspace = forward delete
        await f.tap(*await key(page, "tab"))
        assert await h.wait_for(lambda: ("key", "tab", False) in ev(h))
        assert ev(h) == [
            ("key", "ctrl", True), ("key", "c", True), ("key", "c", False), ("key", "ctrl", False),
            ("text", "v"), ("text", "A"),
            ("key", "home", True), ("key", "home", False),
            ("key", "f5", True), ("key", "f5", False),
            ("key", "esc", True), ("key", "esc", False),
            ("key", "delete", True), ("key", "delete", False),
            ("key", "tab", True), ("key", "tab", False),
        ], ev(h)
        assert await page.evaluate("window.__boardpad.state().keyboard")  # strip taps keep the keyboard up

        # ---- double-tap shift = caps lock
        h.backend.events.clear()
        sx, sy = await key(page, "⇧")
        await f.tap(sx, sy)
        await asyncio.sleep(0.02)
        await f.tap(sx, sy)
        assert await page.evaluate("window.__boardpad.state().mods.shift.state") == "locked"
        await page.keyboard.type("xy")
        await f.tap(sx, sy)  # off again
        await page.keyboard.type("z")
        assert await h.wait_for(lambda: ("text", "z") in ev(h))
        assert ev(h) == [("text", "X"), ("text", "Y"), ("text", "z")]

        # ---- a hardware keyboard on the phone/tablet: arrows, esc, shortcuts
        h.backend.events.clear()
        await page.keyboard.press("ArrowLeft")
        await page.keyboard.press("Control+a")
        assert await h.wait_for(lambda: ("key", "ctrl", False) in ev(h))
        assert ev(h) == [("key", "left", True), ("key", "left", False),
                         ("key", "ctrl", True), ("key", "a", True), ("key", "a", False), ("key", "ctrl", False)], ev(h)

        # ---- arrow auto-repeat while held
        h.backend.events.clear()
        bx, by = await key(page, "←")
        await f.down(3, bx, by)
        await asyncio.sleep(0.8)
        await f.up(3)
        n = ev(h).count(("key", "left", True))
        assert n >= 4, n
        await asyncio.sleep(0.2)
        assert ev(h).count(("key", "left", True)) == n  # stopped on release

        # ---- multitouch: trackpad finger moving while another finger taps a key
        h.backend.events.clear()
        kx, ky = await key(page, "tab")
        await f.down(1, cx - 50, cy)
        await f.move(1, cx - 40, cy + 2)
        await f.tap(kx, ky, i=4)
        await f.move(1, cx - 20, cy + 4)
        await f.move(1, cx, cy + 6)
        await f.up(1)
        await asyncio.sleep(0.35)
        e = ev(h)
        assert ("key", "tab", True) in e and sum(x[1] for x in e if x[0] == "move") > 40, e
        assert not [x for x in e if x[0] == "click"]
        assert await page.evaluate("window.__boardpad.state().keyboard")  # the trackpad doesn't close it

        # ---- shift held on the keyboard + tap on the trackpad = shift-click
        h.backend.events.clear()
        await f.down(5, sx, sy)
        await asyncio.sleep(0.05)
        await f.tap(cx, cy)
        await asyncio.sleep(0.4)  # the click is sent after the double-tap window
        await f.up(5)
        assert await h.wait_for(lambda: ("key", "shift", False) in ev(h))
        assert ev(h) == [("key", "shift", True), ("click", "left", 1), ("key", "shift", False)], ev(h)
        st = await page.evaluate("window.__boardpad.state().mods.shift.state")
        assert st == "off"  # used as a held modifier, so it must not latch

        await page.tap("#kbdToggle")
        await page.wait_for_function("!window.__boardpad.state().keyboard")

        # ---- Left / Right buttons inside the trackpad
        def center(sel):
            return page.evaluate("(s) => { const r = document.querySelector(s).getBoundingClientRect();"
                                 " return [r.x + r.width / 2, r.y + r.height / 2]; }", sel)
        lx, ly = await center('.pbtn[data-btn="left"]')
        rx, ry = await center('.pbtn[data-btn="right"]')
        assert ly > cy + 60 and abs(ly - ry) < 1 and rx > lx  # side by side along the bottom edge

        h.backend.events.clear()
        await f.tap(lx, ly)
        await f.tap(rx, ry)
        assert await h.wait_for(lambda: ("button", "right", False) in ev(h))
        assert ev(h) == [("button", "left", True), ("button", "left", False),
                         ("button", "right", True), ("button", "right", False)], ev(h)

        # hold Left + move another finger on the trackpad = drag; the button finger never moves the cursor
        h.backend.events.clear()
        await f.down(6, lx, ly)
        await f.move(6, lx + 25, ly - 6)  # wiggle on the button: must not move the pointer
        await asyncio.sleep(0.05)
        assert ev(h) == [("button", "left", True)], ev(h)
        assert await page.evaluate("document.querySelector('.pbtn[data-btn=left]').classList.contains('down')")
        await f.swipe(1, cx - 40, cy, 60, 10)
        await f.tap(cx, cy)  # a tap while Left is held must not click
        await asyncio.sleep(0.35)
        await f.up(6)
        assert await h.wait_for(lambda: ("button", "left", False) in ev(h))
        e = ev(h)
        assert e[0] == ("button", "left", True) and e[-1] == ("button", "left", False), e
        assert sum(x[1] for x in e if x[0] == "move") > 60, e
        assert not [x for x in e if x[0] == "click"], e
        assert not await page.evaluate("document.querySelector('.pbtn[data-btn=left]').classList.contains('down')")

        # disconnect while Left is held: the computer releases it, the phone resets the button
        h.backend.events.clear()
        await f.down(6, lx, ly)
        assert await h.wait_for(lambda: ("button", "left", True) in ev(h))
        dev_id = h.store.devices[0]["id"]
        await h.srv.sessions[dev_id].ws.close()
        assert await h.wait_for(lambda: ("button", "left", False) in ev(h))
        await page.wait_for_function("window.__boardpad.state().connected", timeout=5000)
        assert not await page.evaluate("document.querySelector('.pbtn[data-btn=left]').classList.contains('down')")
        await f.up(6)
        await asyncio.sleep(0.2)
        # tap gestures still work afterwards
        h.backend.events.clear()
        await f.tap(cx, cy)
        assert await h.wait_for(lambda: ("click", "left", 1) in ev(h))

        # ---- the page itself never scrolls or zooms
        geo = await page.evaluate("[scrollX, scrollY, document.scrollingElement.scrollTop, visualViewport.scale]")
        assert geo == [0, 0, 0, 1], geo

        # ---- settings panel saves to the computer
        await page.click("#gear")
        await page.evaluate("""() => { const s = document.querySelector('#s_sensitivity');
            s.value = 3.2; s.dispatchEvent(new Event('input')); }""")
        await page.click("#s_natural_scroll")
        await asyncio.sleep(0.5)
        dev_id = h.store.devices[0]["id"]
        h.store.reload()
        saved = h.store.settings_for(dev_id)
        assert saved["sensitivity"] == 3.2 and saved["natural_scroll"] is False, saved
        await page.click("#settingsClose")

        # ---- automatic reconnect when the connection drops (and a Mac gets Mac keys)
        h.srv.os_name = "macos"
        old = h.srv.sessions[dev_id]
        await old.ws.close()
        assert await h.wait_for(lambda: dev_id in h.srv.sessions and h.srv.sessions[dev_id] is not old, 5)
        await page.wait_for_function("window.__boardpad.state().connected", timeout=5000)
        await page.wait_for_function("window.__boardpad.state().os === 'macos'", timeout=5000)
        labels = await page.evaluate("[...document.querySelectorAll('#kbd .row.main .key')].map(k => k.textContent)")
        assert labels == ["esc", "tab", "⇧", "fn", "⌃", "⌥", "⌘", "←", "↑", "↓", "→"], labels
        h.backend.events.clear()
        cmd = await key(page, "⌘")
        await f.down(7, *cmd)  # hold ⌘ on the strip and type on the phone's keyboard
        await page.focus("#typer")
        await page.keyboard.type("s")
        await f.up(7)
        assert await h.wait_for(lambda: ("key", "meta", False) in ev(h))
        assert ev(h) == [("key", "meta", True), ("key", "s", True), ("key", "s", False), ("key", "meta", False)], ev(h)
        await page.evaluate("document.querySelector('#typer').blur()")

        # ---- ...and when the computer goes away and comes back
        await h.stop_site()
        await page.wait_for_function("!window.__boardpad.state().connected", timeout=8000)
        await asyncio.sleep(1.5)
        await h.start_site()
        await page.wait_for_function("window.__boardpad.state().connected", timeout=10000)

        # ---- "Add to Home Screen": a fresh storage context opened at the saved URL
        url = page.url
        ctx2 = await browser.new_context(**iphone)  # empty localStorage, like iOS Home Screen apps
        page2 = await ctx2.new_page()
        page2.on("pageerror", lambda e: errors.append(str(e)))
        await page2.goto(url)
        await page2.wait_for_function("window.__boardpad && window.__boardpad.state().connected", timeout=10000)
        assert await page2.is_hidden("#connect")
        # the older window steps aside instead of fighting over the connection
        await page.wait_for_function("document.querySelector('#statusText').textContent.includes('another window')",
                                     timeout=5000)

        # ---- revoking the phone on the computer
        from boardpad.config import DeviceStore

        DeviceStore(h.cfg.dir).remove(dev_id)
        await page2.wait_for_selector("#choices:not(.hidden)", timeout=5000)
        msg = await page2.text_content("#connectMsg")
        assert "no longer paired" in msg
        assert "#c=" not in page2.url
        assert await page2.evaluate("localStorage.getItem('boardpad.creds.v1')") is None

        # ---- typed pairing code (fallback when the Home Screen app opens unpaired)
        from boardpad.server import PairingWindow

        h.srv.pairing = PairingWindow("phone", 60, code="K7QM3XPD")
        await page2.click("#codeBtn")
        await page2.fill("#codeInput", "k7qm3xpd")
        assert await page2.input_value("#codeInput") == "K7QM-3XPD"
        await page2.click("#codeGo")
        await page2.wait_for_function("window.__boardpad.state().connected", timeout=8000)
        assert len(h.store.devices) == 1

        # ---- landscape layout renders
        await page2.set_viewport_size({"width": 844, "height": 390})
        await asyncio.sleep(0.2)
        await page2.screenshot(path=str(SHOTS / "landscape.png"))

        assert not errors, errors
        await ctx2.close()
        await ctx.close()

    run(go(), timeout=120)
