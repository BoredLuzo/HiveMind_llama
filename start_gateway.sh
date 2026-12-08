#!/usr/bin/env bash
# ==============================================================================
#  HiveMind - Telegram Gateway Launcher (1:1 parity with start_gateway.bat)
#  Usage:
#    ./start_gateway.sh           # run gateway in foreground (Ctrl+C to stop)
#    ./start_gateway.sh setup     # validate + store bot token via keyring
#    ./start_gateway.sh stop      # stop the running gateway instance
# ==============================================================================
set -uo pipefail

_src_path="${BASH_SOURCE[0]}"
_real_src="$(readlink -f "$_src_path" 2>/dev/null || printf '%s' "$_src_path")"
SCRIPT_DIR="$(cd "$(dirname "$_real_src")" && pwd -P)"
cd "$SCRIPT_DIR"

PY=""
if [ -x "$SCRIPT_DIR/.venv/bin/python" ]; then
  PY="$SCRIPT_DIR/.venv/bin/python"
elif command -v python3.14 >/dev/null 2>&1; then
  PY="$(command -v python3.14)"
elif command -v python3 >/dev/null 2>&1; then
  PY="$(command -v python3)"
fi

if [ -z "$PY" ]; then
  echo "[ERROR] Python not found - run ./install.sh first."
  exit 1
fi

ACTION="${1:-}"
case "$ACTION" in
  setup|SETUP)
    echo "[..] Token setup: validate + store in system keyring..."
    "$PY" -m hivemind_gateway.main setup-token
    exit $?
    ;;
  stop|STOP)
    echo "[..] Stopping the running gateway instance..."
    "$PY" -m hivemind_gateway.main stop
    exit $?
    ;;
  *)
    echo "[..] Starting Telegram gateway (Ctrl+C to stop)..."
    "$PY" -m hivemind_gateway.main "$@"
    GW_EXIT=$?
    echo ""
    if [ "$GW_EXIT" -ne 0 ]; then
      echo "[INFO] Gateway stopped with exit code $GW_EXIT. Read the"
      echo "       messages above - a pairing code window also goes here."
    fi
    echo "[INFO] Gateway stopped."
    exit "$GW_EXIT"
    ;;
esac
