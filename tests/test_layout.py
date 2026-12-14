"""Layout fits phones and tablets: portrait/landscape, notches/safe areas, browser
bars, the phone's own keyboard and rotation. No clipped keys, nothing outside the
screen, no page scrolling."""

import asyncio

import pytest

from conftest import Harness, launched_browser

pw = pytest.importorskip("playwright.async_api")

DEVICES = ["iPhone SE", "iPhone 13", "iPhone 15 Pro Max", "Pixel 7", "Galaxy S9+",
           "iPad Mini", "iPad Pro 11", "Galaxy Tab S4"]
FOLD_COVER = {"viewport": {"width": 280, "height": 653}, "device_scale_factor": 3, "is_mobile": True,
              "has_touch": True, "user_agent": "Mozilla/5.0 (Linux; Android 14; SM-F946B) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0 Mobile Safari/537.36"}

MEASURE = """(arg) => {
  const insets = arg.insets, minUsable = arg.min === undefined ? 80 : arg.min;  // null: only must fit
  const vw = innerWidth, vh = innerHeight, bad = [];
  const box = { l: insets.l, t: insets.t, r: vw - insets.r, b: vh - insets.b };
  const sel = '.key, .pbtn, #gear, #kbdToggle, #status';
  for (const el of document.querySelectorAll(sel)) {
    if (!el.offsetParent) continue;
    const r = el.getBoundingClientRect();
    const name = el.id || el.textContent;
    if (r.width < 14 || r.height < 18) bad.push(['tiny', name, Math.round(r.width), Math.round(r.height)]);
    if (r.left < box.l - 0.5 || r.top < box.t - 0.5 || r.right > box.r + 0.5 || r.bottom > box.b + 0.5)
      bad.push(['outside safe area', name, [r.left, r.top, r.right, r.bottom].map(Math.round)]);
    if (el.classList.contains('key') && (el.scrollWidth > el.clientWidth + 1 || el.scrollHeight > el.clientHeight + 1))
      bad.push(['clipped text', name, el.scrollWidth, el.clientWidth]);
  }
  const se = document.scrollingElement;
  if (se.scrollHeight > vh + 1 || se.scrollWidth > vw + 1 || scrollY || scrollX) bad.push(['page scrolls']);
  const pad = document.querySelector('#pad').getBoundingClientRect();
  const btn = document.querySelector('#padButtons').getBoundingClientRect();
  const usable = btn.top - pad.top - 40;  // trackpad surface between top bar and buttons
  if ((minUsable !== null && usable < minUsable) || pad.width < 140) bad.push(['trackpad too small', Math.round(pad.width), Math.round(usable)]);
  const app = getComputedStyle(document.querySelector('#app'));
  return { bad, dir: app.flexDirection, appH: parseFloat(document.documentElement.style.getPropertyValue('--app-h')), vh };
}"""

SET_INSETS = """(i) => { const s = document.documentElement.style;
  s.setProperty('--sat', i.t + 'px'); s.setProperty('--sab', i.b + 'px');
  s.setProperty('--sal', i.l + 'px'); s.setProperty('--sar', i.r + 'px'); }"""


async def check_all_layers(page, insets, label, typing=False, min_usable=80, fn_min_usable=80):
    problems = []
    base = "typing" if typing else ""
    for layer, minimum in ((base, min_usable), (base + " fn", fn_min_usable)):
        await page.evaluate("(l) => { document.body.classList.remove('typing', 'fn');"
                            " l.split(' ').filter(Boolean).forEach(c => document.body.classList.add(c)); }", layer)
        res = await page.evaluate(MEASURE, {"insets": insets, "min": minimum})
        problems += [(label, layer.strip() or "keys", *b) for b in res["bad"]]
    await page.evaluate("() => document.body.classList.remove('typing', 'fn')")
    return problems, res


