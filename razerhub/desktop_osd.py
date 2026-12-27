"""Hide the desktop's own volume popup while RazerHub's OSD is showing it instead.

KDE Plasma: plasma-pa reads `VolumeOsd` / `MuteOsd` (group General of
~/.config/plasmaparc) live when written with `kwriteconfig6 --notify`.
The user's original values are kept in RazerHub's settings so they can be put
back on exit, when the OSD is turned off, or on the next start after a crash.

GNOME Shell has no such setting; the bundled extension
(packaging/gnome-extension) skips its volume OSD while the flag file below exists.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from . import profiles

KDE_KEYS = ("VolumeOsd", "MuteOsd")
UNSET = "__unset__"


def flag_file() -> Path:
    return Path(os.environ.get("XDG_RUNTIME_DIR") or f"/tmp/razerhub-{os.getuid()}") / "razerhub-osd.active"


def _is_kde() -> bool:
    return "KDE" in os.environ.get("XDG_CURRENT_DESKTOP", "").upper()


def _kread(key: str) -> str:
    out = subprocess.run(["kreadconfig6", "--file", "plasmaparc", "--group", "General", "--key", key,
                          "--default", UNSET], capture_output=True, text=True).stdout.strip()
    return out or UNSET


def _kwrite(key: str, value: str) -> None:
    cmd = ["kwriteconfig6", "--file", "plasmaparc", "--group", "General", "--key", key, "--notify"]
    subprocess.run(cmd + (["--delete"] if value == UNSET else [value]), capture_output=True)


def suppress() -> None:
    try:
        flag_file().touch()
    except OSError:
        pass
    if not _is_kde():
        return
    saved = profiles.setting("kde_osd_saved")
    if saved is None:  # remember the user's values only once, before we first change them
        profiles.set_setting("kde_osd_saved", {k: _kread(k) for k in KDE_KEYS})
    for k in KDE_KEYS:
        _kwrite(k, "false")


def restore() -> None:
    try:
        flag_file().unlink(missing_ok=True)
    except OSError:
        pass
    saved = profiles.setting("kde_osd_saved")
    if saved is None:
        return
    if _is_kde():
        for k, v in saved.items():
            _kwrite(k, v)
    profiles.set_setting("kde_osd_saved", None)
