"""Writing firmware to a Razer camera with an Alpha Imaging chip: the Kiyo V2.

Such a camera has no update mode. It takes the new firmware while it runs, through the controls of its own (extension
unit 6), and saves it when it has all of it. The order, the messages and the pace are those of Razer's updater, taken
from a recording of it updating a Kiyo V2 from 1.0.2.1 to 1.0.2.3:

    selector 1, C0 03 01             which version is this; selector 2 has the answer
    selector 4, 2C                   forget an earlier attempt (a camera without one refuses it)
    selector 4, 01 00 03 00 length   a file of this length follows
    selector 3                       the file, 32 bytes at a time
    selector 4, 01 01 03 00 length   that was all: save it
    selector 5                       00 done, 81 still saving, 82 it could not
    selector 1, C0 0E 07 02          restart

There are two files, the program and the data for the picture, one after the other.
"""
from __future__ import annotations

import errno
import time
from contextlib import contextmanager

from ..backends import v4l2
from ..devices.base import RAZER_VID
from ..i18n import tr
from . import FirmwareError
from .bootloader import Interrupted, NoAnswer, _insist, _wait, awake

METHOD = "uvc-ait"
UNIT, COMMAND, REPLY, DATA, CONTROL, STATUS = 6, 1, 2, 3, 4, 5
CHUNK = 32
PACE = 0.0009  # seconds for each piece, as Razer's updater: nobody knows whether the camera can keep up with more
DONE, FAILED = 0x00, 0x82
SETTLE, POLL, SAVE_SECONDS, RETURN_SECONDS = 0.3, 0.03, 180, 40
SAVING = 0.12  # how much of the progress bar each file spends being saved


class Camera:
    """An open camera that is only ours."""

    def __init__(self, device: v4l2.V4L2Device):
        self.device = device

    def set(self, selector: int, data: bytes) -> None:
        self.device.xu_len(UNIT, selector)
        self.device.xu_set(UNIT, selector, data)

    def get(self, selector: int) -> bytes:
        return self.device.xu_get(UNIT, selector, 8)


class CameraBus:
    """The real cameras. simulator.py has the same methods for a made-up one."""

    def _nodes(self, product_id: int) -> list[v4l2.VideoNode]:
        return [n for n in v4l2.enumerate_video(RAZER_VID, product_id) if n.index == 0]  # the others have no picture

    def waiting(self) -> set[int]:
        return set()  # there is no update mode

    def connected(self, product_id: int) -> bool:
        return bool(self._nodes(product_id))

    @contextmanager
    def _open(self, product_id: int):
        nodes = self._nodes(product_id)
        if not nodes:
            raise OSError(errno.ENODEV, tr("not connected"))
        if len(nodes) > 1:
            raise FirmwareError(tr("Two devices of the same model are connected. Leave only the one to update."))
        with v4l2.V4L2Device(nodes[0].path) as device:
            yield device

    @contextmanager
    def device(self, product_id: int):
        """The camera, with its picture reserved so that no other program starts using it meanwhile."""
        with self._open(product_id) as device:
            try:
                device.reserve()
            except OSError as e:
                if e.errno == errno.EBUSY:
                    raise FirmwareError(tr("Another program is using the camera. Close it, and the picture in RazerHub, "
                                           "and start again. Nothing was changed.")) from e
                raise
            yield Camera(device)

    def version(self, product_id: int, dongle: bool = False) -> str:
        with self._open(product_id) as device:
            return read_version(Camera(device))


def read_version(camera) -> str:
    camera.set(COMMAND, bytes.fromhex("C003010000000000"))
    time.sleep(0.01)
    reply = camera.get(REPLY)
    if reply[0] or not any(reply[2:6]):
        raise NoAnswer(f"status {reply[0]:02x} to the version")
    return ".".join(map(str, reply[2:6]))


def _send(camera, data: bytes, progress) -> None:
    length = len(data).to_bytes(4, "little")
    try:
        camera.set(CONTROL, b"\x2C" + bytes(7))
    except OSError as e:
        if e.errno == errno.ENODEV:
            raise
    camera.set(CONTROL, b"\x01\x00\x03\x00" + length)
    status = camera.get(STATUS)[0]
    if status != DONE:
        raise NoAnswer(f"status {status:02x} at the start")
    time.sleep(SETTLE)
    following = time.monotonic()
    for at in range(0, len(data), CHUNK):
        camera.set(DATA, data[at:at + CHUNK].ljust(CHUNK, b"\0"))
        if at % (CHUNK * 256) == 0:
            progress("send", at / len(data) * (1 - SAVING))
        following = max(following + PACE, time.monotonic() - PACE)
        time.sleep(max(0.0, following - time.monotonic()))
    camera.set(CONTROL, b"\x01\x01\x03\x00" + length)
    begun = time.monotonic()
    while True:
        time.sleep(POLL)
        status = camera.get(STATUS)[0]
        if status == DONE:
            return
        passed = time.monotonic() - begun
        if status == FAILED or passed > SAVE_SECONDS:
            raise NoAnswer(f"status {status:02x} while saving")
        progress("save", 1 - SAVING + SAVING * min(1.0, passed / 45))


def install(image, dongle: bool = False, progress=lambda step, fraction: None, bus=None) -> str:
    """Update a camera and return the version it says it has afterwards.

    Until the first piece is sent, a problem is a FirmwareError and the camera is as it was. After it, an Interrupted.
    """
    bus = bus or CameraBus()
    total, before, sent = sum(map(len, image.files)), 0, False
    with awake():
        try:
            with bus.device(image.product_id) as camera:
                read_version(camera)  # it answers, so it is the right kind
                sent = True
                for data in image.files:
                    share = len(data) / total
                    _send(camera, data, lambda step, f: progress(step, before + share * f))
                    before += share
                progress("restart", 0.0)
                try:
                    camera.set(COMMAND, bytes.fromhex("C00E070200000000"))
                except OSError:
                    pass  # it may restart before it answers
        except (OSError, NoAnswer) as e:
            if not sent:
                raise FirmwareError(tr("The camera does not answer ({reason}). Nothing was changed.", reason=e)) from e
            if isinstance(e, NoAnswer):
                raise Interrupted(tr("The firmware could not be written ({reason}).", reason=e)) from e
            raise Interrupted(tr("The connection with the device was lost during the update.")) from e
        _wait(lambda: not bus.connected(image.product_id), 5)
        if not _wait(lambda: bus.connected(image.product_id), RETURN_SECONDS):
            raise Interrupted(tr("The new firmware was written, but the camera has not come back."))
        try:
            return _insist(lambda: bus.version(image.product_id), 10)
        except (OSError, NoAnswer):
            return ""


Bus = CameraBus
