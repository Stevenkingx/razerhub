"""V4L2 + UVC extension-unit access in pure Python (ioctl), no extra deps.

On Windows, Synapse reaches the same camera controls through DirectShow
(IAMCameraControl / IAMVideoProcAmp for standard UVC controls and
IKsControl/KSPROPERTY_EXTENSION_UNIT for vendor XUs) from
RzNative_GenericCamera.dll. On Linux the uvcvideo driver exposes the standard
controls as V4L2 controls and vendor XUs through UVCIOC_CTRL_QUERY.
"""
from __future__ import annotations

import ctypes
import fcntl
import os
import struct
from dataclasses import dataclass, field
from pathlib import Path

_IOC_WRITE, _IOC_READ = 1, 2


def _iowr(typ: str, nr: int, size: int) -> int:
    return ((_IOC_WRITE | _IOC_READ) << 30) | (size << 16) | (ord(typ) << 8) | nr


_QUERYCTRL_FMT = "<II32siiiiI8x"  # struct v4l2_queryctrl (68 bytes)
_QUERYMENU_FMT = "<II32sI"  # struct v4l2_querymenu (44 bytes, packed)
_CONTROL_FMT = "<Ii"  # struct v4l2_control

VIDIOC_G_CTRL = _iowr("V", 27, struct.calcsize(_CONTROL_FMT))
VIDIOC_S_CTRL = _iowr("V", 28, struct.calcsize(_CONTROL_FMT))
VIDIOC_QUERYCTRL = _iowr("V", 36, struct.calcsize(_QUERYCTRL_FMT))
VIDIOC_QUERYMENU = _iowr("V", 37, struct.calcsize(_QUERYMENU_FMT))

_FORMAT_SIZE = 208  # struct v4l2_format, 64 bits
VIDIOC_G_FMT, VIDIOC_S_FMT = _iowr("V", 4, _FORMAT_SIZE), _iowr("V", 5, _FORMAT_SIZE)
VIDIOC_REQBUFS = _iowr("V", 8, 20)  # struct v4l2_requestbuffers

FLAG_NEXT_CTRL = 0x80000000
FLAG_DISABLED, FLAG_GRABBED, FLAG_READ_ONLY, FLAG_INACTIVE = 0x1, 0x2, 0x4, 0x10

TYPE_INTEGER, TYPE_BOOLEAN, TYPE_MENU, TYPE_BUTTON = 1, 2, 3, 4
TYPE_CTRL_CLASS, TYPE_INTEGER_MENU = 6, 9

# UVC request codes for UVCIOC_CTRL_QUERY
UVC_SET_CUR, UVC_GET_CUR, UVC_GET_MIN, UVC_GET_MAX = 0x01, 0x81, 0x82, 0x83
UVC_GET_RES, UVC_GET_LEN, UVC_GET_INFO, UVC_GET_DEF = 0x84, 0x85, 0x86, 0x87


class _XuQuery(ctypes.Structure):
    _fields_ = [
        ("unit", ctypes.c_uint8),
        ("selector", ctypes.c_uint8),
        ("query", ctypes.c_uint8),
        ("size", ctypes.c_uint16),
        ("data", ctypes.POINTER(ctypes.c_uint8)),
    ]


UVCIOC_CTRL_QUERY = _iowr("u", 0x21, ctypes.sizeof(_XuQuery))


@dataclass
class Control:
    id: int
    type: int
    name: str
    minimum: int
    maximum: int
    step: int
    default: int
    flags: int
    menu: dict[int, str] = field(default_factory=dict)

    @property
    def read_only(self) -> bool:
        return bool(self.flags & (FLAG_READ_ONLY | FLAG_GRABBED))

    @property
    def inactive(self) -> bool:
        return bool(self.flags & FLAG_INACTIVE)


@dataclass
class VideoNode:
    path: str
    name: str
    vendor_id: int
    product_id: int
    usb_path: str
    index: int


def enumerate_video(vendor_id: int | None = None, product_id: int | None = None) -> list[VideoNode]:
    nodes = []
    for node in sorted(Path("/sys/class/video4linux").glob("video*")):
        try:
            intf = (node / "device").resolve()
            usbdev = intf.parent
            vid = int((usbdev / "idVendor").read_text(), 16)
            pid = int((usbdev / "idProduct").read_text(), 16)
        except (OSError, ValueError):
            continue
        if vendor_id is not None and vid != vendor_id:
            continue
        if product_id is not None and pid != product_id:
            continue
        nodes.append(
            VideoNode(
                path=f"/dev/{node.name}",
                name=(node / "name").read_text().strip(),
                vendor_id=vid,
                product_id=pid,
                usb_path=usbdev.name,
                index=int((node / "index").read_text()),
            )
        )
    return nodes


