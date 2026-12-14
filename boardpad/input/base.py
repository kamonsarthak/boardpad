"""Input backend interface plus a per-connection session wrapper.

Coordinates and units:
  move(dx, dy)   relative pixels (integers)
  scroll(h, v)   wheel units, 120 = one notch. v > 0 scrolls up, h > 0 scrolls right.
  key names      see NAMED_KEYS / MODIFIERS; anything else must be a single character.
"""

from __future__ import annotations

import math

MODIFIERS = ("shift", "ctrl", "alt", "meta")
BUTTONS = ("left", "right", "middle")
NAMED_KEYS = frozenset(
    ["enter", "backspace", "tab", "esc", "space", "left", "right", "up", "down",
     "delete", "home", "end", "pageup", "pagedown", "insert", "capslock"]
    + [f"f{i}" for i in range(1, 13)]
    + list(MODIFIERS)
)


def is_char(key: str) -> bool:
    """A single user-perceived character (allow a UTF-16 surrogate pair)."""
    return isinstance(key, str) and 0 < len(key) <= 2 and key not in NAMED_KEYS and key.isprintable()


class InputBackend:
    name = "base"
    #: Granularity of scroll(): wheel units are accumulated until a multiple of this.
    scroll_quantum = 1

    def move(self, dx: int, dy: int) -> None:
        raise NotImplementedError

    def scroll(self, h: int, v: int) -> None:
        raise NotImplementedError

    def button(self, button: str, down: bool) -> None:
        raise NotImplementedError

    def click(self, button: str, count: int = 1) -> None:
        for _ in range(count):
            self.button(button, True)
            self.button(button, False)

    def key(self, key: str, down: bool) -> None:
        """Press/release a named key, a modifier, or the physical key for a character."""
        raise NotImplementedError

    def text(self, s: str) -> None:
        """Type literal text, independent of keyboard layout."""
        raise NotImplementedError

    def close(self) -> None:
        pass


def _trunc(x: float) -> int:
    return int(math.trunc(x))


class InputSession:
    """Wraps a backend for one phone connection.

    Accumulates sub-pixel motion, remembers everything currently held down and
    can release it all (on disconnect, when the page is hidden, on errors).
    """

    def __init__(self, backend: InputBackend):
        self.b = backend
        self._fx = self._fy = 0.0
        self._sh = self._sv = 0.0
        self.buttons: set = set()
        self.keys: set = set()

    # pointer -----------------------------------------------------------
    def move(self, dx: float, dy: float) -> None:
        self._fx += dx
        self._fy += dy
        ix, iy = _trunc(self._fx), _trunc(self._fy)
        if ix or iy:
            self._fx -= ix
            self._fy -= iy
            self.b.move(ix, iy)

    def scroll(self, h: float, v: float) -> None:
        q = self.b.scroll_quantum
        self._sh += h
        self._sv += v
        ih = _trunc(self._sh / q) * q
        iv = _trunc(self._sv / q) * q
        if ih or iv:
            self._sh -= ih
            self._sv -= iv
            self.b.scroll(ih, iv)

    def button(self, button: str, down: bool) -> None:
        if down:
            if button in self.buttons:
                return
            self.buttons.add(button)
        else:
            if button not in self.buttons:
                return
            self.buttons.discard(button)
        self.b.button(button, down)

    def click(self, button: str, count: int = 1) -> None:
        if button in self.buttons:  # a click while held would confuse the OS
            self.button(button, False)
        self.b.click(button, count)

    # keyboard ----------------------------------------------------------
    def modifier(self, mod: str, down: bool) -> None:
        if mod not in MODIFIERS:
            raise ValueError(mod)
        if down == (mod in self.keys):
            return
        (self.keys.add if down else self.keys.discard)(mod)
        self.b.key(mod, down)

    def tap(self, key: str, mods=()) -> None:
        """Tap a key with extra modifiers held for just this tap.

        Plain characters (no Ctrl/Alt/Meta involved) are typed as text so any
        symbol works regardless of the computer's keyboard layout.
        """
        if key == " ":
            key = "space"
        mods = [m for m in MODIFIERS if m in mods]
        extra = [m for m in mods if m not in self.keys]
        if is_char(key):
            command_mods = (set(mods) | self.keys) - {"shift"}
            if not command_mods:
                self.b.text(key)
                return
        elif key not in NAMED_KEYS or key in MODIFIERS:
            if key in MODIFIERS and not extra:  # bare modifier tap (e.g. Win key alone)
                self.b.key(key, True)
                self.b.key(key, False)
                return
            if key not in NAMED_KEYS:
                raise ValueError(f"unknown key {key!r}")
        pressed = []
        try:
            for m in extra:
                self.b.key(m, True)
                pressed.append(m)
            self.b.key(key, True)
            self.b.key(key, False)
        finally:
            for m in reversed(pressed):
                self.b.key(m, False)

    def type_text(self, s: str) -> None:
        """Type a string from the phone's own keyboard (a word, an emoji, an autocorrection).

        Control characters are dropped. If Ctrl/Alt/Meta is held, each character
        goes through tap() so it becomes a shortcut instead of plain text.
        """
        s = "".join(ch for ch in s if ch.isprintable() or ch in "‌‍")
        if not s:
            return
        if self.keys - {"shift"}:
            for ch in s:
                self.tap(ch)
        else:
            self.b.text(s)

    def release_all(self) -> None:
        for btn in list(self.buttons):
            try:
                self.b.button(btn, False)
            except Exception:
                pass
        self.buttons.clear()
        for k in list(self.keys):
            try:
                self.b.key(k, False)
            except Exception:
                pass
        self.keys.clear()
        self._fx = self._fy = self._sh = self._sv = 0.0
