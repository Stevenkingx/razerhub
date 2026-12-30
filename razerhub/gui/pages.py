"""Device-kind specific pages (webcam preview, etc.)."""
from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath
from PySide6.QtMultimedia import QCamera, QMediaCaptureSession, QMediaDevices, QVideoSink
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QPushButton, QSizePolicy, QVBoxLayout, QWidget
import shiboken6

from ..devices.base import Device
from ..i18n import tr
from .art import DRAWINGS, Lamps
from .device_page import DevicePage
from .widgets import label


class VideoView(QWidget):
    """Paints frames from a QVideoSink. QVideoWidget uses a native surface that
    ignores the scroll area's clipping and bleeds outside the window."""

    def __init__(self):
        super().__init__()
        self.image = QImage()
        self.setMinimumSize(320, 180)
        policy = QSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, w):
        return w * 9 // 16

    def set_frame(self, frame):
        self.image = frame.toImage()
        self.update()

    def clear(self):
        self.image = QImage()
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(self.rect()), 4, 4)
        p.setClipPath(clip)
        if self.image.isNull():
            p.fillRect(self.rect(), QColor("#0e0f0e"))
            k = min(self.width() / 400, self.height() / 300) * 0.8
            p.translate((self.width() - 400 * k) / 2, (self.height() - 300 * k) / 2)
            p.scale(k, k)
            DRAWINGS["webcam"](p, Lamps({}, 0))
            return
        p.fillRect(self.rect(), QColor("#000"))
        # 4K frames shrunk >2x look the same with the cheap filter and cost far less CPU
        mode = Qt.FastTransformation if self.image.width() > 2 * self.width() else Qt.SmoothTransformation
        img = self.image.scaled(self.size(), Qt.KeepAspectRatio, mode)
        p.drawImage((self.width() - img.width()) // 2, (self.height() - img.height()) // 2, img)


class _CameraManager:
    """One QCamera per physical camera for the whole process.

    Pages come and go (tab switches, rescans when a device appears/disappears); if each page made its
    own QCamera, an old one could keep the V4L2 stream and the next start would fail with "camera is
    in use". Pages only borrow the shared camera and attach their own sink."""

    def __init__(self):
        self.cameras: dict[bytes, QCamera] = {}
        self.session: QMediaCaptureSession | None = None
        self.owner = None

    def _session(self) -> QMediaCaptureSession:
        if self.session is None:
            from PySide6.QtWidgets import QApplication

            self.session = QMediaCaptureSession(QApplication.instance())
        return self.session

    def start(self, owner, device, fmt, sink) -> QCamera:
        key = bytes(device.id())
        cam = self.cameras.get(key)
        if cam is None:
            from PySide6.QtWidgets import QApplication

            cam = self.cameras[key] = QCamera(device, QApplication.instance())
            cam.errorOccurred.connect(lambda e, msg: self.owner._on_error(msg) if self.owner else None)
        if cam.isActive():
            cam.stop()
        if fmt is not None:
            cam.setCameraFormat(fmt)
        session = self._session()
        session.setCamera(cam)
        session.setVideoSink(sink)
        self.owner = owner
        cam.start()
        return cam

    def stop(self, owner=None) -> None:
        """Stop the preview and release the device so other apps (browser, OBS…) can use the camera.

        A stopped QCamera keeps /dev/videoN open with its buffers, which makes every other app get
        "device busy". The camera is therefore destroyed right away (not deleteLater: the next
        start would race the pending deletion and fail with "camera is in use")."""
        if owner is not None and owner is not self.owner:
            return
        if self.session is not None:
            self.session.setVideoSink(None)
            self.session.setCamera(None)
        for cam in self.cameras.values():
            self._destroy(cam)
        self.cameras.clear()
        self.owner = None

    @staticmethod
    def _destroy(cam: QCamera) -> None:
        if cam.isActive():
            cam.stop()
        shiboken6.delete(cam)  # closes the V4L2 file descriptor synchronously

    def forget_missing(self) -> None:
        """Drop cameras whose device disappeared (e.g. the Kiyo rebooted onto a new /dev/video node)."""
        alive = {bytes(c.id()) for c in QMediaDevices.videoInputs()}
        for key in [k for k in self.cameras if k not in alive]:
            cam = self.cameras.pop(key)
            if self.session is not None and self.session.camera() is cam:
                self.session.setCamera(None)
            self._destroy(cam)


CAMERAS = _CameraManager()


class WebcamPage(DevicePage):
    """Shows the live picture where other devices show their drawing."""

    IDLE = tr("Other apps can use the camera while the preview is stopped.")

    def fill_stage(self, stage):
        self.camera = None
        self.art.hide()
        self.video = VideoView()
        self.sink = QVideoSink()
        self.sink.videoFrameChanged.connect(self.video.set_frame)
        stage.addWidget(self.video)
        bar = QHBoxLayout()
        bar.setSpacing(10)
        self.toggle = QPushButton(tr("Start preview"))
        self.toggle.setObjectName("primary")
        self.toggle.clicked.connect(self._toggle)
        self.fmt = QComboBox()
        self.fmt.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.fmt.setAccessibleName(tr("Preview format"))
        bar.addWidget(self.toggle)
        bar.addWidget(self.fmt, 1)
        stage.addSpacing(6)
        stage.addLayout(bar)
        self.status = label(self.IDLE, "help", wrap=True)
        stage.addWidget(self.status)
        speed = getattr(self.device, "usb_speed", 0)
        if 0 < speed < 5000:
            stage.addWidget(label(
                tr("This camera is connected at USB 2.0 speed (480 Mbps), so it only offers up to 1080p. Plug it into "
                   "a USB 3 port (blue / SS / 10 Gbps USB-C) with the original cable to unlock 1440p and 4K."), "warning", wrap=True))
        stage.addStretch(1)
        self._camera_device = self._find_qt_camera()
        self._media = QMediaDevices(self)
        self._media.videoInputsChanged.connect(self._inputs_changed)
        if self._camera_device is None:
            self.toggle.setEnabled(False)
            self.status.setText(tr("Qt Multimedia could not find the camera."))
            return
        fmts = sorted(self._camera_device.videoFormats(),
                      key=lambda f: (f.resolution().width(), f.maxFrameRate()), reverse=True)
        for f in fmts:
            r = f.resolution()
            codec = f.pixelFormat().name.removeprefix("Format_").replace("Jpeg", "MJPEG")
            self.fmt.addItem(f"{r.width()} × {r.height()}, {f.maxFrameRate():.0f} fps, {codec}", f)
        self.fmt.activated.connect(lambda _: self._restart() if self.camera is not None else None)

    def _find_qt_camera(self):
        node = getattr(self.device, "video_path", "")
        cams = QMediaDevices.videoInputs()
        for c in cams:
            if bytes(c.id()).decode(errors="ignore") == node:
                return c
        for c in cams:
            if c.description() == self.device.name:
                return c
        return None

    def _inputs_changed(self):
        CAMERAS.forget_missing()
        ids = {bytes(c.id()) for c in QMediaDevices.videoInputs()}
        if self._camera_device is not None and bytes(self._camera_device.id()) not in ids:
            self._stop(tr("The camera disconnected; it will be picked up again when it is back."))

    def _toggle(self):
        if self.camera is not None and self.camera.isActive():
            self._stop()
        else:
            self._restart()

    def _stop(self, message: str | None = None):
        CAMERAS.stop(self)
        self.camera = None
        self.video.clear()
        self.toggle.setText(tr("Start preview"))
        self.status.setText(message or self.IDLE)

    def _restart(self):
        # Re-resolve: after the Kiyo reboots (e.g. mic settings) its /dev/video node changes.
        CAMERAS.forget_missing()
        self._camera_device = self._find_qt_camera() or self._camera_device
        if self._camera_device is None:
            self.status.setText(tr("The camera is not available right now."))
            return
        self.camera = CAMERAS.start(self, self._camera_device, self.fmt.currentData(), self.sink)
        self.status.setText(tr("While the preview runs, other apps cannot use the camera."))
        self.toggle.setText(tr("Stop preview"))

    def _on_error(self, message: str):
        self._stop(tr("Error: {message}", message=message))

    def hideEvent(self, e):
        if self.camera is not None:
            self._stop()
        super().hideEvent(e)


class InputDevicePage(DevicePage):
    """Keyboards and mice: adds Synapse-style key remapping, macros and Hypershift."""

    def keys_editor(self):
        name = getattr(self.device, "evdev_name", None)
        if not name or getattr(self.device, "is_idle_dongle", False):
            return None
        from .remap_editor import RemapEditor

        return RemapEditor(name)


def page_for(device: Device) -> QWidget:
    if device.kind == "webcam":
        return WebcamPage(device)
    if device.kind in ("keyboard", "keypad", "mouse"):
        return InputDevicePage(device)
    return DevicePage(device)
