"""The firmware assistant: what is new, what can go wrong, and one device part after the other.

The popup only asks. Everything that touches a device starts here, after the user has read the risks and said yes.
"""
from __future__ import annotations

from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QMessageBox, QProgressBar, QPushButton, QVBoxLayout, QWidget

from ..firmware import FirmwareError, bootloader, camera, index, package
from ..firmware.bootloader import Interrupted
from ..firmware.index import Entry, Part, numbers
from ..i18n import language, tr
from ..notify import ask
from ..notify import progress as popup
from .firmware_art import UpdateArt
from .secureboot import Task, clear
from .theme import ACCENT, BLACK, LINE, display_font
from .widgets import label

RISKS = (
    tr("If the update is interrupted, the device stops working until the update is finished. RazerHub keeps the "
       "file and offers to finish it, but nobody can promise that it always works."),
    tr("Do not unplug the device, close the session or turn off the computer until it says it is done."),
    tr("The device cannot be used meanwhile. Have another mouse or keyboard at hand."),
    tr("The device may forget settings stored in it, and RazerHub cannot put the old firmware back."),
    tr("RazerHub is not made by Razer. Razer does not support updating with it."),
)
CAMERA_RISKS = (
    tr("If the update is interrupted, the camera may stop working. It can be tried again as long as the camera still "
       "answers, but nobody can promise that it always works."),
    RISKS[1],
    tr("The camera cannot be used meanwhile, about five minutes. Close the programs that use it."),
    *RISKS[3:],
)
STEPS = {"enter": tr("Starting update mode..."), "erase": tr("Removing the old firmware..."),
         "write": tr("Writing the new firmware..."), "check": tr("Checking what was written..."),
         "restart": tr("Restarting the device..."),
         "send": tr("Sending the new firmware..."), "save": tr("The camera is saving it...")}
SHARE_OF_BAR = {"send": (0, 95), "save": (0, 95),  # of a camera: they say how far the whole update is
                "enter": (0, 5), "erase": (5, 5), "write": (10, 50), "check": (60, 35), "restart": (95, 5)}


def installed_text(installed: dict[int, str]) -> str:
    return ", ".join(sorted(set(installed.values()), key=numbers))


def named(part: Part) -> str:
    """The part inside a sentence."""
    return tr(part.name) if language() == "de" else tr(part.name).lower()  # German nouns keep their capital


