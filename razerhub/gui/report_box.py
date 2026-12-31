"""The buttons that prepare a hardware report. RazerHub sends nothing: the form opens in the browser, filled in."""
from __future__ import annotations

from PySide6.QtCore import QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication, QCheckBox, QHBoxLayout, QPushButton, QVBoxLayout, QWidget

from .. import REPOSITORY, hardware_report
from ..devices.base import Device
from ..i18n import tr
from .secureboot import Task
from .widgets import label


class ReportBox(QWidget):
    _running: set[Task] = set()  # a thread must not be forgotten before it ends, even if the page is gone

    def __init__(self, device: Device, primary: bool = False):
        super().__init__()
        self.device, self.task = device, None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        self.ask = QCheckBox(tr("Also ask the device what it answers to"))
        self.about_ask = label(tr("This helps the most. RazerHub only sends it questions, nothing that changes it. If it is "
                                  "wireless, turn it on first."), "help", wrap=True)
        lay.addWidget(self.ask)
        lay.addWidget(self.about_ask)
        for w in (self.ask, self.about_ask):
            w.setVisible(hardware_report.can_ask(device))
        line = QHBoxLayout()
        self.send = QPushButton(tr("Report it on GitHub"))
        self.send.setObjectName("primary" if primary else "")
        self.send.setToolTip(tr("Opens the form in your browser, already filled in. You decide whether to send it."))
        self.send.clicked.connect(lambda: self._prepare(self._open))
        self.send.setVisible(bool(REPOSITORY))
        self.copy = QPushButton(tr("Copy the device's details"))
        self.copy.setToolTip(tr("Model, technical description, and the versions of RazerHub and Linux. No serial number."))
        self.copy.clicked.connect(lambda: self._prepare(self._copy))
        line.addWidget(self.send)
        line.addWidget(self.copy)
        line.addStretch(1)
        lay.addSpacing(4)
        lay.addLayout(line)
        self.said = label("", "help", wrap=True)
        self.said.hide()
        lay.addWidget(self.said)

    def _prepare(self, then) -> None:
        """In another thread: asking takes a few seconds."""
        if self.task:
            return
        device, asked = self.device, self.ask.isChecked()

        def work():
            return hardware_report.build(device, hardware_report.ask(device) if asked else [])

        self._say(tr("Preparing the report..."))
        self._enable(False)
        self.task = task = Task(work)
        self._running.add(task)
        task.finished.connect(lambda running=self._running: running.discard(task))
        task.done.connect(then)
        task.failed.connect(lambda message: self._say(tr("The report could not be prepared: {reason}", reason=message)))
        task.finished.connect(self._ended)
        task.start()

    def _ended(self) -> None:
        self.task = None
        self._enable(True)

    def _enable(self, on: bool) -> None:
        for w in (self.ask, self.send, self.copy):
            w.setEnabled(on)

    def _say(self, text: str) -> None:
        self.said.setText(text)
        self.said.setVisible(bool(text))

    def _open(self, details: str) -> None:
        url, whole = hardware_report.link(self.device, details, REPOSITORY)
        if not whole:
            QApplication.clipboard().setText(details)
        self._say("" if whole else tr("The details are too long for the link, so they have been copied. Paste them in "
                                      "the form in place of the ones that are there."))
        QDesktopServices.openUrl(QUrl(url))

    def _copy(self, details: str) -> None:
        QApplication.clipboard().setText(details)
        self._say("")
        self.copy.setText(tr("Copied"))
        QTimer.singleShot(1500, self.copy, lambda: self.copy.setText(tr("Copy the device's details")))
