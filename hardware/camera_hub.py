#!/usr/bin/env python3
"""Shared USB camera capture hub for preview / stills / video."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import cv2
import numpy as np

from hardware.camera_device import cycle_camera_usb_port, find_uvc_camera_device
from hardware.power_config import LOW_MODE_CAMERA_FPS, NORMAL_CAMERA_FPS

logger = logging.getLogger(__name__)

USB_SETTLE_S = 2.0
MIN_REOPEN_S = 2.0
MAX_REOPEN_S = 15.0
MISSING_REOPEN_S = 15.0
DISAPPEAR_GRACE_S = 0.8
STALL_BAD_READS = 30

try:
    cv2.utils.logging.setLogLevel(cv2.utils.logging.LOG_LEVEL_ERROR)
except AttributeError:
    pass


@dataclass
class HubStatus:
    running: bool
    recording_video: bool
    width: int
    height: int
    fps: float
    device: str


class CameraHub:
    def __init__(
        self,
        device: str = "/dev/video0",
        width: int = 1280,
        height: int = 720,
        captures_dir: Optional[Path] = None,
    ) -> None:
        self.device = device
        self.width = width
        self.height = height
        self.captures_dir = Path(captures_dir or Path(__file__).resolve().parent.parent / "captures")
        self.captures_dir.mkdir(parents=True, exist_ok=True)

        self._cap: Optional[cv2.VideoCapture] = None
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._frame: Optional[np.ndarray] = None
        self._frame_ts = 0.0
        self._fps = 0.0

        self._writer: Optional[cv2.VideoWriter] = None
        self._video_path: Optional[Path] = None
        self._recording = False

        self._stream_clients = 0
        self._low_power = False
        self._vision_active = False
        self._hold_awake_until = 0.0
        self._timelapse_active = False
        self._timelapse_interval_s = 0.0
        self._last_timelapse_at = 0.0
        self._last_timelapse_path: str | None = None
        self._open_failures = 0
        self._last_open_fail_log = 0.0
        self._bad_reads = 0
        self._cap_lock = threading.Lock()
        self._reopen_after = 0.0
        self._reconnect_reason: str | None = None
        self._missing_since = 0.0
        self._pending_recovered_log = False

    def set_low_power(self, enabled: bool) -> None:
        with self._lock:
            self._low_power = enabled

    def target_capture_fps(self) -> float:
        with self._lock:
            # JPEG stream / encode rate. Hardware capture stays native;
            # ioctl'ing UVC down to 8 fps stalls many webcams.
            if self._recording:
                return float(NORMAL_CAMERA_FPS)
            if self._low_power:
                return float(LOW_MODE_CAMERA_FPS)
            return float(NORMAL_CAMERA_FPS)

    def stream_interval_s(self) -> float:
        return 1.0 / max(1.0, self.target_capture_fps())

    def start_timelapse(self, interval_s: float) -> None:
        interval_s = max(5.0, float(interval_s))
        with self._lock:
            self._timelapse_active = True
            self._timelapse_interval_s = interval_s
            self._last_timelapse_at = 0.0

    def stop_timelapse(self) -> None:
        with self._lock:
            self._timelapse_active = False
            self._timelapse_interval_s = 0.0

    def timelapse_status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "active": self._timelapse_active,
                "interval_s": int(self._timelapse_interval_s) if self._timelapse_active else 0,
                "last_path": self._last_timelapse_path,
            }

    def add_stream_client(self) -> None:
        with self._lock:
            self._stream_clients += 1
        self.hold_awake(10.0)

    def remove_stream_client(self) -> None:
        with self._lock:
            self._stream_clients = max(0, self._stream_clients - 1)

    def set_vision_active(self, active: bool) -> None:
        with self._lock:
            self._vision_active = active
        if active:
            self.hold_awake(10.0)

    def hold_awake(self, seconds: float = 30.0) -> None:
        until = time.monotonic() + max(0.0, seconds)
        with self._lock:
            self._hold_awake_until = max(self._hold_awake_until, until)
        self.ensure_running()

    def recover_camera(self, reason: str = "manual") -> None:
        """Ask the capture thread to reopen after USB settle — never steal the device."""
        logger.info("Camera recovery requested (%s)", reason)
        with self._lock:
            self._open_failures = 0
            self._bad_reads = 0
        found = find_uvc_camera_device(probe_capture=False)
        if not found:
            logger.info("No UVC node; power-cycling camera USB port")
            if cycle_camera_usb_port():
                found = find_uvc_camera_device(probe_capture=False)
        if found:
            if found != self.device:
                logger.info("Camera re-detected at %s (was %s)", found, self.device)
            self.device = found
        self._request_reconnect(reason, USB_SETTLE_S)
        self.hold_awake(45.0)

    def _request_reconnect(self, reason: str, delay_s: float) -> None:
        now = time.monotonic()
        with self._lock:
            if self._reconnect_reason is None:
                self._reopen_after = now + max(0.0, delay_s)
            self._reconnect_reason = reason
            self._pending_recovered_log = True

    @property
    def stream_clients(self) -> int:
        with self._lock:
            return self._stream_clients

    def camera_mode(self) -> str:
        with self._lock:
            if self._stream_clients > 0:
                return "streaming"
            if self._timelapse_active:
                return "timelapse"
            if self._low_power:
                return "idle"
            if self._thread and self._thread.is_alive():
                return "streaming"
            return "stopped"

    def ensure_running(self) -> None:
        if not self._thread or not self._thread.is_alive():
            self.start()

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="camera-hub", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)
            self._thread = None
        self._stop_writer()
        self._release_capture()

    def status(self) -> HubStatus:
        return HubStatus(
            running=bool(self._thread and self._thread.is_alive()),
            recording_video=self._recording,
            width=self.width,
            height=self.height,
            fps=round(self._fps, 1),
            device=self.device,
        )

    def get_jpeg(self, quality: int = 80) -> Optional[bytes]:
        frame = self.get_frame()
        if frame is None:
            return None
        ok, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
        return buf.tobytes() if ok else None

    def get_frame(self) -> Optional[np.ndarray]:
        with self._lock:
            if self._frame is None:
                return None
            return self._frame.copy()

    def take_photo(self) -> Path:
        self.ensure_running()
        deadline = time.time() + 3.0
        frame = None
        while time.time() < deadline:
            frame = self.get_frame()
            if frame is not None:
                break
            time.sleep(0.05)
        if frame is None:
            if not self._ensure_capture_open():
                raise RuntimeError("No camera frame available yet")
            with self._cap_lock:
                cap = self._cap
                if cap is None:
                    raise RuntimeError("No camera frame available yet")
                ok, frame = cap.read()
            if not ok or frame is None:
                raise RuntimeError("No camera frame available yet")
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = self.captures_dir / f"{stamp}_photo.jpg"
        ok, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
        if not ok:
            raise RuntimeError("Failed to encode JPEG")
        path.write_bytes(buf.tobytes())
        return path

    def start_video(self) -> Path:
        if self._recording:
            raise RuntimeError("Already recording video")
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = self.captures_dir / f"{stamp}_video.avi"
        fourcc = cv2.VideoWriter.fourcc(*"MJPG")
        writer = cv2.VideoWriter(str(path), fourcc, 15.0, (self.width, self.height))
        if not writer.isOpened():
            raise RuntimeError("Could not open video writer")
        with self._lock:
            self._writer = writer
            self._video_path = path
            self._recording = True
        return path

    def stop_video(self) -> Optional[Path]:
        return self._stop_writer()

    def _stop_writer(self) -> Optional[Path]:
        with self._lock:
            writer = self._writer
            path = self._video_path
            self._writer = None
            self._video_path = None
            self._recording = False
        if writer is not None:
            writer.release()
        return path

    def _open_capture(self) -> None:
        with self._cap_lock:
            if self._cap is not None:
                self._cap.release()
                self._cap = None
            cap = cv2.VideoCapture(self.device, cv2.CAP_V4L2)
            if not cap.isOpened():
                cap.release()
                raise RuntimeError(f"Could not open camera {self.device}")
            cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter.fourcc(*"MJPG"))
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.width)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.height)
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            self.width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)) or self.width
            self.height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)) or self.height
            self._cap = cap

    def _open_with_rescan(self) -> bool:
        if not Path(self.device).exists():
            found = find_uvc_camera_device(probe_capture=False)
            if not found:
                return False
            if found != self.device:
                logger.info("Camera re-detected at %s (was %s)", found, self.device)
            self.device = found
        try:
            self._open_capture()
            return True
        except RuntimeError:
            self._release_capture()
        found = find_uvc_camera_device(probe_capture=False)
        if not found:
            return False
        self.device = found
        try:
            self._open_capture()
            return True
        except RuntimeError:
            self._release_capture()
            return False

    def _loop(self) -> None:
        frames = 0
        t0 = time.time()
        while not self._stop.is_set():
            if self._should_idle():
                self._release_capture()
                with self._lock:
                    timelapse_on = self._timelapse_active
                    interval = self._timelapse_interval_s if timelapse_on else 0.0
                if timelapse_on and interval > 0:
                    now = time.time()
                    if now - self._last_timelapse_at >= interval:
                        self._capture_timelapse_frame()
                    sleep_s = max(0.25, min(interval, 1.0))
                else:
                    sleep_s = 0.5
                time.sleep(sleep_s)
                continue

            with self._cap_lock:
                cap_ok = self._cap is not None and self._cap.isOpened()
            needs_reopen = bool(self._reconnect_reason) or not cap_ok

            if cap_ok and not Path(self.device).exists():
                if self._missing_since <= 0:
                    self._missing_since = time.monotonic()
                elif time.monotonic() - self._missing_since >= DISAPPEAR_GRACE_S:
                    logger.warning("Camera device %s disappeared; reconnecting", self.device)
                    needs_reopen = True
                    self._request_reconnect("disappeared", MIN_REOPEN_S)
            else:
                self._missing_since = 0.0

            if needs_reopen:
                wait = self._reopen_after - time.monotonic()
                if wait > 0:
                    time.sleep(min(wait, 0.25))
                    continue
                self._release_capture()
                time.sleep(USB_SETTLE_S)
                if not self._open_with_rescan():
                    self._open_failures += 1
                    missing = not Path(self.device).exists()
                    delay = (
                        MISSING_REOPEN_S
                        if missing
                        else min(MAX_REOPEN_S, MIN_REOPEN_S * (2 ** min(self._open_failures - 1, 3)))
                    )
                    self._reconnect_reason = self._reconnect_reason or "open_failed"
                    self._reopen_after = time.monotonic() + delay
                    self._pending_recovered_log = True
                    now = time.time()
                    if now - self._last_open_fail_log >= 30.0:
                        logger.warning(
                            "Camera unavailable at %s (retry in %.1fs)",
                            self.device,
                            delay,
                        )
                        self._last_open_fail_log = now
                    continue
                self._reconnect_reason = None
                self._reopen_after = 0.0
                self._open_failures = 0
                self._bad_reads = 0
                self._missing_since = 0.0
                continue

            with self._cap_lock:
                cap = self._cap
                if cap is None:
                    self._request_reconnect("missing_cap", MIN_REOPEN_S)
                    continue
                t_read = time.time()
                ok, frame = cap.read()
            if not ok or frame is None:
                self._bad_reads += 1
                if self._bad_reads >= STALL_BAD_READS:
                    logger.warning("Camera read stalled; reconnecting")
                    self._request_reconnect("stalled", MIN_REOPEN_S)
                    self._bad_reads = 0
                time.sleep(0.05)
                continue
            self._bad_reads = 0
            if self._pending_recovered_log:
                logger.info("Camera recovered on %s", self.device)
                self._pending_recovered_log = False
            if frame.shape[1] != self.width or frame.shape[0] != self.height:
                frame = cv2.resize(frame, (self.width, self.height))
            with self._lock:
                self._frame = frame
                self._frame_ts = time.time()
                if self._recording and self._writer is not None:
                    self._writer.write(frame)
            self._save_timelapse_if_due(frame)
            frames += 1
            if frames >= 15:
                now = time.time()
                dt = now - t0
                if dt > 0:
                    self._fps = frames / dt
                frames = 0
                t0 = now
            remain = self.stream_interval_s() - (time.time() - t_read)
            if remain > 0.002:
                time.sleep(remain)

    def _should_idle(self) -> bool:
        with self._lock:
            if time.monotonic() < self._hold_awake_until:
                return False
            if self._vision_active:
                return False
            if self._stream_clients > 0:
                return False
            # Keep the device open during timelapse. Closing/reopening the UVC
            # camera between shots resets focus (often back to continuous AF).
            if self._timelapse_active:
                return False
            return self._low_power

    def _release_capture(self) -> None:
        with self._cap_lock:
            if self._cap is None:
                return
            self._cap.release()
            self._cap = None
        self._fps = 0.0

    def _ensure_capture_open(self) -> bool:
        with self._cap_lock:
            if self._cap is not None and self._cap.isOpened() and Path(self.device).exists():
                return True
        return self._open_with_rescan()

    def _save_timelapse_if_due(self, frame: np.ndarray) -> bool:
        with self._lock:
            if not self._timelapse_active:
                return False
            interval = self._timelapse_interval_s
            last = self._last_timelapse_at
        if interval <= 0 or time.time() - last < interval:
            return False
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = self.captures_dir / f"{stamp}_timelapse.jpg"
        ok_enc, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
        if not ok_enc:
            logger.warning("Timelapse JPEG encode failed")
            return False
        path.write_bytes(buf.tobytes())
        with self._lock:
            self._last_timelapse_path = str(path)
            self._last_timelapse_at = time.time()
        logger.info("Timelapse saved %s", path.name)
        return True

    def _capture_timelapse_frame(self) -> None:
        if not self._ensure_capture_open():
            logger.warning("Timelapse skipped: camera did not open")
            return
        with self._cap_lock:
            cap = self._cap
            if cap is None:
                logger.warning("Timelapse skipped: camera did not open")
                return
            ok, frame = cap.read()
        if not ok or frame is None:
            logger.warning("Timelapse skipped: no frame")
            self._release_capture()
            return
        if frame.shape[1] != self.width or frame.shape[0] != self.height:
            frame = cv2.resize(frame, (self.width, self.height))
        self._save_timelapse_if_due(frame)
        with self._lock:
            self._frame = frame
            self._frame_ts = time.time()
        self._release_capture()
