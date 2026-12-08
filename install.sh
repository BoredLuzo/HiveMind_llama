#!/usr/bin/env bash
# ==============================================================================
#  HiveMind - Interactive Linux Installer (local user install + --systemd mode)
#  1:1 parity with install.bat on Windows.
#
#  Usage:
#    ./install.sh                         # interactive 9-step local install
#    ./install.sh --autofit | --8gb       # pre-select hardware tuning profile
#    ./install.sh --optionals             # run optional steps only (6b/6c/7/8/9)
#    ./install.sh --lsp                   # run LSP pack setup only
#    ./install.sh --step N                # run single step 1..9
#    ./install.sh --systemd [flags...]    # delegate to sudo deploy/install_linux.sh
# ==============================================================================
set -uo pipefail

CALL_CWD="$PWD"
_src_path="${BASH_SOURCE[0]}"
_real_src="$(readlink -f "$_src_path" 2>/dev/null || printf '%s' "$_src_path")"
SCRIPT_DIR="$(cd "$(dirname "$_real_src")" && pwd -P)"
cd "$SCRIPT_DIR"

_expand_and_resolve_dir() {
  local raw="$1"
  raw="${raw%\"}"
  raw="${raw#\"}"
  raw="${raw%\'}"
  raw="${raw#\'}"
  case "$raw" in
    "~")   raw="$HOME" ;;
    "~/"*) raw="$HOME/${raw#~/}" ;;
  esac
  if [[ "$raw" != /* ]]; then
    raw="$CALL_CWD/$raw"
  fi
  if command -v realpath >/dev/null 2>&1; then
    realpath -m "$raw"
  elif command -v python3 >/dev/null 2>&1; then
    python3 -c "import os, sys; print(os.path.normpath(os.path.abspath(sys.argv[1])))" "$raw"
  else
    printf '%s\n' "${raw%/}"
  fi
}

HM_PROFILE="${HIVEMIND_PROFILE:-}"
TARGET_DIR="${HIVEMIND_INSTALL_DIR:-}"
MODE=""
SINGLE_STEP=""
USE_SYSTEMD=0
PASSTHROUGH_ARGS=()

while [ $# -gt 0 ]; do
  case "$1" in
    --systemd)
      USE_SYSTEMD=1
      ;;
    --dir|--install-dir)
      shift
      if [ $# -eq 0 ] || [ -z "$1" ]; then
        echo "  [ERROR] --install-dir requires a target directory path." >&2
        exit 2
      fi
      TARGET_DIR="$1"
      PASSTHROUGH_ARGS+=(--install-dir "$1")
      ;;
    --dir=*|--install-dir=*)
      TARGET_DIR="${1#*=}"
      PASSTHROUGH_ARGS+=(--install-dir "$TARGET_DIR")
      ;;
    --autofit)
      HM_PROFILE="autofit"
      PASSTHROUGH_ARGS+=("$1")
      ;;
    --8gb|--reference-8gb)
      HM_PROFILE="8gb"
      PASSTHROUGH_ARGS+=("$1")
      ;;
    --optionals)
      MODE="O"
      ;;
    --lsp)
      MODE="L"
      ;;
    --step)
      shift
      if [ $# -eq 0 ]; then
        echo "  [ERROR] --step requires a step number (1-9)." >&2
        exit 1
      fi
      SINGLE_STEP="$1"
      MODE="STEP"
      ;;
    --help|-h)
      cat <<'EOF'
Usage: ./install.sh [OPTIONS]

Options:
  --install-dir, --dir DIR  Install into a custom directory (local or --systemd)
  --autofit                 Pre-select auto-fit hardware profile
  --8gb                     Pre-select 8 GB reference profile
  --optionals               Run optional components only (Decider, LSP, SearXNG, Voice, Telegram)
  --lsp                     Run language-server (LSP) setup only
  --step N                  Run only step N (1-9)
  --systemd [ARGS]          Headless system-wide install via sudo deploy/install_linux.sh
  -h, --help                Show this help
EOF
      exit 0
      ;;
    *)
      PASSTHROUGH_ARGS+=("$1")
      ;;
  esac
  shift
done

if [ "$USE_SYSTEMD" -eq 1 ]; then
  _sudo_env=()
  for _ev in HIVEMIND_INSTALL_DIR HIVEMIND_LOG_DIR HIVEMIND_MODELS_DIR HIVEMIND_SERVICE_USER HIVEMIND_GPU_BACKEND HIVEMIND_PROFILE HIVEMIND_VOICE HIVEMIND_TTS HIVEMIND_WOOF; do
    if [ -n "${!_ev:-}" ]; then
      _sudo_env+=("${_ev}=${!_ev}")
    fi
  done
  if [ -n "$HM_PROFILE" ] && [ -z "${HIVEMIND_PROFILE:-}" ]; then
    _sudo_env+=("HIVEMIND_PROFILE=$HM_PROFILE")
  fi
  if [ "$(id -u)" -eq 0 ]; then
    exec env ${_sudo_env[@]+"${_sudo_env[@]}"} bash "$SCRIPT_DIR/deploy/install_linux.sh" ${PASSTHROUGH_ARGS[@]+"${PASSTHROUGH_ARGS[@]}"}
  else
    exec sudo env ${_sudo_env[@]+"${_sudo_env[@]}"} bash "$SCRIPT_DIR/deploy/install_linux.sh" ${PASSTHROUGH_ARGS[@]+"${PASSTHROUGH_ARGS[@]}"}
  fi
fi

# Reject unknown flags in local mode (only --autofit/--8gb/--dir/--install-dir are valid)
_unknown_local=()
_i=0
while [ $_i -lt ${#PASSTHROUGH_ARGS[@]} ]; do
  _tok="${PASSTHROUGH_ARGS[$_i]}"
  case "$_tok" in
    --autofit|--8gb|--reference-8gb) ;;
    --install-dir) _i=$((_i + 1)) ;;
    *) _unknown_local+=("$_tok") ;;
  esac
  _i=$((_i + 1))
done
if [ ${#_unknown_local[@]} -gt 0 ]; then
  echo "  [ERROR] Unknown option(s) for local install: ${_unknown_local[*]} (use --help or --systemd)." >&2
  exit 2
fi

if [ -n "$TARGET_DIR" ]; then
  TARGET_DIR="$(_expand_and_resolve_dir "$TARGET_DIR")"
  if [ "$TARGET_DIR" != "$SCRIPT_DIR" ]; then
    if [[ "$TARGET_DIR" == "$SCRIPT_DIR"/* ]] || [[ "$SCRIPT_DIR" == "$TARGET_DIR"/* ]]; then
      echo "  [ERROR] Target dir ($TARGET_DIR) and source dir ($SCRIPT_DIR) must not be nested." >&2
      exit 1
    fi
    echo "  [..] Syncing HiveMind to custom install directory: $TARGET_DIR"
    mkdir -p "$TARGET_DIR"
    if command -v rsync >/dev/null 2>&1; then
      rsync -a \
        --exclude '.git' --exclude '.venv' --exclude '__pycache__' \
        --exclude '/sessions' --exclude '/logs' --exclude '/stt' \
        --exclude '/models' --exclude '/llama' --exclude '/.cache' \
        --exclude '/.local' --exclude '/voice_models' --exclude '/tts-venv' \
        --exclude 'node_modules' --exclude 'settings.json' --exclude 'presets.json' \
        --exclude 'gateway.toml' --exclude '/models.json' --exclude '/default_workspace' \
        --exclude '/_update_tmp' --exclude '/update_backup_*' --exclude '/update_removed_*' \
        "$SCRIPT_DIR"/ "$TARGET_DIR"/
    else
      tar -C "$SCRIPT_DIR" \
        --exclude='./.git' --exclude='./.venv' --exclude='__pycache__' \
        --exclude='./sessions' --exclude='./logs' --exclude='./stt' \
        --exclude='./models' --exclude='./llama' --exclude='./.cache' \
        --exclude='./.local' --exclude='./voice_models' --exclude='./tts-venv' \
        --exclude='./node_modules' --exclude='./settings.json' --exclude='./presets.json' \
        --exclude='./gateway.toml' --exclude='./models.json' --exclude='./default_workspace' \
        --exclude='./_update_tmp' --exclude='./update_backup_*' --exclude='./update_removed_*' \
        -cf - . | tar -C "$TARGET_DIR" -xf -
    fi
    SCRIPT_DIR="$TARGET_DIR"
    cd "$SCRIPT_DIR"
  fi
fi

# Helpers
PY=""
BACKEND=""
VRAM=""
VRAM_FROM_SETTINGS=""
HM_PORT=""
SEARXNG_PORT="8888"
UV_PATH_ADDED=""

ask_yn() {
  local prompt="$1"
  local default_ans="${2:-N}"
  local ans=""
  while true; do
    read -r -p "$prompt" ans || ans=""
    ans="$(printf '%s' "$ans" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')"
    if [ -z "$ans" ]; then
      ans="$(printf '%s' "$default_ans" | tr '[:upper:]' '[:lower:]')"
    fi
    case "$ans" in
      y|yes) return 0 ;;
      n|no)  return 1 ;;
      *) echo "  Please answer Y or N." ;;
    esac
  done
}

resolve_uv_on_path() {
  if command -v uv >/dev/null 2>&1; then
    return 0
  fi
  for _d in "$HOME/.local/bin" "/usr/local/bin"; do
    if [ -x "$_d/uv" ]; then
      export PATH="$_d:$PATH"
      UV_PATH_ADDED="$_d"
      return 0
    fi
  done
  return 1
}

init_resume_env() {
  if [ -z "$PY" ]; then
    if [ -x "$SCRIPT_DIR/.venv/bin/python" ]; then
      PY="$SCRIPT_DIR/.venv/bin/python"
    elif command -v python3.14 >/dev/null 2>&1; then
      PY="$(command -v python3.14)"
    elif command -v python3 >/dev/null 2>&1; then
      PY="$(command -v python3)"
    fi
  fi
  resolve_uv_on_path >/dev/null 2>&1 || true
  if [ -z "$BACKEND" ]; then
    BACKEND="vulkan"
    if [ -f "$SCRIPT_DIR/settings.json" ] && [ -n "$PY" ]; then
      _b="$("$PY" -c "import json; d=json.load(open('settings.json', encoding='utf-8')); print(d.get('gpu_backend') or '')" 2>/dev/null || true)"
      if [ -n "$_b" ]; then
        BACKEND="$_b"
      fi
    fi
  fi
  if [ -z "$HM_PORT" ]; then
    HM_PORT="8001"
    if [ -f "$SCRIPT_DIR/settings.json" ] && [ -n "$PY" ]; then
      _p="$("$PY" -c "import json; d=json.load(open('settings.json', encoding='utf-8')); print(d.get('server_port') or '')" 2>/dev/null || true)"
      if [ -n "$_p" ]; then
        HM_PORT="$_p"
      fi
    fi
  fi
  SEARXNG_PORT="${SEARXNG_PORT:-8888}"
}

step_1() {
  echo "  =========================================================="
  echo "   [1/9] Setting up Python"
  echo "  =========================================================="
  echo ""

  echo "  =========================================================="
  echo "   [uv] Setting up package manager"
  echo "  =========================================================="
  echo ""

  if ! resolve_uv_on_path; then
    echo "  [uv] uv not found - installing..."
    echo "  [uv] Target: $HOME/.local/bin"
    if ! command -v curl >/dev/null 2>&1; then
      echo ""
      echo "   [ERROR] curl is required to install uv."
      echo "   Install curl (e.g. sudo apt install curl) or uv manually:"
      echo "   https://docs.astral.sh/uv/"
      exit 1
    fi
    if ! curl -LsSf https://astral.sh/uv/install.sh | sh; then
      echo ""
      echo "   [ERROR] uv could not be installed."
      echo "   Install it manually: https://docs.astral.sh/uv/"
      exit 1
    fi
    resolve_uv_on_path || true
  fi

  if ! command -v uv >/dev/null 2>&1; then
    echo ""
    echo "   [ERROR] uv could not be found after installation."
    echo "   Add \$HOME/.local/bin to your PATH and re-run ./install.sh."
    exit 1
  fi

  if [ -n "$UV_PATH_ADDED" ]; then
    echo "   [uv] ok: $UV_PATH_ADDED"
    echo "   [uv] NOTE: uv was added to THIS shell's PATH only."
    echo "   [uv] NOTE: open a NEW terminal (or add $UV_PATH_ADDED to your"
    echo "   [uv] NOTE: ~/.bashrc / ~/.zshrc) before running uv yourself."
  else
    echo "   [uv] ok: $(command -v uv)"
  fi
  uv --version
  echo ""

  export UV_NO_DEV=1

  echo "  =========================================================="
  echo "   [python] Ensuring Python 3.14 (managed by uv)"
  echo "  =========================================================="
  echo ""
  if ! uv python install 3.14; then
    echo "   [python] retrying with --force (an unmanaged python3.14 exists)"
    uv python install 3.14 --force || true
  fi
  if ! uv python find 3.14 >/dev/null 2>&1; then
    echo ""
    echo "   [ERROR] No usable Python 3.14."
    echo "   uv could not provision it. Install Python 3.14 or check your"
    echo "   internet connection, then re-run ./install.sh."
    exit 1
  fi
  echo ""

  echo "  =========================================================="
  echo "   [venv] Setting up virtual environment"
  echo "  =========================================================="
  echo ""
  if [ -d "$SCRIPT_DIR/.venv" ] && [ ! -x "$SCRIPT_DIR/.venv/bin/python" ]; then
    echo "   [venv] removing a broken leftover .venv (no bin/python inside)"
    rm -rf "$SCRIPT_DIR/.venv"
  fi

  if [ -f "$SCRIPT_DIR/pyproject.toml" ]; then
    local _uv_sync_flags=(--all-extras --inexact --python 3.14)
    if [ -f "$SCRIPT_DIR/uv.lock" ]; then
      _uv_sync_flags=(--all-extras --frozen --inexact --python 3.14)
    fi
    if ! uv sync "${_uv_sync_flags[@]}"; then
      echo ""
      echo "   [ERROR] Dependency installation failed (uv sync)."
      echo "   Check your internet connection and run ./install.sh again."
      exit 1
    fi
  else
    echo "   [uv] pyproject.toml not found - using requirements.txt fallback."
    if ! uv venv --python 3.14 || ! uv pip install --python "$SCRIPT_DIR/.venv/bin/python" -r requirements.txt; then
      echo ""
      echo "   [ERROR] Dependency installation failed (uv pip)."
      echo "   Check your internet connection and run ./install.sh again."
      exit 1
    fi
  fi

  PY="$SCRIPT_DIR/.venv/bin/python"
  if [ ! -x "$PY" ]; then
    echo ""
    echo "   [ERROR] .venv/bin/python not found after dependency install."
    exit 1
  fi
  if ! "$PY" -c "import sys; raise SystemExit(0 if sys.version_info[:2] == (3, 14) else 1)" >/dev/null 2>&1; then
    _found_ver="$("$PY" -c "import sys; print(sys.version.split()[0])" 2>/dev/null || echo "unknown")"
    echo ""
    echo "   [ERROR] The virtual environment was built with the wrong Python: $_found_ver"
    echo "   HiveMind needs 3.14. Fix: delete .venv and run ./install.sh again."
    exit 1
  fi

  echo "  =========================================================="
  echo "   [playwright] Installing Chromium browser"
  echo "  =========================================================="
  echo ""
  if "$PY" -m playwright install chromium; then
    echo "   OK."
  else
    echo ""
    echo "   [WARN] Chromium installation failed - HiveMind works without it,"
    echo "   only the browser tool stays unavailable. Manual retry:"
    echo "     ./.venv/bin/python -m playwright install chromium"
    echo ""
  fi
  echo ""
  echo "   [OK] step 1/9 Python - done."
  echo ""
}

step_2() {
  init_resume_env
  echo "  =========================================================="
  echo "   [2/9] GPU backend"
  echo "  =========================================================="
  echo ""
  echo "   [V] Vulkan  - AMD / Intel GPUs (universal)"
  echo "   [C] CUDA    - NVIDIA GPUs"
  echo "   [R] ROCm    - AMD GPUs (ROCm runtime)"
  echo "   [P] CPU     - Pure CPU (no GPU)"
  echo ""

  local hm_nvidia=0
  local hm_gpu_name=""
  local hm_driver_cuda=""
  if command -v nvidia-smi >/dev/null 2>&1; then
    hm_gpu_name="$(nvidia-smi --query-gpu=name --format=csv,noheader 2>/dev/null | head -n 1 | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')"
    if [ -n "$hm_gpu_name" ] && ! printf '%s' "$hm_gpu_name" | grep -qi '^ERROR:'; then
      hm_nvidia=1
      hm_driver_cuda="$(nvidia-smi 2>/dev/null | sed -n 's/.*CUDA Version:[[:space:]]*\([0-9.]*\).*/\1/p' | head -n 1)"
    fi
  fi

  local hm_rocm=0
  if [ -e /dev/kfd ] || command -v rocminfo >/dev/null 2>&1; then
    hm_rocm=1
  fi

  local default_choice="V"
  if [ "$hm_nvidia" -eq 1 ]; then
    echo "   Detected: $hm_gpu_name"
    if [ -n "$hm_driver_cuda" ]; then
      echo "   Driver CUDA version: $hm_driver_cuda"
    fi
    echo ""
    echo "   CUDA recommended for NVIDIA GPUs - the installer downloads the"
    echo "   llama.cpp build matching your driver's CUDA version automatically."
    echo ""
    default_choice="C"
  elif [ "$hm_rocm" -eq 1 ]; then
    echo "   AMD GPU / ROCm device detected (/dev/kfd)."
    echo "   Vulkan (universal) or ROCm recommended for AMD GPUs."
    echo ""
    default_choice="V"
  else
    echo "   No NVIDIA GPU detected - Vulkan recommended for AMD/Intel (or [P] for CPU)."
    echo ""
    default_choice="V"
  fi

  local be_pick=""
  read -r -p "Choose backend [V/C/R/P, default $default_choice]: " be_pick || be_pick=""
  be_pick="$(printf '%s' "${be_pick:-$default_choice}" | tr '[:lower:]' '[:upper:]' | tr -d '[:space:]')"
  case "$be_pick" in
    C|CUDA)   BACKEND="cuda" ;;
    R|ROCM)   BACKEND="rocm" ;;
    P|CPU)    BACKEND="cpu" ;;
    *)        BACKEND="vulkan" ;;
  esac
  echo "   Selected: $BACKEND"
  echo ""

  VRAM=""
  VRAM_FROM_SETTINGS=""
  if [ -f "$SCRIPT_DIR/settings.json" ] && [ -n "$PY" ]; then
    VRAM="$("$PY" -c "import json; d=json.load(open('settings.json', encoding='utf-8')); v=d.get('vram_budget_gb'); print('' if v is None else v)" 2>/dev/null || true)"
  fi
  if [ -n "$VRAM" ]; then
    VRAM_FROM_SETTINGS=1
  elif [ "$HM_PROFILE" = "8gb" ] || [ "$HM_PROFILE" = "reference" ] || [ "$HM_PROFILE" = "reference-8gb" ]; then
    VRAM="7.5"
  elif [ -n "$PY" ]; then
    VRAM="$("$PY" -c "from deploy.fetch_models import probe_hardware; v = probe_hardware()[0] or 0; print(v if v >= 2 else '')" 2>/dev/null || true)"
  fi
  if [ -z "$VRAM" ]; then
    VRAM="8.0"
  fi
  echo "   VRAM budget: $VRAM GB (auto-detected; adjustable in Quick Start / Models tab)"
  echo ""

  local port_in=""
  read -r -p "Server port [Enter = keep $HM_PORT]: " port_in || port_in=""
  if [ -n "$port_in" ]; then
    HM_PORT="$port_in"
  fi
  echo ""

  if ! HM_BACKEND="$BACKEND" HM_VRAM="$VRAM" HM_PORT="$HM_PORT" "$PY" -c "
