"""Ambient Awareness — LEDs follow the average colours of the screen, like Synapse's effect.

On Wayland the only way to see the screen is the xdg-desktop-portal ScreenCast
interface: the portal hands over a PipeWire node that a small GStreamer pipeline
scales down to 64x36. The restore token is saved so the user is asked once.
Gi/Gst/numpy are imported only when sampling starts.
"""
from __future__ import annotations

import atexit
import os
import secrets
import threading
import time

from . import lighting, profiles

Color = lighting.Color
REGIONS = ("full", "left", "top", "right", "bottom")
WIDTH, HEIGHT, SAMPLE_FPS = 64, 36, 12
IDLE_STOP = 5.0  # s without colors() calls before the capture is released
_SMOOTH = {1: 0.6, 2: 0.3, 3: 0.12}  # speed -> per-frame blend factor
_BUS, _PATH = "org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop"
_SC = "org.freedesktop.portal.ScreenCast"


class PortalError(Exception):
    pass


class ScreenSampler:
    """Process-wide screen capture through the ScreenCast portal, run on its own GLib loop thread."""

    def __init__(self):
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._frame = None  # numpy (HEIGHT, WIDTH, 3) uint8
        self._smooth: dict[tuple, object] = {}
        self._stopping = False
        self._ctx = self._loop = self._pipeline = None
        self._last_use = 0.0
        self._next_try = 0.0
        self.last_error: str | None = None
        self.cancelled = False

    # -- public API

    def start(self) -> None:
        """Start capturing in the background; no-op if running or the user declined."""
        with self._lock:
            self._last_use = time.monotonic()
            if self.cancelled or time.monotonic() < self._next_try or (self._thread and self._thread.is_alive()):
                return
            self._stopping = False
            self._thread = threading.Thread(target=self._run, name="ambient-sampler", daemon=True)
            self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        """Release the capture and wait (up to `timeout`) for the thread to finish."""
        with self._lock:
            self._stopping = True
            ctx, loop, thread = self._ctx, self._loop, self._thread
        if loop:
            loop.quit()
        if ctx:
            ctx.wakeup()
        if thread and thread is not threading.current_thread():
            thread.join(timeout)

    def retry(self) -> None:
        """Forget a previous refusal so the next start() asks again."""
        self.cancelled = False
        self.last_error = None
        self._next_try = 0.0

    def available(self) -> bool:
        """True while frames are arriving."""
        return self._frame is not None and self.last_error is None

    def colors(self, n: int, region: str = "full", smooth: float = 0.3) -> list[Color]:
        """n average colours of `region` (left→right for full/top/bottom, top→bottom for left/right)."""
        self._last_use = time.monotonic()
        frame = self._frame
        if frame is None or n <= 0:
            return [(0, 0, 0)] * max(n, 0)
        import numpy as np

        img = frame.astype(np.float32)
        h, w = img.shape[:2]
        if region == "left":
            prof = img[:, : w // 4].mean(axis=1)
        elif region == "right":
            prof = img[:, w - w // 4 :].mean(axis=1)
        elif region == "top":
            prof = img[: h // 3].mean(axis=0)
        elif region == "bottom":
            prof = img[h - h // 3 :].mean(axis=0)
        else:
            prof = img.mean(axis=0)
        # Fractional slices via the cumulative sum, so any n works (even n > profile length).
        cs = np.vstack([np.zeros((1, 3), np.float32), np.cumsum(prof, axis=0)])
        pos = np.linspace(0, len(prof), n + 1)
        idx = np.arange(len(cs))
        cum = np.stack([np.interp(pos, idx, cs[:, ch]) for ch in range(3)], axis=1)
        out = np.diff(cum, axis=0) / np.diff(pos)[:, None]
        gray = out.mean(axis=1, keepdims=True)
        out = np.clip(gray + (out - gray) * 1.3, 0, 255)  # mild saturation boost
        key = (n, region, smooth)
        prev = self._smooth.get(key)
        if prev is not None:
            out = prev + (out - prev) * smooth
        self._smooth[key] = out
        return [tuple(int(v) for v in c) for c in out]

    # -- capture thread

    def _run(self):
        try:
            import gi

            gi.require_version("Gst", "1.0")
            from gi.repository import GLib, Gst

            Gst.init(None)
            ctx = GLib.MainContext.new()
            ctx.push_thread_default()
            with self._lock:
                self._ctx, self._loop = ctx, GLib.MainLoop.new(ctx, False)
            try:
                fd, node, session = self._open_portal(ctx)
                try:
                    self._capture(fd, node, ctx)
                finally:
                    self._close_session(session)
            finally:
                ctx.pop_thread_default()
        except Exception as e:
            if not self._stopping:
                self.last_error = str(e) if isinstance(e, PortalError) else f"{type(e).__name__}: {e}"
        if self.last_error:
            self._next_try = time.monotonic() + 30  # don't hammer a broken portal
        with self._lock:
            self._ctx = self._loop = self._pipeline = None
            self._frame = None
            self._smooth.clear()

    def _open_portal(self, ctx) -> tuple[int, int, str]:
        from gi.repository import Gio, GLib

        self._conn = conn = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        sender = conn.get_unique_name()[1:].replace(".", "_")

        def request(method: str, args: list, sig: str) -> dict:
            token = "razerhub_" + secrets.token_hex(6)
            handle = f"/org/freedesktop/portal/desktop/request/{sender}/{token}"
            reply: list = []
            sub = conn.signal_subscribe(_BUS, "org.freedesktop.portal.Request", "Response", handle, None,
                                        Gio.DBusSignalFlags.NO_MATCH_RULE,
                                        lambda *a: reply.append(a[5].unpack()))
            try:
                opts = args[-1]
                opts["handle_token"] = GLib.Variant("s", token)
                conn.call_sync(_BUS, _PATH, _SC, method, GLib.Variant(sig, tuple(args)), None,
                               Gio.DBusCallFlags.NONE, -1, None)
                while not reply and not self._stopping:
                    ctx.iteration(True)
            finally:
                conn.signal_unsubscribe(sub)
            if self._stopping:
                raise PortalError("Stopped")
            code, results = reply[0]
            if code == 1:
                self.cancelled = True
                raise PortalError("Screen sharing was declined")
            if code != 0:
                raise PortalError(f"Screen sharing failed ({method})")
            return results

        def v(fmt, val):
            return GLib.Variant(fmt, val)

        session = request("CreateSession", [{"session_handle_token": v("s", "razerhub_" + secrets.token_hex(4))}],
                          "(a{sv})")["session_handle"]
        sel = {"types": v("u", 1), "multiple": v("b", False), "persist_mode": v("u", 2), "cursor_mode": v("u", 1)}
        token = profiles.setting("ambient_restore_token")
        if token:
            sel["restore_token"] = v("s", token)
        request("SelectSources", [session, sel], "(oa{sv})")
        res = request("Start", [session, "", {}], "(osa{sv})")
        if res.get("restore_token"):
            profiles.set_setting("ambient_restore_token", res["restore_token"])
        streams = res.get("streams") or []
        if not streams:
            raise PortalError("No screen was shared")
        node = streams[0][0]
        ret, fds = conn.call_with_unix_fd_list_sync(_BUS, _PATH, _SC, "OpenPipeWireRemote",
                                                     GLib.Variant("(oa{sv})", (session, {})), None,
                                                     Gio.DBusCallFlags.NONE, -1, None, None)
        fd = fds.get(ret.unpack()[0])
        return fd, node, session

    def _close_session(self, session: str) -> None:
        from gi.repository import Gio

        try:
            self._conn.call_sync(_BUS, session, "org.freedesktop.portal.Session", "Close", None, None,
                                 Gio.DBusCallFlags.NONE, 1000, None)
        except Exception:
            pass

    def _capture(self, fd: int, node: int, ctx) -> None:
        from gi.repository import GLib, Gst

        pipeline = Gst.parse_launch(
            f"pipewiresrc fd={fd} path={node} do-timestamp=true keepalive-time=500 ! "
            f"videorate drop-only=true ! video/x-raw,framerate={SAMPLE_FPS}/1 ! "
            f"videoscale ! video/x-raw,width={WIDTH},height={HEIGHT} ! "  # scale before converting: ~10x less CPU
            "videoconvert ! video/x-raw,format=RGB ! "
            "appsink name=sink max-buffers=1 drop=true sync=false emit-signals=true")
        pipeline.get_by_name("sink").connect("new-sample", self._on_sample)
        with self._lock:
            self._pipeline = pipeline
        bus = pipeline.get_bus()

        def watchdog():
            while (msg := bus.pop_filtered(Gst.MessageType.ERROR | Gst.MessageType.EOS)) is not None:
                if msg.type == Gst.MessageType.ERROR:
                    self.last_error = f"Capture error: {msg.parse_error()[0].message}"
                self._loop.quit()
                return False
            if time.monotonic() - self._last_use > IDLE_STOP:
                self._loop.quit()  # nobody is reading colours any more
                return False
            return True

        src = GLib.timeout_source_new(500)
        src.set_callback(lambda *_: watchdog())
        src.attach(ctx)
        try:
            if pipeline.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
                msg = bus.pop_filtered(Gst.MessageType.ERROR)
                raise PortalError("Could not start the screen capture"
                                  + (f": {msg.parse_error()[0].message}" if msg else ""))
            if not self._stopping:
                self._loop.run()
        finally:
            src.destroy()
            pipeline.set_state(Gst.State.NULL)
            try:
                os.close(fd)
            except OSError:
                pass

    def _on_sample(self, sink):
        import numpy as np
        from gi.repository import Gst

        sample = sink.emit("pull-sample")
        buf = sample.get_buffer()
        s = sample.get_caps().get_structure(0)
        w, h = s.get_value("width"), s.get_value("height")
        ok, info = buf.map(Gst.MapFlags.READ)
        if ok:
            try:
                stride = (w * 3 + 3) & ~3
                arr = np.frombuffer(info.data, np.uint8, count=stride * h).reshape(h, stride)
                self._frame = arr[:, : w * 3].reshape(h, w, 3).copy()
            finally:
                buf.unmap(info)
        return Gst.FlowReturn.OK


SAMPLER = ScreenSampler()
atexit.register(SAMPLER.stop)  # tear Gst down before the interpreter does


class Ambient(lighting.Effect):
    """Average screen colours of `region` (full, left, top, right, bottom)."""

    label = "Ambient"
    uses_speed = True

    def __init__(self, *a, region: str = "full", **kw):
        super().__init__(*a, **kw)
        self.region = region
        SAMPLER.retry()  # picking the effect again may re-ask after a refusal

    def frame(self, t):
        SAMPLER.start()
        return SAMPLER.colors(self.n, self.region, _SMOOTH.get(self.speed, 0.3))


lighting.SOFTWARE_EFFECTS["sw_ambient"] = Ambient
