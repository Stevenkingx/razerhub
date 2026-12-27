"""Finds every supported device across backends."""
from __future__ import annotations

from .devices import audio, headset, openrazer_bridge, webcam
from .devices.base import Device


def discover_all() -> list[Device]:
    devices: list[Device] = []
    for mod in (webcam, headset, openrazer_bridge, audio):
        try:
            # plain USB audio takes only what the specific drivers left
            devices += mod.discover({d.product_id for d in devices}) if mod is audio else mod.discover()
        except Exception as e:  # one broken backend must not hide the others
            print(f"razerhub: {mod.__name__} discovery failed: {e}")
    return devices
