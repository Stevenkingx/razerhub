"""Run by test_direct in a message bus of its own: OpenRazer's real daemon with a simulated wireless mouse that goes
from its receiver to its cable and back. Prints what the daemon has after each step."""
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from razerhub.direct import daemon  # noqa: E402

USB = "/sys/devices/usb1"
RECEIVER = [f"{USB}/1-5/1-5:1.{i}/0003:1532:00AB.000{i + 1}" for i in (0, 1)]
CABLE = [f"{USB}/1-6/1-6:1.{i}/0003:1532:00AA.000{i + 3}" for i in (0, 1)]


class Mouse:
    on_cable = off = False
    dpi = b"1600:1600"


class Everything(list):
    def __contains__(self, name):
        return "." not in name


class Interface:
    def __init__(self, path):
        self.path, self.files = path, Everything()

    def mode(self, _name):
        return 0o660

    def answers(self):
        return (self.path in CABLE) == Mouse.on_cable and not Mouse.off

    def read(self, name):
        if name == "device_type":
            return b"Mouse\n"
        if name == "device_serial":
            return b"ABC123\n" if self.answers() else b"\n"
        if name == "firmware_version":
            return b"v3.0\n" if self.answers() else b"v0.0\n"
        if name == "dpi":
            return Mouse.dpi if self.answers() else b"0:0"
        return b"100\n"

    def write(self, name, data):
        if name == "dpi" and self.answers():
            Mouse.dpi = b"%d:%d" % (int.from_bytes(data[:2], "big"), int.from_bytes(data[2:4], "big"))

    def close(self):
        pass


def main():
    plugged = {p: Interface(p) for p in RECEIVER}
    device = lambda path: SimpleNamespace(sys_name=path.rsplit("/", 1)[1], sys_path=path, action="add", device_path=path)
    with tempfile.TemporaryDirectory() as folder, mock.patch.object(daemon, "_interface", plugged.get), \
            mock.patch.object(daemon, "_listdir", lambda p=".", real=daemon._listdir: ["device_type"] if p in plugged else real(p)), \
            mock.patch.object(daemon, "PERSISTENCE", Path(folder) / "persistence.conf"), \
            mock.patch.object(daemon, "CONFIG", Path(folder) / "none"):
        Mouse.on_cable = "cable" in sys.argv
        if Mouse.on_cable:
            plugged.update({p: Interface(p) for p in CABLE})
        import pyudev

        with mock.patch.object(pyudev.Context, "list_devices", lambda *_a, **_k: [device(p) for p in plugged]):
            service = daemon.service()

        def show(step):
            print(step, *sorted(f"{d.device_id[10:14]}={d.serial}" for d in service._razer_devices), Mouse.dpi.decode())

        def cable(on):
            Mouse.on_cable = on
            if on:
                plugged.update({p: Interface(p) for p in CABLE})
                service._collecting_udev_devices, service._collecting_udev = [device(p) for p in CABLE], True
                with mock.patch("time.sleep"):
                    t = threading.Thread(target=service._collecting_udev_method, args=(None,))
                    t.start()
                    t.join(20)
            else:
                for p in CABLE:
                    del plugged[p]
                    service._remove_device(device(p))
            service.look_again()
            show("on" if on else "off")

        show("start")
        for on in ((False, True, False) if Mouse.on_cable else (True, False, True)):
            Mouse.dpi = b"3200:3200"  # with the mouse's own button
            cable(on)
        print("listening", not service._collecting_udev)
        if not Mouse.on_cable:
            Mouse.off = True
            service.look_again()
            Mouse.off = False
            service.look_again()
            show("switched off and on")
    sys.stdout.flush()
    import os
    os._exit(0)


main()
