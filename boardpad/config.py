"""Config directory, server identity and the paired-device store."""

from __future__ import annotations

import json
import os
import secrets
import sys
import time
from pathlib import Path

from .crypto import b64d, b64e, new_keypair

DEFAULT_PORT = 8765

DEFAULT_SETTINGS = {
    "sensitivity": 1.8,     # pointer speed multiplier
    "acceleration": 0.9,    # 0 = linear; higher = faster swipes travel further
    "scroll_speed": 1.0,
    "natural_scroll": True,  # content follows your fingers (like iOS/macOS)
    "inertia": True,         # scrolling keeps gliding after you lift
    "tap_to_click": True,
    "haptics": True,
}
_RANGES = {"sensitivity": (0.2, 6.0), "acceleration": (0.0, 3.0), "scroll_speed": (0.1, 5.0)}


def clean_settings(raw) -> dict:
    """Validate settings coming from a phone or the CLI; unknown keys are dropped."""
    out = {}
    if not isinstance(raw, dict):
        return out
    for k, v in raw.items():
        if k in _RANGES and isinstance(v, (int, float)) and not isinstance(v, bool):
            lo, hi = _RANGES[k]
            if v == v:  # not NaN
                out[k] = round(min(max(float(v), lo), hi), 3)
        elif k in DEFAULT_SETTINGS and isinstance(DEFAULT_SETTINGS[k], bool) and isinstance(v, bool):
            out[k] = v
    return out


def app_dir() -> Path:
    env = os.environ.get("BOARDPAD_HOME")
    if env:
        p = Path(env)
    elif sys.platform == "win32":
        p = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / "boardpad"
    elif sys.platform == "darwin":
        p = Path.home() / "Library" / "Application Support" / "boardpad"
    else:
        p = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "boardpad"
    p.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        os.chmod(p, 0o700)
    return p


def _write_json(path: Path, data) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    if os.name == "posix":
        os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _read_json(path: Path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except (json.JSONDecodeError, OSError) as e:
        raise RuntimeError(f"Could not read {path}: {e}. Fix or delete the file.") from e


class Config:
    """config.json: the server's long-term X25519 identity, port and mDNS name."""

    def __init__(self, directory: Path = None):
        self.dir = Path(directory) if directory else app_dir()
        self.path = self.dir / "config.json"
        data = _read_json(self.path, {})
        changed = False
        if "server_sk" not in data:
            sk, pk = new_keypair()
            data["server_sk"], data["server_pk"] = b64e(sk), b64e(pk)
            changed = True
        if "mdns_name" not in data:
            data["mdns_name"] = "boardpad-" + secrets.token_hex(2)
            changed = True
        data.setdefault("port", DEFAULT_PORT)
        data.setdefault("https", False)
        self.data = data
        if changed:
            self.save()

    def save(self):
        _write_json(self.path, self.data)

    @property
    def server_sk(self) -> bytes:
        return b64d(self.data["server_sk"])

    @property
    def server_pk(self) -> bytes:
        return b64d(self.data["server_pk"])

    @property
    def port(self) -> int:
        return int(self.data["port"])

    @property
    def mdns_host(self) -> str:
        return self.data["mdns_name"] + ".local"


class DeviceStore:
    """devices.json. Re-read when the file changes, so `boardpad remove` in
    another terminal takes effect immediately in a running server."""

    def __init__(self, directory: Path = None):
        self.dir = Path(directory) if directory else app_dir()
        self.path = self.dir / "devices.json"
        self._mtime = None
        self.devices = []
        self.reload()

    def _stat(self):
        try:
            st = self.path.stat()
            return (st.st_mtime_ns, st.st_size)
        except FileNotFoundError:
            return None

    def reload(self) -> bool:
        """Reload if changed on disk. Returns True if it changed."""
        m = self._stat()
        if m == self._mtime and self._mtime is not None:
            return False
        self.devices = _read_json(self.path, {"devices": []}).get("devices", [])
        self._mtime = m
        return True

    def save(self):
        _write_json(self.path, {"devices": self.devices})
        self._mtime = self._stat()

    def get(self, device_id: str):
        return next((d for d in self.devices if d["id"] == device_id), None)

    def find(self, name_or_id: str):
        q = name_or_id.strip().lower()
        return [d for d in self.devices if d["id"] == q or d["name"].lower() == q]

    def add(self, name: str, public_key: bytes, info: str = "") -> dict:
        """Register a phone. A device with the same name is replaced (its old key revoked)."""
        self.reload()
        old = [d for d in self.devices if d["name"].lower() == name.lower()]
        self.devices = [d for d in self.devices if d not in old]
        dev = {
            "id": secrets.token_hex(8),
            "name": name,
            "pub": b64e(public_key),
            "info": info[:120],
            "created": int(time.time()),
            "last_seen": None,
            "last_ip": None,
            "settings": dict(DEFAULT_SETTINGS),
        }
        self.devices.append(dev)
        self.save()
        return dev

    def remove(self, device_id: str) -> bool:
        self.reload()
        n = len(self.devices)
        self.devices = [d for d in self.devices if d["id"] != device_id]
        if len(self.devices) != n:
            self.save()
            return True
        return False

    def touch(self, device_id: str, ip: str):
        self.reload()
        d = self.get(device_id)
        if d:
            d["last_seen"] = int(time.time())
            d["last_ip"] = ip
            self.save()

    def settings_for(self, device_id: str) -> dict:
        d = self.get(device_id) or {}
        s = dict(DEFAULT_SETTINGS)
        s.update(clean_settings(d.get("settings", {})))
        return s

    def update_settings(self, device_id: str, new: dict) -> dict:
        self.reload()
        d = self.get(device_id)
        if not d:
            return {}
        s = self.settings_for(device_id)
        s.update(clean_settings(new))
        d["settings"] = s
        self.save()
        return s
