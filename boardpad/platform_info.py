"""OS detection and permission checks."""

from __future__ import annotations

import ctypes
import os
import platform
import subprocess
import sys
from dataclasses import dataclass, field


def detect_os() -> str:
    """Return 'windows', 'macos' or 'linux' (or the raw platform name)."""
    if sys.platform == "win32":
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    if sys.platform.startswith("linux"):
        return "linux"
    return sys.platform


def os_pretty() -> str:
    name = detect_os()
    if name == "windows":
        return f"Windows {platform.release()} (build {platform.version()})"
    if name == "macos":
        return f"macOS {platform.mac_ver()[0]}"
    if name == "linux":
        session = os.environ.get("XDG_SESSION_TYPE") or ("x11" if os.environ.get("DISPLAY") else "unknown")
        return f"Linux {platform.release()} ({session} session)"
    return platform.platform()


@dataclass
class Check:
    ok: bool
    title: str
    detail: str = ""


@dataclass
class PermissionReport:
    os_name: str
    checks: list = field(default_factory=list)

    @property
    def blocking(self):
        return [c for c in self.checks if not c.ok]


def _windows_is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _windows_network_profiles() -> list:
    """[(name, category)] for connected networks, via PowerShell. Best effort."""
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             "Get-NetConnectionProfile | ForEach-Object { $_.Name + '|' + $_.NetworkCategory + '|' + $_.InterfaceAlias }"],
            capture_output=True, text=True, timeout=8,
        ).stdout
    except Exception:
        return []
    rows = []
    for line in out.splitlines():
        parts = line.strip().split("|")
        if len(parts) == 3:
            rows.append(tuple(parts))
    return rows


def _macos_accessibility_trusted():
    try:
        lib = ctypes.cdll.LoadLibrary(
            "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
        lib.AXIsProcessTrusted.restype = ctypes.c_bool
        return bool(lib.AXIsProcessTrusted())
    except Exception:
        return None


def permission_report(include_network: bool = True) -> PermissionReport:
    """Check what this OS needs before boardpad can control the input."""
    name = detect_os()
    rep = PermissionReport(name)

    if name == "windows":
        rep.checks.append(Check(True, "Input injection (SendInput) needs no special permission."))
        if _windows_is_admin():
            rep.checks.append(Check(True, "Running elevated (Administrator).",
                                    "Can also control admin windows such as Task Manager and installers."))
        else:
            rep.checks.append(Check(True, "Running as a normal user.",
                                    "Windows blocks input to windows running as Administrator (Task Manager, "
                                    "installers, UAC prompts). Run boardpad from an Administrator terminal if "
                                    "you need those. The lock screen and Ctrl+Alt+Del can never be controlled."))
        if include_network:
            profiles = _windows_network_profiles()
            for pname, cat, alias in profiles:
                if cat.lower() == "public":
                    rep.checks.append(Check(False, f"Network '{pname}' ({alias}) is set to Public.",
                                            "Windows Firewall blocks incoming connections on Public networks. "
                                            "If this is your home Wi-Fi, set it to Private: Settings > Network & "
                                            "internet > Wi-Fi > (your network) > Network profile type > Private."))
                else:
                    rep.checks.append(Check(True, f"Network '{pname}' ({alias}) is {cat}."))
            rep.checks.append(Check(True, "Firewall:",
                                    "The first time boardpad starts, Windows asks whether Python may communicate on "
                                    "networks. Allow it on Private networks. If you dismissed the dialog, see the "
                                    "README (Troubleshooting) for a one-line firewall rule."))
    elif name == "macos":
        trusted = _macos_accessibility_trusted()
        if trusted is True:
            rep.checks.append(Check(True, "Accessibility permission granted."))
        else:
            rep.checks.append(Check(False, "Accessibility permission is required.",
                                    "System Settings > Privacy & Security > Accessibility: add and enable the app "
                                    "you run boardpad from (Terminal, iTerm, VS Code...). Restart that app afterwards. "
                                    "Without it macOS silently ignores the mouse and keyboard events."))
        rep.checks.append(Check(True, "Local Network:",
                                "If macOS asks whether your terminal may find devices on the local network, allow it. "
                                "The macOS firewall may also ask whether Python may accept incoming connections: allow."))
    elif name == "linux":
        session = os.environ.get("XDG_SESSION_TYPE", "").lower()
        if session == "wayland":
            rep.checks.append(Check(False, "Wayland session detected.",
                                    "Wayland does not let normal apps inject input. Log in with an 'X11'/'Xorg' "
                                    "session, or run under XWayland apps only (limited)."))
        elif not os.environ.get("DISPLAY"):
            rep.checks.append(Check(False, "No X display ($DISPLAY is not set).",
                                    "Run boardpad from inside your desktop session."))
        else:
            rep.checks.append(Check(True, "X11 session: input via XTest, no special permission needed."))
    else:
        rep.checks.append(Check(False, f"Unsupported OS '{name}'."))
    return rep