class V4L2Device:
    def __init__(self, path: str):
        self.path = path
        self.fd = os.open(path, os.O_RDWR | os.O_NONBLOCK)

    def close(self) -> None:
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1

    def __enter__(self) -> "V4L2Device":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # --- standard controls ---

    def query(self, ctrl_id: int) -> Control | None:
        buf = bytearray(struct.pack(_QUERYCTRL_FMT, ctrl_id, 0, b"", 0, 0, 0, 0, 0))
        try:
            fcntl.ioctl(self.fd, VIDIOC_QUERYCTRL, buf, True)
        except OSError:
            return None
        cid, typ, name, mn, mx, step, dflt, flags = struct.unpack(_QUERYCTRL_FMT, buf)
        c = Control(cid, typ, name.split(b"\0")[0].decode(), mn, mx, step, dflt, flags)
        if typ in (TYPE_MENU, TYPE_INTEGER_MENU):
            c.menu = self._menu(c)
        return c

    def controls(self) -> list[Control]:
        out, cid = [], FLAG_NEXT_CTRL
        while (c := self.query(cid)) is not None:
            if c.type != TYPE_CTRL_CLASS and not c.flags & FLAG_DISABLED:
                out.append(c)
            cid = c.id | FLAG_NEXT_CTRL
        return out

    def _menu(self, c: Control) -> dict[int, str]:
        items = {}
        for i in range(c.minimum, c.maximum + 1):
            buf = bytearray(struct.pack(_QUERYMENU_FMT, c.id, i, b"", 0))
            try:
                fcntl.ioctl(self.fd, VIDIOC_QUERYMENU, buf, True)
            except OSError:
                continue
            _, idx, raw, _ = struct.unpack(_QUERYMENU_FMT, buf)
            if c.type == TYPE_INTEGER_MENU:
                items[idx] = str(struct.unpack_from("<q", raw)[0])
            else:
                items[idx] = raw.split(b"\0")[0].decode()
        return items

    def get(self, ctrl_id: int) -> int:
        buf = bytearray(struct.pack(_CONTROL_FMT, ctrl_id, 0))
        fcntl.ioctl(self.fd, VIDIOC_G_CTRL, buf, True)
        return struct.unpack(_CONTROL_FMT, buf)[1]

    def set(self, ctrl_id: int, value: int) -> None:
        buf = bytearray(struct.pack(_CONTROL_FMT, ctrl_id, int(value)))
        fcntl.ioctl(self.fd, VIDIOC_S_CTRL, buf, True)

    def reserve(self) -> None:
        """Keep other programs from starting the picture until this is closed. EBUSY when one already has."""
        form = bytearray(struct.pack("<I", 1).ljust(_FORMAT_SIZE, b"\0"))
        fcntl.ioctl(self.fd, VIDIOC_G_FMT, form, True)
        fcntl.ioctl(self.fd, VIDIOC_S_FMT, form, True)  # the same one: until then there is no size to reserve
        fcntl.ioctl(self.fd, VIDIOC_REQBUFS, bytearray(struct.pack("<5I", 1, 1, 1, 0, 0)), True)  # capture, mmap

    # --- UVC extension units ---

    def xu_query(self, unit: int, selector: int, query: int, size: int, data: bytes | None = None) -> bytes:
        buf = (ctypes.c_uint8 * max(size, 1))(*(data or b"")[:size])
        q = _XuQuery(unit, selector, query, size, ctypes.cast(buf, ctypes.POINTER(ctypes.c_uint8)))
        fcntl.ioctl(self.fd, UVCIOC_CTRL_QUERY, q, True)
        return bytes(buf)[:size]

    def xu_len(self, unit: int, selector: int) -> int:
        return struct.unpack("<H", self.xu_query(unit, selector, UVC_GET_LEN, 2))[0]

    def xu_get(self, unit: int, selector: int, size: int | None = None, query: int = UVC_GET_CUR) -> bytes:
        return self.xu_query(unit, selector, query, size or self.xu_len(unit, selector))

    def xu_set(self, unit: int, selector: int, data: bytes) -> None:
        self.xu_query(unit, selector, UVC_SET_CUR, len(data), data)


# Well-known V4L2 control ids (linux/v4l2-controls.h)
CID_BRIGHTNESS = 0x00980900
CID_CONTRAST = 0x00980901
CID_SATURATION = 0x00980902
CID_WHITE_BALANCE_AUTO = 0x0098090C
CID_GAIN = 0x00980913
CID_POWER_LINE_FREQUENCY = 0x00980918
CID_WHITE_BALANCE_TEMPERATURE = 0x0098091A
CID_SHARPNESS = 0x0098091B
CID_BACKLIGHT_COMPENSATION = 0x0098091C
CID_EXPOSURE_AUTO = 0x009A0901
CID_EXPOSURE_ABSOLUTE = 0x009A0902
CID_EXPOSURE_AUTO_PRIORITY = 0x009A0903
CID_PAN_ABSOLUTE = 0x009A0908
CID_TILT_ABSOLUTE = 0x009A0909
CID_FOCUS_ABSOLUTE = 0x009A090A
CID_FOCUS_AUTO = 0x009A090C
CID_ZOOM_ABSOLUTE = 0x009A090D
