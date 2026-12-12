#!/usr/bin/env python3
"""Test WS2812 status LED strip.

Wiring (see README):
  Din  → GPIO 10 (physical pin 19)
  +5V  → 5 V buck rail (not Pi 5 V pin)
  GND  → common ground

On the Pi, rpi_ws281x needs root for DMA:
  sudo .venv/bin/python3 tools/led_test.py
  sudo .venv/bin/python3 tools/led_test.py --cycle
"""

from __future__ import annotations

import argparse
import sys
import time

from tools._bootstrap import bootstrap

bootstrap()

from hardware.status_led import Status, StatusLED, demo_cycle


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--cycle",
        action="store_true",
        help="cycle through all status patterns",
    )
    parser.add_argument(
        "--status",
        choices=[s.value for s in Status if s != Status.OFF],
        default="ready",
        help="show one status (default: ready)",
    )
    args = parser.parse_args()

    try:
        leds = StatusLED()
    except ImportError as exc:
        print(exc, file=sys.stderr)
        return 1
    except RuntimeError as exc:
        print(f"LED init failed: {exc}", file=sys.stderr)
        print("Try running with sudo.", file=sys.stderr)
        return 1

    try:
        if args.cycle:
            print("Cycling status patterns (Ctrl+C to stop)…")
            while True:
                demo_cycle(leds)
        else:
            status = Status(args.status)
            print(f"Showing status: {status.value} (Ctrl+C to stop)")
            leds.set_status(status)
            while True:
                leds.tick()
                time.sleep(0.05)
    except KeyboardInterrupt:
        pass
    finally:
        leds.close()
        print("\nLEDs off.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