class FirmwareWindow(QWidget):
    closed = Signal()
    working = 0  # updates under way now

    def __init__(self, entry: Entry, installed: dict[int, str], bus=None, exe: bytes | None = None):
        super().__init__()
        self.method = index.METHODS.get(entry.method, bootloader)
        self.entry, self.installed, self.bus = entry, dict(installed), bus or self.method.Bus()
        self.camera = self.method is camera
        self.exe = exe  # given in rehearsals; otherwise it comes from Razer
        self.images: dict[int, package.Image] = {}
        self.todo: list[Part] = []
        self.finished: list[Part] = []
        self.busy, self.shown = False, -1
        self.part: Part | None = None  # the one being updated
        self.again = bool(installed) and not self.bus.waiting() and all(
            numbers(v) >= numbers(entry.version) for v in installed.values())  # it has this version already
        self.tasks: list[Task] = []
        self.setWindowTitle(tr("Firmware update: {name}", name=entry.name))
        self.setStyleSheet(f"QProgressBar {{ background: {LINE}; border: none; border-radius: 5px; max-height: 10px; }}"
                           f"QProgressBar::chunk {{ background: {ACCENT}; border-radius: 5px; }}")
        self.resize(860, 520)
        columns = QHBoxLayout(self)
        columns.setContentsMargins(0, 0, 0, 0)
        columns.setSpacing(0)
        left = QWidget()
        left.setObjectName("stage")
        left.setStyleSheet(f"QWidget#stage {{ background: {BLACK}; }}")
        stage = QVBoxLayout(left)
        stage.setContentsMargins(24, 24, 24, 24)
        stage.addWidget(label(entry.name, "title", wrap=True))
        self.art = UpdateArt(entry.kind)
        stage.addWidget(self.art, 1)
        columns.addWidget(left, 8)
        self.panel = QVBoxLayout()
        self.panel.setContentsMargins(30, 28, 32, 26)
        self.panel.setSpacing(12)
        columns.addLayout(self.panel, 13)
        self.look = QTimer(self, interval=1000, timeout=self._look)
        self.show_offer()

    # --- pages

    def _page(self, title: str, *texts: str) -> None:
        self.look.stop()
        self.art.show_scene("")
        clear(self.panel)
        self.panel.addWidget(label(title, "section", wrap=True))
        for t in texts:
            self.panel.addWidget(label(t, "subtitle", wrap=True))

    def _buttons(self, *buttons: tuple[str, object]) -> list[QPushButton]:
        """The first one is what Enter does: the mouse may be the device being updated."""
        self.panel.addStretch(1)
        line, made = QHBoxLayout(), []
        for i, (text, slot) in enumerate(buttons):
            b = QPushButton(text)
            b.setAutoDefault(True)
            b.setObjectName("" if i else "primary")
            b.clicked.connect(lambda _=False, s=slot: s())
            line.addWidget(b)
            made.append(b)
        line.addStretch(1)
        self.panel.addLayout(line)
        if made:
            made[0].setFocus()
        return made

    def show_offer(self) -> None:
        e = self.entry
        waiting = [p for p in e.parts if p.product_id in self.bus.waiting()]
        if waiting:
            part = named(waiting[0])
            self._page(tr("An update was not finished"),
                       tr("The {part} is waiting for its firmware and does not work until it gets it.", part=part),
                       tr("Finishing the update should bring it back."))
        elif self.again:
            self._page(tr("Version {version} is installed", version=installed_text(self.installed)),
                       tr("It is the newest one. You can install it again, for example when the device does not work "
                          "as it should."))
        else:
            now, notes = installed_text(self.installed), tr(e.notes)
            self._page(tr("Version {version} is available", version=e.version), *([tr("This device has {now}.",
                                                                                      now=now)] if now else []),
                       *([tr("What Razer says is new: {notes}", notes=notes)] if e.notes else []))
        if not e.installable:
            self.panel.addWidget(label(
                tr("RazerHub cannot install this one yet, because nobody has tried it on this model. For now it "
                   "takes Razer's own updater, which needs Windows.") if e.method else
                tr("This device is updated in a way that RazerHub does not know yet. For now it takes Razer's own "
                   "updater, which needs Windows."), "warning", wrap=True))
            buttons = [(tr("Close"), self.close)]
            if e.page.startswith("https://mysupport.razer.com/"):
                buttons.append((tr("Open Razer's page"), lambda: QDesktopServices.openUrl(QUrl(e.page))))
            self._buttons(*buttons)
            return
        self.panel.addSpacing(4)
        self.panel.addWidget(label(tr("Before you start"), "section"))
        self.panel.addWidget(label("<ul style='margin-left:-22px'>" + "".join(
            f"<li style='margin-bottom:5px'>{r}</li>" for r in (CAMERA_RISKS if self.camera else RISKS)) + "</ul>", wrap=True))
        agree = QCheckBox(tr("I have read this and want to update the device"))
        self.panel.addWidget(agree)
        start = self._buttons((tr("Finish the update") if waiting else tr("Start"), self.start),
                              (tr("Not now"), self.close),
                              *([] if waiting or self.again else [(tr("Skip this version"), self.skip)]))[0]
        start.setEnabled(False)
        agree.toggled.connect(start.setEnabled)
        agree.setFocus()

    def skip(self) -> None:
        index.silence(self.entry)
        self.close()

    def start(self) -> None:
        if bootloader.on_battery():
            QMessageBox.information(self, "RazerHub", tr("This computer is running from its battery. Connect it to "
                                                         "power and start again."))
            return
        self._working(tr("Getting the firmware from Razer..."), tr("The file is checked before it is used."))

        def prepare(progress):
            exe = self.exe or package.fetch(self.entry, lambda f: progress("download", f, None))
            return package.images_for(self.entry, exe)
        self._run(prepare, self._prepared, lambda _s, f, _x: self._percent(round(f * 100)))

    def _prepared(self, images: dict) -> None:
        self.busy = False
        self.images = images
        waiting = self.bus.waiting()
        done = {p for p, v in self.installed.items() if numbers(v) >= numbers(self.entry.version) and not self.again}
        self.todo = [p for p in self.entry.parts if p.product_id in waiting or p.product_id not in done]
        self.todo.sort(key=lambda p: p.product_id not in waiting)  # what does not work now goes first
        self.next_part()

    def next_part(self) -> None:
        if not self.todo:
            return self.show_done()
        part = self.todo[0]
        self.ready = None
        several = len(self.entry.parts) > 1
        name, step, total = tr(part.name), len(self.finished) + 1, len(self.finished) + len(self.todo)
        self._page(tr("{name}: step {step} of {total}", name=name, step=step, total=total) if several else name,
                   tr(part.prepare) if part.prepare else tr("Connect the device to the computer."))
        self.art.show_scene(part.picture)
        self.seen = label("", "", wrap=True)
        self.panel.addWidget(self.seen)
        part = named(part)
        self.go, _ = self._buttons((tr("Update the {part}", part=part), self.update_part), (tr("Stop here"), self.close))
        self._look()
        self.look.start()

    def _look(self) -> None:
        """Offer the button while the part is there."""
        product = self.todo[0].product_id
        ready = product in self.bus.waiting() or self.bus.connected(product)
        if ready == self.ready:
            return
        self.ready = ready
        self.go.setEnabled(ready)
        self.art.set_connected(ready)
        self.seen.setStyleSheet(f"color: {ACCENT};" if ready else "")
        self.seen.setText(tr("Waiting for it to be connected...") if not ready
                          else tr("Connected. Make sure it is switched off, then go on (Enter).")
                          if self.todo[0].picture == "switch-and-cable" else tr("Connected. You can go on (Enter)."))
        if ready:
            self.go.setFocus()

    def update_part(self) -> None:
        part = self.todo[0]
        name = named(part)
        self._working(tr("Updating the {name}", name=name),
                      tr("It takes about five minutes. You cannot use the camera meanwhile, and at the end it "
                         "disconnects for a moment.") if self.camera else
                      tr("It takes about a minute. It is normal that it does not work meanwhile and that its lights go "
                         "out."))
        self.panel.insertWidget(self.panel.count() - 1, label(tr("Do not unplug it and do not turn off the computer."),
                                                              "warning", wrap=True))
        self.part = part
        FirmwareWindow.working += 1
        self._percent(0)
        self._run(lambda progress: self.method.install(self.images[part.product_id], part.dongle,
                                                      lambda step, f: progress(step, f, None), self.bus),
                  lambda version: self._updated(part, version), self._progress)

    def _progress(self, step: str, fraction: float, _x) -> None:
        self.step.setText(STEPS[step])
        start, width = SHARE_OF_BAR[step]
        self._percent(round(start + width * fraction))

    def _percent(self, n: int) -> None:
        if n == self.shown:
            return
        self.shown = n
        self.bar.setValue(n)
        self.figure.setText(f"{n}%")
        if self.part:
            self.art.set_progress(n / 100)
            self._popup(tr("Do not unplug it and do not turn off the computer."), "running")

    def _popup(self, text: str, state: str) -> None:
        """The same on screen, for whoever has this window behind others."""
        name = named(self.part)
        popup(self.entry.kind, tr("Updating the {name}", name=name) if state == "running" else
              tr("Firmware of the {name}", name=name),
              self.entry.name, text, self.shown, state)

    def _over(self, text: str, state: str) -> None:
        if self.part:
            FirmwareWindow.working -= 1
            self._popup(text, state)
            self.part = None

    def _updated(self, part: Part, version: str) -> None:
        self.busy = False
        if version and numbers(version) != numbers(self.entry.version):
            return self._failed(tr("The device restarted but says it has version {version}.", version=version))
        self.shown = 100
        following = named(self.todo[1]) if len(self.todo) > 1 else ""
        self._over(tr("Done, it has version {version} now. Next: the {following}.",
                      version=self.entry.version, following=following) if following
                   else tr("Done, it has version {version} now.", version=self.entry.version), "done")
        self.installed[part.product_id] = version or self.entry.version
        self.finished.append(self.todo.pop(0))
        self.next_part()

    def show_done(self) -> None:
        self._page(tr("The device is up to date"), tr("It has version {version} now.", version=self.entry.version),
                   tr("Switch the mouse on again with the switch underneath.") if self.entry.kind == "mouse"
                   and any(p.dongle for p in self.entry.parts) else tr("You can use it again."))
        self.art.set_progress(1.0)
        self._buttons((tr("Close"), self.close))

    # --- work

    def _working(self, title: str, text: str) -> None:
        self.busy, self.shown = True, -1
        self._page(title, text)
        self.panel.addSpacing(6)
        self.figure = label("0%")
        self.figure.setFont(display_font(40))
        self.figure.setStyleSheet("font-size: 40pt;")
        self.panel.addWidget(self.figure)
        self.step = label("")
        self.panel.addWidget(self.step)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setRange(0, 100)
        self.panel.addWidget(self.bar)
        self.panel.addStretch(1)

    def _run(self, fn, done, progress) -> None:
        def work(report):
            try:
                return True, fn(report)
            except Interrupted as e:
                return False, (str(e), True)
            except FirmwareError as e:
                return False, (str(e), False)

        task = Task(work, self, with_progress=True)
        task.progress.connect(progress)
        task.done.connect(lambda r: done(r[1]) if r[0] else self._failed(*r[1]))
        task.failed.connect(lambda message: self._failed(message, True))
        task.finished.connect(lambda: self.tasks.remove(task))
        self.tasks.append(task)
        task.start()

    def _failed(self, message: str, stopped: bool = False) -> None:
        self.busy = False
        self._over(tr("The update did not finish. RazerHub's window says how to go on.")
                   if stopped else tr("The update could not be done. Nothing was changed."), "failed")
        self._page(tr("The update did not finish") if stopped else tr("The update could not be done"), message)
        if stopped:
            self.panel.addWidget(label(
                tr("Unplug the camera, wait ten seconds, plug it in again and press “Try again”. If RazerHub cannot "
                   "finish the update, Razer's own updater on a Windows computer may.") if self.camera else
                tr("Unplug the device, wait ten seconds, plug it in again and press “Try again”. It is normal that "
                   "it does not work until the update is finished. If RazerHub cannot finish it, Razer's own "
                   "updater on a Windows computer may."), wrap=True))
        self._buttons((tr("Try again"), self.next_part if self.images else self.start), (tr("Close"), self.close))

    def closeEvent(self, e) -> None:
        if self.busy:
            e.ignore()  # stopping now is what must not happen
            return
        self.look.stop()
        super().closeEvent(e)
        self.closed.emit()