import os, re
from settings import load_settings, save_settings
s = load_settings()
vram_raw = os.environ.get('HM_VRAM', '8.0').strip().replace(',', '.')
m = re.match(r'\d+(\.\d+)?', vram_raw)
s['gpu_backend'] = os.environ.get('HM_BACKEND', 'vulkan')
kv = s.get('vram_budget_gb', 8.0)
s['vram_budget_gb'] = float(m.group(0)) if m else (kv if isinstance(kv, (int, float)) and kv > 0 else 8.0)
p = os.environ.get('HM_PORT', '8001').strip()
kp = s.get('server_port', 8001)
s['server_port'] = int(p) if p.isdigit() and 1 <= int(p) <= 65535 else (kp if isinstance(kp, int) and 1 <= kp <= 65535 else 8001)
s.setdefault('workspace', '')
save_settings(s)
print('   settings.json written (gpu_backend={}, vram_budget_gb={}, server_port={})'.format(s['gpu_backend'], s['vram_budget_gb'], s['server_port']))
"; then
    echo ""
    echo "   [ERROR] Could not write settings.json."
    exit 1
  fi
  echo ""

  if [ "$HM_PROFILE" = "reference" ] || [ "$HM_PROFILE" = "reference-8gb" ]; then
    HM_PROFILE="8gb"
  fi
  if [ "$HM_PROFILE" != "8gb" ] && [ "$HM_PROFILE" != "autofit" ]; then
    echo "   Settings profile for tuning parameters (ubatch, KV cache, concurrency):"
    echo "     [A] Auto-fit to your GPU/RAM (recommended for 12GB+ / 24GB / A100)"
    echo "     [8] Keep 8 GB reference defaults"
    local prof_pick=""
    read -r -p "Choose settings profile [A or 8, default A]: " prof_pick || prof_pick=""
    prof_pick="$(printf '%s' "${prof_pick:-A}" | tr '[:lower:]' '[:upper:]' | tr -d '[:space:]')"
    if [ "$prof_pick" = "8" ]; then
      HM_PROFILE="8gb"
    else
      HM_PROFILE="autofit"
    fi
  fi

  if [ -f "$SCRIPT_DIR/deploy/hardware_autofit.py" ]; then
    if [ "$HM_PROFILE" = "8gb" ]; then
      "$PY" "$SCRIPT_DIR/deploy/hardware_autofit.py" --profile 8gb --backend "$BACKEND" --force \
        || echo "   [WARN] Reference 8 GB profile skipped - using default tuning parameters."
    elif [ -n "$VRAM_FROM_SETTINGS" ]; then
      "$PY" "$SCRIPT_DIR/deploy/hardware_autofit.py" --profile autofit --backend "$BACKEND" --vram-gb "$VRAM" --keep-vram-budget --force \
        || echo "   [WARN] Hardware auto-fit skipped - using default tuning parameters."
    else
      "$PY" "$SCRIPT_DIR/deploy/hardware_autofit.py" --profile autofit --backend "$BACKEND" --force \
        || echo "   [WARN] Hardware auto-fit skipped - using default tuning parameters."
    fi
  fi
  echo ""
  echo "   [OK] step 2/9 GPU backend - done."
  echo ""
}

