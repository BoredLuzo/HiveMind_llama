#!/usr/bin/env bash
# ==============================================================================
#  HiveMind - Stop Server & llama.cpp (1:1 parity with stop_llama.bat)
# ==============================================================================
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

AUTO_YES=0
for arg in "$@"; do
  case "$arg" in
    -y|--yes|/y) AUTO_YES=1 ;;
  esac
done

echo ""
echo "  +=============================================================+"
echo "  |    HIVEMIND - STOP SERVER & LLAMA                           |"
echo "  |    Stops HiveMind and kills ALL llama.cpp servers           |"
echo "  +=============================================================+"
echo ""
echo "  What this does:"
echo "    1) Stops the HiveMind server (if running)."
echo "    2) Kills ALL llama.cpp server processes (frees up VRAM)."
echo ""

if [ "$AUTO_YES" -eq 0 ]; then
  ans=""
  read -r -p "Stop HiveMind and all llama.cpp server processes now? [Y/N] " ans || ans="N"
  ans="$(printf '%s' "$ans" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')"
  if [ "$ans" != "y" ] && [ "$ans" != "yes" ]; then
    echo ""
    echo "  Aborted - nothing was stopped."
    echo ""
    exit 0
  fi
  echo ""
fi

PY=""
if [ -x "$SCRIPT_DIR/.venv/bin/python" ]; then
  PY="$SCRIPT_DIR/.venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
  PY="$(command -v python3)"
fi

HM_PORT="8001"
if [ -f "$SCRIPT_DIR/settings.json" ] && [ -n "$PY" ]; then
  _p="$("$PY" -c "import json; d=json.load(open('settings.json', encoding='utf-8')); print(d.get('server_port') or 8001)" 2>/dev/null || true)"
  if [ -n "$_p" ]; then
    HM_PORT="$_p"
  fi
fi

# 1) Stop HiveMind server listening on HM_PORT (verified via /proc cmdline)
SRV_PID=""
if command -v lsof >/dev/null 2>&1; then
  SRV_PID="$(lsof -tiTCP:"$HM_PORT" -sTCP:LISTEN 2>/dev/null | head -n 1 || true)"
elif command -v ss >/dev/null 2>&1; then
  SRV_PID="$(ss -ltnp "sport = :$HM_PORT" 2>/dev/null | sed -n 's/.*pid=\([0-9]*\).*/\1/p' | head -n 1 || true)"
fi

SRV_STOPPED=0
if [ -n "$SRV_PID" ] && [ -r "/proc/$SRV_PID/cmdline" ]; then
  cmdline="$(tr '\0' ' ' < "/proc/$SRV_PID/cmdline" 2>/dev/null || true)"
  if printf '%s' "$cmdline" | grep -Eq 'server\.py|run\.py|hivemind'; then
    kill -TERM "$SRV_PID" 2>/dev/null || true
    sleep 1
    kill -KILL "$SRV_PID" 2>/dev/null || true
    SRV_STOPPED=1
  fi
fi

if [ "$SRV_STOPPED" -eq 1 ]; then
  echo "  [OK] HiveMind server stopped (PID $SRV_PID)."
else
  echo "  [INFO] HiveMind server was not running on port $HM_PORT."
fi
echo ""

# 2) Kill all llama-server processes
LLAMA_KILLED=0
if pgrep -x llama-server >/dev/null 2>&1; then
  pkill -TERM -x llama-server 2>/dev/null || true
  sleep 1
  pkill -KILL -x llama-server 2>/dev/null || true
  LLAMA_KILLED=1
fi

LLAMA_LEFT=0
if pgrep -x llama-server >/dev/null 2>&1; then
  LLAMA_LEFT="$(pgrep -cx llama-server 2>/dev/null || echo 1)"
fi

if [ "$LLAMA_LEFT" -gt 0 ]; then
  echo "  [WARN] $LLAMA_LEFT llama-server process(es) could not be terminated."
  echo "  [HINT] Try running with sudo: sudo ./stop_llama.sh"
elif [ "$LLAMA_KILLED" -eq 1 ]; then
  echo "  [OK] All llama.cpp server processes stopped."
else
  echo "  [INFO] No llama.cpp server process was running."
fi

echo ""
if [ "$LLAMA_LEFT" -eq 0 ]; then
  echo "  Done. VRAM has been released."
else
  echo "  Finished with warnings - some llama.cpp processes are still running."
fi
echo ""
exit 0
