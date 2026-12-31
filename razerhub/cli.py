"""razerhub command line.

  razerhub                         open the GUI
  razerhub --tray                  start minimized to the system tray (used at login)
  razerhub list                    list devices
  razerhub show <device>           show every feature and its value
  razerhub set <device> <feature> <value>
  razerhub profile <device> list|save NAME|load NAME|delete NAME
  razerhub apply                   re-apply each device's active profile
  razerhub view N                  recall Kiyo view preset N (bind it to a keyboard shortcut)
  razerhub language [es]           language of the windows and popups ("system" follows the desktop)
  razerhub report DEVICE [--ask]   details of a device for a hardware report; --ask sends it questions, no changes
  razerhub osd [--demo]            volume on-screen display (the tray starts it)
  razerhub watch                   apply active profiles whenever a device is plugged in
  razerhub secureboot              Secure Boot & anti-cheat assistant (signed drivers, Fedora)
  razerhub secureboot status       what it would do, as text (--json for scripts)
  razerhub firmware                installed and published firmware of the connected devices
  razerhub firmware inspect FILE   what is inside one of Razer's updaters, without running it

<device> is an index from `list`, a kind (webcam, headset, mouse...) or part of the name.
"""
from __future__ import annotations

import argparse
import sys
import time

from . import i18n, profiles
from .devices.base import Device
from .registry import discover_all


def pick(devices: list[Device], query: str) -> Device:
    if query.isdigit() and int(query) < len(devices):
        return devices[int(query)]
    q = query.lower()
    matches = [d for d in devices if d.kind == q] or [d for d in devices if q in d.name.lower()]
    if not matches:
        sys.exit(f"razerhub: no device matches {query!r}")
    return matches[0]


def show(d: Device) -> None:
    print(f"{d.name}  [{d.kind}]")
    for k, v in d.info().items():
        print(f"  {k}: {v}")
    group = None
    for f in d.features():
        if f.hidden:
            continue
        if f.group != group:
            group = f.group
            print(f"\n  {group}")
        if f.kind == "action":
            print(f"    {f.id:<24} (action)")
            continue
        try:
            v = f.read()
        except Exception as e:
            v = f"<error: {e}>"
        if f.kind == "choice":
            v = f"{f.options.get(v, v)}   options: {', '.join(map(str, f.options.values()))}"
        elif f.kind == "range":
            v = f"{v}{f.unit}   range: {f.minimum}..{f.maximum}"
        elif f.kind == "color" and isinstance(v, tuple):
            v = "#%02x%02x%02x" % v
        ro = "" if f.writable or f.kind == "info" else "  (read-only)"
        print(f"    {f.id:<24} {f.label}: {v}{ro}")


def apply_active(devices: list[Device]) -> None:
    for d in devices:
        name = profiles.active(d)
        if name and name in profiles.list_profiles(d):
            errors = profiles.load(d, name)
            print(f"{d.name}: profile '{name}' applied" + (f" ({len(errors)} errors)" if errors else ""))


def watch() -> None:
    """Poll for newly connected devices and apply their active profile (Synapse does this on connect)."""
    try:
        import pyudev
    except ImportError:
        pyudev = None
    seen: set[str] = set()

    def scan():
        devices = discover_all()
        new = [d for d in devices if d.key not in seen]
        seen.clear()
        seen.update(d.key for d in devices)
        if new:
            time.sleep(1.5)  # let the firmware finish enumerating
            apply_active(new)
        for d in devices:
            d.close()

    scan()
    if pyudev is None:
        while True:
            time.sleep(3)
            scan()
    ctx = pyudev.Context()
    mon = pyudev.Monitor.from_netlink(ctx)
    mon.filter_by("usb")
    for dev in iter(mon.poll, None):
        if dev.action in ("add", "remove") and dev.get("ID_VENDOR_ID", "") == "1532":
            scan()


def secureboot(a) -> None:
    if a.action == "status":
        import json

        from .secureboot import flow, report, system

        i18n.use("en")  # what the terminal prints is English
        p = system.probe()
        step = flow.current(p, flow.UserState.load())
        print(json.dumps(report.as_dict(p, step), indent=2) if a.json else report.as_text(p, step))
        return
    from PySide6.QtWidgets import QApplication

    from .gui.app import signal_running_instance

    app = QApplication(sys.argv)
    if signal_running_instance(b"secureboot"):   # RazerHub is in the tray: let it open the assistant
        return
    from .gui.secureboot import main as assistant

    assistant()


def firmware(a) -> None:
    from pathlib import Path

    from .firmware import FirmwareError, index, package

    if a.file:
        try:
            data = Path(a.file).read_bytes()
            known = next((e for e in index.entries().values() if package.verified(e, data)), None)
            print(f"The file Razer publishes for {known.name}, version {known.version}" if known
                  else "Not one of the files in RazerHub's list")
            for i in package.images(data):
                print(f"  {i.product_id:04x}  version {i.version}  {len(i.data)} bytes at {i.start:#x}")
        except (OSError, FirmwareError) as e:
            sys.exit(f"razerhub: {e}")
        return
    if not index.check():
        print("(the list could not be downloaded: using the one on this computer)")
    devices = discover_all()
    connected = {u.product_id for u in index.plugged_in()}
    for e in index.entries().values():
        for part in e.parts:
            if part.product_id in connected:
                print(f"{e.name}, {part.name.lower()}: {index.installed_version(e, part, devices) or 'unknown'} "
                      f"installed, {e.version} published")
    for e, part in index.waiting():
        print(f"{e.name}, {part.name.lower()}: waiting for its firmware, open RazerHub to finish the update")
    for d in devices:
        d.close()


