"""Hardware reports: what they say, and that asking a device never changes it. Without hardware.

    python3 -m unittest discover -s tests
"""
from __future__ import annotations

import os
import unittest
from types import SimpleNamespace
from unittest import mock
from urllib.parse import parse_qs, urlparse

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["RAZERHUB_LANGUAGE"] = "en"  # the tests look for the English texts

from razerhub import hardware_report as report  # noqa: E402
from razerhub.devices.base import Device, Feature  # noqa: E402

REPOSITORY = "https://github.com/someone/something"


class Board:
    """Answers the 90-byte messages with one transaction id, and only knows some commands."""

    def __init__(self, transaction=0x3F, status=2):
        self.transaction, self.status, self.asked = transaction, status, []

    def send_feature_report(self, data):
        m = data[1:]
        self.asked.append((m[6], m[7]))
        reply = bytearray(m)
        reply[0] = self.status if (m[6], m[7]) in ((0, 0x81), (7, 0x80)) else 5
        reply[5], reply[8:10] = 2, b"\x01\x02"
        self.reply = bytes(reply) if m[1] == self.transaction or self.status == 4 else bytes(90)

    def get_feature_report(self, _number, _length):
        return b"\0" + self.reply


class AskTest(unittest.TestCase):
    def test_only_questions_can_be_sent(self):
        for group, command in ((0x0F, 0x02), (0x00, 0x04), (0x10, 0x01), (0x10, 0x83), (0x00, 0x82)):
            with self.assertRaises(ValueError):
                report.request(0x1F, group, command, 2)
        for group, command, size, arguments in (report.FIRMWARE, *report.QUESTIONS.values()):
            self.assertEqual(len(report.request(0x1F, group, command, size, arguments)), 90)
        self.assertFalse([c for c in report.HEADSET_QUESTIONS.values() if c & 0x80 or c == 0x00])  # 00: serial number

    def test_finds_the_transaction_id_and_what_is_supported(self):
        board = Board()
        with mock.patch.object(report, "exchange", lambda h, t, q, _s=0.02, real=report.exchange: real(h, t, q, 0.02)):
            said = report.ask_messages(board)
        self.assertIn("  [1f] 00/81 firmware: no answer", said)
        self.assertIn("  [3f] 00/81 firmware: 01 02", said)
        self.assertIn("  [3f] 07/80 battery: 01 02", said)
        self.assertIn("  [3f] 04/85 dpi: not supported", said)

    def test_a_receiver_without_its_device_is_not_asked_everything(self):
        board = Board(status=4)
        self.assertEqual(len(report.ask_messages(board)), 1)
        self.assertEqual(len(board.asked), len(report.TRANSACTIONS))

    def test_headset(self):
        def command(c, retries):
            if c == 0x27:
                raise OSError("cmd 0x27: not supported")
            return bytes([c, 1])
        said = report.ask_headset(SimpleNamespace(command=command))
        self.assertIn("  21 battery: 21 01", said)
        self.assertIn("  27 block calls: not supported", said)


class ReportTest(unittest.TestCase):
    def setUp(self):
        class Lamp(Device):
            backend = "test"

            def build_features(self):
                def broken():
                    raise OSError("SECRET-9 did not answer")
                return [Feature("color", "Color", "color", "Lighting", get=lambda: "private"),
                        Feature("dpi", "DPI", "range", "Performance", get=broken)]

        self.device = Lamp("Razer Thing", 0x1532, 0xF00, serial="SECRET-9")

    def test_says_what_works_but_no_values_or_serial_number(self):
        text = report.build(self.device, ["Answers"])
        self.assertIn("USB ID: 1532:0f00", text)
        self.assertIn("Settings: color", text)
        self.assertIn("Settings without an answer: dpi (OSError)", text)
        self.assertNotIn("SECRET-9", text)
        self.assertNotIn("private", text)

    def test_link_is_filled_in_and_short_enough(self):
        url, whole = report.link(self.device, "USB ID: 1532:0f00", REPOSITORY)
        self.assertTrue(whole)
        self.assertEqual(parse_qs(urlparse(url).query)["template"], ["hardware.yml"])
        url, whole = report.link(self.device, "USB ID: 1532:0f00\n" + "\n".join("ab" * 400 for _ in range(30)), REPOSITORY)
        details = parse_qs(urlparse(url).query)["details"][0]
        self.assertFalse(whole)
        self.assertLessEqual(len(url), report.LONGEST_LINK)
        self.assertTrue(details.startswith("USB ID: 1532:0f00") and details.endswith(report.CUT))

    def test_camera_units(self):
        interface = bytes([9, 4, 0, 0, 1, 0x0E, 1, 0, 0])
        unit = bytes([27, 0x24, 6, 6]) + bytes(range(16)) + bytes([3, 1, 2, 2, 0b101, 1, 0])
        streaming = bytes([9, 4, 1, 0, 0, 0x0E, 2, 0, 0]) + unit
        self.assertEqual(report.extension_units(interface + unit + streaming),
                         [(6, "03020100-0504-0706-0809-0a0b0c0d0e0f", [1, 3, 9])])
        self.assertEqual(report.extension_units(interface + unit[:10]), [])  # cut short

    def test_the_buttons(self):
        import time

        from PySide6.QtWidgets import QApplication

        from razerhub.gui import report_box

        app = QApplication.instance() or QApplication([])
        opened = []
        with mock.patch.object(report_box.QDesktopServices, "openUrl", lambda u: opened.append(u.toString())), \
                mock.patch.object(report, "can_ask", return_value=True), \
                mock.patch.object(report, "ask", return_value=["Answers: yes"]) as ask:
            box = report_box.ReportBox(self.device)
            for ticked in (False, True):
                box.ask.setChecked(ticked)
                box.send.click()
                limit = time.monotonic() + 10
                while box.task and time.monotonic() < limit:
                    app.processEvents()
                    time.sleep(0.002)
                self.assertEqual(ask.called, ticked)  # not without the user's yes
        self.assertEqual(["Answers" in u for u in opened], [False, True])
        box.deleteLater()


if __name__ == "__main__":
    unittest.main()
