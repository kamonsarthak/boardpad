"""macOS (Quartz) and Linux (X11/XTest) backend built on pynput."""

from __future__ import annotations

import sys

from .base import InputBackend


class PynputBackend(InputBackend):
    def __init__(self):
        from pynput import keyboard, mouse  # imported lazily: optional on Windows

        self._kb = keyboard.Controller()
        self._mouse = mouse.Controller()
        K = keyboard.Key
        self._KeyCode = keyboard.KeyCode
        self._buttons = {"left": mouse.Button.left, "right": mouse.Button.right, "middle": mouse.Button.middle}
        self._keys = {
            "enter": K.enter, "backspace": K.backspace, "tab": K.tab, "esc": K.esc, "space": K.space,
            "left": K.left, "right": K.right, "up": K.up, "down": K.down, "delete": K.delete,
            "home": K.home, "end": K.end, "pageup": K.page_up, "pagedown": K.page_down,
            "capslock": K.caps_lock, "shift": K.shift, "ctrl": K.ctrl, "alt": K.alt, "meta": K.cmd,
            **{f"f{i}": getattr(K, f"f{i}") for i in range(1, 13)},
        }
        ins = getattr(K, "insert", None)
        if ins is not None:
            self._keys["insert"] = ins
        if sys.platform == "darwin":
            self.name = "macOS Quartz events (pynput)"
            # pynput's macOS scroll() posts pixel-unit events in steps of ~10px.
            self.scroll_quantum = 30
        else:
            self.name = "X11 XTest (pynput)"
            self.scroll_quantum = 120  # one wheel "click" per step

    def move(self, dx: int, dy: int) -> None:
        self._mouse.move(dx, dy)

    def scroll(self, h: int, v: int) -> None:
        q = self.scroll_quantum
        self._mouse.scroll(h // q, v // q)

    def button(self, button: str, down: bool) -> None:
        b = self._buttons[button]
        (self._mouse.press if down else self._mouse.release)(b)

    def click(self, button: str, count: int = 1) -> None:
        self._mouse.click(self._buttons[button], count)  # sets the macOS click-count field

    def key(self, key: str, down: bool) -> None:
        k = self._keys.get(key)
        if k is None:
            k = self._KeyCode.from_char(key.lower() if len(key) == 1 else key)
        (self._kb.press if down else self._kb.release)(k)

    def text(self, s: str) -> None:
        self._kb.type(s)
