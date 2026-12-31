"""Firmware updates, on a made-up device and a made-up updater. No real device is touched.

    python3 -m unittest discover -s tests
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import struct
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["RAZERHUB_LANGUAGE"] = "en"  # the tests look for the English texts

from razerhub.firmware import FirmwareError, bootloader, camera, index, package  # noqa: E402
from razerhub.firmware.bootloader import Interrupted  # noqa: E402
from razerhub.firmware.package import Image  # noqa: E402
from razerhub.firmware.simulator import (SimulatedBus, SimulatedCamera, SimulatedCameraBus,  # noqa: E402
                                         SimulatedDevice)


def program(start: int, size: int = 5000) -> bytes:
    """Looks like an ARM program: stack, start address, and then anything."""
    return struct.pack("<II", 0x20004000, start + 0x101) + bytes(i * 7 % 251 for i in range(size - 8))


def hex_lines(start: int, data: bytes) -> list[str]:
    def record(address, kind, body):
        r = bytes([len(body)]) + address.to_bytes(2, "big") + bytes([kind]) + body
        return ":" + (r + bytes([-sum(r) & 0xFF])).hex().upper()

    lines, upper = [], None
    for at in range(0, len(data), 16):
        address = start + at
        if address >> 16 != upper:
            upper = address >> 16
            lines.append(record(0, 4, upper.to_bytes(2, "big")))
        lines.append(record(address & 0xFFFF, 0, data[at:at + 16]))
    return [*lines, record(0, 1, b"")]


def resources(values: dict) -> bytes:
    """A .NET resource file, as package.parse_resources reads it."""
    def length(n):
        out = b""
        while n >= 0x80:
            out, n = out + bytes([n & 0x7F | 0x80]), n >> 7
        return out + bytes([n])

    names, data, positions = b"", b"", []
    for k, v in values.items():
        positions.append(len(names))
        name = k.encode("utf-16-le")
        names += length(len(name)) + name + struct.pack("<I", len(data))
        if isinstance(v, bool):
            data += b"\x02" + bytes([v])
        elif isinstance(v, bytes):
            data += b"\x20" + struct.pack("<I", len(v)) + v
        elif isinstance(v, int):
            data += b"\x08" + struct.pack("<i", v)
        else:
            data += b"\x01" + length(len(v.encode())) + v.encode()
    head = struct.pack("<III", 0xBEEFCACE, 1, 0) + struct.pack("<III", 2, len(values), 0)
    head += bytes(-len(head) % 8) + bytes(4 * len(values)) + struct.pack(f"<{len(values)}I", *positions)
    return head + struct.pack("<I", len(head) + 4 + len(names)) + names + data


def updater(change=None) -> bytes:
    values: dict = {"DeviceNum": 2, "DummyUpdater": False}
    for n, product, start in (("1", "00AB", 0x10000), ("2", "00AA", 0x27000)):
        values |= {f"PID{n}": product, f"VID{n}": "1532", f"BLVID{n}": "1532", f"BLPID{n}": "110E",
                   f"BLVER{n}": "2.0", f"BCDPID_BL{n}": product, f"FWType{n}": "2", f"DevFWUpdate{n}": "1",
                   f"DevFWVer{n}": "3.00.01"}
        lines = hex_lines(start, program(start))
        values[f"Dev{n}FWLineNum"] = len(lines)
        values |= {f"Dev{n}FWLine{i}": line for i, line in enumerate(lines)}
    return packed(values | (change or {}))


def packed(values: dict) -> bytes:
    z = io.BytesIO()
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("DeviceUpdater.resources", resources(values))
    name = b"Updater.exe"
    return b"MZ" + bytes(500) + package.MARK + struct.pack("<I", len(name)) + name \
        + struct.pack("<Q", len(z.getvalue())) + z.getvalue() + b"signature"


def camera_file(size: int) -> bytes:
    return package.CAMERA_FILE + bytes(12) + struct.pack("<I", size - 32) + bytes(i * 7 % 251 for i in range(size - 20))


def camera_updater(change=None) -> bytes:
    values: dict = {"VID": "1532", "PID": "0E0B", "SupportDevNum": "1", "Mode": "3", "ROMVID": "114D", "ROMPID": "8A03",
                    "UpdateIQFile": 1, "Dev1NewFWVer": "1.0.2.3"}
    for name, size in (("Device1FW", 12304), ("IQFW", 20512)):
        data, values[f"{name}FileSize"] = camera_file(size), size
        pieces = {f"{name}Sector{i}": data[i * 1024:(i + 1) * 1024] for i in range(-(-size // 1024))}
        values |= {k: pieces[k] for k in sorted(pieces)}  # as in Razer's file: 0, 1, 10, 11, 2...
    return packed(values | (change or {}))


EXE = updater()


def entry(**change) -> index.Entry:
    return index.Entry(**{
        "id": "mouse", "name": "Razer Test Mouse", "kind": "mouse", "version": "3.00.01", "method": bootloader.METHOD,
        "url": "https://dl.razerzone.com/x.exe", "size": len(EXE), "sha256": hashlib.sha256(EXE).hexdigest(),
        "tested": True, "parts": (index.Part(0xAB, "Wireless dongle", True), index.Part(0xAA, "Mouse")), **change})


class Quick(unittest.TestCase):
    """Without the real waits, and with settings and files of its own."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.settings: dict = {}
        for target, name, value in (
                (bootloader, "ENTER_SECONDS", 0.3), (bootloader, "RETURN_SECONDS", 0.3),
                (bootloader, "awake", contextlib.nullcontext), (package, "SHARE", Path(folder.name)),
                (index, "SHARE", Path(folder.name)),
                (index.profiles, "setting", lambda k, d=None: self.settings.get(k, d)),
                (index.profiles, "set_setting", self.settings.__setitem__)):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)


