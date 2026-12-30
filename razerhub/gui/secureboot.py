"""Secure Boot & anti-cheat assistant window.

Walks the user through razerhub.secureboot.flow one step at a time. Two of the
steps are confirmed on the firmware's blue "MOK management" screen during a
restart, where nothing of RazerHub is visible, so before each of those the window
shows what that screen will look like and what to choose. After the restart the
tray reopens this window and it carries on from what it finds.
"""
from __future__ import annotations

import json
import shutil
import sys
import weakref
from pathlib import Path

from PySide6.QtCore import QProcess, QRectF, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QMessageBox, QPlainTextEdit,
    QProgressBar, QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from ..i18n import language, tr
from ..secureboot import MOK_PASSWORD, flow, registry, system
from ..secureboot.system import KMODS

ACCENT = "#44d62c"
WARN = "#e8b339"
HELPER = Path(__file__).resolve().parent.parent / "secureboot" / "helper.py"
STEP_TITLES = (tr("Trust the signing key"), tr("Install signed drivers"), tr("Remove rejected keys"), tr("Ready"))

EXTRA_STYLE = f"""
QFrame#card {{ background: #1c1f1c; border-radius: 4px; }}
QLabel#pill {{ border: 1px solid #333; border-radius: 14px; padding: 6px 14px; color: #777; }}
QLabel#pill[state="done"] {{ border-color: #2c5a25; color: {ACCENT}; }}
QLabel#pill[state="current"] {{ border-color: {ACCENT}; color: #fff; background: #1d2a1b; }}
QLabel#stepTitle {{ font-size: 14pt; font-weight: 600; }}
QLabel#password {{ font-family: monospace; font-size: 26pt; font-weight: 700; color: {ACCENT}; letter-spacing: 4px; }}
QLabel#warn {{ color: {WARN}; }}
QLabel#muted {{ color: #888; }}
QLabel#caption {{ color: #bbb; }}
QWidget#guide {{ background: transparent; }}
QPushButton#primary {{ background: {ACCENT}; color: #0b0b0b; border: none; font-weight: 600; padding: 9px 22px; }}
QPushButton#primary:hover {{ background: #5be445; }}
QPushButton#primary:disabled {{ background: #2a3a27; color: #666; }}
QPushButton#flat {{ background: transparent; border: none; color: #888; padding: 6px 8px; }}
QPushButton#flat:hover {{ color: #ddd; }}
QPlainTextEdit {{ background: #0b0b0b; border: 1px solid #262626; border-radius: 6px; font-family: monospace; font-size: 8.5pt; color: #9a9a9a; }}
QProgressBar {{ background: #222; border: none; border-radius: 3px; height: 6px; }}
QProgressBar::chunk {{ background: {ACCENT}; border-radius: 3px; }}
"""


class Task(QThread):
    """Run a blocking function off the UI thread."""
    done = Signal(object)
    failed = Signal(str)
    progress = Signal(str, object, object)   # byte counts do not fit a C int

    live: "weakref.WeakSet[Task]" = weakref.WeakSet()

    def __init__(self, fn, parent=None, with_progress: bool = False):
        super().__init__(parent)
        self.fn, self.with_progress = fn, with_progress
        Task.live.add(self)

    def run(self):
        try:
            self.done.emit(self.fn(self.progress.emit) if self.with_progress else self.fn())
        except Exception as e:
            self.failed.emit(str(e) or type(e).__name__)


# --- the blue screen, drawn ---------------------------------------------------------------

class MokScreen(QWidget):
    """A sketch of one page of the firmware's MOK manager, with the entry to pick highlighted."""

    def __init__(self, title: str, lines: list[tuple[str, bool]]):
        super().__init__()
        self.title, self.lines = title, lines
        self.setFixedSize(264, 148)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(QPen(QColor("#2b2bd0"), 1))
        p.setBrush(QColor("#0000a8"))
        p.drawRoundedRect(r, 6, 6)
        font = QFont("monospace")
        font.setStyleHint(QFont.Monospace)
        font.setPixelSize(12)
        p.setFont(font)
        box = r.adjusted(14, 12, -14, -12)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor("#aaaaaa"), 1))
        p.drawRect(box)
        p.setPen(QColor("#ffffff"))
        y = box.top() + 8
        if self.title:
            p.drawText(QRectF(box.left(), y, box.width(), 16), Qt.AlignCenter, self.title)
            y += 24
        for text, selected in self.lines:
            row = QRectF(box.left() + 12, y, box.width() - 24, 17)
            if selected:
                p.fillRect(row, QColor("#000000"))
            p.setPen(QColor("#ffffff"))
            p.drawText(row.adjusted(6, 0, -6, 0), Qt.AlignVCenter | Qt.AlignLeft, text)
            y += 18
        p.end()


