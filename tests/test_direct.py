"""OpenRazer's driver as a library, without hardware. The parts that need it compiled (make -C native) say so."""
from __future__ import annotations

import configparser
import importlib.util
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

import razerhub
from razerhub import catalog, direct
from razerhub.direct import daemon, native

ROOT = Path(__file__).resolve().parent.parent


class ChoiceTest(unittest.TestCase):
    def test_a_loaded_kernel_module_is_respected(self):
        with mock.patch.dict("os.environ", {"RAZERHUB_DRIVER": ""}):
            with mock.patch.object(direct, "MODULES", ("no_such_module",)):
                self.assertTrue(direct.in_use())
            with mock.patch.object(direct.Path, "exists", return_value=True):
                self.assertFalse(direct.in_use())

    def test_versions_agree(self):
        project = re.search(r'^version = "(.+)"', (ROOT / "pyproject.toml").read_text(), re.M)[1]
        self.assertEqual(razerhub.__version__, project)

    def test_bundled_openrazer_says_where_it_comes_from(self):
        version = re.search(r"__version__ = '(.+)'", (direct.VENDOR / "openrazer_daemon/daemon.py").read_text())[1]
        self.assertIn(f"OpenRazer {version}", (direct.VENDOR / "README.md").read_text())
        self.assertTrue((direct.VENDOR / "LICENSE").is_file())


@unittest.skipIf(native.library() is None, "compile it first: make -C native")
class LibraryTest(unittest.TestCase):
    def test_every_listed_device_is_in_the_driver(self):
        missing = [f"{pid:04x}" for pid in catalog.openrazer_devices() if not native.supported(pid)]
        self.assertEqual(missing, [])


class FakeInterface:
    files = ["device_type", "dpi", "device_mode"]

    def __init__(self):
        self.written = []

    def mode(self, _name):
        return 0o660

    def read(self, _name):
        return b"1600:1600\n"

    def write(self, name, data):
        self.written.append((name, data))


class OverlayTest(unittest.TestCase):
    PATH = "/sys/devices/x/0003:1532:0084.0001"

    def setUp(self):
        self.interface = FakeInterface()
        patch = mock.patch.object(daemon, "_interface", lambda p: self.interface if p == self.PATH else None)
        patch.start()
        self.addCleanup(patch.stop)

    def test_files_of_the_driver_are_answered(self):
        with daemon.open_(self.PATH + "/dpi") as f:
            self.assertEqual(f.read(), "1600:1600\n")
        with daemon.open_(self.PATH + "/dpi", "wb") as f:
            f.write(b"\x01\x02")
            f.write(b"\x03")
        with daemon.open_(self.PATH + "/dpi", "w") as f:
            f.write("800")
        self.assertEqual(self.interface.written, [("dpi", b"\x01\x02\x03"), ("dpi", b"800")])
        self.assertTrue(daemon.exists(self.PATH + "/dpi"))
        self.assertFalse(daemon.exists(self.PATH + "/nothing"))

    def test_everything_else_is_left_alone(self):
        with daemon.open_(__file__) as f:
            self.assertIn("OverlayTest", f.read())
        self.assertEqual(daemon.listdir(str(ROOT)), daemon._listdir(str(ROOT)))

    def test_driver_mode_is_never_asked_for(self):
        interface = object.__new__(native.Interface)
        interface.driver = "razerkbd"
        state, written = {"device_mode": b"\x00\x00", "poll_rate": b"8000"}, []

        def store(name, data):
            written.append(name)
            state[name] = data
            if name == "device_mode":
                state["poll_rate"] = b"1000"  # as a Huntsman V2 does

        interface._index, interface._store, interface.read = {"device_mode": 4, "poll_rate": 5}, store, state.get
        with mock.patch.object(native.time, "sleep"):
            interface.write("device_mode", b"\x03\x00")
            self.assertEqual(written, [])
            state["device_mode"] = b"\x03\x00"
            interface.write("device_mode", b"\x03\x00")
        self.assertEqual((written, state), (["device_mode", "poll_rate"], {"device_mode": b"\x00\x00", "poll_rate": b"8000"}))


class FirstTimeTest(unittest.TestCase):
    def test_a_new_device_keeps_its_settings(self):
        wrote = []

        class Device:
            METHODS, _device_path, storage_name = ["get_dpi_xy"], OverlayTest.PATH, "S1"

            def __init__(self):
                self.persistence, self.poll_rate = configparser.ConfigParser(), 500
                self.zone = {"backlight": {"present": True, "brightness": 75.0}}

            def getDPI(self):
                return 3200, 3200

            def restore_dpi_poll_rate(self):
                wrote.append("dpi")

            def restore_brightness(self):
                wrote.append("brightness")

        daemon.keep_settings(Device)
        interface = FakeInterface()
        interface.files, interface.read = ["poll_rate", "matrix_brightness"], {"poll_rate": b"1000\n", "matrix_brightness": b"255\n"}.get
        with mock.patch.object(daemon, "_interface", return_value=interface):
            d = Device()
            d.restore_dpi_poll_rate()
            d.restore_brightness()
            self.assertEqual((d.dpi, d.poll_rate, d.zone["backlight"]["brightness"], wrote), ([3200, 3200], 1000, 100.0, []))
            d.restore_brightness()  # the screen is unlocked
            d.persistence.add_section("S1")
            d.restore_dpi_poll_rate()
        self.assertEqual(wrote, ["brightness", "dpi"])


@unittest.skipUnless(shutil.which("dbus-run-session") and all(map(importlib.util.find_spec, ("dbus", "gi", "pyudev"))),
                     "needs dbus-run-session and what OpenRazer's daemon uses")
class CableTest(unittest.TestCase):
    """A wireless mouse has one serial number, on its cable and through its receiver."""

    CABLE, RECEIVER = "00AA=ABC123 00AB=UNKNOWN_153200AB_0000", "00AB=ABC123"

    def steps(self, start):
        r = subprocess.run(["dbus-run-session", "--", sys.executable, str(ROOT / "tests/service_check.py"), start],
                           capture_output=True, text=True, timeout=60)
        self.assertNotIn("Traceback", r.stderr + r.stdout)
        return [line for line in r.stdout.splitlines() if line.split()[0] in ("start", "on", "off", "listening", "switched")]

    def test_from_the_cable_to_the_receiver_and_back(self):
        self.assertEqual(self.steps("cable"), [
            f"start {self.CABLE} 1600:1600", f"off {self.RECEIVER} 3200:3200", f"on {self.CABLE} 3200:3200",
            f"off {self.RECEIVER} 3200:3200", "listening True", f"switched off and on {self.RECEIVER} 3200:3200"])

    def test_from_the_receiver_to_the_cable_and_back(self):
        self.assertEqual(self.steps("wireless"), [
            f"start {self.RECEIVER} 1600:1600", f"on {self.CABLE} 3200:3200", f"off {self.RECEIVER} 3200:3200",
            f"on {self.CABLE} 3200:3200", "listening True"])


if __name__ == "__main__":
    unittest.main()
