#!/usr/bin/env python3
"""Test MAX98357A I2S speaker on the Pi.

Prerequisites:
  bash scripts/setup_audio.sh && sudo reboot
  PWMA motor wire on GPIO 12 (not 18) — see gpio_config.py

Usage:
  python3 audio_test.py           # play test beep
  python3 audio_test.py --list    # show ALSA devices
  python3 audio_test.py my.wav    # play a WAV file
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from hardware.audio_player import _write_tone_wav


def list_devices() -> int:
    if not shutil.which("aplay"):
        print("aplay not found. Run: sudo apt install alsa-utils", file=sys.stderr)
        return 1
    subprocess.run(["aplay", "-l"], check=False)
    print()
    subprocess.run(["aplay", "-L"], check=False)
    return 0


def make_beep_wav(path: Path, *, freq_hz: float = 440.0, duration_s: float = 0.5) -> None:
    _write_tone_wav(path, freq_hz=freq_hz, duration_s=duration_s)


def play_wav(path: Path, device: str | None) -> int:
    if not shutil.which("aplay"):
        print("aplay not found. Run: sudo apt install alsa-utils", file=sys.stderr)
        return 1
    cmd = ["aplay", "-q"]
    if device:
        cmd.extend(["-D", device])
    cmd.append(str(path))
    print(f"Playing {path} …")
    try:
        subprocess.run(cmd, check=True)
    except subprocess.CalledProcessError as exc:
        print(f"aplay failed (exit {exc.returncode}). Try: python3 tools/audio_test.py --list", file=sys.stderr)
        return exc.returncode
    print("Done.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wav", nargs="?", help="WAV file to play (default: generated beep)")
    parser.add_argument("--list", action="store_true", help="list ALSA playback devices")
    parser.add_argument(
        "-D",
        "--device",
        default=None,
        help='ALSA device (e.g. "hw:0,0" or "plughw:0,0")',
    )
    parser.add_argument("--freq", type=float, default=440.0, help="beep frequency Hz")
    args = parser.parse_args()

    if args.list:
        return list_devices()

    if args.wav:
        path = Path(args.wav)
        if not path.is_file():
            print(f"File not found: {path}", file=sys.stderr)
            return 1
        return play_wav(path, args.device)

    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
        tmp_path = Path(tmp.name)
    try:
        make_beep_wav(tmp_path, freq_hz=args.freq)
        return play_wav(tmp_path, args.device)
    finally:
        tmp_path.unlink(missing_ok=True)


if __name__ == "__main__":
    raise SystemExit(main())
