#!/usr/bin/env bash
# ==============================================================================
#  HiveMind - Interactive Linux Launcher (1:1 parity with start_hivemind.bat)
# ==============================================================================
set -uo pipefail

_src_path="${BASH_SOURCE[0]}"
_real_src="$(readlink -f "$_src_path" 2>/dev/null || printf '%s' "$_src_path")"
SCRIPT_DIR="$(cd "$(dirname "$_real_src")" && pwd -P)"
cd "$SCRIPT_DIR"

echo ""
echo "      ___"
echo "   __/   \\__"
echo "  /  \\___/  \\"
echo "  \\__/   \\__/"
echo "  /  \\___/  \\"
echo "  \\__/   \\__/"
echo "     \\___/"
echo ""
echo "   H I V E M I N D"

HM_VER="dev"
if [ -f "$SCRIPT_DIR/core/version.py" ]; then
  _v="$(sed -n "s/.*HIVEMIND_VERSION[[:space:]]*=[[:space:]]*['\"]\([0-9][0-9.a-z-]*\)['\"].*/\1/p" "$SCRIPT_DIR/core/version.py" | head -n 1)"
  if [ -n "$_v" ]; then
    HM_VER="$_v"
  fi
fi
echo "   by: Luzo | v$HM_VER"
echo "   TIP: press Ctrl+K in the web UI to search every feature/setting"
echo ""

# Resolve Python: project .venv first, then python3.14 / python3
PY=""
if [ -x "$SCRIPT_DIR/.venv/bin/python" ]; then
  PY="$SCRIPT_DIR/.venv/bin/python"
elif command -v python3.14 >/dev/null 2>&1; then
  PY="$(command -v python3.14)"
elif command -v python3 >/dev/null 2>&1; then
  PY="$(command -v python3)"
fi

if [ -z "$PY" ] || ! "$PY" --version >/dev/null 2>&1; then
  echo ""
  echo "  [ERROR] Python not found. Please run ./install.sh first."
  echo ""
  exit 1
fi
echo "  [OK] Python: $PY"
echo ""

# PORT CHECK (2026-12-11): tools/port_check.py decides for this script,
# start_hivemind.bat and run.py alike. Port: HIVEMIND_PORT > settings.json
# "server_port" > 8001. Answers: free / hivemind (a HiveMind answers its own
# /health) / other (another program has the port: start on the next free
# one, which it prints) / full. Only a confirmed HiveMind may be stopped
# here - an unrelated program on the port is never touched.
HM_PORT_STATE=""
HM_PORT=""
HM_PORT_PID=""
read -r HM_PORT_STATE HM_PORT HM_PORT_PID < <("$PY" "$SCRIPT_DIR/tools/port_check.py" || true) || true
HM_PORT_PID="${HM_PORT_PID%$'\r'}"  # a Windows-built Python may end the line with CR
HM_PORT="${HM_PORT:-8001}"
if [ "$HM_PORT_STATE" = "full" ]; then
  exit 1
fi
if [ -n "$HM_PORT_STATE" ]; then
  # run.py starts on exactly this port (for "other" the free one named above)
  export HIVEMIND_PORT="$HM_PORT"
fi

if [ "$HM_PORT_STATE" = "hivemind" ]; then
  echo ""
  echo "  [INFO] HiveMind is already running on port $HM_PORT."
  echo "  [INFO] Open: http://localhost:$HM_PORT"
  echo ""
  case "$HM_PORT_PID" in
    ""|"-"|*[!0-9]*)
      echo "  [INFO] Its process could not be identified. Close the other HiveMind"
      echo "         first, then start again."
      exit 0
      ;;
  esac
  ans=""
  read -r -p "Stop it and start fresh? [Y/N] " ans || ans="N"
  ans="$(printf '%s' "$ans" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')"
  if [ "$ans" != "y" ] && [ "$ans" != "yes" ]; then
    echo "  [INFO] Kept the running instance."
    exit 0
  fi

  # IDENTITY-GUARD (second check): the PID must still be a HiveMind process -
  # guards against a PID that was reused meanwhile. Unreadable = not ours.
  cmdline=""
  if [ -r "/proc/$HM_PORT_PID/cmdline" ]; then
    cmdline="$(tr '\0' ' ' < "/proc/$HM_PORT_PID/cmdline" 2>/dev/null || true)"
  fi
  if ! printf '%s' "$cmdline" | grep -Eq 'server\.py|server:app|run\.py|hivemind'; then
    echo "  [WARN] PID $HM_PORT_PID no longer looks like HiveMind - not stopping it."
    exit 1
  fi

  echo "  [..] Stopping PID $HM_PORT_PID ..."
  kill -TERM "$HM_PORT_PID" 2>/dev/null || true
  wait_s=0
  while kill -0 "$HM_PORT_PID" 2>/dev/null && [ "$wait_s" -lt 10 ]; do
    sleep 1
    if [ "$wait_s" -eq 4 ]; then
      kill -KILL "$HM_PORT_PID" 2>/dev/null || true
    fi
    wait_s=$((wait_s + 1))
  done
  if kill -0 "$HM_PORT_PID" 2>/dev/null; then
    echo "  [WARN] PID $HM_PORT_PID is still running - cannot start."
    exit 1
  fi
  sleep 1  # the socket is released a moment after the process ends
