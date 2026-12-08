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

# Resolve server port from settings.json (default 8001)
HM_PORT="${HIVEMIND_PORT:-}"
if [ -z "$HM_PORT" ] && [ -f "$SCRIPT_DIR/settings.json" ] && [ -n "$PY" ]; then
  _p="$("$PY" -c "import json; d=json.load(open('settings.json', encoding='utf-8')); print(d.get('server_port') or 8001)" 2>/dev/null || true)"
  if [ -n "$_p" ]; then
    HM_PORT="$_p"
  fi
fi
HM_PORT="${HM_PORT:-8001}"

find_port_pid() {
  local port="$1"
  local pid=""
  if command -v lsof >/dev/null 2>&1; then
    pid="$(lsof -tiTCP:"$port" -sTCP:LISTEN 2>/dev/null | head -n 1 || true)"
  elif command -v ss >/dev/null 2>&1; then
    pid="$(ss -ltnp "sport = :$port" 2>/dev/null | sed -n 's/.*pid=\([0-9]*\).*/\1/p' | head -n 1 || true)"
  fi
  if [ -z "$pid" ] && [ -n "$PY" ]; then
    pid="$("$PY" -c "
import os, glob, re, sys
port = int(sys.argv[1])
want = f'{port:04X}'
inodes = set()
for pf in ('/proc/net/tcp', '/proc/net/tcp6'):
    try:
        for ln in open(pf).read().splitlines()[1:]:
            parts = ln.split()
            if len(parts) >= 10 and parts[3] == '0A' and parts[1].split(':')[-1].upper() == want:
                inodes.add(parts[9])
    except OSError:
        pass
for fd in glob.glob('/proc/[0-9]*/fd/*'):
    try:
        t = os.readlink(fd)
        m = re.match(r'socket:\[(\d+)\]', t)
        if m and m.group(1) in inodes:
            print(fd.split('/')[2])
            break
    except OSError:
        pass
" "$port" 2>/dev/null || true)"
  fi
  printf '%s' "$pid"
}

HM_PORT_PID="$(find_port_pid "$HM_PORT")"
if [ -n "$HM_PORT_PID" ]; then
  echo ""
  echo "  [INFO] HiveMind is already running on port $HM_PORT (PID: $HM_PORT_PID)."
  echo "  [INFO] Open: http://localhost:$HM_PORT"
  echo ""
  ans=""
  read -r -p "Kill the running instance and start fresh? [Y/N] " ans || ans="N"
  ans="$(printf '%s' "$ans" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')"
  if [ "$ans" != "y" ] && [ "$ans" != "yes" ]; then
    echo "  [INFO] Kept the running instance."
    exit 0
  fi

  # Identity guard: only kill if cmdline identifies a HiveMind engine
  cmdline=""
  if [ -r "/proc/$HM_PORT_PID/cmdline" ]; then
    cmdline="$(tr '\0' ' ' < "/proc/$HM_PORT_PID/cmdline" 2>/dev/null || true)"
  fi
  if [ -n "$cmdline" ] && ! printf '%s' "$cmdline" | grep -Eq 'server\.py|run\.py|hivemind'; then
    echo "  [WARN] The process on port $HM_PORT (PID $HM_PORT_PID) is not a HiveMind engine. Not killing it."
    exit 1
  fi

  echo "  [..] Killing PID $HM_PORT_PID ..."
  kill -TERM "$HM_PORT_PID" 2>/dev/null || true
  wait_s=0
  while [ "$wait_s" -lt 10 ]; do
    sleep 1
    HM_PORT_PID="$(find_port_pid "$HM_PORT")"
    if [ -z "$HM_PORT_PID" ]; then
      break
    fi
    if [ "$wait_s" -eq 4 ]; then
      kill -KILL "$HM_PORT_PID" 2>/dev/null || true
    fi
    wait_s=$((wait_s + 1))
  done
  if [ -n "$HM_PORT_PID" ]; then
    echo "  [WARN] Port $HM_PORT still occupied (PID: $HM_PORT_PID) - cannot start."
    exit 1
  fi
fi

if [ -z "$PY" ] || ! "$PY" --version >/dev/null 2>&1; then
  echo ""
  echo "  [ERROR] Python not found. Please run ./install.sh first."
  echo ""
  exit 1
fi
echo "  [OK] Python: $PY"
echo ""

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