class PackageTest(Quick):
    def test_reads_both_parts(self):
        found = package.images_for(entry(), EXE)
        self.assertEqual({p: (i.start, i.end, i.version) for p, i in found.items()},
                         {0xAB: (0x10000, 0x10000 + 5000, "3.00.01"), 0xAA: (0x27000, 0x27000 + 5000, "3.00.01")})
        self.assertEqual(found[0xAA].data, program(0x27000))

    def test_refuses_what_is_not_for_this_device(self):
        for e in (entry(version="3.00.02"), entry(parts=(index.Part(0xAA, "Mouse"),))):
            with self.assertRaises(FirmwareError):
                package.images_for(e, EXE)

    def test_refuses_damage(self):
        good = hex_lines(0x27000, program(0x27000))
        wrong = good[5][:-1] + ("0" if good[5][-1] != "0" else "1")
        for change in ({"Dev2FWLine5": wrong}, {"Dev2FWLineNum": len(good) - 1}, {"BLVER2": "3.0"},
                       {"BCDPID_BL2": "00AB"}, {"FWType2": "1"}, {"Dev2FWLine5": good[4]},
                       {"Dev2FWLine1": hex_lines(0x27000, b"\0" * 16)[1]}):
            with self.subTest(change), self.assertRaises(FirmwareError):
                package.images(updater(change))
        for data in (b"", b"MZ", EXE[:-3000], package.MARK, EXE.replace(b"DeviceUpdater", b"SomethingElse")):
            with self.subTest(len(data)), self.assertRaises(FirmwareError):
                package.images(data)

    def test_only_razers_server_and_only_the_known_file(self):
        for url in ("http://dl.razerzone.com/x", "https://example.com/x", "https://dl.razerzone.com.example.com/x"):
            with self.assertRaises(FirmwareError):
                package.fetch(entry(url=url))
        opener = mock.Mock()
        opener.open.side_effect = lambda *_a, **_k: contextlib.closing(io.BytesIO(EXE))
        with mock.patch.object(package.urllib.request, "build_opener", return_value=opener):
            with self.assertRaises(FirmwareError):
                package.fetch(entry(sha256="0" * 64))
            self.assertFalse(package.stored(entry()).exists())
            self.assertEqual(package.fetch(entry()), EXE)
            self.assertEqual(package.fetch(entry()), EXE)  # the second time from the copy
        self.assertEqual(opener.open.call_count, 2)