class Updates(QObject):
    """Looks for new firmware once a week and asks the user. Lives in the tray, or in the window without one."""

    checked = Signal(object, bool)  # offers, whether there was network

    def __init__(self, window):
        super().__init__(window)
        self.main = window
        self.windows: dict[str, FirmwareWindow] = {}
        self.offers: list[index.Offer] = []
        self.current: list[index.Offer] = []  # up to date
        self.running: Task | None = None
        self.unfinished: set[int] = set()  # already asked about
        self.timer = QTimer(self, interval=3_600_000, timeout=self.look)
        self.timer.start()
        QTimer.singleShot(90_000, self, self.look)  # not while the session is still starting
        QTimer.singleShot(8_000, self, self.look_for_unfinished)

    @property
    def busy(self) -> bool:
        return any(w.busy for w in self.windows.values())

    def look(self) -> None:
        if index.due():
            self.check()

    def check(self, asked: bool = False) -> bool:
        """In the background. `asked`: the user pressed the button, so the answer goes there and not to a popup."""
        if self.running or self.busy:
            return False
        devices = list(self.main.devices)

        def work():
            online = index.check()
            return *index.look(devices), online

        def done(result):
            self.offers, self.current, online = result
            self.checked.emit(self.offers, online)
            if not asked and online:
                self.announce()
            index.looked(online)

        self.running = task = Task(work, self)
        task.done.connect(done)
        task.failed.connect(lambda _m: (index.looked(False), self.checked.emit([], False)))
        task.finished.connect(self._ended)
        task.start()
        return True

    def _ended(self) -> None:
        self.running = None

    def announce(self) -> None:
        for offer in index.to_announce(self.offers):
            e = offer.entry
            installed = installed_text(offer.installed)
            if e.installable:
                text = (tr("Version {version} is out and this one has {installed}. Do you want to update it? You "
                           "will see the risks first.", version=e.version, installed=installed))
                buttons = [(tr("Update..."), f"firmware:{e.id}"), (tr("Not now"), "")]
            else:
                index.silence(e)  # good to know, but not every week
                text = tr("Version {version} is out and this one has {installed}. RazerHub cannot install this one "
                          "yet.", version=e.version, installed=installed)
                buttons = [(tr("Details"), f"firmware:{e.id}"), (tr("Close"), "")]
            self._ask(e, tr("New firmware from Razer"), text, buttons)

    def look_for_unfinished(self) -> None:
        if self.busy:
            return
        try:
            waiting = index.waiting()
        except (OSError, ValueError):
            return
        new, self.unfinished = {p.product_id for _, p in waiting} - self.unfinished, {p.product_id for _, p in waiting}
        for e, part in waiting:
            if part.product_id in new and e.id not in self.windows:
                part = named(part)
                self._ask(e, tr("Update not finished"),
                          tr("The {part} is waiting for its firmware and does not work until it gets it.", part=part),
                          [(tr("Finish it..."), f"firmware:{e.id}"), (tr("Not now"), "")])

    def _ask(self, e: Entry, about: str, text: str, buttons) -> None:
        if ask(e.kind, about, e.name, text, buttons):
            return
        tray = getattr(self.main, "tray", None)  # the popups are switched off: the desktop's own notification
        if tray:
            tray.showMessage("RazerHub", f"{e.name}: {about}. {text} " + tr("Open RazerHub's settings to see it."))

    def open(self, entry_id: str) -> None:
        entry = index.entries().get(entry_id)
        if entry is None:
            return
        w = self.windows.get(entry_id)
        if w is None:
            installed = next((o.installed for o in self.offers if o.entry.id == entry_id), None)
            if installed is None:
                installed = {p.product_id: v for p in entry.parts
                             if (v := index.installed_version(entry, p, self.main.devices))}
            w = self.windows[entry_id] = FirmwareWindow(entry, installed)
            w.closed.connect(lambda: self._closed(entry_id))
        w.showNormal()
        w.raise_()
        w.activateWindow()

    def show_busy(self) -> None:
        for w in self.windows.values():
            if w.busy:
                w.showNormal()
                w.raise_()
                w.activateWindow()

    def _closed(self, entry_id: str) -> None:
        w = self.windows.pop(entry_id, None)
        if w:
            if w.finished:
                self.offers = [o for o in self.offers if o.entry.id != entry_id]
                self.checked.emit(self.offers, True)
            w.deleteLater()
