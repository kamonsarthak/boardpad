"""Real input injection on Windows. Opt-in: set BOARDPAD_REAL_INPUT=1.

The mouse test moves the cursor a little and puts it back. The keyboard test
opens a small window and only types while that window has keyboard focus.
"""

import os
import sys
import time

import pytest

pytestmark = [
    pytest.mark.skipif(sys.platform != "win32", reason="Windows only"),
    pytest.mark.skipif(os.environ.get("BOARDPAD_REAL_INPUT") != "1", reason="set BOARDPAD_REAL_INPUT=1"),
]


def _cursor():
    import ctypes
    from ctypes import wintypes

    pt = wintypes.POINT()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


def test_mouse_relative_move_and_scroll():
    import ctypes

    from boardpad.input.windows import WindowsBackend

    b = WindowsBackend()
    x0, y0 = _cursor()
    try:
        ctypes.windll.user32.SetCursorPos(400, 400)
        b.move(40, 25)
        time.sleep(0.05)
        x1, y1 = _cursor()
        assert x1 > 400 and y1 > 400, (x1, y1)
        b.move(-40, -25)
        b.scroll(0, 0)  # no-op must not raise
    finally:
        ctypes.windll.user32.SetCursorPos(x0, y0)


def test_keyboard_into_own_window():
    import ctypes
    import tkinter as tk

    from boardpad.input import InputSession
    from boardpad.input.windows import WindowsBackend

    root = tk.Tk()
    root.title("boardpad keyboard test")
    root.geometry("420x80+200+200")
    root.attributes("-topmost", True)
    entry = tk.Entry(root, width=50)
    entry.pack(padx=10, pady=20)

    def pump(t=0.15):
        end = time.time() + t
        while time.time() < end:
            root.update()
            time.sleep(0.01)

    try:
        pump(0.3)
        root.focus_force()
        entry.focus_force()
        pump(0.3)
        hwnd = int(root.wm_frame(), 16)
        if ctypes.windll.user32.GetForegroundWindow() != hwnd:
            pytest.skip("Windows did not give the test window focus; not typing into another window")
        s = InputSession(WindowsBackend())
        for ch in "Helo, World! @#~":
            s.tap(ch)
        pump()
        assert entry.get() == "Helo, World! @#~"
        # Arrow/edit keys: move left past "@#~" and the space, insert an "l" -> fix the typo.
        for _ in range(len("o, World! @#~")):
            s.tap("left")
        s.tap("l")
        s.tap("end")
        s.tap("backspace")
        pump()
        assert entry.get() == "Hello, World! @#"
        # Ctrl+A (VK path with a modifier) then type over the selection.
        s.tap("a", ["ctrl"])
        s.tap("Z")
        pump()
        assert entry.get() == "Z"
        s.release_all()
    finally:
        root.destroy()