class InstallTest(Quick):
    def setUp(self):
        super().setUp()
        self.image = Image(0xAA, "3.00.01", 0x27000, program(0x27000))
        self.device = SimulatedDevice(self.image, "2.50.03")
        self.bus = SimulatedBus(self.device)

    def install(self, **kw):
        return bootloader.install(self.image, bus=self.bus, **kw)

    def test_whole_update(self):
        steps = []
        self.device.busy = 2
        self.assertEqual(self.install(progress=lambda s, f: steps.append((s, f))), "3.00.01")
        self.assertEqual(bytes(self.device.flash), self.image.data)
        self.assertEqual(list(dict(steps)), ["enter", "erase", "write", "check", "restart"])
        self.assertEqual([dict(steps)[s] for s in ("write", "check")], [1.0, 1.0])

    def test_dongle(self):
        self.device.dongle = True
        self.assertEqual(self.install(dongle=True), "3.00.01")

    def test_does_not_start(self):
        self.device.ignore_enter = True
        with self.assertRaises(FirmwareError) as e:
            self.install()
        self.assertNotIsInstance(e.exception, Interrupted)
        self.assertNotIn("10/01", self.device.log)
        self.device.plugged = False
        with self.assertRaises(FirmwareError):
            self.install()

    def test_another_device_in_the_bootloader_is_left_alone(self):
        self.device.in_bootloader, self.device.product_id = True, 0xAB  # says it is another one
        with self.assertRaises(FirmwareError):
            self.install()
        self.assertNotIn("10/01", self.device.log)

    def test_unplugged_and_finished_later(self):
        self.device.unplug_after = 20
        with self.assertRaises(Interrupted):
            self.install()
        self.assertFalse(self.device.intact)
        self.device.plugged = True
        self.assertEqual(self.bus.waiting(), {0xAA})
        self.assertEqual(self.install(), "3.00.01")
        self.assertTrue(self.device.intact)

    def test_written_wrong_once_is_done_again(self):
        self.device.spoil = {640}
        self.assertEqual(self.install(), "3.00.01")
        self.assertEqual(self.device.log.count("10/01"), 2)

    def test_written_wrong_always_is_not_started(self):
        with mock.patch.object(self.device, "spoil", mock.MagicMock(__contains__=lambda _s, at: at == 640)):
            with self.assertRaises(Interrupted):
                self.install()
        self.assertNotIn("10/05", self.device.log)


def camera_entry(**change) -> index.Entry:
    return entry(id="camera", name="Razer Test Camera", kind="webcam", version="1.0.2.3", method=camera.METHOD,
                 parts=(index.Part(0x0E0B, "Webcam"),), **change)