step_3() {
  init_resume_env
  echo "  =========================================================="
  echo "   [3/9] llama.cpp backend"
  echo "  =========================================================="
  echo ""
  echo "   Target: $SCRIPT_DIR/llama/"
  echo ""
  if ask_yn "Download llama.cpp backend now? [Y/N] " "Y"; then
    if ! "$PY" "$SCRIPT_DIR/deploy/fetch_llamacpp.py" --backend "$BACKEND" --upgrade; then
      echo ""
      echo "   [ERROR] Could not download llama.cpp automatically."
      echo "   Download it manually from https://github.com/ggml-org/llama.cpp/releases"
      echo "   and extract it into $SCRIPT_DIR/llama/, then run ./install.sh again."
      echo ""
      echo "   Stopping BEFORE the model download - prevents wasted downloads."
      exit 1
    fi
  fi

  local found_bin=""
  if [ -d "$SCRIPT_DIR/llama" ]; then
    found_bin="$(find "$SCRIPT_DIR/llama" -type f -name 'llama-server' 2>/dev/null | head -n 1 || true)"
  fi
  if [ -n "$found_bin" ]; then
    chmod +x "$found_bin" 2>/dev/null || true
    echo "   [OK] llama-server found: $found_bin"
  else
    echo "   [NOTE] No llama-server found."
    echo "   HiveMind will only start once llama.cpp is present -"
    echo "   but you can already download the models now."
  fi
  echo ""
  echo "   [OK] step 3/9 llama.cpp backend - done."
  echo ""
}

