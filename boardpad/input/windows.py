"""Native Windows backend using SendInput (no third-party dependency)."""

from __future__ import annotations

import ctypes
from ctypes import wintypes

from .base import InputBackend

user32 = ctypes.WinDLL("user32", use_last_error=True)

ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
user32.SendInput.restype = wintypes.UINT
user32.MapVirtualKeyW.argtypes = (wintypes.UINT, wintypes.UINT)
user32.MapVirtualKeyW.restype = wintypes.UINT
user32.VkKeyScanExW.argtypes = (wintypes.WCHAR, wintypes.HKL)
user32.VkKeyScanExW.restype = ctypes.c_short
user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.GetKeyboardLayout.argtypes = (wintypes.DWORD,)
user32.GetKeyboardLayout.restype = wintypes.HKL

INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x0002, 0x0004
MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP = 0x0008, 0x0010
MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP = 0x0020, 0x0040
MOUSEEVENTF_WHEEL, MOUSEEVENTF_HWHEEL = 0x0800, 0x1000
KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP, KEYEVENTF_UNICODE = 0x1, 0x2, 0x4
MAPVK_VK_TO_VSC = 0

#: Marks events injected by boardpad (visible to low-level hooks).
EXTRA_INFO = 0xB0A2DBAD

_BUTTON_FLAGS = {
    "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
    "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
    "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
}

VK = {
    "backspace": 0x08, "tab": 0x09, "enter": 0x0D, "esc": 0x1B, "space": 0x20,
    "pageup": 0x21, "pagedown": 0x22, "end": 0x23, "home": 0x24,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "insert": 0x2D, "delete": 0x2E, "capslock": 0x14,
    "shift": 0xA0, "ctrl": 0xA2, "alt": 0xA4, "meta": 0x5B,
    **{f"f{i}": 0x6F + i for i in range(1, 13)},
}
_EXTENDED = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5C}


class InjectionError(RuntimeError):
    pass


def _send(inputs) -> None:
    n = len(inputs)
    if not n:
        return
    arr = (INPUT * n)(*inputs)
    sent = user32.SendInput(n, arr, ctypes.sizeof(INPUT))
    if sent != n:
        err = ctypes.get_last_error()
        raise InjectionError(
            f"SendInput injected {sent}/{n} events (error {err}). The focused window may be running as "
            "Administrator or the secure desktop (lock screen/UAC) is active.")


def _mouse(flags, dx=0, dy=0, data=0) -> INPUT:
    return INPUT(type=INPUT_MOUSE, u=_INPUTUNION(mi=MOUSEINPUT(dx, dy, data & 0xFFFFFFFF, flags, 0, EXTRA_INFO)))


def _vk_input(vk: int, down: bool) -> INPUT:
    flags = 0 if down else KEYEVENTF_KEYUP
    if vk in _EXTENDED:
        flags |= KEYEVENTF_EXTENDEDKEY
    scan = user32.MapVirtualKeyW(vk, MAPVK_VK_TO_VSC) & 0xFFFF
    return INPUT(type=INPUT_KEYBOARD, u=_INPUTUNION(ki=KEYBDINPUT(vk, scan, flags, 0, EXTRA_INFO)))


def _unicode_inputs(s: str) -> list:
    out = []
    data = s.encode("utf-16-le")
    for i in range(0, len(data), 2):
        unit = data[i] | (data[i + 1] << 8)
        for flags in (KEYEVENTF_UNICODE, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP):
            out.append(INPUT(type=INPUT_KEYBOARD, u=_INPUTUNION(ki=KEYBDINPUT(0, unit, flags, 0, EXTRA_INFO))))
    return out


def _foreground_layout():
    hwnd = user32.GetForegroundWindow()
    tid = user32.GetWindowThreadProcessId(hwnd, None) if hwnd else 0
    return user32.GetKeyboardLayout(tid)


def char_to_vk(ch: str):
    """Virtual key for a character in the foreground window's layout, or None."""
    if len(ch) != 1:
        return None
    res = user32.VkKeyScanExW(ch, _foreground_layout())
    if res == -1:
        return None
    return res & 0xFF


class WindowsBackend(InputBackend):
    name = "Windows SendInput (native)"
    scroll_quantum = 1  # modern Windows apps accept fractional wheel deltas

    def move(self, dx: int, dy: int) -> None:
        _send([_mouse(MOUSEEVENTF_MOVE, dx, dy)])

    def scroll(self, h: int, v: int) -> None:
        ev = []
        if v:
            ev.append(_mouse(MOUSEEVENTF_WHEEL, data=v))
        if h:
            ev.append(_mouse(MOUSEEVENTF_HWHEEL, data=h))
        _send(ev)

    def button(self, button: str, down: bool) -> None:
        d, u = _BUTTON_FLAGS[button]
        _send([_mouse(d if down else u)])

    def click(self, button: str, count: int = 1) -> None:
        d, u = _BUTTON_FLAGS[button]
        _send([_mouse(f) for _ in range(count) for f in (d, u)])

    def key(self, key: str, down: bool) -> None:
        vk = VK.get(key)
        if vk is None:
            vk = char_to_vk(key.lower() if len(key) == 1 else key)
            if vk is None:
                if down:
                    self.text(key)
                return
        _send([_vk_input(vk, down)])

    def text(self, s: str) -> None:
        _send(_unicode_inputs(s))
