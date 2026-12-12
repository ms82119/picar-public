#!/usr/bin/env python3
"""Interactive, local keyboard diagnostics. Stop robot-agent before use."""

from __future__ import annotations

import argparse
from contextlib import ExitStack
import os
import select
import signal
import sys
import termios
import time
import tty

POLL_S = 0.02
MOTOR_HOLD_S = 0.15
SERVO_HOLD_S = 0.15
SERVO_REPEAT_S = 0.06
ESCAPE_S = 0.15
MAX_ESCAPE_BYTES = 32

DRIVE_KEYS = {
    b" ": "forward", b"w": "forward", b"s": "reverse",
    b"q": "turn_left", b"e": "turn_right",
}


class Keyboard:
    """Consume terminal input without buffered reads or blocking escape drains."""

    def __init__(self, fd: int) -> None:
        self.fd = fd
        self.escape: bytearray | None = None
        self.escape_deadline = 0.0

    def read(self) -> bytes | None:
        if self.escape is not None and time.monotonic() >= self.escape_deadline:
            return b""  # ambiguous/incomplete input: exit stopped
        if not select.select([self.fd], [], [], POLL_S)[0]:
            return None
        ch = os.read(self.fd, 1)
        if not ch or ch in (b"\x03", b"\x04"):
            return b""
        if self.escape is not None:
            if time.monotonic() >= self.escape_deadline:
                return b""
            self.escape.extend(ch)
            if len(self.escape) == 1:
                if ch not in (b"[", b"O"):
                    return b""  # never treat an Alt/unknown suffix as motion
            elif 0x40 <= ch[0] <= 0x7e:
                seq, self.escape = bytes(self.escape), None
                if seq in (b"[200~", b"[201~"):
                    return b""  # never drive from bracketed paste
            elif len(self.escape) >= MAX_ESCAPE_BYTES or not 0x20 <= ch[0] <= 0x3f:
                return b""
            return b"?"  # stop/cancel; arrow suffixes are not movement keys
        if ch == b"\x1b":
            self.escape = bytearray()
            self.escape_deadline = time.monotonic() + ESCAPE_S
            return b"?"
        return ch.lower()


def _init_servos(cleanup: ExitStack):
    # The motors-only path must not import smbus2 or any servo module.
    from hardware.pca9685 import Pca9685
    from hardware.servos import CameraServos
    from servo_config import PAN_CHANNEL, PAN_STEP, TILT_CHANNEL, TILT_STEP

    pca = Pca9685()
    cleanup.callback(pca.close)
    # Register both releases BEFORE the servo constructor can energize either.
    cleanup.callback(pca.release, PAN_CHANNEL)
    cleanup.callback(pca.release, TILT_CHANNEL)
    servos = CameraServos(pca)
    cleanup.callback(servos.close)
    return servos, {
        b"r": (servos.nudge_tilt, TILT_STEP),
        b"f": (servos.nudge_tilt, -TILT_STEP),
        b"a": (servos.nudge_pan, -PAN_STEP),
        b"d": (servos.nudge_pan, PAN_STEP),
    }


def _init_drive(cleanup: ExitStack):
    # The servos-only path must not import gpiozero or initialize drive GPIO.
    from hardware.drive import Drive

    drive = Drive()
    cleanup.callback(drive.close)
    drive.stop()
    return drive


def _run_keys(keys: Keyboard, drive, servos, servo_actions: dict) -> None:
    active_drive = None
    active_servo = None
    drive_until = servo_until = next_servo = 0.0
    last_status = ""

    while True:
        now = time.monotonic()
        if active_drive is not None and now >= drive_until:
            drive.stop()
            active_drive = None
        ch = keys.read()
        now = time.monotonic()
        if active_drive is not None and now >= drive_until:
            drive.stop()
            active_drive = None
        if ch == b"":
            return

        action = DRIVE_KEYS.get(ch) if drive is not None else None
        if action is not None:
            active_servo = None
            if active_drive != action:
                if active_drive is not None:
                    drive.stop()
                getattr(drive, action)()
                active_drive = action
            drive_until = now + MOTOR_HOLD_S
            # No serial/terminal output or I2C writes while motors are active.
            continue

        if ch is not None:
            if active_drive is not None:
                drive.stop()
                active_drive = None
            if ch in servo_actions:
                servo_until = now + SERVO_HOLD_S
                if active_servo != ch:
                    active_servo = ch
                    next_servo = now
            else:
                active_servo = None

        if active_drive is None:
            if active_servo is not None:
                if now >= servo_until:
                    active_servo = None
                elif now >= next_servo:
                    fn, delta = servo_actions[active_servo]
                    fn(delta)
                    next_servo = now + SERVO_REPEAT_S
            if servos is not None:
                status = f"tilt {servos.tilt_deg:.0f}°  pan {servos.pan_deg:.0f}°"
                if status != last_status:
                    print(f"\r{status}   ", end="", flush=True)
                    last_status = status


def _quiet_exit(_signum, _frame) -> None:
    raise KeyboardInterrupt


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--motors-only", action="store_true", help="skip servo/I²C setup")
    modes.add_argument("--servos-only", action="store_true", help="skip motor GPIO setup")
    args = parser.parse_args(argv)

    if not sys.stdin.isatty():
        print("A terminal is required (for SSH, allocate a TTY).", file=sys.stderr)
        return 2
    fd = sys.stdin.fileno()
    title = "Motor test" if args.motors_only else (
        "Servo test" if args.servos_only else "Motor + servo test"
    )

    try:
        with ExitStack() as cleanup:
            old = termios.tcgetattr(fd)
            for signum in (signal.SIGHUP, signal.SIGTERM):
                previous = signal.signal(signum, _quiet_exit)
                cleanup.callback(signal.signal, signum, previous)
            cleanup.callback(termios.tcsetattr, fd, termios.TCSAFLUSH, old)
            print(f"{title} (keyboard)")
            print("Stop robot-agent and other diagnostics before using this test.")
            if not args.servos_only:
                print("  W/Space = forward, S = reverse, Q/E = turn. Raise the wheels.")
            if not args.motors_only:
                print("  R/F = tilt, A/D = pan. Clear the mount before powering it.")
            print("  Ctrl+C = quit. Tap keys; do not paste into this terminal.", flush=True)

            servos, servo_actions = (None, {}) if args.motors_only else _init_servos(cleanup)
            drive = None if args.servos_only else _init_drive(cleanup)
            # Flush keys typed while hardware was initializing.
            tty.setcbreak(fd, termios.TCSAFLUSH)
            _run_keys(Keyboard(fd), drive, servos, servo_actions)
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        print(f"\nDiagnostic failed: {exc}", file=sys.stderr)
        return 1

    print("\nDiagnostic ended.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
