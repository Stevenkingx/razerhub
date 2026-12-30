"""Per-device profiles stored as JSON under ~/.config/razerhub/.

Synapse keeps profiles in the cloud/IndexedDB and re-applies them when a
device connects; RazerHub keeps them locally and the `razerhub apply`
command (or the user service) re-applies the active one.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from .devices.base import Device
from .i18n import tr

CONFIG = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "razerhub"


def _dir(device: Device) -> Path:
    return CONFIG / "profiles" / re.sub(r"[^A-Za-z0-9_.-]", "_", device.key)


def list_profiles(device: Device) -> list[str]:
    return sorted(p.stem for p in _dir(device).glob("*.json"))


def save(device: Device, name: str) -> Path:
    path = _dir(device) / f"{name}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"device": device.name, "values": device.snapshot()}, indent=2))
    set_active(device, name)
    return path


def load(device: Device, name: str) -> list[str]:
    from .notify import notify

    data = json.loads((_dir(device) / f"{name}.json").read_text())
    set_active(device, name)
    errors = device.apply(data["values"])
    color = data["values"].get("color")
    failed = len(errors)
    notify(device.name, tr("Profile '{name}' applied ({failed} settings failed)", name=name, failed=failed) if failed
           else tr("Profile '{name}' applied", name=name),
           tuple(color) if color else None)
    return errors


def delete(device: Device, name: str) -> None:
    (_dir(device) / f"{name}.json").unlink(missing_ok=True)


def _state() -> dict:
    try:
        return json.loads((CONFIG / "state.json").read_text())
    except (OSError, ValueError):
        return {}


def active(device: Device) -> str | None:
    return _state().get("active", {}).get(device.key)


def set_active(device: Device, name: str) -> None:
    st = _state()
    st.setdefault("active", {})[device.key] = name
    CONFIG.mkdir(parents=True, exist_ok=True)
    (CONFIG / "state.json").write_text(json.dumps(st, indent=2))


def setting(key: str, default=None):
    return _state().get("settings", {}).get(key, default)


def set_setting(key: str, value) -> None:
    st = _state()
    st.setdefault("settings", {})[key] = value
    CONFIG.mkdir(parents=True, exist_ok=True)
    (CONFIG / "state.json").write_text(json.dumps(st, indent=2))