step_4() {
  init_resume_env
  echo "  =========================================================="
  echo "   [4/9] Linux system & browser deps (optional)"
  echo "  =========================================================="
  echo ""
  echo "   POSIX tools (grep/sed/awk/find) are native on Linux."
  local missing_tools=()
  for t in curl git grep sed awk; do
    if ! command -v "$t" >/dev/null 2>&1; then
      missing_tools+=("$t")
    fi
  done
  if [ "${#missing_tools[@]}" -eq 0 ]; then
    echo "   [OK] Core CLI tools present (curl, git, grep, sed, awk)."
  else
    echo "   [NOTE] Missing CLI tool(s): ${missing_tools[*]}"
  fi

  if [ -d /dev/dri ]; then
    local user_groups=""
    user_groups="$(id -nG 2>/dev/null || true)"
    for grp in video render; do
      if getent group "$grp" >/dev/null 2>&1 && ! printf ' %s ' "$user_groups" | grep -q " $grp "; then
        echo "   [NOTE] Your user is not in the '$grp' group (needed for GPU access on some distros)."
        echo "          Run: sudo usermod -aG render,video \$USER  (then log out/in)"
      fi
    done
  fi
  echo ""
  echo "   Playwright Chromium may require system shared libraries (libgbm, libasound, etc.)."
  if [ -n "$PY" ] && [ -x "$PY" ] && command -v sudo >/dev/null 2>&1; then
    if ask_yn "Install Playwright Chromium system libraries via sudo now? [y/N] " "N"; then
      sudo "$PY" -m playwright install-deps chromium \
        || echo "   [NOTE] playwright install-deps did not complete (non-fatal)."
    else
      echo "   Skipped. Run later if browser tool needs libs:"
      echo "     sudo $PY -m playwright install-deps chromium"
    fi
  else
    echo "   [NOTE] If the browser tool reports missing shared libraries, run:"
    echo "     sudo ./.venv/bin/python -m playwright install-deps chromium"
  fi
  echo ""
  echo "   [OK] step 4/9 Linux system checks - done."
  echo ""
}

