#!/usr/bin/env bash
# Start PiCar robot-agent (drive + camera + WebSocket API).
# Status LEDs need DMA access — if LEDs stay off, run: sudo bash scripts/run_agent.sh
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ -f .venv/bin/activate ]]; then
  # shellcheck disable=SC1091
  source .venv/bin/activate
fi
exec python3 -m robot_agent.main "$@"
