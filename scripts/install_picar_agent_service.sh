#!/usr/bin/env bash
# Install picar-agent as a systemd service (survives SSH disconnect).
#
# Default: user service + linger (no login required).
#   bash scripts/install_picar_agent_service.sh
#
# With status LEDs (WS2812 needs root for DMA):
#   bash scripts/install_picar_agent_service.sh --root
#
# After code updates:
#   git pull && systemctl --user restart picar-agent
#   # or, if installed with --root:
#   git pull && sudo systemctl restart picar-agent
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
MODE=user
START=1

usage() {
  sed -n '2,14p' "$0"
  exit "${1:-0}"
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --root) MODE=root; shift ;;
    --user) MODE=user; shift ;;
    --no-start) START=0; shift ;;
    -h|--help) usage 0 ;;
    *) echo "Unknown option: $1" >&2; usage 1 ;;
  esac
done

if [[ ! -x "$REPO_ROOT/scripts/run_agent.sh" ]]; then
  echo "Missing $REPO_ROOT/scripts/run_agent.sh" >&2
  exit 1
fi
if [[ ! -x "$REPO_ROOT/.venv/bin/python3" ]]; then
  echo "Missing venv at $REPO_ROOT/.venv — run: bash scripts/setup_venv.sh" >&2
  exit 1
fi

install_user_service() {
  local unit_dir="$HOME/.config/systemd/user"
  local log_dir="${XDG_STATE_HOME:-$HOME/.local/state}/picar-agent"
  mkdir -p "$unit_dir" "$log_dir"
  sed -e "s|@REPO_ROOT@|$REPO_ROOT|g" -e "s|@LOG_DIR@|$log_dir|g" \
    "$REPO_ROOT/scripts/picar-agent.service" >"$unit_dir/picar-agent.service"
  if ! loginctl show-user "$USER" -p Linger --value 2>/dev/null | grep -qx yes; then
    echo "Enabling linger for $USER (service runs without an SSH login)..."
    if ! sudo loginctl enable-linger "$USER"; then
      echo "Warning: could not enable linger — run: sudo loginctl enable-linger $USER" >&2
      echo "         (without linger, picar-agent stops when you log out)" >&2
    fi
  fi
  systemctl --user daemon-reload
  systemctl --user enable picar-agent.service
  if [[ "$START" -eq 1 ]]; then
    systemctl --user restart picar-agent.service
  fi
  echo
  echo "PiCar agent installed (user service)."
  echo "  status:  systemctl --user status picar-agent"
  echo "  logs:    tail -f $log_dir/picar-agent.log"
  echo "  restart: systemctl --user restart picar-agent"
  echo "  stop:    systemctl --user stop picar-agent"
}

install_root_service() {
  local unit_path="/etc/systemd/system/picar-agent.service"
  local log_dir="/var/log/picar-agent"
  sudo mkdir -p "$log_dir"
  sed -e "s|@REPO_ROOT@|$REPO_ROOT|g" -e "s|@LOG_DIR@|$log_dir|g" \
    "$REPO_ROOT/scripts/picar-agent.service.root" | sudo tee "$unit_path" >/dev/null
  if systemctl --user is-active --quiet picar-agent.service 2>/dev/null; then
    echo "Stopping user picar-agent service..."
    systemctl --user disable --now picar-agent.service 2>/dev/null || true
  fi
  sudo systemctl daemon-reload
  sudo systemctl enable picar-agent.service
  if [[ "$START" -eq 1 ]]; then
    sudo systemctl restart picar-agent.service
  fi
  echo
  echo "PiCar agent installed (system service as root — status LEDs enabled)."
  echo "  status:  sudo systemctl status picar-agent"
  echo "  logs:    sudo tail -f $log_dir/picar-agent.log"
  echo "  restart: sudo systemctl restart picar-agent"
  echo "  stop:    sudo systemctl stop picar-agent"
}

if [[ "$MODE" == root ]]; then
  install_root_service
else
  install_user_service
fi
