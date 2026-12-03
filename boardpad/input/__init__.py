"""Pick the right input backend for this OS."""

from __future__ import annotations

import os

from ..platform_info import detect_os
from .base import BUTTONS, MODIFIERS, NAMED_KEYS, InputBackend, InputSession, is_char


class RecordingBackend(InputBackend):
    """Records events instead of injecting them (tests, --dry-run)."""

    name = "dry run (events are logged, not injected)"

    def __init__(self, echo=None):
        self.events = []
        self._echo = echo

    def _rec(self, *ev):
        self.events.append(ev)
        if self._echo:
            self._echo(ev)

    def move(self, dx, dy):
        self._rec("move", dx, dy)

    def scroll(self, h, v):
        self._rec("scroll", h, v)

    def button(self, button, down):
        self._rec("button", button, down)

    def click(self, button, count=1):
        self._rec("click", button, count)

    def key(self, key, down):
        self._rec("key", key, down)

    def text(self, s):
        self._rec("text", s)


def get_backend(dry_run: bool = False) -> InputBackend:
    if dry_run or os.environ.get("BOARDPAD_DRY_RUN") == "1":
        return RecordingBackend()
    name = detect_os()
    if name == "windows":
        from .windows import WindowsBackend

        return WindowsBackend()
    if name in ("macos", "linux"):
        try:
            from .pynput_backend import PynputBackend
        except ImportError as e:  # pragma: no cover
            raise RuntimeError("pynput is required on macOS/Linux: pip install pynput") from e
        return PynputBackend()
    raise RuntimeError(f"Unsupported OS: {name}")


__all__ = ["get_backend", "InputBackend", "InputSession", "RecordingBackend",
           "MODIFIERS", "NAMED_KEYS", "BUTTONS", "is_char"]
