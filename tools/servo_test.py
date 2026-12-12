#!/usr/bin/env python3
"""Find PCA9685 channels and test tilt/pan servos.

Finding channel 0 on the board
------------------------------
Along the long edge of the PCA9685 there are rows of 3-pin headers (PWM / V+ / GND).
Small numbers **0–15** are printed on the PCB next to each row — that is the channel.

If labels are hard to read, use --find with ONE servo plugged in:

  python3 tools/servo_test.py --find

The script wiggles each channel in turn; note which number moves your servo.

Then set TILT_CHANNEL and PAN_CHANNEL in servo_config.py (defaults: 14 and 15).

Examples:

  python3 tools/servo_test.py --find
  python3 tools/servo_test.py --channel 14
  python3 tools/servo_test.py
"""

from __future__ import annotations

import argparse
import select
import sys
import termios
import time
import tty

from tools._bootstrap import bootstrap

bootstrap()

from hardware.pca9685 import Pca9685
from servo_config import (
    PAN_CHANNEL,
    PAN_MAX,
    PAN_MIN,
    PAN_START,
    PAN_STEP,
    TILT_CHANNEL,
    TILT_MAX,
    TILT_MIN,
    TILT_START,
    TILT_STEP,
    pan_pulse_us,
    tilt_pulse_us,
)

CENTER_US = 1500
WIGGLE_LOW_US = 1300
WIGGLE_HIGH_US = 1700
WIGGLE_HOLD_S = 0.6
FIND_PAUSE_S = 1.0
POLL_S = 0.02
SERVO_HOLD_S = 0.15
SERVO_REPEAT_S = 0.06


def wiggle(driver: Pca9685, channel: int) -> None:
    for pulse in (CENTER_US, WIGGLE_HIGH_US, CENTER_US, WIGGLE_LOW_US, CENTER_US):
        driver.set_pulse_us(channel, pulse)
        time.sleep(WIGGLE_HOLD_S)


def run_find(driver: Pca9685, start: int, end: int) -> None:
    print("Channel finder")
    print("==============")
    print("Plug in ONE servo only. Each channel will wiggle in turn.")
    print("Watch which channel number moves the servo.")
    print()
    for channel in range(start, end + 1):
        input(f"Press Enter to wiggle channel {channel}… ")
        print(f"  → channel {channel}")
        wiggle(driver, channel)
        time.sleep(FIND_PAUSE_S)
    print()
    print("Done. Update TILT_CHANNEL / PAN_CHANNEL in servo_config.py if needed.")


def run_channel(driver: Pca9685, channel: int) -> None:
    print(f"Wiggling channel {channel} only (Ctrl+C to stop)")
    try:
        while True:
            wiggle(driver, channel)
    except KeyboardInterrupt:
        print("\nStopped.")


def run_interactive(driver: Pca9685, fd: int) -> None:
    tilt = float(TILT_START)
    pan = float(PAN_START)
    print("Interactive servo test (PCA9685)")
    print(f"  Hold R / F  → tilt up / down {TILT_STEP}°")
    print(f"  Hold A / D  → pan left / right {PAN_STEP}°")
    print("  Q to quit")
    print()

    def apply() -> None:
        driver.set_pulse_us(TILT_CHANNEL, tilt_pulse_us(tilt))
        driver.set_pulse_us(PAN_CHANNEL, pan_pulse_us(pan))
        print(
            f"\r  tilt {tilt:5.1f}° ({tilt_pulse_us(tilt)} µs)  "
            f"pan {pan:5.1f}° ({pan_pulse_us(pan)} µs)   ",
            end="",
            flush=True,
        )

    def nudge_tilt(delta: float) -> None:
        nonlocal tilt
        tilt = max(TILT_MIN, min(TILT_MAX, tilt + delta))
        apply()

    def nudge_pan(delta: float) -> None:
        nonlocal pan
        pan = max(PAN_MIN, min(PAN_MAX, pan + delta))
        apply()

    servo_actions = {
        "tilt_up": (nudge_tilt, TILT_STEP),
        "tilt_down": (nudge_tilt, -TILT_STEP),
        "pan_left": (nudge_pan, -PAN_STEP),
        "pan_right": (nudge_pan, PAN_STEP),
    }

    apply()
    servo_state: str | None = None
    last_servo_key_at = 0.0
    last_servo_nudge_at = 0.0
    try:
        while True:
            now = time.monotonic()
            ready, _, _ = select.select([fd], [], [], POLL_S)
            key: str | None = None
            if ready:
                ch = sys.stdin.read(1)
                if ch in ("q", "Q", "\x03"):
                    break
                if ch in ("r", "R"):
                    key = "tilt_up"
                elif ch in ("f", "F"):
                    key = "tilt_down"
                elif ch in ("a", "A"):
                    key = "pan_left"
                elif ch in ("d", "D"):
                    key = "pan_right"

            if key in servo_actions:
                last_servo_key_at = now
                if servo_state != key:
                    servo_state = key
                    fn, delta = servo_actions[key]
                    fn(delta)
                    last_servo_nudge_at = now
            elif servo_state is not None and (now - last_servo_key_at) >= SERVO_HOLD_S:
                servo_state = None
            elif (
                servo_state is not None
                and (now - last_servo_nudge_at) >= SERVO_REPEAT_S
            ):
                fn, delta = servo_actions[servo_state]
                fn(delta)
                last_servo_nudge_at = now
    except KeyboardInterrupt:
        pass
    finally:
        print("\nBye.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--find",
        action="store_true",
        help="wiggle channels one at a time to identify which header is which",
    )
    parser.add_argument("--channel", type=int, metavar="N", help="wiggle only channel N (0–15)")
    parser.add_argument("--start", type=int, default=0, help="first channel for --find (default 0)")
    parser.add_argument("--end", type=int, default=15, help="last channel for --find (default 15)")
    args = parser.parse_args()

    try:
        driver = Pca9685()
    except OSError as exc:
        print(f"Cannot open I2C bus / PCA9685: {exc}", file=sys.stderr)
        print("Check wiring and: i2cdetect -y 1  (expect 40)", file=sys.stderr)
        return 1

    try:
        if args.find:
            run_find(driver, args.start, args.end)
        elif args.channel is not None:
            run_channel(driver, args.channel)
        else:
            fd = sys.stdin.fileno()
            old = termios.tcgetattr(fd)
            try:
                tty.setcbreak(fd)
                run_interactive(driver, fd)
            finally:
                termios.tcsetattr(fd, termios.TCSADRAIN, old)
    finally:
        driver.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
