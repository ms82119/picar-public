#!/usr/bin/env python3
"""PCA9685 wiring diagnostic — run with a multimeter handy.

  python3 tools/pca9685_diag.py

Checks I2C, chip wake state, and PWM register writes.
Prints multimeter steps for power, OE, and signal pins.
"""

from __future__ import annotations

import sys

from tools._bootstrap import bootstrap

bootstrap()

from hardware.pca9685 import Pca9685
from servo_config import PCA9685_ADDRESS


def main() -> int:
    print("PCA9685 diagnostic")
    print("=" * 50)

    try:
        pca = Pca9685()
    except OSError as exc:
        print(f"FAIL: cannot open I2C / PCA9685: {exc}")
        print("  Run: i2cdetect -y 1  (expect 40 at address 0x40)")
        return 1

    m1 = pca.read_mode1()
    sleeping = bool(m1 & 0x10)
    print(f"I2C OK  address=0x{PCA9685_ADDRESS:02x}")
    print(f"MODE1=0x{m1:02x}  sleep={'YES — was broken, should be fixed now' if sleeping else 'no'}")

    pca.set_pulse_us(0, 1500)
    off = pca.read_channel_off(0)
    print(f"Channel 0 pulse set to 1500 µs → register OFF count = {off} (expect ~307)")

    if off < 50 or off > 600:
        print("  WARN: OFF count looks wrong — PWM registers may not be updating")
    else:
        print("  OK: chip is accepting PWM commands")

    pca.close()

    print()
    print("Multimeter checks (power OFF unless noted)")
    print("-" * 50)
    print("1. V+ screw to GND screw ........... expect ~5.0 V (battery/buck ON)")
    print("2. VCC pin to GND ................. expect ~3.3 V (Pi ON)")
    print("3. OE pin to GND .................. expect 0 V (must be tied to GND)")
    print("   If OE floats or reads ~3 V, outputs are DISABLED.")
    print("4. On channel-0 header, V+ to GND . expect ~5 V")
    print("5. Signal pin (PWM) to GND ........ expect ~0.7–1.5 V DC")
    print("   (meter averages the 50 Hz PWM; 0 V = no signal)")
    print()
    print("Servo plug on each 3-pin row (check board silkscreen order):")
    print("  brown → GND   red → V+   yellow → PWM/signal")
    print()
    print("Then test one servo:")
    print("  python3 tools/servo_test.py --channel 14")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
