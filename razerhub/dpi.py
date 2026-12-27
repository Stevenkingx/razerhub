"""Notices when a Razer mouse changes its DPI by itself (the DPI button behind the wheel).

The firmware cycles its DPI stages on its own and announces the result with HID input report 5, the
one Synapse's middleware calls `hardwareEventReportID`: `05 02 XX XX YY YY`, big endian. Reading
hidraw is passive, so the mouse, OpenRazer and the desktop are not affected, and several RazerHub
processes (window and on-screen display) can listen at the same time.
"""
from __future__ import annotations

import os
import select
import threading
import time
from pathlib import Path
from typing import Callable

from .backends.hidraw import enumerate_hidraw
from .devices.base import RAZER_VID

REPORT_ID, EVENT_DPI = 0x05, 0x02
RESCAN_SECONDS = 3.0


def parse(report: bytes) -> tuple[int, int] | None:
    """(x, y) DPI if this input report is a DPI announcement."""
    if len(report) < 6 or report[0] != REPORT_ID or report[1] != EVENT_DPI:
        return None
    x, y = int.from_bytes(report[2:4], "big"), int.from_bytes(report[4:6], "big")
    return (x, y) if 50 <= x <= 60000 else None


def _is_mouse(path: str, product_id: int) -> bool:
    from .catalog import openrazer_devices

    driver = Path("/sys/class/hidraw") / Path(path).name / "device" / "driver"
    return driver.resolve().name == "razermouse" or openrazer_devices().get(product_id, ("",))[0] == "mouse"


def event_nodes() -> dict[str, int]:
    """hidraw path -> product id of every mouse interface that can announce DPI changes."""
    # 0x59 is the LampArray collection, which also numbers its reports 1..6
    return {h.path: h.product_id for h in enumerate_hidraw(RAZER_VID)
            if REPORT_ID in h.report_ids() and 0x59 not in h.usage_pages and _is_mouse(h.path, h.product_id)}


class DpiWatcher:
    """Calls `on_change(product_id, x, y)` from a background thread."""

    def __init__(self, on_change: Callable[[int, int, int], None]):
        self.on_change = on_change
        self._stop = threading.Event()

    def start(self) -> None:
        threading.Thread(target=self._run, daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        fds: dict[int, tuple[str, int]] = {}
        next_scan = 0.0
        while not self._stop.is_set():
            if time.monotonic() >= next_scan:
                next_scan = time.monotonic() + RESCAN_SECONDS
                nodes = event_nodes()
                for fd, (path, pid) in list(fds.items()):
                    if nodes.get(path) != pid:
                        os.close(fd)
                        del fds[fd]
                opened = {path for path, _ in fds.values()}
                for path, pid in nodes.items():
                    if path not in opened:
                        try:
                            fds[os.open(path, os.O_RDONLY | os.O_NONBLOCK)] = (path, pid)
                        except OSError:
                            pass
            ready, _, _ = select.select(list(fds), [], [], 0.5)
            for fd in ready:
                try:
                    dpi = parse(os.read(fd, 64))
                except BlockingIOError:
                    continue
                except OSError:  # unplugged
                    os.close(fd)
                    del fds[fd]
                    continue
                if dpi:
                    self.on_change(fds[fd][1], *dpi)
        for fd in fds:
            os.close(fd)


# --- more stages than the mouse can hold

HELD = 5  # stages a Razer mouse stores
MAX_STAGES = 10


def window(stages: list[int], current: int) -> tuple[int, list[int]]:
    """What to store in the mouse so its button moves on from stage `current` (from 0) of a longer list:
    (active stage from 1, stages). Two stages on either side, going round at the ends."""
    n = len(stages)
    if n <= HELD:
        return current + 1, list(stages)
    return 3, [stages[(current + k) % n] for k in range(-2, 3)]


def _model(name: str) -> str:
    return name.split(" (")[0]  # a wireless mouse is two devices, "(Wired)" and "(Wireless)", with one memory


def stages_for(mouse: str) -> list[int]:
    """The longer list set for a mouse (by name), or [] when it uses only its own stages."""
    from . import profiles

    return list((profiles.setting("dpi_lists") or {}).get(_model(mouse), []))


def set_stages_for(mouse: str, stages: list[int]) -> None:
    from . import profiles

    key = _model(mouse)
    lists = dict(profiles.setting("dpi_lists") or {})
    if lists.get(key, []) != stages:
        lists.pop(key, None)
        if stages:
            lists[key] = stages
        profiles.set_setting("dpi_lists", lists)
