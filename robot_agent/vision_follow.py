"""ArUco marker follow — closed-loop vision on Pi."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, Any

import cv2
import numpy as np

if TYPE_CHECKING:
    from hardware.camera_hub import CameraHub
    from robot_agent.state import RobotState

logger = logging.getLogger(__name__)

ARUCO_DICTIONARY = "DICT_4X4_50"
LOOP_INTERVAL_S = 0.1


@dataclass
class VisionConfig:
    marker_id: int = 0
    linear: float = 0.25
    max_angular: float = 0.45
    k_p: float = 1.2
    process_width: int = 320
    drive_ttl_ms: int = 400
    lost_behavior: str = "stop"  # stop | spin
    spin_angular: float = 0.35


@dataclass
class VisionRuntimeStatus:
    active: bool = False
    marker_found: bool = False
    marker_id: int | None = None
    offset_x: float = 0.0
    linear: float = 0.0
    angular: float = 0.0
    fps: float = 0.0
    markers_seen: list[int] = field(default_factory=list)
    last_error: str | None = None


def _create_aruco() -> tuple[Any, Any, Any | None]:
    dict_id = getattr(cv2.aruco, ARUCO_DICTIONARY)
    aruco_dict = cv2.aruco.getPredefinedDictionary(dict_id)
    params = cv2.aruco.DetectorParameters()
    # Slightly relaxed defaults help re-acquire after the marker leaves frame.
    params.adaptiveThreshWinSizeMin = 3
    params.adaptiveThreshWinSizeMax = 23
    params.minMarkerPerimeterRate = 0.02
    params.maxMarkerPerimeterRate = 4.0
    if hasattr(cv2.aruco, "CORNER_REFINE_SUBPIX"):
        params.cornerRefinementMethod = cv2.aruco.CORNER_REFINE_SUBPIX
    detector = None
    if hasattr(cv2.aruco, "ArucoDetector"):
        detector = cv2.aruco.ArucoDetector(aruco_dict, params)
    return aruco_dict, params, detector


def _detect_markers(
    gray: np.ndarray,
    aruco_dict: Any,
    params: Any,
    detector: Any | None,
) -> tuple[list[np.ndarray], np.ndarray | None]:
    if detector is not None:
        corners, ids, _rejected = detector.detectMarkers(gray)
    else:
        corners, ids, _rejected = cv2.aruco.detectMarkers(gray, aruco_dict, parameters=params)
    if ids is None or len(ids) == 0:
        return [], None
    return list(corners), ids


class VisionFollowController:
    def __init__(self, camera: CameraHub, state: RobotState) -> None:
        self._camera = camera
        self._state = state
        self._config = VisionConfig()
        self._status = VisionRuntimeStatus()
        self._task: asyncio.Task | None = None
        self._debug_jpeg: bytes | None = None
        self._lock = asyncio.Lock()
        self._aruco_dict, self._aruco_params, self._aruco_detector = _create_aruco()
        self._clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
        self._last_loop_at = 0.0
        self._lost_frames = 0

    @property
    def is_active(self) -> bool:
        return self._status.active

    def get_config(self) -> dict[str, Any]:
        return asdict(self._config)

    def set_config(self, updates: dict[str, Any]) -> dict[str, Any]:
        cfg = self._config
        if "marker_id" in updates:
            cfg.marker_id = int(updates["marker_id"])
        if "linear" in updates:
            cfg.linear = max(0.0, min(0.5, float(updates["linear"])))
        if "max_angular" in updates:
            cfg.max_angular = max(0.1, min(1.0, float(updates["max_angular"])))
        if "k_p" in updates:
            cfg.k_p = max(0.1, min(3.0, float(updates["k_p"])))
        if "process_width" in updates:
            cfg.process_width = max(160, min(640, int(updates["process_width"])))
        if "drive_ttl_ms" in updates:
            cfg.drive_ttl_ms = max(200, min(2000, int(updates["drive_ttl_ms"])))
        if "lost_behavior" in updates:
            behavior = str(updates["lost_behavior"]).lower()
            if behavior in ("stop", "spin"):
                cfg.lost_behavior = behavior
        if "spin_angular" in updates:
            cfg.spin_angular = max(0.1, min(0.8, float(updates["spin_angular"])))
        return self.get_config()

    def get_status(self) -> dict[str, Any]:
        return {
            **asdict(self._status),
            "config": self.get_config(),
            "dictionary": ARUCO_DICTIONARY,
            "mode": "aruco_follow",
        }

    def get_debug_jpeg(self) -> bytes | None:
        return self._debug_jpeg

    def _publish_debug_jpeg(self, overlay: np.ndarray) -> None:
        ok, buf = cv2.imencode(".jpg", overlay, [int(cv2.IMWRITE_JPEG_QUALITY), 75])
        if ok:
            self._debug_jpeg = buf.tobytes()

    def _publish_debug_placeholder(self, message: str) -> None:
        overlay = np.zeros((180, 320, 3), dtype=np.uint8)
        cv2.putText(
            overlay,
            message[:44],
            (8, 90),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.45,
            (200, 200, 200),
            1,
            cv2.LINE_AA,
        )
        self._publish_debug_jpeg(overlay)

    async def start(self) -> None:
        async with self._lock:
            if self._status.active:
                return
            self._status = VisionRuntimeStatus(active=True)
            self._last_loop_at = time.monotonic()
            self._lost_frames = 0
            self._publish_debug_placeholder("Starting…")
            self._camera.set_vision_active(True)
            self._camera.hold_awake(60.0)
            self._task = asyncio.create_task(self._loop(), name="vision-follow")

    async def stop(self) -> None:
        async with self._lock:
            if not self._status.active and self._task is None:
                return
            self._status.active = False
            task = self._task
            self._task = None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        self._state.stop_motors()
        self._camera.set_vision_active(False)
        # Keep the USB camera open so UVC autofocus/exposure stay as the user set them.
        self._status.marker_found = False
        self._status.linear = 0.0
        self._status.angular = 0.0
        self._debug_jpeg = None
        logger.info("Vision follow stopped")

    async def _loop(self) -> None:
        try:
            while self._status.active:
                started = time.monotonic()
                try:
                    await asyncio.to_thread(self._process_once)
                except Exception as exc:
                    logger.exception("Vision loop error")
                    self._status.last_error = str(exc)
                    self._state.stop_motors()
                elapsed = time.monotonic() - started
                await asyncio.sleep(max(0.0, LOOP_INTERVAL_S - elapsed))
        except asyncio.CancelledError:
            self._state.stop_motors()
            raise

    def _find_target_marker(
        self,
        frame: np.ndarray,
        marker_id: int,
        widths: list[int],
    ) -> tuple[bool, list[int], np.ndarray | None, float, np.ndarray]:
        h, w = frame.shape[:2]
        markers_seen: list[int] = []
        target_corners: np.ndarray | None = None
        proc_w = widths[0]
        proc_h = max(1, int(h * (proc_w / max(w, 1))))
        overlay = np.zeros((proc_h, proc_w, 3), dtype=np.uint8)

        for proc_w in widths:
            proc_h = max(1, int(h * (proc_w / max(w, 1))))
            small = cv2.resize(frame, (proc_w, proc_h), interpolation=cv2.INTER_AREA)
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            gray = self._clahe.apply(gray)
            corners, ids = _detect_markers(
                gray, self._aruco_dict, self._aruco_params, self._aruco_detector
            )
            overlay = small.copy()
            markers_seen = []
            target_corners = None
            if ids is not None:
                markers_seen = [int(x) for x in ids.flatten().tolist()]
                cv2.aruco.drawDetectedMarkers(overlay, corners, ids)
                for i, mid in enumerate(markers_seen):
                    if mid == marker_id:
                        target_corners = corners[i]
                        break
            if target_corners is not None:
                break

        offset_x = 0.0
        if target_corners is not None:
            pts = target_corners.reshape(-1, 2)
            cx = float(np.mean(pts[:, 0]))
            offset_x = (cx - (proc_w / 2.0)) / (proc_w / 2.0)
            offset_x = max(-1.0, min(1.0, offset_x))
            cv2.circle(overlay, (int(cx), int(np.mean(pts[:, 1]))), 6, (0, 255, 0), -1)
            cv2.line(
                overlay,
                (proc_w // 2, 0),
                (proc_w // 2, proc_h),
                (255, 255, 0),
                1,
            )

        marker_found = target_corners is not None
        return marker_found, markers_seen, target_corners, offset_x, overlay

    def _process_once(self) -> None:
        frame = self._camera.get_frame()
        if frame is None:
            self._status.marker_found = False
            self._status.last_error = "no camera frame"
            self._publish_debug_placeholder("Waiting for camera…")
            return

        cfg = self._config
        h, w = frame.shape[:2]
        widths = [cfg.process_width]
        if self._lost_frames > 3:
            widths.append(min(640, w))
        if self._lost_frames > 10 and w > widths[-1]:
            widths.append(min(960, w))

        marker_found, markers_seen, _target_corners, offset_x, overlay = self._find_target_marker(
            frame, cfg.marker_id, widths
        )

        linear = 0.0
        angular = 0.0
        if marker_found:
            self._lost_frames = 0
            angular = max(-cfg.max_angular, min(cfg.max_angular, offset_x * cfg.k_p))
            linear = cfg.linear
        else:
            self._lost_frames += 1
            if cfg.lost_behavior == "spin":
                angular = cfg.spin_angular
                linear = 0.0

        if self._status.active:
            self._state.apply_drive(linear, angular, ttl_ms=cfg.drive_ttl_ms)

        now = time.monotonic()
        dt = now - self._last_loop_at
        self._last_loop_at = now
        if dt > 0:
            self._status.fps = round(1.0 / dt, 1)

        self._status.marker_found = marker_found
        self._status.marker_id = cfg.marker_id if marker_found else None
        self._status.offset_x = round(offset_x, 3)
        self._status.linear = round(linear, 3)
        self._status.angular = round(angular, 3)
        self._status.markers_seen = markers_seen
        self._status.last_error = None

        if marker_found:
            label = f"id={cfg.marker_id} found"
            color = (0, 255, 0)
        else:
            seen = ",".join(str(x) for x in markers_seen) if markers_seen else "none"
            label = f"id={cfg.marker_id} lost · seen={seen}"
            color = (0, 0, 255)
        cv2.putText(
            overlay,
            label,
            (8, 20),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.5,
            color,
            2,
            cv2.LINE_AA,
        )
        self._publish_debug_jpeg(overlay)