step_5() {
  echo "  =========================================================="
  echo "   [5/9] Desktop launcher (optional)"
  echo "  =========================================================="
  echo ""
  echo "   Creates a desktop application entry (hivemind.desktop) that"
  echo "   launches ./start_hivemind.sh in a terminal."
  echo ""
  if ask_yn "Create a Desktop application entry (hivemind.desktop)? [Y/N] " "N"; then
    local app_dir="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
    local icon_line=""
    if [ -f "$SCRIPT_DIR/static/favicon.ico" ]; then
      icon_line="Icon=$SCRIPT_DIR/static/favicon.ico"
    elif [ -f "$SCRIPT_DIR/static/favicon-32x32.png" ]; then
      icon_line="Icon=$SCRIPT_DIR/static/favicon-32x32.png"
    elif [ -f "$SCRIPT_DIR/static/favicon.svg" ]; then
      icon_line="Icon=$SCRIPT_DIR/static/favicon.svg"
    elif [ -f "$SCRIPT_DIR/static/icon.png" ]; then
      icon_line="Icon=$SCRIPT_DIR/static/icon.png"
    fi
    local exec_dir_esc
    exec_dir_esc="${SCRIPT_DIR//\\/\\\\}"
    exec_dir_esc="${exec_dir_esc//\"/\\\"}"
    exec_dir_esc="${exec_dir_esc//\$/\\\$}"
    exec_dir_esc="${exec_dir_esc//\`/\\\`}"
    exec_dir_esc="${exec_dir_esc//%/%%}"
    mkdir -p "$app_dir"
    cat > "$app_dir/hivemind.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=HiveMind
Comment=Local-first AI Coding Assistant
Exec="${exec_dir_esc}/start_hivemind.sh"
Path=$SCRIPT_DIR
Terminal=true
Categories=Development;Utility;
${icon_line}
EOF
    chmod +x "$app_dir/hivemind.desktop"
    echo "   [OK] Created: $app_dir/hivemind.desktop"
    local desktop_dir=""
    if command -v xdg-user-dir >/dev/null 2>&1; then
      desktop_dir="$(xdg-user-dir DESKTOP 2>/dev/null || true)"
    fi
    if [ -z "$desktop_dir" ] || [ "$desktop_dir" = "$HOME" ]; then
      desktop_dir="$HOME/Desktop"
    fi
    if [ -d "$desktop_dir" ]; then
      cp -f "$app_dir/hivemind.desktop" "$desktop_dir/HiveMind.desktop"
      chmod +x "$desktop_dir/HiveMind.desktop"
      echo "   [OK] Copied:  $desktop_dir/HiveMind.desktop"
    fi
  else
    echo "   Skipped."
  fi
  echo ""
  echo "   [OK] step 5/9 Desktop launcher - done."
  echo ""
}

