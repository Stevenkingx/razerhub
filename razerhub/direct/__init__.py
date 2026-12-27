"""Keyboards, mice and mousepads without a kernel module.

OpenRazer normally is a module for the kernel plus a daemon the applications talk to. The module has to be built on
each computer, and with Secure Boot signed with a key made there, which the anti-cheat of games such as Fortnite
rejects. Here the same driver runs as an ordinary program (native.py) under the same daemon (daemon.py), so the rest
of RazerHub, and any other OpenRazer application, notices no difference.

A computer whose kernel module is loaded keeps using it. RAZERHUB_DRIVER=direct or =kernel decides otherwise.
"""
from __future__ import annotations

import fcntl
import importlib.util
import os
import subprocess
import sys
import time
from pathlib import Path

from .. import __version__

ROOT = Path(__file__).resolve().parent.parent.parent
#: OpenRazer's own Python code: next to the application once installed, in the source tree otherwise
VENDOR = next((p for p in (ROOT / "vendor/openrazer", ROOT / "third_party/openrazer") if p.is_dir()), ROOT / "vendor/openrazer")
MODULES = ("razerkbd", "razermouse", "razerkraken", "razeraccessory")
CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "openrazer/razer.conf"
PERSISTENCE = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "openrazer/persistence.conf"
LOG = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "razerhub/driver.log"
NAME = "org.razer"
TAG = f"--razerhub={__version__}"
START = 25  # seconds a daemon may take to look at every device


def in_use() -> bool:
    """Whether this computer goes without the kernel module."""
    wanted = os.environ.get("RAZERHUB_DRIVER", "")
    if wanted in ("direct", "kernel"):
        return wanted == "direct"
    return not any(Path("/sys/module", m).exists() for m in MODULES)


def available() -> bool:
    from . import native

    return native.library() is not None and VENDOR.is_dir()


def _owner(bus) -> list[str] | None:
    """The command line of whoever answers as OpenRazer's daemon, None when nobody does."""
    import dbus

    try:
        pid = bus.call_blocking("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                                "GetConnectionUnixProcessID", "s", (NAME,))
        return Path(f"/proc/{int(pid)}/cmdline").read_bytes().decode(errors="replace").split("\0")
    except (dbus.DBusException, OSError):
        return None


def _wait(condition, seconds: float) -> bool:
    end = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > end:
            return False
        time.sleep(0.05)
    return True


def _start() -> None:
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, (str(ROOT), os.environ.get("PYTHONPATH"))))}
    with open(LOG, "w") as log:
        subprocess.Popen([sys.executable, "-m", "razerhub.direct.daemon", TAG], stdin=subprocess.DEVNULL, stdout=log,
                         stderr=log, start_new_session=True, env=env, cwd="/")


def ensure() -> None:
    """Have the daemon of this version running, if this computer needs it and something for it is plugged in."""
    if str(VENDOR) not in sys.path and importlib.util.find_spec("openrazer") is None:
        sys.path.append(str(VENDOR))
    if not in_use() or not available():
        return
    import dbus

    from . import native
    from ..catalog import plugged_in

    bus = dbus.SessionBus()
    if TAG in (_owner(bus) or ()):
        return
    if not any(native.supported(d.product_id) for d in plugged_in()):
        return
    LOG.parent.mkdir(parents=True, exist_ok=True)
    lock = os.open(LOG.parent / "driver.lock", os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)  # the window, the tray and a command may all start at once
        owner = _owner(bus)
        if TAG in (owner or ()):
            return
        if owner is not None:  # OpenRazer's own daemon, which finds nothing without the module, or an older version
            bus.call_blocking(NAME, "/org/razer", "razer.daemon", "stop", "", ())
            _wait(lambda: _owner(bus) is None, 5)
        _start()
        _wait(lambda: TAG in (_owner(bus) or ()), START)
    finally:
        os.close(lock)


def manager():
    """OpenRazer's client, whichever driver is behind it."""
    ensure()
    from openrazer.client import DeviceManager

    return DeviceManager()
