"""Discover the USB (UVC) camera V4L2 device node."""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

logger = logging.getLogger(__name__)

DEFAULT_CAMERA_DEVICE = "/dev/video0"
# Pi 3B+ LAN is hub 1-1 port 1 (0424:2514 → lan78xx). Never power-cycle that port.
_CAMERA_HUB = "1-1"
_ETHERNET_PORT = "1"


def _has_video_capture(device: str) -> bool:
    try:
        result = subprocess.run(
            ["v4l2-ctl", "-d", device, "--info"],
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError:
        return Path(device).exists()
    text = result.stdout or ""
    return result.returncode == 0 and "Video Capture" in text


def _opencv_can_capture(device: str) -> bool:
    try:
        import cv2
    except ImportError:
        return Path(device).exists()

    cap = cv2.VideoCapture(device, cv2.CAP_V4L2)
    if not cap.isOpened() and device.startswith("/dev/video"):
        try:
            index = int(device.replace("/dev/video", ""))
        except ValueError:
            index = -1
        cap = cv2.VideoCapture(index, cv2.CAP_V4L2)
    if not cap.isOpened():
        return False
    ok, frame = cap.read()
    cap.release()
    return bool(ok and frame is not None)


def find_uvc_camera_device(*, probe_capture: bool = True) -> str | None:
    """Return the first UVC capture node, or None.

    probe_capture opens the device with OpenCV. Skip that while the camera hub
    already owns /dev/videoN — a second open resets cheap UVC cameras.
    """
    v4l_dir = Path("/sys/class/video4linux")
    if not v4l_dir.is_dir():
        return None

    def _node_num(path: Path) -> int:
        try:
            return int(path.name.replace("video", ""))
        except ValueError:
            return 9999

    for node in sorted(v4l_dir.glob("video*"), key=_node_num):
        driver_link = node / "device" / "driver"
        if not driver_link.exists():
            continue
        if driver_link.resolve().name != "uvcvideo":
            continue
        device = f"/dev/{node.name}"
        if not _has_video_capture(device):
            continue
        if probe_capture and not _opencv_can_capture(device):
            continue
        return device
    return None


def resolve_camera_device(preferred: str | None = None) -> str:
    """Pick camera device: env override, explicit preferred, UVC auto-detect, then default."""
    env = os.environ.get("PICAR_CAMERA_DEVICE", "").strip()
    if env:
        return env
    if preferred and preferred != DEFAULT_CAMERA_DEVICE and Path(preferred).exists():
        return preferred
    found = find_uvc_camera_device()
    if found:
        return found
    if preferred and Path(preferred).exists():
        return preferred
    return DEFAULT_CAMERA_DEVICE


def cycle_camera_usb_port(*, hold_off_s: float = 4.0) -> bool:
    """Power-cycle the USB port that has (or last had) the UVC camera.

    Uses uhubctl on the Pi's SMSC hub. Skips the ethernet hub port.
    """
    uhubctl = shutil.which("uhubctl")
    if not uhubctl:
        return False
    try:
        listed = subprocess.run(
            [uhubctl],
            capture_output=True,
            text=True,
            check=False,
            timeout=8,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    if listed.returncode != 0:
        return False

    current_hub: str | None = None
    targets: list[tuple[str, str]] = []
    hub_re = re.compile(r"Current status for hub (\S+)")
    port_re = re.compile(
        r"\s+Port (\d+):.*\bconnect\b(?:.*\[(32e4:8430|[^\]]*)\])?",
        re.IGNORECASE,
    )
    for line in listed.stdout.splitlines():
        hub_match = hub_re.match(line)
        if hub_match:
            current_hub = hub_match.group(1)
            continue
        port_match = port_re.match(line)
        if not port_match or current_hub != _CAMERA_HUB:
            continue
        port = port_match.group(1)
        if port == _ETHERNET_PORT:
            continue
        ident = (port_match.group(2) or "").strip()
        if ident.startswith("0424:"):
            continue
        targets.append((current_hub, port))

    if not targets:
        return False

    delay = max(1, int(hold_off_s))
    cycled = False
    for hub, port in targets:
        try:
            result = subprocess.run(
                [uhubctl, "-l", hub, "-p", port, "-a", "cycle", "-d", str(delay)],
                capture_output=True,
                text=True,
                check=False,
                timeout=delay + 10,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            logger.warning("USB port cycle failed for hub %s port %s: %s", hub, port, exc)
            continue
        if result.returncode == 0:
            logger.info("Cycled USB power on hub %s port %s", hub, port)
            cycled = True
        else:
            err = (result.stderr or result.stdout or "uhubctl failed").strip()
            logger.warning("USB port cycle failed for hub %s port %s: %s", hub, port, err)
    if cycled:
        time.sleep(1.5)
    return cycled