step_6b_decider() {
  init_resume_env
  echo ""
  echo "   Routing decider (optional, off by default): a small CPU classifier"
  echo "   that picks direct answer vs. code run. It needs gliner2 + CPU torch"
  echo "   (~2.5 GB env) plus the model (~1-2 GB). Enable it later in"
  echo "   Settings -> Routing. Without it, keyword rules decide."
  if ! ask_yn "Pre-install the decider environment + model? [y/N] " "N"; then
    echo "   Skipped - the default. Enable later: Settings -> Routing -> Decider."
    echo "   The engine downloads the encoder on first use if it is missing."
    return 0
  fi

  mkdir -p "$SCRIPT_DIR/logs"
  local dec_log="$SCRIPT_DIR/logs/decider_install.log"
  echo "  Working - the environment download can take a few minutes..."
  echo "  Log: $dec_log"
  {
    echo ""
    echo "==== $(date) ===="
  } >> "$dec_log"

  if ! command -v uv >/dev/null 2>&1; then
    echo "   [NOTE] uv not found - run step 1 first to provision uv."
    return 0
  fi
  uv pip install --python "$PY" --index-url https://download.pytorch.org/whl/cpu torch --quiet >> "$dec_log" 2>&1 \
    || uv pip install --python "$PY" torch --quiet >> "$dec_log" 2>&1 || true
  uv pip install --python "$PY" --index-url https://download.pytorch.org/whl/cpu --extra-index-url https://pypi.org/simple --index-strategy unsafe-best-match -r "$SCRIPT_DIR/requirements-decider.txt" --quiet >> "$dec_log" 2>&1 \
    || uv pip install --python "$PY" "gliner2[local]" transformers huggingface_hub --quiet >> "$dec_log" 2>&1 || true

  echo "  Fetching the model weights..."
  local dec_snap=0
  "$PY" -c "from huggingface_hub import snapshot_download; snapshot_download('fastino/GLiNER2.5-Decide')" >> "$dec_log" 2>&1 || dec_snap=$?

  if ! "$PY" -c "import torch, gliner2; from gliner2 import AutoExtractor" >/dev/null 2>&1; then
    echo "   [NOTE] Environment incomplete (torch/gliner2 import failed)."
    echo "          Keyword rules decide; re-run this step to retry."
    echo "          Details: $dec_log"
  elif [ "$dec_snap" -ne 0 ]; then
    echo "   [NOTE] Model download failed (offline?) - environment is ready,"
    echo "          the engine fetches the model on first use when online."
    echo "          Details: $dec_log"
  else
    echo "   Decider environment + model ready - enabling it later is instant."
  fi
}

step_6c_lsp() {
  init_resume_env
  local skip_yn="${1:-0}"
  if [ "$skip_yn" -eq 0 ]; then
    echo ""
    echo "   Language servers (optional): gives the coding agent real diagnostics,"
    echo "   definition/reference lookup and formatting for the languages you use."
    echo "   Nothing is required - the built-in analysis works without them."
    if ! ask_yn "Install language-server packs now? [Y/N] " "N"; then
      echo "   Skipped. Add later: deploy/install_lsp_packs.sh"
      return 0
    fi
  fi
  echo ""
  bash "$SCRIPT_DIR/deploy/install_lsp_packs.sh" --list
  echo ""
  local lsp_pick=""
  read -r -p "Pack numbers (e.g. 1,2,3 or A = all - Enter = skip): " lsp_pick || lsp_pick=""
  lsp_pick="$(printf '%s' "$lsp_pick" | tr ',' ' ' | xargs 2>/dev/null || true)"
  if [ -n "$lsp_pick" ]; then
    local _lsp_args=()
    read -r -a _lsp_args <<< "$lsp_pick"
    bash "$SCRIPT_DIR/deploy/install_lsp_packs.sh" "${_lsp_args[@]}"
  fi
}

