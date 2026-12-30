"""Send a message to the on-screen display process (razerhub osd).

Plain AF_UNIX socket so the CLI can use it without Qt. Silently does nothing
if the OSD is not running (e.g. tray disabled).
"""
from __future__ import annotations

import json
import os
import socket

from .i18n import tr


def socket_path() -> str:
    base = os.environ.get("XDG_RUNTIME_DIR") or f"/tmp/razerhub-{os.getuid()}"
    os.makedirs(base, exist_ok=True)
    return os.path.join(base, "razerhub-osd.sock")


def notify(title: str, text: str, color: tuple[int, int, int] | None = None, kind: str = "notice") -> bool:
    return _send({"kind": kind, "title": title, "text": text, "color": list(color) if color else None})


def _send(msg: dict) -> bool:
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(0.3)
            s.connect(socket_path())
            s.sendall(json.dumps(msg).encode() + b"\n")
        return True
    except OSError:
        return False


def notify_device(device, battery: int | None, charging: bool, lights: dict) -> bool:
    """A device was connected: show it wearing its lights, or what it still needs."""
    need = getattr(device, "need", None)
    msg = {"kind": "device", "device": device.kind, "title": device.name, "battery": battery, "charging": charging,
           "need": need.title if need else "", "lights": lights}
    return _send(msg)


def ask(device: str, about: str, title: str, text: str, buttons: list[tuple[str, str]]) -> bool:
    """A popup with buttons. The answer chosen (second of each pair, "" for none) is sent to RazerHub's window."""
    return _send({"kind": "question", "device": device, "about": about, "title": title, "text": text,
                  "buttons": [list(b) for b in buttons]})


def progress(device: str, about: str, title: str, text: str, percent: int, state: str = "running") -> bool:
    """A popup that stays while something must not be interrupted. `state` "done" or "failed" ends it."""
    return _send({"kind": "progress", "device": device, "about": about, "title": title, "text": text,
                  "percent": percent, "state": state})


LIGHTING_GROUPS = ("Lighting", "Chroma lighting")


def notify_feature(device, feature) -> None:
    """Synapse-style popup for lighting changes (color, effect, brightness)."""
    if feature.group not in LIGHTING_GROUPS and feature.kind != "color":
        return
    try:
        value = feature.read()
    except Exception:
        return
    color = None
    if feature.kind == "color":
        color, shown = value, "#%02x%02x%02x" % tuple(value)
    elif feature.kind == "choice":
        shown = tr(str(feature.options.get(value, value)))
    else:
        shown = f"{value}{feature.unit}"
    if color is None:
        try:
            color = device.feature("color").read()
        except Exception:
            pass
    notify(device.name, f"{tr(feature.label)}: {shown}", color)