fi

# Expose project venv and standard user bin dirs on PATH (for uvx/TTS, LSPs, etc.)
for _pdir in "/usr/local/bin" "$HOME/go/bin" "$HOME/.cargo/bin" "$HOME/.npm-global/bin" "$HOME/.local/bin" "$SCRIPT_DIR/.venv/bin"; do
  if [ -d "$_pdir" ] && [[ ":$PATH:" != *":$_pdir:"* ]]; then
    PATH="$_pdir:$PATH"
  fi
done
export PATH

# Quick dependency check (only cross-platform core deps; keyring & tzdata are win32-only in pyproject.toml)
if ! "$PY" -c "import httpx, fastapi, uvicorn, rich, pydantic, pypdf, watchfiles" >/dev/null 2>&1; then
  echo "  [..] Installing missing packages..."
  HM_UV=""
  if command -v uv >/dev/null 2>&1; then
    HM_UV="$(command -v uv)"
  elif [ -x "$HOME/.local/bin/uv" ]; then
    HM_UV="$HOME/.local/bin/uv"
  elif [ -x "/usr/local/bin/uv" ]; then
    HM_UV="/usr/local/bin/uv"
  fi
  if [ -n "$HM_UV" ]; then
    "$HM_UV" pip install --python "$PY" httpx fastapi uvicorn rich pydantic pypdf watchfiles --quiet \
      || echo "  [WARN] Package install failed - trying to continue with a check."
  else
    "$PY" -m pip install httpx fastapi uvicorn rich pydantic pypdf watchfiles --quiet \
      || echo "  [WARN] Package install failed - trying to continue with a check."
  fi
  if ! "$PY" "$SCRIPT_DIR/tools/env_check.py" --repair; then
    exit 1
  fi
fi

# Startup update check (skip when HIVEMIND_NO_UPDATE_CHECK is set)
if [ -z "${HIVEMIND_NO_UPDATE_CHECK:-}" ]; then
  "$PY" "$SCRIPT_DIR/tools/update_check.py"
  UPD_CHK_RC=$?
  if [ "$UPD_CHK_RC" -eq 11 ]; then
    echo ""
    echo "  [ERROR] Update did not finish cleanly. Inspect the messages above"
    echo "          or run ./update.sh before starting HiveMind."
    exit 1
  elif [ "$UPD_CHK_RC" -eq 10 ]; then
    echo ""
    echo "  [INFO] Update installed. Start ./start_hivemind.sh again to use it."
    exit 0
  fi
fi

_ll_bin="${HIVEMIND_LLAMA_BIN:-}"
case "$_ll_bin" in
  "~")   _ll_bin="$HOME" ;;
  "~/"*) _ll_bin="$HOME/${_ll_bin#~/}" ;;
esac
if [ ! -d "$SCRIPT_DIR/llama" ] && { [ -z "$_ll_bin" ] || [ ! -f "$_ll_bin" ]; }; then
  echo "  [NOTE] Folder 'llama/' is missing - run ./install.sh first or"
  echo "         extract llama.cpp manually into it."
  echo ""
fi

HM_HAS_MODELS="$("$PY" -c "
import json, os, pathlib
ok = bool(os.environ.get('HIVEMIND_MODELS_DIR'))
if not ok and pathlib.Path('models').is_dir():
    ok = any(pathlib.Path('models').rglob('*.gguf'))
if not ok and pathlib.Path('settings.json').is_file():
    try:
        ok = bool(json.load(open('settings.json', encoding='utf-8')).get('models_dir'))
    except Exception:
        pass
if not ok and pathlib.Path('models.json').is_file():
    try:
        d = json.load(open('models.json', encoding='utf-8'))
        ok = any(not k.startswith('_') and v for k, v in d.items())
    except Exception:
        pass
print('1' if ok else '0')
" 2>/dev/null || echo "1")"

if [ "$HM_HAS_MODELS" != "1" ]; then
  echo "  [NOTE] No models configured. Run ./setup_models.sh, set"
  echo "         HIVEMIND_MODELS_DIR, or drop GGUFs into the models/ folder."
  echo ""
fi

echo "  --------------------------------------------------------------"
echo "   HiveMind  >  http://localhost:$HM_PORT   |   Ctrl+C to stop"
echo "  --------------------------------------------------------------"
echo ""

# Open browser automatically only when a GUI display is available
if [ -z "${HIVEMIND_OPEN_BROWSER:-}" ]; then
  if [ -n "${DISPLAY:-}" ] || [ -n "${WAYLAND_DISPLAY:-}" ]; then
    export HIVEMIND_OPEN_BROWSER=1
  fi
fi

"$PY" "$SCRIPT_DIR/run.py"
RC=$?
if [ "$RC" -ne 0 ]; then
  echo ""
  echo "  [ERROR] HiveMind exited with code $RC. Read the error message above."
fi
exit "$RC"