step_6() {
  init_resume_env
  echo "  =========================================================="
  echo "   [6/9] Models"
  echo "  =========================================================="
  echo ""
  if ask_yn "Set up / register models now? [Y/N] " "Y"; then
    HIVEMIND_NO_PAUSE=1 bash "$SCRIPT_DIR/setup_models.sh"
  else
    echo "   Skipped - run ./setup_models.sh anytime."
  fi
  step_6b_decider
  step_6c_lsp 0
  echo ""
  echo "   [OK] step 6/9 Models - done."
  echo ""
}

step_7() {
  init_resume_env
  echo "  =========================================================="
  echo "   [7/9] SearXNG (web search, requires Docker)"
  echo "  =========================================================="
  echo ""
  if ! command -v docker >/dev/null 2>&1; then
    echo "   Docker not found - web search stays disabled."
    echo "   Can be installed later: ./searxng.sh"
    echo ""
  else
    if ask_yn "Set up SearXNG now? [Y/N] " "N"; then
      HIVEMIND_NO_PAUSE=1 bash "$SCRIPT_DIR/searxng.sh" install "$SEARXNG_PORT"
    fi
  fi
  echo ""
  echo "   [OK] step 7/9 SearXNG - done."
  echo ""
}

step_8() {
  init_resume_env
  echo "  =========================================================="
  echo "   [8/9] Voice (optional: speech to text / text to speech)"
  echo "  =========================================================="
  echo ""
  echo "   Local speech-to-text turns a Telegram voice note (or the"
  echo "   UI microphone) into text. Nothing is installed by default;"
  echo "   the engine + model are ~420 MB and CPU only (English only)."
  echo ""
  echo "   This step is OPTIONAL and can be run at any time later -"
  echo "   NO reinstall needed, nothing else in the install changes:"
  echo "     - Settings -> Voice -> Download  (UI, with progress)"
  echo "     - or deploy/setup_voice.sh [model] [--tts|--woof|--both]"
  echo "   Text-to-speech supports two local engines:"
  echo "     - Underdog Woof (recommended): CPU NumPy ~41 MB, no Hugging Face login needed"
  echo "     - Pocket TTS: PyTorch CPU ~200 MB, gated Hugging Face model"
  echo "       (accept kyutai/pocket-tts + Read token + hf auth login once)"
  echo ""
  echo "   [1] Speech to text only              (~420 MB, English)"
  echo "   [2] Speech to text + text to speech  (STT + pick Underdog Woof or Pocket TTS)"
  echo "   [3] Text to speech only              (pick Underdog Woof or Pocket TTS)"
  echo "   [4] Skip (recommended if unsure) - add it later without reinstalling:"
  echo "       Settings -> Voice, or deploy/setup_voice.sh"
  echo ""

  local voice_pick=""
  read -r -p "Choose [1-4, default 4]: " voice_pick || voice_pick=""
  voice_pick="$(printf '%s' "${voice_pick:-4}" | tr -d '[:space:]')"
  case "$voice_pick" in
    1|2|3|4) ;;
    *) voice_pick="4" ;;
  esac

  if [ "$voice_pick" = "4" ]; then
    echo "   Skipped - add it later with no reinstall: Settings -> Voice, or deploy/setup_voice.sh."
  elif [ "$voice_pick" = "1" ]; then
    HIVEMIND_NO_PAUSE=1 bash "$SCRIPT_DIR/deploy/setup_voice.sh"
  else
    echo ""
    echo "   Text-to-speech provider:"
    echo "     [W] Underdog Woof  (recommended - CPU NumPy ~41 MB, no Hugging Face login needed)"
    echo "     [P] Pocket TTS     (PyTorch CPU ~200 MB, gated Hugging Face model)"
    echo "     [B] Both           (install Underdog Woof + Pocket TTS)"
    echo ""
    local tts_pick=""
    read -r -p "TTS provider [W/P/B, default W]: " tts_pick || tts_pick=""
    tts_pick="$(printf '%s' "${tts_pick:-W}" | tr '[:lower:]' '[:upper:]' | tr -d '[:space:]')"

    local tts_args=()
    local tts_pref="woof"
    case "$tts_pick" in
      P)
        tts_pref="pocket"
        if [ "$voice_pick" = "2" ]; then
          tts_args=(--both)
        else
          tts_args=(--tts)
        fi
        ;;
      B)
        tts_pref="woof"
        if [ "$voice_pick" = "2" ]; then
          tts_args=(--both --woof)
        else
          tts_args=(--tts --woof)
        fi
        ;;
      *)
        tts_pref="woof"
        if [ "$voice_pick" = "2" ]; then
          tts_args=(parakeet-q4k --woof)
        else
          tts_args=(--woof)
        fi
        ;;
    esac

    HIVEMIND_NO_PAUSE=1 bash "$SCRIPT_DIR/deploy/setup_voice.sh" "${tts_args[@]}"
    if [ -n "$PY" ] && [ -x "$PY" ]; then
      HM_TTS_PREF="$tts_pref" "$PY" -c "import os; from settings import load_settings, save_settings; s = load_settings(); s['tts_backend'] = os.environ.get('HM_TTS_PREF', 'woof'); save_settings(s)" >/dev/null 2>&1 || true
    fi
  fi
  echo ""
  echo "   [OK] step 8/9 Voice - done."
  echo ""
}

step_9() {
  init_resume_env
  echo "  =========================================================="
  echo "   [9/9] Telegram gateway (optional)"
  echo "  =========================================================="
  echo ""
  echo "   Control HiveMind from your phone via your own Telegram bot."
  echo "   You need a bot token from @BotFather in Telegram (2-3 min)"
  echo "   and two-step verification ON for your Telegram account."
  echo "   The gateway is OFF until you set it up - skipping is fine"
  echo "   (set it up anytime: ./start_gateway.sh setup)."
  echo ""
  if ask_yn "Set up the Telegram gateway now? [Y/N] " "N"; then
    HIVEMIND_NO_PAUSE=1 bash "$SCRIPT_DIR/start_gateway.sh" setup
  fi
  echo ""
  echo "   [OK] step 9/9 Telegram gateway - done."
  echo ""
}

