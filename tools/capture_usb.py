#!/usr/bin/env python3
"""Capture a still from a USB (UVC) webcam using v4l2-ctl."""

from __future__ import annotations

import argparse
import subprocess
import sys
from datetime import datetime
from pathlib import Path


def run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, check=False, text=True, capture_output=True)


def list_devices() -> None:
    result = run(["v4l2-ctl", "--list-devices"])
    print((result.stdout or result.stderr or "").strip())


def capture(device: str, output_dir: Path, width: int, height: int) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = output_dir / f"{stamp}_usb.jpg"

    fmt = run(
        [
            "v4l2-ctl",
            "-d",
            device,
            f"--set-fmt-video=width={width},height={height},pixelformat=MJPG",
        ]
    )
    if fmt.returncode != 0:
        print((fmt.stderr or fmt.stdout or "Failed to set format").strip())
        sys.exit(fmt.returncode)

    # Grab a couple of frames so auto-exposure can settle, keep the last.
    tmp = output_dir / f".{stamp}_usb_raw.mjpg"
    stream = run(
        [
            "v4l2-ctl",
            "-d",
            device,
            "--stream-mmap",
            "--stream-count=5",
            f"--stream-to={tmp}",
        ]
    )
    if stream.returncode != 0 or not tmp.exists() or tmp.stat().st_size == 0:
        print((stream.stderr or stream.stdout or "Capture failed").strip())
        tmp.unlink(missing_ok=True)
        sys.exit(stream.returncode or 1)

    # MJPG stream is concatenated JPEGs; extract the last complete frame.
    data = tmp.read_bytes()
    tmp.unlink(missing_ok=True)
    soi = data.rfind(b"\xff\xd8")
    eoi = data.rfind(b"\xff\xd9")
    if soi < 0 or eoi < soi:
        print("Could not find a JPEG frame in the stream.")
        sys.exit(1)

    path.write_bytes(data[soi : eoi + 2])
    print(f"Saved: {path.resolve()}")
    return path


def main() -> None:
    parser = argparse.ArgumentParser(description="Capture a still from a USB camera")
    parser.add_argument(
        "-d",
        "--device",
        default="/dev/video0",
        help="V4L2 device (default: /dev/video0)",
    )
    parser.add_argument(
        "-o",
        "--output-dir",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "captures",
    )
    parser.add_argument("--width", type=int, default=1280)
    parser.add_argument("--height", type=int, default=720)
    parser.add_argument("--list", action="store_true", help="List V4L2 devices")
    args = parser.parse_args()

    if args.list:
        list_devices()
        return

    capture(args.device, args.output_dir, args.width, args.height)


if __name__ == "__main__":
    main()
