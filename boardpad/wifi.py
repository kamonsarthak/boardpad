"""Low-latency Wi-Fi on Windows while a phone is connected.

Windows Wi-Fi periodically scans for other networks in the background and, on
battery, dozes between packets. Both stall incoming packets for tens to hundreds
of milliseconds, which shows up as the cursor freezing and then jumping.

Windows has a per-application "media streaming mode" for exactly this (game
streaming apps use it): no background scans, no power saving, while the mode is
held. It needs no admin rights, and Windows drops it as soon as our handle is
closed, including when boardpad exits or crashes.

On other systems, or if anything fails, this does nothing.
"""

from __future__ import annotations

import sys

_MEDIA_STREAMING_MODE = 3  # WLAN_INTF_OPCODE wlan_intf_opcode_media_streaming_mode


class LowLatencyWifi:
    def __init__(self, log=None):
        self._log = log
        self._handle = None
        self._api = None
        self.active = False
        self.supported = sys.platform == "win32"

    def set(self, on: bool) -> None:
        if on == self.active or not self.supported:
            return
        try:
            if on:
                n = self._enable()
                self.active = n > 0
                if self.active and self._log:
                    self._log("Wi-Fi low-latency mode on while a phone is connected")
            else:
                self._disable()
                self.active = False
        except Exception:  # missing wlanapi (no Wi-Fi service), unexpected errors: never fatal
            self.supported = False
            self.active = False
            self._close()

    # ------------------------------------------------------------ Windows
    def _load(self):
        import ctypes
        from ctypes import wintypes

        class GUID(ctypes.Structure):
            _fields_ = [("d1", wintypes.DWORD), ("d2", wintypes.WORD), ("d3", wintypes.WORD),
                        ("d4", ctypes.c_ubyte * 8)]

        class INTERFACE_INFO(ctypes.Structure):
            _fields_ = [("guid", GUID), ("desc", wintypes.WCHAR * 256), ("state", ctypes.c_int)]

        class INTERFACE_LIST(ctypes.Structure):
            _fields_ = [("count", wintypes.DWORD), ("index", wintypes.DWORD), ("items", INTERFACE_INFO * 1)]

        api = ctypes.WinDLL("wlanapi.dll")
        api.WlanOpenHandle.argtypes = (wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD),
                                       ctypes.POINTER(wintypes.HANDLE))
        api.WlanEnumInterfaces.argtypes = (wintypes.HANDLE, ctypes.c_void_p,
                                           ctypes.POINTER(ctypes.POINTER(INTERFACE_LIST)))
        api.WlanSetInterface.argtypes = (wintypes.HANDLE, ctypes.POINTER(GUID), ctypes.c_int, wintypes.DWORD,
                                         ctypes.c_void_p, ctypes.c_void_p)
        api.WlanCloseHandle.argtypes = (wintypes.HANDLE, ctypes.c_void_p)
        api.WlanFreeMemory.argtypes = (ctypes.c_void_p,)
        self._api = (ctypes, wintypes, api, INTERFACE_INFO, INTERFACE_LIST)

    def _interfaces(self):
        ctypes, wintypes, api, INFO, LIST = self._api
        lst = ctypes.POINTER(LIST)()
        if api.WlanEnumInterfaces(self._handle, None, ctypes.byref(lst)) != 0:
            return []
        try:
            items = ctypes.cast(ctypes.addressof(lst.contents.items), ctypes.POINTER(INFO))
            return [INFO.from_buffer_copy(items[i]) for i in range(lst.contents.count)]
        finally:
            api.WlanFreeMemory(lst)

    def _set_all(self, value: bool) -> int:
        ctypes, wintypes, api, _, _ = self._api
        flag = wintypes.BOOL(1 if value else 0)
        done = 0
        for info in self._interfaces():
            r = api.WlanSetInterface(self._handle, ctypes.byref(info.guid), _MEDIA_STREAMING_MODE,
                                     ctypes.sizeof(flag), ctypes.byref(flag), None)
            done += r == 0
        return done

    def _enable(self) -> int:
        if self._api is None:
            self._load()
        ctypes, wintypes, api, _, _ = self._api
        handle, version = wintypes.HANDLE(), wintypes.DWORD()
        if api.WlanOpenHandle(2, None, ctypes.byref(version), ctypes.byref(handle)) != 0:
            return 0  # WLAN service not running (e.g. a desktop on Ethernet)
        self._handle = handle
        n = self._set_all(True)
        if n == 0:
            self._close()
        return n

    def _disable(self) -> None:
        if self._handle is not None:
            try:
                self._set_all(False)
            finally:
                self._close()

    def _close(self) -> None:
        if self._handle is not None and self._api is not None:
            try:
                self._api[2].WlanCloseHandle(self._handle, None)
            except Exception:
                pass
        self._handle = None
