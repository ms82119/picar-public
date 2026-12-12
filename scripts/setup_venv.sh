#!/bin/bash
# Create venv and install dependencies on Raspberry Pi OS / Debian.
set -euo pipefail
cd "$(dirname "$0")/.."

echo "Installing system GPIO packages (apt)..."
sudo apt install -y python3-venv python3-lgpio python3-gpiozero

echo "Creating venv (with system site-packages so lgpio is available)..."
python3 -m venv .venv --system-site-packages

# shellcheck disable=SC1091
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt

echo
echo "Done. Activate with:"
echo "  source .venv/bin/activate"
python3 -c "import lgpio, gpiozero, flask; print('lgpio, gpiozero, flask OK')"
