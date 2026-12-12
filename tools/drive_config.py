#!/usr/bin/env python3
"""View or change saved motor direction mapping.

Examples:
  python3 tools/drive_config.py
  python3 tools/drive_config.py --invert-linear on
  python3 tools/drive_config.py --invert-left off --invert-right on

Restart robot-agent (or motor_test.py) after changing settings.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from hardware.drive_config import CONFIG_PATH, DEFAULTS, load, set_option  # noqa: E402


def _parse_bool(raw: str) -> bool:
    value = raw.strip().lower()
    if value in {"1", "true", "on", "yes", "y"}:
        return True
    if value in {"0", "false", "off", "no", "n"}:
        return False
    raise argparse.ArgumentTypeError(f"expected on/off, got {raw!r}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Configure PiCar motor direction mapping")
    parser.add_argument("--invert-linear", type=_parse_bool, metavar="on|off")
    parser.add_argument("--invert-angular", type=_parse_bool, metavar="on|off")
    parser.add_argument("--invert-left", type=_parse_bool, metavar="on|off")
    parser.add_argument("--invert-right", type=_parse_bool, metavar="on|off")
    args = parser.parse_args()

    changed = False
    for key, arg in (
        ("invert_linear", args.invert_linear),
        ("invert_angular", args.invert_angular),
        ("invert_left", args.invert_left),
        ("invert_right", args.invert_right),
    ):
        if arg is not None:
            set_option(key, arg)
            changed = True

    cfg = load()
    print(f"Config file: {CONFIG_PATH}")
    for key in DEFAULTS:
        mark = " (default)" if cfg[key] == DEFAULTS[key] and not CONFIG_PATH.is_file() else ""
        print(f"  {key}: {cfg[key]}{mark}")

    if changed:
        print("\nRestart robot-agent for changes to take effect:")
        print("  bash scripts/run_agent.sh")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