class CameraTest(Quick):
    def setUp(self):
        super().setUp()
        for name, value in (("PACE", 0), ("SETTLE", 0), ("POLL", 0), ("RETURN_SECONDS", 0.3),
                            ("awake", contextlib.nullcontext), ("_wait", lambda condition, _s: condition())):
            p = mock.patch.object(camera, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.image = package.images_for(camera_entry(), camera_updater())[0x0E0B]
        self.camera = SimulatedCamera(self.image, "1.0.2.1")
        self.bus = SimulatedCameraBus(self.camera)

    def install(self, **kw):
        return camera.install(self.image, bus=self.bus, **kw)

    def test_puts_the_pieces_in_order(self):
        self.assertEqual(self.image.files, (camera_file(12304), camera_file(20512)))

    def test_refuses_damage(self):
        for change in ({"VID": "046D"}, {"Mode": "2"}, {"UpdateIQFile": 0}, {"IQFWSector3": b"short"},
                       {"Device1FWSector0": bytes(1024)}, {"IQFWFileSize": 20480}, {"Device1FWSector13": b"more"},
                       {"IQFWSector4": "text"}):
            with self.subTest(change), self.assertRaises(FirmwareError):
                package.images(camera_updater(change))

    def test_whole_update(self):
        steps = []
        self.assertEqual(self.install(progress=lambda s, f: steps.append((s, f))), "1.0.2.3")
        self.assertEqual(list(dict.fromkeys(s for s, _ in steps)), ["send", "save", "restart"])
        told = [f for s, f in steps if s != "restart"]
        self.assertEqual(told, sorted(told))
        self.assertEqual([(s, d.hex()) for s, d in self.camera.log][:-1], [  # as Razer's updater
            (1, "c003010000000000"),
            (4, "2c00000000000000"), (4, "0100030010300000"), (4, "0101030010300000"),
            (4, "2c00000000000000"), (4, "0100030020500000"), (4, "0101030020500000"),
            (1, "c00e070200000000")])

    def test_nothing_is_sent_when_it_cannot_start(self):
        self.camera.in_use = True
        with self.assertRaises(FirmwareError) as e:
            self.install()
        self.assertNotIsInstance(e.exception, Interrupted)
        self.camera.in_use, self.camera.plugged = False, False
        with self.assertRaises(FirmwareError) as e:
            self.install()
        self.assertNotIsInstance(e.exception, Interrupted)
        self.assertEqual(self.camera.log, [])

    def test_unplugged_and_done_again(self):
        self.camera.unplug_after = 500  # in the second file
        with self.assertRaises(Interrupted):
            self.install()
        self.camera.plugged = True
        self.assertEqual(self.install(), "1.0.2.3")

    def test_a_file_it_cannot_save_is_not_started(self):
        self.camera.refuse_to_save = True
        with self.assertRaises(Interrupted):
            self.install()
        self.assertNotIn("c00e0702", [d.hex()[:8] for _, d in self.camera.log])

    def test_another_program_has_the_picture(self):
        node = mock.Mock(path="/dev/null", index=0)
        device = mock.MagicMock()
        device.__enter__.return_value = device
        device.reserve.side_effect = OSError(16, "busy")
        with mock.patch.object(camera.v4l2, "enumerate_video", return_value=[node]), \
                mock.patch.object(camera.v4l2, "V4L2Device", return_value=device), \
                self.assertRaises(FirmwareError) as e:
            camera.install(self.image)
        self.assertIn("Another program", str(e.exception))
        device.xu_set.assert_not_called()


class ReserveTest(unittest.TestCase):
    def test_sets_the_size_first(self):
        """Without a size the kernel refuses, and writes a warning in its log."""
        from razerhub.backends import v4l2

        asked = []
        with mock.patch.object(v4l2.fcntl, "ioctl", lambda fd, request, data, change: asked.append(request)):
            with v4l2.V4L2Device("/dev/null") as device:
                device.reserve()
        self.assertEqual(asked, [v4l2.VIDIOC_G_FMT, v4l2.VIDIOC_S_FMT, v4l2.VIDIOC_REQBUFS])
        self.assertEqual(asked, [0xC0D05604, 0xC0D05605, 0xC0145608])  # as in linux/videodev2.h


class RecognizeTest(Quick):
    """Which product a bootloader belongs to: they all have the same USB ID and only say it when asked."""

    def test_asked_once_each_time_it_is_plugged_in(self):
        device = SimulatedDevice(Image(0xAB, "3.00.01", 0x10000, program(0x10000)), "2.50.03", dongle=True)
        device.in_bootloader = True
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(bootloader.HidBus, "_known", {}), \
                mock.patch.object(bootloader.HidBus, "_nodes", lambda _s, p: ["n"] * (p == bootloader.BOOTLOADER)), \
                mock.patch.object(bootloader, "_usb", lambda _n: Path(folder)), \
                mock.patch.object(bootloader, "_alone", lambda _n: contextlib.nullcontext(bootloader.Port(device))):
            number = Path(folder, "devnum")
            number.write_text("12\n")
            bus = bootloader.HidBus()
            self.assertEqual([bus.waiting(), bus.waiting()], [{0xAB}, {0xAB}])
            self.assertEqual(device.log, ["10/80"])
            number.write_text("13\n")
            device.plugged = False
            self.assertEqual(bus.waiting(), set())  # does not answer: not taken for anything
            device.plugged = True
            self.assertEqual(bus.waiting(), {0xAB})


class IndexTest(Quick):
    def test_bundled_list(self):
        found = index.parse(index.LIST.read_bytes())
        for e in found.values():
            self.assertTrue(e.page.startswith("https://mysupport.razer.com/"))
            if e.method:
                package._check_address(e.url)
                self.assertEqual((len(e.sha256), e.size > 0), (64, True))

    def test_versions(self):
        self.assertLess(index.numbers("2.50.03"), index.numbers("3.00.01"))
        self.assertLess(index.numbers("1.0.2.1"), index.numbers("1.0.2.3"))
        self.assertEqual(index.numbers("1.4.0"), index.numbers("v1.4.0.0"))

    def test_once_a_week(self):
        now = time.time()
        self.assertTrue(index.due(now))
        self.assertTrue(index.check(lambda: None))
        self.assertTrue(index.due(now))  # nobody has been told yet
        index.looked(True)
        self.assertFalse(index.due(now + 6 * index.DAY))
        self.assertTrue(index.due(now + 7 * index.DAY + 60))
        self.settings["firmware_check"] = False
        self.assertFalse(index.due(now + 30 * index.DAY))
        self.settings.update(firmware_check=True, firmware_looked_by="0.0.1")
        self.assertTrue(index.due(now))  # a new RazerHub looks at once

    def test_without_network_it_tries_the_next_day(self):
        def offline():
            raise OSError
        self.assertFalse(index.check(offline))
        index.looked(False)
        self.assertFalse(index.due(time.time() + 3600))
        self.assertTrue(index.due(time.time() + index.DAY + 60))

    def test_only_a_newer_and_valid_list_replaces_the_bundled_one(self):
        bundled = json.loads(index.LIST.read_bytes())
        later = {"serial": bundled["serial"] + 1, "devices": [{"id": "new", "name": "New", "kind": "mouse",
                 "version": "1.0", "something": "else", "parts": [{"product": "00aa", "name": "Mouse"}]}]}
        for data, expected in ((json.dumps(later), {"new"}), ("{", None),
                               (json.dumps(later | {"serial": bundled["serial"]}), None),
                               (json.dumps(later | {"devices": [{"id": "x"}]}), None)):
            (index.SHARE / "firmware.json").write_text(data)
            self.assertEqual(set(index.entries()), expected or {e["id"] for e in bundled["devices"]})

    def test_offers(self):
        have = {0xAB: "3.00.01", 0xAA: "2.50.03"}
        usb = [mock.Mock(product_id=p) for p in have]
        with mock.patch.object(index, "entries", lambda: {"mouse": entry()}), \
                mock.patch.object(index, "plugged_in", lambda: usb):
            found = index.look(read=lambda _e, p, _d: have[p.product_id])[0]
            self.assertEqual([o.installed for o in found], [have])
            self.assertEqual(index.to_announce(found), found)
            index.silence(entry())
            self.assertEqual(index.to_announce(found), [])
            have[0xAA] = "3.00.01"
            behind, current = index.look(read=lambda _e, p, _d: have[p.product_id])
            self.assertEqual((behind, [o.installed for o in current]), ([], [have]))

    def test_news_again_when_it_can_be_installed(self):
        index.silence(entry(tested=False))
        self.assertEqual(len(index.to_announce([index.Offer(entry(), {})])), 1)


class WindowTest(Quick):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        from razerhub.gui import theme
        cls.app = QApplication.instance() or QApplication([])
        theme.apply(cls.app)

    def setUp(self):
        super().setUp()
        images = package.images_for(entry(), EXE)
        self.dongle = SimulatedDevice(images[0xAB], "2.50.03", dongle=True)
        self.mouse = SimulatedDevice(images[0xAA], "2.50.03")
        from razerhub.gui import firmware

        self.popups = []  # (percent, state); not on the screen of whoever runs this
        for target, name, value in ((bootloader, "on_battery", lambda: False),
                                    (firmware, "popup", lambda *a: self.popups.append(a[-2:]))):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def window(self, **change):
        from razerhub.gui.firmware import FirmwareWindow

        w = FirmwareWindow(entry(**change), {0xAB: "2.50.03", 0xAA: "2.50.03"},
                           SimulatedBus(self.dongle, self.mouse), EXE)
        w.show()
        self.addCleanup(w.deleteLater)
        return w

    def button(self, w, text):
        from PySide6.QtWidgets import QPushButton

        return next((b for b in w.findChildren(QPushButton) if b.text() == text), None)

    def until(self, condition):
        limit = time.monotonic() + 20
        while not condition():
            self.assertLess(time.monotonic(), limit, "took too long")
            self.app.processEvents()
            time.sleep(0.002)

    def agree(self, w):
        from PySide6.QtWidgets import QCheckBox

        w.findChild(QCheckBox).setChecked(True)

    def test_nothing_starts_without_agreeing(self):
        w = self.window()
        self.assertFalse(self.button(w, "Start").isEnabled())
        self.agree(w)
        self.assertTrue(self.button(w, "Start").isEnabled())
        self.assertEqual(self.mouse.log + self.dongle.log, [])

    def test_dongle_and_then_mouse(self):
        w = self.window()
        self.agree(w)
        self.button(w, "Start").click()
        self.until(lambda: self.button(w, "Update the wireless dongle"))
        self.button(w, "Update the wireless dongle").click()
        self.assertTrue(w.busy)
        w.close()
        self.assertTrue(w.isVisible())  # not in the middle of it
        self.until(lambda: self.button(w, "Update the mouse"))
        self.assertEqual((self.dongle.version, self.mouse.version), ("3.00.01", "2.50.03"))
        self.button(w, "Update the mouse").click()
        self.until(lambda: self.button(w, "Close"))
        self.assertEqual(self.mouse.version, "3.00.01")
        self.assertFalse(w.busy)
        # the popup counts up to 100 once for each part and says when it is over
        ends = [i for i, (_, state) in enumerate(self.popups) if state == "done"]
        self.assertEqual(len(ends), 2)
        for part in (self.popups[:ends[0] + 1], self.popups[ends[0] + 1:]):
            percents = [n for n, _ in part]
            self.assertEqual((percents[0], percents[-1], percents), (0, 100, sorted(percents)))
        self.assertEqual(type(w).working, 0)

    def test_a_camera(self):
        from PySide6.QtWidgets import QLabel

        from razerhub.gui.firmware import FirmwareWindow

        exe = camera_updater()
        device = SimulatedCamera(package.images(exe)[0], "1.0.2.1")
        with mock.patch.object(camera, "PACE", 0), mock.patch.object(camera, "SETTLE", 0), \
                mock.patch.object(camera, "awake", contextlib.nullcontext), \
                mock.patch.object(camera, "_wait", lambda condition, _s: condition()):
            w = FirmwareWindow(camera_entry(), {0x0E0B: "1.0.2.1"}, SimulatedCameraBus(device), exe)
            self.addCleanup(w.deleteLater)
            w.show()
            self.assertTrue(any("five minutes" in x.text() for x in w.findChildren(QLabel)))
            self.agree(w)
            self.button(w, "Start").click()
            self.until(lambda: self.button(w, "Update the webcam"))
            self.button(w, "Update the webcam").click()
            self.until(lambda: self.button(w, "Close") and not w.busy)
        self.assertEqual(device.version, "1.0.2.3")
        percents = [n for n, _ in self.popups]
        self.assertEqual((percents[-1], percents), (100, sorted(percents)))

    def test_the_same_version_again(self):
        from razerhub.gui.firmware import FirmwareWindow

        self.dongle.version = self.mouse.version = "3.00.01"
        w = FirmwareWindow(entry(), {0xAB: "3.00.01", 0xAA: "3.00.01"}, SimulatedBus(self.dongle, self.mouse), EXE)
        self.addCleanup(w.deleteLater)
        w.show()
        self.assertIsNone(self.button(w, "Skip this version"))
        self.agree(w)
        self.button(w, "Start").click()
        for part in ("Update the wireless dongle", "Update the mouse"):
            self.until(lambda: self.button(w, part))
            self.button(w, part).click()
        self.until(lambda: self.button(w, "Close") and not w.busy)
        for device in (self.dongle, self.mouse):  # really erased, written and started
            self.assertEqual((device.log.count("10/01"), device.log.count("10/05"), device.intact), (1, 1, True))

    def test_interrupted_then_finished(self):
        self.dongle.version = "3.00.01"
        self.mouse.unplug_after = 5
        w = self.window()
        w.installed[0xAB] = "3.00.01"
        self.agree(w)
        self.button(w, "Start").click()
        self.until(lambda: self.button(w, "Update the mouse"))
        self.button(w, "Update the mouse").click()
        self.until(lambda: self.button(w, "Try again"))
        self.assertEqual((self.popups[-1][1], type(w).working), ("failed", 0))
        self.button(w, "Try again").click()
        self.assertFalse(self.button(w, "Update the mouse").isEnabled())  # still unplugged
        self.mouse.plugged = True
        self.until(lambda: self.button(w, "Update the mouse").isEnabled())
        self.button(w, "Update the mouse").click()
        self.until(lambda: self.button(w, "Close") and not w.busy)
        self.assertEqual((self.mouse.version, self.mouse.intact), ("3.00.01", True))

    def test_untested_models_only_get_information(self):
        w = self.window(tested=False)
        self.assertIsNone(self.button(w, "Start"))
        self.assertIsNotNone(self.button(w, "Close"))

    def test_every_picture_in_the_list_can_be_drawn(self):
        from razerhub.gui.firmware_art import SCENES, UpdateArt

        art = UpdateArt("mouse")
        for scene in {p.picture for e in index.parse(index.LIST.read_bytes()).values() for p in e.parts} | {"newer"}:
            art.show_scene(scene)
            self.assertEqual(art.scene, scene if scene in SCENES else "")
            self.assertFalse(art.grab().isNull())
        self.assertLessEqual({"dongle", "switch-and-cable"}, set(SCENES))

    def test_progress_popup_stays_until_it_is_over(self):
        from razerhub.gui.osd import DEMO_PROGRESS, Progress

        q = Progress()
        q.tell({**DEMO_PROGRESS, "percent": 250})
        self.assertEqual((q.msg["percent"], q.isVisible(), q.timer.interval()), (100, True, 60_000))
        q.tell({**DEMO_PROGRESS, "state": "done"})
        self.assertEqual(q.timer.interval(), 6000)
        self.assertFalse(q.grab().isNull())
        q.hide()

    def test_popup_answers(self):
        from PySide6.QtCore import QEvent

        from razerhub.gui.osd import DEMO_QUESTION, Question

        q, answers = Question(), []
        # In RazerHub it lives as long as the program. Here its buttons must be gone before it is.
        self.addCleanup(lambda: (self.app.sendPostedEvents(None, QEvent.DeferredDelete), q.deleteLater()))
        q.answered.connect(answers.append)
        q.ask(DEMO_QUESTION)
        q.ask(DEMO_QUESTION)  # the same one twice is one
        self.button(q, "Update...").click()
        self.assertEqual((answers, q.isVisible()), (["demo"], False))
        q.ask(DEMO_QUESTION)
        self.app.processEvents()
        [b for b in q.findChildren(type(self.button(q, "Not now"))) if b.text() == "Not now" and b.isVisible()][0].click()
        self.assertEqual((answers, q.isVisible()), (["demo"], False))


if __name__ == "__main__":
    unittest.main()