def test_layout_fits_every_device_and_orientation(tmp_path, run):
    async def go():
        async with Harness(tmp_path) as h, pw.async_playwright() as p:
            async with launched_browser(p) as browser:
                # pair once; every device then opens the saved (paired) address
                ctx = await browser.new_context(**p.devices["iPhone 13"], bypass_csp=True)
                page = await ctx.new_page()
                await page.goto(f"{h.base}/#p=ABCDEFGH")
                await page.wait_for_function("window.__boardpad && window.__boardpad.state().connected", timeout=10000)
                url = page.url
                await ctx.close()

                problems = []
                devices = [(n, dict(p.devices[n])) for n in DEVICES if n in p.devices]
                devices.append(("Fold cover", FOLD_COVER))
                assert len(devices) >= 8
                for name, desc in devices:
                    desc = {k: v for k, v in desc.items() if k != "default_browser_type"}
                    ctx = await browser.new_context(**desc, bypass_csp=True)
                    page = await ctx.new_page()
                    await page.goto(url)
                    await page.wait_for_function("window.__boardpad.state().connected", timeout=10000)
                    w, hgt = desc["viewport"]["width"], desc["viewport"]["height"]
                    for orient, (vw, vh) in (("portrait", (w, hgt)), ("landscape", (hgt, w))):
                        await page.set_viewport_size({"width": vw, "height": vh})
                        await asyncio.sleep(0.15)
                        # notch + home indicator (iPhone-like) in each orientation
                        insets = {"t": 47, "b": 34, "l": 0, "r": 0} if orient == "portrait" else \
                            {"t": 0, "b": 21, "l": 47, "r": 47}
                        await page.evaluate(SET_INSETS, insets)
                        # fn adds a temporary F1-F12 row; short landscape screens may give it trackpad room
                        fn_min = 80 if orient == "portrait" else 40
                        bad, res = await check_all_layers(page, insets, f"{name} {orient}", fn_min_usable=fn_min)
                        problems += bad
                        assert abs(res["appH"] - vh) <= 1, (name, orient, res)  # follows the visible viewport
                        assert res["dir"] == "column", (name, orient, res["dir"])
                        # browser bars appearing (visible height shrinks) must re-fit too
                        await page.set_viewport_size({"width": vw, "height": vh - 56})
                        await asyncio.sleep(0.15)
                        bad, res = await check_all_layers(page, insets, f"{name} {orient} +bars", fn_min_usable=fn_min)
                        problems += bad
                        assert abs(res["appH"] - (vh - 56)) <= 1
                        # the phone's own keyboard open: the app fits the space above it, the
                        # bottom inset is behind the keyboard. Landscape phones keep a sliver of
                        # trackpad (25px+ above the buttons); with fn's extra row it only has to fit.
                        kh = round((vh - 56) * (0.55 if orient == "portrait" else 0.42))
                        await page.set_viewport_size({"width": vw, "height": kh})
                        await asyncio.sleep(0.15)
                        kb_insets = dict(insets, b=0)
                        await page.evaluate(SET_INSETS, kb_insets)
                        portrait = orient == "portrait"
                        bad, res = await check_all_layers(page, kb_insets, f"{name} {orient} +keyboard", typing=True,
                                                          min_usable=60 if portrait else -15,
                                                          fn_min_usable=60 if portrait else None)
                        problems += bad
                        assert abs(res["appH"] - kh) <= 1
                    if name in ("iPhone 13", "Pixel 7"):
                        await page.screenshot(path=str(tmp_path / f"{name}.png"))
                    await ctx.close()
                assert not problems, "\n".join(map(str, problems[:40]))

    run(go(), timeout=240)


def test_connect_screen_fits_small_screens(tmp_path, run):
    async def go():
        async with Harness(tmp_path) as h, pw.async_playwright() as p:
            async with launched_browser(p) as browser:
                for vw, vh in ((280, 653), (653, 280), (375, 667), (667, 375), (568, 320)):
                    ctx = await browser.new_context(viewport={"width": vw, "height": vh}, is_mobile=True,
                                                    has_touch=True, bypass_csp=True)
                    page = await ctx.new_page()
                    await page.goto(h.base + "/")
                    await page.wait_for_selector("#choices:not(.hidden)", timeout=5000)
                    for sel in ("#scanBtn", "#codeBtn"):
                        r = await page.evaluate("(s) => { const r = document.querySelector(s).getBoundingClientRect();"
                                                " return [r.left, r.top, r.right, r.bottom]; }", sel)
                        assert r[0] >= 0 and r[2] <= vw and r[3] > r[1] + 30, (vw, vh, sel, r)
                        await page.locator(sel).scroll_into_view_if_needed()  # reachable even if the card scrolls
                    await page.click("#codeBtn")
                    assert await page.is_visible("#codeInput") and await page.is_visible("#codeGo")
                    await ctx.close()

    run(go(), timeout=120)


def test_rotation_relayouts(tmp_path, run):
    async def go():
        async with Harness(tmp_path) as h, pw.async_playwright() as p:
            async with launched_browser(p) as browser:
                ctx = await browser.new_context(**p.devices["iPhone 13"], bypass_csp=True)
                page = await ctx.new_page()
                await page.goto(f"{h.base}/#p=ABCDEFGH")
                await page.wait_for_function("window.__boardpad.state().connected", timeout=10000)
                for vw, vh, d in ((390, 664, "column"), (844, 340, "column"), (390, 664, "column")):
                    await page.set_viewport_size({"width": vw, "height": vh})
                    await page.evaluate("() => window.dispatchEvent(new Event('orientationchange'))")
                    await asyncio.sleep(0.3)
                    res = await page.evaluate(MEASURE, {"insets": {"t": 0, "b": 0, "l": 0, "r": 0}})
                    assert res["dir"] == d and abs(res["appH"] - vh) <= 1 and not res["bad"], res
                await ctx.close()

    run(go(), timeout=90)