def mok_guide(mode: str) -> QWidget:
    """The six things to do on the blue screen. mode: "enroll" or "delete"."""
    verb = "Enroll" if mode == "enroll" else "Delete"
    menu = [("Continue boot", False), (f"{verb} MOK", True), ("Enroll key from disk", False),
            ("Enroll hash from disk", False)]
    # What is on the blue screen is always English; only the explanations are translated.
    screens = [
        ("Shim UEFI key management", [("Press any key to perform", False), ("MOK management", False), ("", False),
                                      ("Booting in 10 seconds", False)], tr("Press any key. You have 10 seconds.")),
        ("Perform MOK management", menu, tr("Choose “{verb} MOK”.", verb=verb)),
        (f"[{verb} MOK]", [("View key 0", False), ("Continue", True)], tr("Choose “Continue”.")),
        (f"{verb} the key(s)?", [("No", False), ("Yes", True)], tr("Choose “Yes”.")),
        ("", [("Password:", False)], tr("Type {password} (nothing shows) and press Enter.",
                                        password=MOK_PASSWORD)),
        ("Perform MOK management", [("Reboot", True)], tr("Choose “Reboot”.")),
    ]
    w = QWidget()
    w.setObjectName("guide")
    grid = QGridLayout(w)
    grid.setContentsMargins(0, 4, 0, 0)
    grid.setHorizontalSpacing(18)
    grid.setVerticalSpacing(14)
    for i, (title, lines, caption) in enumerate(screens):
        cell = QVBoxLayout()
        cell.setSpacing(6)
        cell.addWidget(MokScreen(title, lines))
        label = QLabel(f"<b style='color:{ACCENT}'>{i + 1}</b>&nbsp;&nbsp;{caption}")
        label.setObjectName("caption")
        label.setWordWrap(True)
        label.setFixedWidth(264)
        cell.addWidget(label)
        grid.addLayout(cell, i // 3, i % 3)
    grid.setColumnStretch(3, 1)
    return w


# --- small builders -----------------------------------------------------------------------

def text(html: str, name: str = "") -> QLabel:
    label = QLabel(html)
    label.setWordWrap(True)
    label.setTextFormat(Qt.RichText)
    label.setTextInteractionFlags(Qt.TextSelectableByMouse)
    if name:
        label.setObjectName(name)
    return label


def bullets(items: list[str]) -> QLabel:
    return text("<ul style='margin-left:-18px'>" + "".join(f"<li style='margin-bottom:5px'>{i}</li>" for i in items) + "</ul>")


def button(label: str, slot, name: str = "") -> QPushButton:
    b = QPushButton(label)
    if name:
        b.setObjectName(name)
    b.setCursor(Qt.PointingHandCursor)
    b.clicked.connect(slot)
    return b


def card() -> tuple[QFrame, QVBoxLayout]:
    frame = QFrame()
    frame.setObjectName("card")
    lay = QVBoxLayout(frame)
    lay.setContentsMargins(22, 18, 22, 20)
    lay.setSpacing(12)
    return frame, lay


def clear(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.setParent(None)   # gone from the window now, not at the next event loop turn
            widget.deleteLater()
        elif item.layout():
            clear(item.layout())


def size(n: int) -> str:
    return f"{n / 2**30:.1f} GB" if n >= 2**30 else f"{n / 2**20:.0f} MB"


def restart_computer(parent: QWidget, firmware: bool = False) -> None:
    """Restart through the desktop's own dialog, so open documents get their chance to save."""
    if firmware:
        QProcess.startDetached("systemctl", ["reboot", "--firmware-setup"])
        return
    try:
        from PySide6.QtDBus import QDBusConnection, QDBusInterface

        kde = QDBusInterface("org.kde.LogoutPrompt", "/LogoutPrompt", "org.kde.LogoutPrompt", QDBusConnection.sessionBus())
        if kde.isValid():
            kde.call("promptReboot")
            return
    except Exception:
        pass
    if shutil.which("gnome-session-quit") and QProcess.startDetached("gnome-session-quit", ["--reboot"]):
        return
    if QMessageBox.question(parent, "RazerHub", tr("Restart the computer now?\nSave your work in other applications "
                                                   "first.")) \
            == QMessageBox.Yes:
        QProcess.startDetached("systemctl", ["reboot"])


# --- the window ---------------------------------------------------------------------------

class SecureBootWindow(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(tr("RazerHub — Secure Boot & anti-cheat"))
        self.setStyleSheet(EXTRA_STYLE)
        self.resize(960, 820)
        self.probe: system.Probe | None = None
        self.step: flow.Step | None = None
        self.state = flow.UserState.load()
        self.plan: flow.Plan | None = None
        self.tasks: list[Task] = []
        self.helper: QProcess | None = None
        self.busy = False
        self.generation = 0     # bumped on every redraw, so late background results can tell they are stale
        self.key_boxes: list[tuple[QCheckBox, system.MokKey]] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(28, 22, 28, 16)
        root.setSpacing(14)
        title = QLabel(tr("Secure Boot & anti-cheat"))
        title.setObjectName("title")
        root.addWidget(title)
        root.addWidget(text(
            tr("Games protected by Easy Anti-Cheat (Fortnite) only start with Secure Boot on and every kernel "
               "driver signed by a key they know. This assistant replaces the drivers built on this computer with "
               "the same ones signed by Universal Blue."), "subtitle"))
        pills = QHBoxLayout()
        pills.setSpacing(8)
        self.pills = []
        for i, name in enumerate(STEP_TITLES):
            pill = QLabel(f"{i + 1}  {name}")
            pill.setObjectName("pill")
            self.pills.append(pill)
            pills.addWidget(pill)
        pills.addStretch(1)
        root.addLayout(pills)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        self.body = QVBoxLayout(body)
        self.body.setContentsMargins(0, 4, 8, 4)
        self.body.setSpacing(14)
        self.stage_frame, self.stage = card()
        self.body.addWidget(self.stage_frame)
        self.work_frame, work = card()
        self.work_label = text("")
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setFixedHeight(130)
        for w in (self.work_label, self.bar, self.log):
            work.addWidget(w)
        self.work_frame.hide()
        self.body.addWidget(self.work_frame)
        self.checks_frame, self.checks = card()
        self.body.addWidget(self.checks_frame)
        self.body.addStretch(1)
        scroll.setWidget(body)
        root.addWidget(scroll, 1)

        footer = QHBoxLayout()
        self.undo_button = button(tr("Undo everything…"), self.confirm_undo, "flat")
        footer.addWidget(self.undo_button)
        footer.addStretch(1)
        footer.addWidget(button(tr("Check again"), self.refresh))
        footer.addWidget(button(tr("Close"), self.close))
        root.addLayout(footer)
        self.refresh()

    # --- plumbing ---------------------------------------------------------------------

    def run_task(self, fn, on_done, on_failed=None, with_progress: bool = False) -> Task:
        task = Task(fn, self, with_progress)
        task.done.connect(on_done)
        task.failed.connect(on_failed or self.show_error)
        task.finished.connect(lambda: self.tasks.remove(task) if task in self.tasks else None)
        self.tasks.append(task)
        task.start()
        return task

    def working(self, message: str, indeterminate: bool = True) -> None:
        self.busy = True
        self.work_frame.show()
        self.work_label.setText(message)
        self.bar.setRange(0, 0 if indeterminate else 1000)
        self.log.setVisible(False)
        self.set_buttons(False)

    def idle(self) -> None:
        self.busy = False
        self.work_frame.hide()
        self.set_buttons(True)

    def set_buttons(self, enabled: bool) -> None:
        for b in self.stage_frame.findChildren(QPushButton):
            b.setEnabled(enabled)
        self.undo_button.setEnabled(enabled)

    def show_error(self, message: str) -> None:
        self.idle()
        QMessageBox.warning(self, "RazerHub", message)

    def run_helper(self, args: list[str], message: str, on_result) -> None:
        """Start the root helper through pkexec and follow its progress."""
        if not shutil.which("pkexec"):
            self.show_error(tr("pkexec (polkit) is needed to make system changes and was not found."))
            return
        self.working(message)
        self.log.clear()
        self.log.setVisible(True)
        python = "/usr/bin/python3" if Path("/usr/bin/python3").exists() else sys.executable
        proc = QProcess(self)
        self.helper = proc
        result: dict = {}
        buffer = bytearray()

        def read():
            buffer.extend(bytes(proc.readAllStandardOutput()))
            while b"\n" in buffer:
                line, _, rest = bytes(buffer).partition(b"\n")
                buffer[:] = rest
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if msg.get("t") == "step":
                    self.work_label.setText(msg["msg"] + "…")
                    self.log.appendPlainText("== " + msg["msg"])
                elif msg.get("t") == "log":
                    self.log.appendPlainText(msg["msg"])
                elif msg.get("t") == "result":
                    result.update(msg)

        def finished(code, _status):
            read()
            self.helper = None
            self.idle()
            if code in (126, 127) and not result:
                QMessageBox.information(self, "RazerHub", tr("Nothing was changed: the administrator password was "
                                                             "not given."))
                return
            if not result.get("ok"):
                self.show_error(result.get("msg") or tr("The helper stopped unexpectedly (exit code {code}).\n\n",
                                                        code=code)
                                + self.log.toPlainText()[-600:])
                return
            on_result(result)

        proc.readyReadStandardOutput.connect(read)
        proc.finished.connect(finished)
        proc.start("pkexec", [python, "-I", str(HELPER), "--language", language(), *args])

    # --- state ------------------------------------------------------------------------

    def refresh(self) -> None:
        if self.busy:
            return
        self.plan = None
        self.working(tr("Inspecting this computer…"))

        def inspect():
            p = system.probe()
            return p, flow.current(p, flow.UserState.load())

        self.run_task(inspect, self.inspected)

    def inspected(self, result) -> None:
        self.probe, self.step = result
        self.state = flow.UserState.load()
        p, u = self.probe, self.state
        # A restart that did what it was meant to do needs no more remembering.
        if (u.awaiting == "enroll" and p.ublue_key == "enrolled") or \
                (u.awaiting == "delete" and not [k for k in p.foreign_keys if k.sha1 not in u.keep_keys]):
            u.awaiting = ""
            u.save()
        self.idle()
        self.render()

    def render(self) -> None:
        p, s = self.probe, self.step
        at = flow.position(s)
        for i, pill in enumerate(self.pills):
            pill.setProperty("state", "done" if (i < at or s.id == "done") else "current" if i == at else "")
            pill.setText(("✓  " if (i < at or s.id == "done") else f"{i + 1}  ") + STEP_TITLES[i])
            pill.style().unpolish(pill)
            pill.style().polish(pill)
        clear(self.stage)
        self.key_boxes = []
        self.generation += 1
        getattr(self, "render_" + s.id)()
        self.render_checks()
        self.undo_button.setVisible(bool(p.root_state) or p.ublue_key != "absent" and s.id != "unsupported")

    def heading(self, title: str) -> None:
        label = QLabel(title)
        label.setObjectName("stepTitle")
        self.stage.addWidget(label)

    def actions(self, *buttons: QPushButton) -> None:
        row = QHBoxLayout()
        row.setSpacing(10)
        for b in buttons:
            row.addWidget(b)
        row.addStretch(1)
        self.stage.addLayout(row)

    def blue_screen(self, mode: str, missed: bool, retry) -> None:
        """What to do during the coming restart, shared by the enroll and delete steps."""
        if missed:
            self.stage.addWidget(text(
                tr("The last restart did not complete this step. The blue screen only waits 10 seconds for a key "
                   "press, then starts Fedora as if nothing had been asked. Nothing is broken; it just has to be "
                   "asked again."), "warn"))
            self.actions(button(tr("Try again"), retry, "primary"))
            return
        self.stage.addWidget(text(
            tr("When the computer restarts, a <b>blue screen</b> appears <b>before Fedora</b>. RazerHub is not on "
               "screen then, so this is what you will see and what to pick. Use the arrow keys and Enter.")))
        row = QHBoxLayout()
        row.setSpacing(16)
        for label, name in ((tr("One-time password"), "muted"), (MOK_PASSWORD, "password"),
                            (tr("use the number keys above the letters, without Shift"), "muted")):
            part = QLabel(label)
            part.setObjectName(name)
            row.addWidget(part)
        row.addStretch(1)
        self.stage.addLayout(row)
        self.stage.addWidget(mok_guide(mode))
        self.stage.addWidget(text(
            tr("Tip: take a photo of this window with your phone before restarting. If you miss the blue screen or "
               "pick the wrong entry, Fedora starts normally and RazerHub offers to try again."), "muted"))
        self.actions(button(tr("Restart now"), lambda: restart_computer(self), "primary"),
                     button(tr("I'll restart later"), self.close))

    # --- steps ------------------------------------------------------------------------

    def render_unsupported(self) -> None:
        self.heading(tr("Not available on this system"))
        self.stage.addWidget(text(self.probe.unsupported_reason))

    def render_enroll(self) -> None:
        s = self.step
        self.heading(tr("Step 1 — Trust Universal Blue's signing key"))
        if s.state in ("requested", "missed"):
            self.blue_screen("enroll", s.state == "missed", self.start_enroll)
            return
        p = self.probe
        handled = flow.handled_sets(p)
        drivers = ", ".join(KMODS[sid]["title"] for sid in handled) or "OpenRazer"
        self.stage.addWidget(text(
            tr("Drivers built on this computer ({drivers}) have to be signed, for Secure Boot, with a key made "
               "here. The anti-cheat refuses to start while such a home-made key is trusted by the firmware, "
               "because the same key could sign a cheat.", drivers=drivers)))
        self.stage.addWidget(text(tr("<b>What the assistant does</b>")))
        items = [
            tr("Adds <b>Universal Blue's key</b> to the keys your firmware trusts. Universal Blue builds the same "
               "drivers for Fedora's kernels, and its key is on the anti-cheat's list."),
            tr("Replaces those drivers with Universal Blue's signed build of the same version."),
            tr("Removes the home-made keys, with your confirmation for each."),
        ]
        self.stage.addWidget(bullets(items))
        self.stage.addWidget(text(tr("<b>What you should know first</b>")))
        notes = [
            tr("It takes <b>three restarts</b>. At two of them you confirm the change yourself on a blue firmware "
               "screen; RazerHub shows you exactly what to pick."),
            tr("You are trusting a third party (Universal Blue, the project behind Bazzite) to sign kernel drivers "
               "for this computer."),
        ]
        if "nvidia" in handled:
            notes.append(tr("Kernel and NVIDIA driver updates stop arriving through the normal software updates. "
                            "RazerHub offers them once signed drivers for the new kernel exist, usually a day or "
                            "two later."))
        notes.append(tr("Everything can be undone from this window."))
        self.stage.addWidget(bullets(notes))
        for sid, mset in p.sets.items():
            if mset.wanted and mset.blocker:
                self.stage.addWidget(text(tr("{title}: {blocker}. RazerHub cannot replace it, and the anti-cheat will "
                                             "keep rejecting it.", title=mset.title, blocker=mset.blocker), "warn"))
        self.actions(button(tr("Start"), self.start_enroll, "primary"))

    def start_enroll(self) -> None:
        def done(_result):
            self.state.expect("enroll", self.probe.boot_id)
            self.refresh()

        self.run_helper(["enroll"], tr("Asking the firmware to trust Universal Blue's key…"), done)

    def render_install(self) -> None:
        if not self.step.needs.sets:   # only settings left to apply: nothing to download
            self.plan = flow.Plan(kernel=self.probe.kernel, sets=[])
            return self.render_plan(self.plan, update=False)
        self.heading(tr("Step 2 — Install the signed drivers"))
        self.stage.addWidget(text(tr("Looking up the signed drivers for your kernel…"), "muted"))
        self.working(tr("Contacting ghcr.io…"))
        self.run_task(lambda: flow.plan(self.probe), self.planned)

    def planned(self, plan: flow.Plan) -> None:
        self.plan = plan
        self.idle()
        self.render_plan(plan, update=False)

    def render_plan(self, plan: flow.Plan, update: bool) -> None:
        p, n = self.probe, self.step.needs
        clear(self.stage)
        self.heading(tr("A newer kernel with signed drivers is available") if update
                     else tr("Step 2 — Install the signed drivers"))
        if plan.problem:
            self.stage.addWidget(text(plan.problem, "warn"))
            return
        items = []
        if plan.kernel != p.kernel:
            items.append(tr("Fedora kernel <b>{kernel}</b> is installed and becomes the one the computer starts.",
                            kernel=plan.kernel)
                         if plan.install_kernel else
                         tr("Fedora kernel <b>{kernel}</b> becomes the one the computer starts.", kernel=plan.kernel))
            if not update:
                items.append(tr("There are no signed drivers for the running kernel {kernel} yet.", kernel=p.kernel))
        for sid in plan.sets:
            version = (plan.offer.versions.get(sid) if plan.offer else "") or p.sets[sid].version
            name = f"{KMODS[sid]['title']} {version}".strip()
            items.append(tr("<b>{name}</b>: Universal Blue's signed build of the driver, for kernel {kernel}, "
                            "replaces the one built on this computer.", name=name, kernel=plan.kernel))
        if plan.nvidia_upgrade:
            items.append(tr("The NVIDIA packages are updated to <b>{version}</b> to match the signed driver.",
                            version=plan.nvidia_upgrade))
        holds = n.holds if not update else []
        if any(h.startswith("kernel") for h in holds):
            items.append(tr("Software updates stop offering new kernels and NVIDIA drivers; RazerHub offers them "
                            "when signed drivers exist."))
        elif holds:
            items.append(tr("OpenRazer's DKMS package is held back so it does not rebuild an unsigned driver."))
        if n.kernel_args and not update:
            options = " ".join(n.kernel_args)
            items.append(tr("Kernel options the anti-cheat requires are added: <code>{options}</code>",
                            options=options))
        if not plan.sets:
            items.insert(0, tr("The drivers on this computer are already the signed ones; only settings are left."))
        self.stage.addWidget(bullets(items))
        cached = not plan.sets or registry.cached(plan.kernel, plan.sets) is not None
        if plan.sets:
            self.stage.addWidget(text(
                tr("Already downloaded.") if cached else
                tr("Download: {size} from ghcr.io. Only the driver files, a few megabytes, are kept.",
                   size=size(plan.download_bytes)),
                "muted"))
        self.stage.addWidget(text(tr("You will be asked for your password once."), "muted"))
        label = tr("Apply") if not plan.sets else tr("Install") if cached else tr("Download and install")
        self.actions(button(label, self.start_install, "primary"))

    def start_install(self) -> None:
        plan = self.plan
        if not plan.sets:
            return self.run_helper(["install", "--kernel", plan.kernel], tr("Applying the settings…"),
                                   lambda _r: self.refresh())
        bundle = registry.cached(plan.kernel, plan.sets)
        if bundle is not None:
            self.install(bundle)
            return
        self.working(tr("Downloading the signed drivers…"), indeterminate=False)

        def progress(_what, done, total):
            self.bar.setValue(int(1000 * done / total) if total else 0)
            self.work_label.setText(tr("Downloading the signed drivers… {done} of {total}", done=size(done),
                                       total=size(total)))

        task = self.run_task(lambda report: registry.download(plan.offer, report), self.install, with_progress=True)
        task.progress.connect(progress)

    def install(self, bundle: registry.Bundle) -> None:
        self.idle()
        self.run_helper(["install", "--kernel", bundle.kernel, "--bundle", str(bundle.path), "--sets", ",".join(self.plan.sets)],
                        tr("Installing the signed drivers…"), lambda _r: self.refresh())

    def render_restart(self) -> None:
        s, p = self.step, self.probe
        self.heading(tr("Step 2 — Restart to load the signed drivers"))
        self.stage.addWidget(text(tr("The signed drivers are installed; the ones in memory are still the old ones.")))
        if s.kernel and s.kernel != p.kernel:
            self.stage.addWidget(text(tr("The computer will start kernel <b>{kernel}</b>.", kernel=s.kernel)))
        self.stage.addWidget(text(
            tr("There is <b>no blue screen</b> at this restart. Your home-made key is still trusted, so if anything "
               "does not work afterwards, “Undo everything” brings the old drivers back.")))
        self.actions(button(tr("Restart now"), lambda: restart_computer(self), "primary"),
                     button(tr("I'll restart later"), self.close))

    def render_keys(self) -> None:
        s, p = self.step, self.probe
        self.heading(tr("Step 3 — Remove the keys the anti-cheat rejects"))
        if s.state in ("requested", "missed"):
            self.blue_screen("delete", s.state == "missed", self.start_delete)
            return
        self.stage.addWidget(text(
            tr("Your drivers now load with Universal Blue's key. These other keys are still trusted by the "
               "firmware, and the anti-cheat refuses to start while any of them is. Removing a key only stops "
               "things signed with it from loading; it can be enrolled again later.")))
        running = f"({p.kernel})"
        for key in s.keys:
            now = [u for u in key.used_by if u.endswith(running)]
            old = sorted({u.split(" (")[1].rstrip(")") for u in key.used_by if not u.endswith(running)})
            box = QCheckBox()
            box.setChecked(not now)
            row = QHBoxLayout()
            row.addWidget(box, 0, Qt.AlignTop)
            used, kernels = ", ".join(u.split(" ")[0] for u in now), ", ".join(old)
            color, use = "#888", tr("Nothing on this computer is signed with it.")
            if now:
                color, use = WARN, (tr("Drivers in use right now are signed with it ({used}). They stop loading if "
                                       "you remove it.", used=used))
            elif old:
                use = tr("Only drivers of older kernels still use it ({kernels}); those kernels will start without "
                         "them.", kernels=kernels)
            detail = (f"<b>{key.cn}</b><br><span style='color:#888'>{key.origin[:1].upper() + key.origin[1:]}.</span>"
                      f"<br><span style='color:{color}'>{use}</span>")
            row.addWidget(text(detail), 1)
            self.stage.addLayout(row)
            self.key_boxes.append((box, key))
        self.actions(button(tr("Remove the selected keys"), self.start_delete, "primary"),
                     button(tr("Keep them — I don't need the anti-cheat"), self.keep_keys))

    def start_delete(self) -> None:
        if self.key_boxes and self.step.state == "todo":
            chosen = [k.sha1 for box, k in self.key_boxes if box.isChecked()]
            kept = [k.sha1 for box, k in self.key_boxes if not box.isChecked()]
        else:   # retry after a skipped blue screen: the same keys as before
            chosen, kept = [k.sha1 for k in self.step.keys], []
        if not chosen:
            return self.keep_keys()
        args = ["delete-keys"]
        for fp in chosen:
            args += ["--sha1", fp]

        def done(_result):
            self.state.keep_keys = sorted(set(self.state.keep_keys) | set(kept))
            self.state.expect("delete", self.probe.boot_id)
            self.refresh()

        self.run_helper(args, tr("Asking the firmware to remove the keys…"), done)

    def keep_keys(self) -> None:
        self.state.keep_keys = sorted(set(self.state.keep_keys) | {k.sha1 for k in self.step.keys})
        self.state.save()
        self.refresh()

    def render_done(self) -> None:
        p, u = self.probe, self.state
        kept = [k for k in p.foreign_keys if k.sha1 in u.keep_keys]
        failing = [c for c in p.checks if not c.ok]
        self.heading(tr("Ready") if not kept and not failing else tr("Drivers are signed"))
        handled = flow.handled_sets(p)
        if handled:
            names = ", ".join(KMODS[sid]["title"] for sid in handled)
            self.stage.addWidget(text(tr("Drivers signed by Universal Blue, with a key the firmware trusts: {names}.",
                                         names=names)))
        if kept:
            names = ", ".join(f"“{k.cn}”" for k in kept)
            self.stage.addWidget(text(tr("You kept {names}. Games with Easy Anti-Cheat will refuse to start while "
                                         "it is enrolled.", names=names), "warn"))
            self.actions(button(tr("Review those keys"), self.review_keys))
        if failing:
            self.stage.addWidget(text(tr("Some anti-cheat requirements are not met yet; see below."), "warn"))
        if not kept and not failing:
            self.stage.addWidget(text(tr("Every anti-cheat requirement RazerHub can check is met.")))
        if u.active:
            u.active = False
            u.save()
        note = text(tr("Checking for a newer kernel with signed drivers…"), "muted")
        self.stage.addWidget(note)
        generation = self.generation

        def checked(plan):
            if generation != self.generation:
                return
            if plan is None:
                note.setText(tr("Kernel {kernel} is the newest one with signed drivers.", kernel=p.kernel))
            else:
                self.plan = plan
                self.render_plan(plan, update=True)

        def failed(_error):
            if generation == self.generation:
                note.setText(tr("Could not check for newer signed drivers (no connection to ghcr.io)."))

        self.run_task(lambda: flow.update(p), checked, failed)

    def review_keys(self) -> None:
        self.state.keep_keys = []
        self.state.save()
        self.refresh()

    # --- requirements and undo --------------------------------------------------------

    def render_checks(self) -> None:
        clear(self.checks)
        title = QLabel(tr("Anti-cheat requirements"))
        title.setObjectName("cardTitle")
        self.checks.addWidget(title)
        p = self.probe
        firmware = False
        configured = p.root_state.get("kernel_args", [])
        for c in p.checks:
            mark = f"<span style='color:{ACCENT}'>✓</span>" if c.ok else f"<span style='color:{WARN}'>✗</span>"
            hint = ""
            if not c.ok:
                if c.fix == "firmware":
                    firmware = True
                    hint = c.detail or tr("change it in the firmware settings")
                elif c.fix == "kernel":
                    hint = (tr("set, takes effect after a restart") if configured and p.root_state.get("boot_id") == p.boot_id
                            else tr("RazerHub sets this in step 2"))
                else:
                    hint = c.detail
            elif c.id == "secure_boot":
                hint = c.detail
            self.checks.addWidget(text(f"{mark}&nbsp;&nbsp;{c.label}" + (f" <span style='color:#888'>— {hint}</span>" if hint else "")))
        if p.supported:
            trusted = ", ".join(k.origin for k in p.keys if k.trust == "trusted") or "none"
            rejected = len(p.foreign_keys)
            self.checks.addWidget(text(tr("Keys trusted by the firmware: {trusted}. Keys the anti-cheat rejects: "
                                          "{rejected}.", trusted=trusted, rejected=rejected)
                                       if rejected else tr("Keys trusted by the firmware: {trusted}.",
                                                           trusted=trusted), "muted"))
        if firmware:
            row = QHBoxLayout()
            row.addWidget(button(tr("Restart into the firmware settings"), lambda: restart_computer(self, firmware=True)))
            row.addStretch(1)
            self.checks.addLayout(row)
            if not p.check("secure_boot").ok and self.step.id not in ("done", "unsupported"):
                self.checks.addWidget(text(tr("Turn Secure Boot on after the steps above are finished, not before: "
                                              "the drivers keep loading that way."), "muted"))

    def confirm_undo(self) -> None:
        if QMessageBox.question(
                self, "RazerHub",
                tr("Put back the drivers built on this computer?\n\nThe held-back updates are released and, if this "
                   "computer's own signing key was removed, you will be asked to enroll it again on the blue screen "
                   "at the next restart. Universal Blue's key stays trusted; it does no harm.\n\nGames with Easy "
                   "Anti-Cheat will stop working.")) != QMessageBox.Yes:
            return

        def done(result):
            self.state = flow.UserState()
            self.state.save()
            if result.get("awaiting") == "enroll":
                clear(self.stage)
                self.heading(tr("Undone — one restart left"))
                self.stage.addWidget(text(tr("The previous drivers are back, but this computer's own signing key "
                                             "has to be trusted again before they load.")))
                self.blue_screen("enroll", False, None)
            else:
                QMessageBox.information(self, "RazerHub", f"{result.get('msg', '')}\n" + tr("Restart the computer "
                                                                                            "to load them."))
                self.refresh()

        self.run_helper(["undo"], tr("Restoring the previous drivers…"), done)

    def closeEvent(self, e):
        if self.helper is not None:
            e.ignore()   # never abandon the root helper half way
            return
        super().closeEvent(e)


_window: SecureBootWindow | None = None


def show_assistant() -> SecureBootWindow:
    """Open the assistant, or bring it to the front."""
    global _window
    if _window is None:
        _window = SecureBootWindow()
    else:
        _window.refresh()
    _window.showNormal()
    _window.raise_()
    _window.activateWindow()
    return _window


class UpdateWatcher:
    """Tells the user when signed drivers can be installed for a new kernel.

    With NVIDIA the kernel is held back in dnf, so without this nobody would ever hear of a
    newer one. Without NVIDIA the kernel updates on its own and the Razer driver is then missing
    until the signed one for it is fetched. Only runs once the assistant has been used here.
    """
    INTERVAL = 24 * 3600 * 1000

    def __init__(self, tray):
        self.tray = tray
        self.task: Task | None = None
        self.timer = QTimer(tray, interval=self.INTERVAL, timeout=self.check)
        self.timer.start()
        QTimer.singleShot(90_000, self.check)
        tray.messageClicked.connect(self.clicked)
        self.pending = False

    def check(self) -> None:
        if (self.task and self.task.isRunning()) or not system.parse_holds(system.read(system.DNF_CONF)):
            return
        self.task = Task(self.look, self.tray)
        self.task.done.connect(self.found)
        self.task.start()

    @staticmethod
    def look() -> tuple[str, str] | None:
        p = system.probe()
        if not p.supported or p.ublue_key != "enrolled":
            return None
        if flow.needs(p).sets:
            return "drivers", p.kernel
        plan = flow.update(p)
        return ("kernel", plan.kernel) if plan else None

    def found(self, result) -> None:
        if result is None:
            return
        kind, kernel = result
        state = flow.UserState.load()
        if state.update_seen == f"{kind}:{kernel}":
            return
        state.update_seen = f"{kind}:{kernel}"
        state.save()
        self.pending = True
        self.tray.showMessage("RazerHub", tr("Kernel {kernel} is available with signed drivers. Click to install.",
                                             kernel=kernel)
                              if kind == "kernel" else
                              tr("This kernel has no signed Razer driver installed yet. Click to install it."))

    def clicked(self) -> None:
        if self.pending:
            self.pending = False
            show_assistant()


def busy() -> bool:
    return _window is not None and _window.busy


def shutdown() -> None:
    """Stop lookups still under way; a QThread must not outlive the application."""
    for task in list(Task.live):
        if task.isRunning():
            task.terminate()
            task.wait(2000)


def resume_if_pending() -> bool:
    """Called at login: reopen the assistant when a setup is still under way."""
    if not flow.UserState.load().active:
        return False
    show_assistant()
    return True


def main() -> None:
    """Stand-alone window, for `razerhub secureboot` when RazerHub is not already running."""
    from . import qt_texts, theme
    from .tray import app_icon

    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("RazerHub")
    app.setDesktopFileName("razerhub")
    app.setWindowIcon(app_icon())
    theme.apply(app)
    qt_texts.install(app)
    show_assistant()
    app.aboutToQuit.connect(shutdown)
    sys.exit(app.exec())