print_summary() {
  HM_PORT="${HM_PORT:-8001}"
  echo "  =============================================================="
  echo "   Installation finished!"
  echo ""
  echo "   Start:        ./start_hivemind.sh"
  echo "   UI:           http://localhost:$HM_PORT"
  echo "   Models:       ./setup_models.sh"
  echo "   Update:       ./update.sh"
  echo "   Optional:     Telegram gateway - ./start_gateway.sh setup"
  echo "                 (docs/gateway_setup.md, off by default)"
  echo "   Optional:     Voice - deploy/setup_voice.sh [--tts|--woof|--both]"
  echo "                 (no reinstall needed, or use Settings -> Voice)"
  echo ""
  echo "   IMPORTANT: Before the first run, set a workspace"
  echo "   in the UI (field \"Workspace\") - there is no default."
  if [ -n "$UV_PATH_ADDED" ]; then
    echo ""
    echo "   NOTE: uv was installed into $UV_PATH_ADDED and added to this shell's PATH."
    echo "   NOTE: Open a NEW terminal (or add $UV_PATH_ADDED to ~/.bashrc / ~/.zshrc)"
    echo "   NOTE: before running 'uv' yourself."
  fi
  echo "  =============================================================="
  echo ""
}

# ==============================================================================
#  Main menu / dispatch
# ==============================================================================
echo ""
echo "  +=============================================================+"
echo "  |    HIVEMIND - INSTALLATION (LINUX)                          |"
echo "  |    Full setup: Python, packages, GPU backend                |"
echo "  +=============================================================+"
echo ""
echo "  What this does (you will be asked before every step):"
echo "    [1/9] Python            - set up python 3.14 environment (uv)"
echo "    [2/9] GPU backend       - CUDA (NVIDIA), Vulkan (AMD/Intel), ROCm, or CPU"
echo "    [3/9] llama.cpp backend - downloaded for the chosen backend"
echo "    [4/9] Linux checks      - CLI tools, GPU groups & Playwright OS deps"
echo "    [5/9] Desktop launcher  - optional hivemind.desktop entry"
echo "    [6/9] Models            - downloaded into your chosen folder"
echo "          (also offers optional Routing Decider and LSP packs;"
echo "           the judge role can use any installed model)"
echo "    [7/9] SearXNG           - optional web search (requires Docker)"
echo "    [8/9] Voice             - optional speech to text / text to speech"
echo "    [9/9] Telegram gateway  - optional: message HiveMind from"
echo "                              your phone via your own bot"
echo "                              (needs a @BotFather token, 2FA on)"
echo ""
echo "  Install directory: $SCRIPT_DIR (local user install)"
echo "  (For a headless systemd service in /opt/hivemind, run: ./install.sh --systemd)"
echo ""

if [ -z "$MODE" ]; then
  echo "   [Y] full install    [N] abort    [O] only the optional parts"
  echo "       (Decider / LSP / SearXNG / Voice / Telegram - for an existing"
  echo "        installation, or to add them to one you installed a while ago)"
  echo "   [L] language servers only (LSP)"
  echo "   [1-9] run only that single step (e.g. 6 = Models+Decider+LSP, 8 = Voice)"
  echo ""
  local_pick=""
  read -r -p "Install HiveMind now? [Y/N/O/L/1-9] " local_pick || local_pick="N"
  local_pick="$(printf '%s' "$local_pick" | tr '[:lower:]' '[:upper:]' | tr -d '[:space:]')"
  case "$local_pick" in
    Y) MODE="FULL" ;;
    O) MODE="O" ;;
    L) MODE="L" ;;
    1|2|3|4|5|6|7|8|9)
      MODE="STEP"
      SINGLE_STEP="$local_pick"
      ;;
    *)
      echo ""
      echo "  Aborted - nothing was installed."
      echo ""
      exit 0
      ;;
  esac
  echo ""
fi

case "$MODE" in
  FULL)
    step_1
    step_2
    step_3
    step_4
    step_5
    step_6
    step_7
    step_8
    step_9
    print_summary
    ;;
  O)
    echo "  =========================================================="
    echo "   Optional parts only"
    echo "  =========================================================="
    echo ""
    echo "   Skipping: Python, GPU backend, llama.cpp, Linux checks, launcher, model weights."
    echo "   Running : Routing decider, Language servers (LSP), SearXNG, Voice, Telegram gateway."
    echo ""
    init_resume_env
    if [ -z "$PY" ]; then
      echo "   [NOTE] No Python environment in this folder. SearXNG works on its own,"
      echo "          but Decider, Voice and the Telegram gateway need step 1/9 first."
      echo ""
    fi
    step_6b_decider
    step_6c_lsp 0
    step_7
    step_8
    step_9
    print_summary
    ;;
  L)
    echo "   Running language-server setup only [L] ..."
    echo ""
    init_resume_env
    step_6c_lsp 1
    print_summary
    ;;
  STEP)
    echo "   Running single step [$SINGLE_STEP/9] ..."
    echo ""
    init_resume_env
    case "$SINGLE_STEP" in
      1) step_1 ;;
      2) step_2 ;;
      3) step_3 ;;
      4) step_4 ;;
      5) step_5 ;;
      6) step_6 ;;
      7) step_7 ;;
      8) step_8 ;;
      9) step_9 ;;
      *)
        echo "  [ERROR] Unknown step '$SINGLE_STEP' (expected 1-9)."
        exit 1
        ;;
    esac
    print_summary
    ;;
esac
