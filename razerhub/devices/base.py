"""Device/feature model shared by the GUI, the CLI and profiles.

Synapse describes each device in its middleware as a config object (product
id, category, report ids, default profile with feature values). RazerHub
mirrors that with a list of declarative `Feature`s per device so the GUI and
CLI can be generated instead of hand-written per device.
"""
from __future__ import annotations

import contextvars
from dataclasses import dataclass, field
from typing import Any, Callable

RAZER_VID = 0x1532
# True while a setting is changed by the user (GUI/CLI) rather than by applying a saved profile.
USER_ACTION: contextvars.ContextVar[bool] = contextvars.ContextVar("user_action", default=False)


@dataclass
class Feature:
    id: str
    label: str
    kind: str  # "range" | "toggle" | "choice" | "color" | "action" | "info"
    group: str = "General"
    get: Callable[[], Any] | None = None
    set: Callable[[Any], None] | None = None
    minimum: int = 0
    maximum: int = 100
    step: int = 1
    unit: str = ""
    options: dict[Any, str] = field(default_factory=dict)  # value -> label
    default: Any = None
    persist: bool = True  # included in saved profiles
    depends_on: tuple[str, Any] | None = None  # (feature id, value or set of values) that enables this one
    hidden: bool = False  # saved in profiles but not shown in the GUI/CLI
    refresh_all: bool = False  # changing it alters controls in other groups (presets, reset)
    help: str = ""

    @property
    def writable(self) -> bool:
        return self.set is not None

    def read(self) -> Any:
        return self.get() if self.get else None

    def coerce(self, raw: str) -> Any:
        """Parse a CLI string into this feature's value type."""
        if self.kind == "toggle":
            return raw.lower() in ("1", "on", "true", "yes", "si", "sí")
        if self.kind == "range":
            return int(float(raw))
        if self.kind == "color":
            raw = raw.lstrip("#")
            return tuple(int(raw[i : i + 2], 16) for i in (0, 2, 4))
        if self.kind == "choice":
            for value, label in self.options.items():
                if raw == str(value) or raw.lower() == label.lower():
                    return value
            raise ValueError(f"{raw!r} not in {list(self.options.values())}")
        return raw


class Device:
    kind = "device"  # webcam | headset | microphone | speaker | keyboard | keypad | mouse | mousemat | accessory
    experimental = False  # written from protocol notes and never tried on the real device by us
    pending = False  # plugged in, but nothing can configure it (see catalog.py)
    backend = ""

    def __init__(self, name: str, vendor_id: int, product_id: int, serial: str = ""):
        self.name = name
        self.vendor_id = vendor_id
        self.product_id = product_id
        self.serial = serial
        self._features: list[Feature] | None = None

    @property
    def key(self) -> str:
        """Stable id used for profiles and the CLI."""
        return f"{self.vendor_id:04x}:{self.product_id:04x}"

    def build_features(self) -> list[Feature]:
        return []

    def features(self) -> list[Feature]:
        if self._features is None:
            self._features = self.build_features()
        return self._features

    def feature(self, fid: str) -> Feature:
        for f in self.features():
            if f.id == fid:
                return f
        raise KeyError(fid)

    def info(self) -> dict[str, str]:
        return {"Name": self.name, "USB ID": self.key, "Backend": self.backend}

    def present(self) -> bool:
        """False for a wireless device whose receiver is plugged in but the device itself is off."""
        return True

    def set_live(self, on: bool) -> None:
        """While on, RazerHub draws the animated firmware effects itself, so the window can show the
        very colors the device has. Off: the device animates on its own again."""

    def adopt_changes(self) -> bool:
        """Notice a lighting effect set by another program; True if there was one."""
        return False

    def led_at(self, zone: str, u: float, row: int) -> int | None:
        """Index in the device's frame of the LED at `u` (0..1) in a zone of its drawing."""
        return None

    def dpi_pressed(self, now: int) -> None:
        """The mouse's own DPI button was pressed and chose `now`."""

    def close(self) -> None:
        pass

    def snapshot(self) -> dict[str, Any]:
        values = {}
        for f in self.features():
            if f.writable and f.persist and f.kind != "action":
                try:
                    value = f.read()
                except Exception:
                    continue
                if value is not None:  # e.g. an unused DPI stage, or no image preset in effect
                    values[f.id] = value
        return values

    def apply(self, values: dict[str, Any]) -> list[str]:
        errors = []
        for f in self.features():
            if f.id in values and f.writable and f.kind != "action":
                v = values[f.id]
                if f.kind == "color" and isinstance(v, list):
                    v = tuple(v)
                try:
                    f.set(v)
                except Exception as e:  # keep applying the rest
                    errors.append(f"{f.id}: {e}")
        return errors