def main(argv=None) -> None:
    p = argparse.ArgumentParser(prog="razerhub", description="Configure Razer hardware on Linux")
    p.add_argument("--tray", action="store_true", help="start minimized to the system tray")
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("gui")
    sub.add_parser("list")
    s = sub.add_parser("show")
    s.add_argument("device")
    s = sub.add_parser("set")
    s.add_argument("device")
    s.add_argument("feature")
    s.add_argument("value", nargs="?", default="")
    s = sub.add_parser("profile")
    s.add_argument("device")
    s.add_argument("action", choices=["list", "save", "load", "delete"])
    s.add_argument("name", nargs="?")
    sub.add_parser("apply")
    s = sub.add_parser("view", help="recall a webcam view preset (zoom/pan/tilt)")
    s.add_argument("slot", type=int, choices=range(1, 6))
    sub.add_parser("watch")
    s = sub.add_parser("osd", help="Razer-style volume on-screen display (started by the tray)")
    s.add_argument("--demo", action="store_true")
    s = sub.add_parser("secureboot", help="Secure Boot & anti-cheat assistant: signed OpenRazer/NVIDIA drivers")
    s.add_argument("action", nargs="?", choices=["status"], help="print the current state instead of opening the assistant")
    s.add_argument("--json", action="store_true", help="with status: machine-readable output")
    s = sub.add_parser("firmware", help="installed and published firmware versions")
    s.add_argument("action", nargs="?", choices=["inspect"], help="look inside one of Razer's updaters")
    s.add_argument("file", nargs="?")
    s = sub.add_parser("report", help="the details of a device for a hardware report, also of one that is not supported")
    s.add_argument("device")
    s.add_argument("--ask", action="store_true", help="also ask the device what it answers to (changes nothing)")
    s = sub.add_parser("language", help="the language of the windows and popups; without a code, what it is now")
    s.add_argument("code", nargs="?", choices=["system", *i18n.available()])
    a = p.parse_args(argv)
    if a.cmd == "firmware" and bool(a.action) != bool(a.file):
        p.error("firmware inspect needs a file")

    if a.cmd in (None, "gui"):
        from .gui.app import main as gui

        return gui(tray=a.tray)
    if a.cmd == "language":
        if a.code:
            profiles.set_setting("language", "" if a.code == "system" else a.code)
        return print(i18n.language())
    if a.cmd == "watch":
        return watch()
    if a.cmd == "osd":
        from .gui.osd import main as osd

        return osd(["--demo"] if a.demo else [])
    if a.cmd == "secureboot":
        return secureboot(a)
    if a.cmd == "firmware":
        return firmware(a)
    devices = discover_all()
    if a.cmd == "report":
        from . import catalog, hardware_report

        d = pick([*devices, *catalog.pending({x.product_id for x in devices})], a.device)
        print(hardware_report.build(d, hardware_report.ask(d) if a.ask else []))
    elif a.cmd == "list":
        for i, d in enumerate(devices):
            print(f"{i}  {d.kind:<9} {d.key:<28} {d.name}  ({d.backend})")
    elif a.cmd == "show":
        show(pick(devices, a.device))
    elif a.cmd == "set":
        d = pick(devices, a.device)
        f = d.feature(a.feature)
        if not f.writable:
            sys.exit(f"razerhub: {f.id} is read-only")
        from .devices.base import USER_ACTION

        USER_ACTION.set(True)
        f.set(f.coerce(a.value) if f.kind != "action" else None)
        from .notify import notify_feature

        notify_feature(d, f)
        if f.kind != "action":
            print(f"{f.label}: {f.read()}")
    elif a.cmd == "profile":
        d = pick(devices, a.device)
        if a.action == "list":
            act = profiles.active(d)
            for n in profiles.list_profiles(d):
                print(("* " if n == act else "  ") + n)
        elif not a.name:
            sys.exit("razerhub: missing profile name")
        elif a.action == "save":
            print(profiles.save(d, a.name))
        elif a.action == "load":
            for e in profiles.load(d, a.name):
                print("error:", e)
        else:
            profiles.delete(d, a.name)
    elif a.cmd == "apply":
        apply_active(devices)
    elif a.cmd == "view":
        from .notify import notify

        cams = [d for d in devices if d.kind == "webcam"]
        if not cams:
            sys.exit("razerhub: no webcam found")
        cams[0].feature("view_preset").set(a.slot)
        notify(cams[0].name, f"View {a.slot}")
    for d in devices:
        d.close()


if __name__ == "__main__":
    main()
