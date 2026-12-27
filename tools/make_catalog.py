"""Writes razerhub/data/catalog.json: product id -> [kind, name] of every device OpenRazer knows.

Run it on a machine with openrazer-daemon installed after OpenRazer adds devices. The list lets
RazerHub and its installer name a device before any driver is installed.
"""
import importlib
import inspect
import json
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "razerhub/data/catalog.json"
found = {}
for part in ("keyboards", "mouse", "mouse_mat", "headsets", "core", "accessory"):
    module = importlib.import_module(f"openrazer_daemon.hardware.{part}")
    for name, cls in inspect.getmembers(module, inspect.isclass):
        kind = next((m[len("get_device_type_"):] for m in getattr(cls, "METHODS", []) if m.startswith("get_device_type_")), None)
        if cls.__module__ == module.__name__ and getattr(cls, "USB_PID", None) and kind:
            title = (cls.__doc__ or name).strip().splitlines()[0]
            for prefix in ("Class for the ", "Class for "):
                title = title.removeprefix(prefix)
            found[f"{cls.USB_PID:04x}"] = [kind, title]
OUT.write_text(json.dumps(dict(sorted(found.items())), indent=0, ensure_ascii=False) + "\n")
print(f"{len(found)} devices -> {OUT}")
