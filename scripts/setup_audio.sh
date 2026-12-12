#!/usr/bin/env bash
# Enable MAX98357A I2S amp on Raspberry Pi OS (Pi 3B+).
# After running: sudo reboot, then: python3 tools/audio_test.py
set -euo pipefail
REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$REPO_ROOT"
if [ -f /boot/firmware/config.txt ]; then
  CONFIG=/boot/firmware/config.txt
elif [ -f /boot/config.txt ]; then
  CONFIG=/boot/config.txt
else
  echo "Cannot find boot config.txt" >&2
  exit 1
fi

echo "Using $CONFIG"

add_line() {
  local line="$1"
  if grep -qF "$line" "$CONFIG"; then
    echo "  already present: $line"
  else
    echo "  adding: $line"
    echo "$line" | sudo tee -a "$CONFIG" >/dev/null
  fi
}

echo "Enabling I2S + HiFiBerry DAC overlay (standard MAX98357A wiring)..."
add_line "dtparam=i2s=on"
add_line "dtoverlay=hifiberry-dac"

echo "Installing ALSA utilities..."
sudo apt install -y alsa-utils

echo
echo "IMPORTANT — motor wiring change:"
echo "  Move TB6612 PWMA from GPIO 18 (physical pin 12) to GPIO 12 (physical pin 32)."
echo "  motor_test.py already uses PWMA=12 in gpio_config.py."
echo
echo "MAX98357A wiring:"
echo "  VIN  → 5 V buck rail"
echo "  GND  → common ground"
echo "  BCLK → GPIO 18 (pin 12)"
echo "  LRC  → GPIO 19 (pin 35)"
echo "  DIN  → GPIO 21 (pin 40)"
echo "  SD   → 3.3 V (enable amp; leave GAIN unconnected unless you want louder)"
echo
echo "Reboot, then test:"
echo "  aplay -l"
echo "  python3 tools/audio_test.py"
