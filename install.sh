#!/usr/bin/env bash
# ==============================================================================
#  HiveMind - Interactive Linux Installer (local user install + --systemd mode)
#  1:1 parity with install.bat on Windows.
#
#  Usage:
#    ./install.sh                         # interactive 9-step local install (asks for install dir)
#    ./install.sh --autofit | --8gb       # pre-select hardware tuning profile
#    ./install.sh --optionals             # run optional steps only (6b/6c/7/8/9)
#    ./install.sh --lsp                   # run LSP pack setup only
#    ./install.sh --step N                # run single step 1..9
#    ./install.sh --install-dir DIR       # explicit target (skips the prompt)
#    ./install.sh --systemd [flags...]    # ask dir (default /opt/hivemind), delegate to sudo
#    ./install.sh --move-to DIR           # move THIS install (incl. user data)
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
    "~/"*) raw="$HOME/${raw:2}" ;;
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

# Interactive full installs ask where to install. Enter keeps the default;
# --install-dir/--dir and HIVEMIND_INSTALL_DIR are explicit and skip this.
# CALL_CWD/HOME are the caller's, so ~ and relative paths resolve before sudo.
_ask_install_dir() {
  local default_dir="$1" raw=""
  echo "" >&2
  echo "  Where should HiveMind be installed?" >&2
  read -r -p "  Install directory [$default_dir] (Enter = default): " raw || raw=""
  raw="${raw%$'\r'}"
  if [ -z "$raw" ]; then
    raw="$default_dir"
  fi
  _expand_and_resolve_dir "$raw"
}

HM_PROFILE="${HIVEMIND_PROFILE:-}"
TARGET_DIR="${HIVEMIND_INSTALL_DIR:-}"
TARGET_EXPLICIT=0
MOVE_TO=""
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
      TARGET_EXPLICIT=1
      ;;
    --dir=*|--install-dir=*)
      TARGET_DIR="${1#*=}"
      if [ -z "$TARGET_DIR" ]; then
        echo "  [ERROR] --install-dir requires a target directory path." >&2
        exit 2
      fi
      TARGET_EXPLICIT=1
      ;;
    --move-to)
      shift
      if [ $# -eq 0 ] || [ -z "$1" ]; then
        echo "  [ERROR] --move-to requires a target directory path." >&2
        exit 2
      fi
      MOVE_TO="$1"
      ;;
    --move-to=*)
      MOVE_TO="${1#*=}"
      if [ -z "$MOVE_TO" ]; then
        echo "  [ERROR] --move-to requires a target directory path." >&2
        exit 2
      fi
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
  --install-dir, --dir DIR  Install into DIR and skip the install-directory prompt
  --move-to DIR             Move THIS existing install to DIR, including settings,
                            models, sessions and .venv; rewrites venv paths, the
                            desktop entry and (via sudo) the systemd unit
  --autofit                Pre-select auto-fit hardware profile
  --8gb                     Pre-select 8 GB reference profile
  --optionals               Run optional components only (Decider, LSP, SearXNG, Voice, Telegram)
  --lsp                     Run language-server (LSP) setup only
  --step N                  Run only step N (1-9)
  --systemd [ARGS]          Headless system-wide install via sudo deploy/install_linux.sh;
                            asks for the install directory (default /opt/hivemind).
                            ARGS: --log-dir DIR, --models-dir DIR, --service-user USER,
                            --voice, --tts, --woof, --both
  -h, --help                Show this help

  Without --install-dir (or HIVEMIND_INSTALL_DIR), a full interactive install
  asks for the install directory after you confirm it; Enter uses the current
  folder. --optionals, --lsp, --step and --move-to do not ask.
EOF
      exit 0
      ;;
    *)
      PASSTHROUGH_ARGS+=("$1")
      ;;
  esac
  shift
done

if [ -n "$TARGET_DIR" ]; then
  TARGET_EXPLICIT=1
fi

# MOVE (2026-12-09): relocate THIS install including its user data. The
# Python helper does the move + path rewrites; this wrapper only handles the
# systemd side (sudo, stop/start, ownership) when the unit runs this folder.
if [ -n "$MOVE_TO" ]; then
  if [ "$USE_SYSTEMD" -eq 1 ] || [ -n "$TARGET_DIR" ] || [ -n "$MODE" ] || [ ${#PASSTHROUGH_ARGS[@]} -gt 0 ]; then
    echo "  [ERROR] --move-to cannot be combined with other options." >&2
    exit 2
  fi
  MOVE_TO="$(_expand_and_resolve_dir "$MOVE_TO")"
  _mv_py=""
  if [ -x "$SCRIPT_DIR/.venv/bin/python" ]; then
    _mv_py="$SCRIPT_DIR/.venv/bin/python"
  elif command -v python3 >/dev/null 2>&1; then
    _mv_py="$(command -v python3)"
  fi
  if [ -z "$_mv_py" ]; then
    echo "  [ERROR] No Python found (needed for the move helper)." >&2
    exit 1
  fi
  _mv_tool="$SCRIPT_DIR/deploy/linux_install_tools.py"
  _mv_unit=0
  _mv_was_active=0
  if "$_mv_py" "$_mv_tool" unit-info --base "$SCRIPT_DIR" >/dev/null 2>&1; then
    _mv_unit=1
    if [ "$(id -u)" -ne 0 ]; then
      if ! command -v sudo >/dev/null 2>&1; then
        echo "  [ERROR] This install runs as the systemd service - re-run as root." >&2
        exit 1
      fi
      echo "  [..] This install runs as the systemd service - re-running with sudo."
      exec sudo bash "$SCRIPT_DIR/install.sh" --move-to "$MOVE_TO"
    fi
    if command -v systemctl >/dev/null 2>&1 && systemctl is-active --quiet hivemind.service 2>/dev/null; then
      _mv_was_active=1
      echo "  [..] Stopping hivemind.service for the move..."
      if ! systemctl stop hivemind.service; then
        echo "  [ERROR] Could not stop hivemind.service - nothing was moved." >&2
        exit 1
      fi
    fi
  fi
  echo "  [..] Moving $SCRIPT_DIR -> $MOVE_TO"
  "$_mv_py" "$_mv_tool" move --src "$SCRIPT_DIR" --dst "$MOVE_TO"
  _mv_rc=$?
  if [ "$_mv_rc" -ne 0 ]; then
    if [ "$_mv_was_active" -eq 1 ]; then
      systemctl start hivemind.service || echo "  [WARN] could not restart hivemind.service" >&2
    fi
    exit "$_mv_rc"
  fi
  if [ "$_mv_unit" -eq 1 ]; then
    _mv_py_new="$MOVE_TO/.venv/bin/python"
    [ -x "$_mv_py_new" ] || _mv_py_new="$_mv_py"
    mapfile -t _mv_info < <("$_mv_py_new" "$MOVE_TO/deploy/linux_install_tools.py" unit-info --base "$MOVE_TO" 2>/dev/null)
    if [ ${#_mv_info[@]} -ge 2 ]; then
      chown -R "${_mv_info[0]}:${_mv_info[1]}" "$MOVE_TO" \
        || echo "  [WARN] could not chown $MOVE_TO to ${_mv_info[0]}" >&2
      # the service user's home was the old folder (install_linux.sh sets it)
      if [ "$(getent passwd "${_mv_info[0]}" 2>/dev/null | cut -d: -f6)" = "$SCRIPT_DIR" ]; then
        usermod -d "$MOVE_TO" "${_mv_info[0]}" || echo "  [WARN] could not update the home folder of ${_mv_info[0]}" >&2
      fi
    fi
    if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
      systemctl daemon-reload || echo "  [WARN] systemctl daemon-reload failed" >&2
      if [ "$_mv_was_active" -eq 1 ]; then
        echo "  [..] Starting hivemind.service from the new folder..."
        systemctl start hivemind.service || echo "  [WARN] could not start hivemind.service - check: sudo systemctl status hivemind" >&2
      fi
    fi
  fi
  echo ""
  echo "  Done. Start HiveMind from the new folder:"
  if [ "$_mv_unit" -eq 1 ]; then
    echo "    sudo systemctl start hivemind   (if it is not running)"
  else
    echo "    cd \"$MOVE_TO\" && ./start_hivemind.sh"
  fi
  exit 0
fi

# Resolve an explicit --install-dir/--dir or HIVEMIND_INSTALL_DIR before any
# privilege switch, so relative paths, ~ and spaces resolve in the caller's
# environment. The prompt helper resolves its input the same way.
if [ -n "$TARGET_DIR" ]; then
  TARGET_DIR="$(_expand_and_resolve_dir "$TARGET_DIR")"
fi

if [ "$USE_SYSTEMD" -eq 1 ]; then
  if [ ! -d /run/systemd/system ]; then
    echo "  [WARN] systemd is not running on this host; --systemd cannot enable the service." >&2
    echo "         For a normal local install without systemd, run ./install.sh instead." >&2
  fi
  if [ "$TARGET_EXPLICIT" -eq 0 ]; then
    TARGET_DIR="$(_ask_install_dir "/opt/hivemind")"
    echo "  [..] Install directory: $TARGET_DIR"
  fi
  PASSTHROUGH_ARGS+=(--install-dir "$TARGET_DIR")
  # Resolve relative or ~/ paths for --models-dir/--log-dir BEFORE sudo drops
  # the caller's cwd and $HOME.
  _resolved_args=()
  _j=0
  while [ $_j -lt ${#PASSTHROUGH_ARGS[@]} ]; do
    _pa="${PASSTHROUGH_ARGS[$_j]}"
    case "$_pa" in
      --models-dir|--log-dir)
        _resolved_args+=("$_pa")
        if [ $((_j + 1)) -lt ${#PASSTHROUGH_ARGS[@]} ]; then
          _j=$((_j + 1))
          _resolved_args+=("$(_expand_and_resolve_dir "${PASSTHROUGH_ARGS[$_j]}")")
        fi
        ;;
      --models-dir=*)
        _val="${_pa#*=}"
        if [ -z "$_val" ]; then
          echo "  [ERROR] --models-dir requires a directory path." >&2
          exit 2
        fi
        _resolved_args+=("--models-dir=$(_expand_and_resolve_dir "$_val")")
        ;;
      --log-dir=*)
        _val="${_pa#*=}"
        if [ -z "$_val" ]; then
          echo "  [ERROR] --log-dir requires a directory path." >&2
          exit 2
        fi
        _resolved_args+=("--log-dir=$(_expand_and_resolve_dir "$_val")")
        ;;
      *)
        _resolved_args+=("$_pa")
        ;;
    esac
    _j=$((_j + 1))
  done
  PASSTHROUGH_ARGS=("${_resolved_args[@]}")
  _sudo_env=()
  for _ev in HIVEMIND_INSTALL_DIR HIVEMIND_LOG_DIR HIVEMIND_MODELS_DIR HIVEMIND_SERVICE_USER HIVEMIND_GPU_BACKEND HIVEMIND_PROFILE HIVEMIND_VOICE HIVEMIND_TTS HIVEMIND_WOOF; do
    if [ "$_ev" = "HIVEMIND_INSTALL_DIR" ] && [ -n "$TARGET_DIR" ]; then
      _sudo_env+=("HIVEMIND_INSTALL_DIR=$TARGET_DIR")
    elif [ "$_ev" = "HIVEMIND_MODELS_DIR" ] || [ "$_ev" = "HIVEMIND_LOG_DIR" ]; then
      if [ -n "${!_ev:-}" ]; then
        _sudo_env+=("${_ev}=$(_expand_and_resolve_dir "${!_ev}")")
      fi
    elif [ -n "${!_ev:-}" ]; then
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

_guard_target_dir() {
  local dir="$1" root home_dir
  local -a system_roots=(/bin /boot /dev /etc /home /lib /lib64 /opt /proc /root
                         /run /sbin /srv /sys /tmp /usr /var /var/log /var/lib)
  if [ -z "$dir" ] || [ "$dir" = "/" ]; then
    echo "  [ERROR] Refusing to use '/' as install directory." >&2
    exit 1
  fi
  for root in "${system_roots[@]}"; do
    if [ "$dir" = "$root" ]; then
      echo "  [ERROR] Refusing to use system directory '$dir' as install directory." >&2
      exit 1
    fi
  done
  for home_dir in "${HOME:-}" "${SUDO_USER:+$(getent passwd "$SUDO_USER" 2>/dev/null | cut -d: -f6)}"; do
    [ -n "$home_dir" ] || continue
    if [ "$dir" = "$(_expand_and_resolve_dir "$home_dir")" ]; then
      echo "  [ERROR] Refusing to use home directory '$dir' itself as install directory." >&2
      exit 1
    fi
  done
  if [ -e "$dir" ] && [ ! -d "$dir" ]; then
    echo "  [ERROR] Target '$dir' exists and is not a directory." >&2
    exit 1
  fi
  if [ -d "$dir" ] && [ -n "$(ls -A "$dir" 2>/dev/null)" ]; then
    if [ ! -f "$dir/server.py" ] || [ ! -f "$dir/core/version.py" ]; then
      echo "  [ERROR] Target '$dir' is not empty and is not a HiveMind install." >&2
      exit 1
    fi
  fi
}

# Copy the release tree to a custom local target. This is called only after a
# full install was confirmed (or for an explicit --dir with an optional/single
# step run), so answering N at the menu copies nothing.
_sync_to_target_dir() {
  [ -n "${TARGET_DIR:-}" ] || return 0
  TARGET_DIR="$(_expand_and_resolve_dir "$TARGET_DIR")"
  if [ "$TARGET_DIR" = "$SCRIPT_DIR" ]; then
    if [ "$(id -u)" -ne 0 ] && [ ! -w "$SCRIPT_DIR" ]; then
      echo "  [ERROR] Install directory '$SCRIPT_DIR' is not writable by the current user." >&2
      echo "         Pick another directory, or use ./install.sh --systemd for a root-owned service install." >&2
      exit 1
    fi
    return 0
  fi
  if [[ "$TARGET_DIR" == "$SCRIPT_DIR"/* ]] || [[ "$SCRIPT_DIR" == "$TARGET_DIR"/* ]]; then
    echo "  [ERROR] Target dir ($TARGET_DIR) and source dir ($SCRIPT_DIR) must not be nested." >&2
    exit 1
  fi
  _guard_target_dir "$TARGET_DIR"
  # Local installs never fall back to sudo. Fail clearly instead of leaving a
  # half-copied root-owned target; --systemd is the supported root install path.
  local _probe="$TARGET_DIR"
  if [ -d "$_probe" ]; then
    if [ ! -w "$_probe" ]; then
      echo "  [ERROR] Install directory '$_probe' is not writable by the current user." >&2
      echo "         Pick another directory, or use ./install.sh --systemd for a root-owned service install." >&2
      exit 1
    fi
  else
    while [ ! -e "$_probe" ] && [ "$_probe" != "/" ]; do
      _probe="$(dirname "$_probe")"
    done
    if [ ! -w "$_probe" ]; then
      echo "  [ERROR] Cannot create install directory '$TARGET_DIR': '$_probe' is not writable by the current user." >&2
      echo "         Pick another directory, or use ./install.sh --systemd for a root-owned service install." >&2
      exit 1
    fi
  fi
  echo "  [..] Syncing HiveMind to custom install directory: $TARGET_DIR"
  if ! mkdir -p "$TARGET_DIR"; then
    echo "  [ERROR] Could not create install directory '$TARGET_DIR'." >&2
    exit 1
  fi
  _EXCLUDES=(
    .git .venv node_modules settings.json presets.json gateway.toml BUILD_INFO.txt
    sessions logs stt models llama .cache .local voice_models tts-venv models.json default_workspace
    memory.json soul.json automations.json memories_db.json vision_model.json routing_weights.json
    gateway_state.json gateway_audit.jsonl gateway.disabled gateway.pid gateway.lock
    'gateway_state.*' 'gateway_audit.jsonl.*' runtime_models.json token_stats.json run_counter.json .env
    custom_prompts .hive_uploads learning_logs learning/sessions context/projects
    context/last_workspace.json context/decider_cache.json
    model_configs/user model_configs/learned model_configs/learning_logs model_configs/gguf_filename_tags.json
    infra/sessions searxng-config/settings.yml searxng-config/docker-compose.yml
    bench/results bench/.work _update_tmp 'update_backup_*' 'update_removed_*' update_manifest_installed.txt
  )
  if command -v rsync >/dev/null 2>&1; then
    _ex_args=()
    for _e in "${_EXCLUDES[@]}"; do _ex_args+=(--exclude "/$_e"); done
    _ex_args+=(--exclude __pycache__)
    if ! rsync -a "${_ex_args[@]}" "$SCRIPT_DIR"/ "$TARGET_DIR"/; then
      echo "  [ERROR] Copying HiveMind to '$TARGET_DIR' failed (rsync)." >&2
      exit 1
    fi
  else
    _ex_args=()
    for _e in "${_EXCLUDES[@]}"; do _ex_args+=(--exclude "./$_e"); done
    _ex_args+=(--exclude __pycache__)
    if ! tar -C "$SCRIPT_DIR" "${_ex_args[@]}" -cf - . | tar -C "$TARGET_DIR" -xf -; then
      echo "  [ERROR] Copying HiveMind to '$TARGET_DIR' failed (tar)." >&2
      exit 1
    fi
  fi
  SCRIPT_DIR="$TARGET_DIR"
  cd "$SCRIPT_DIR"
}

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

# GPU-RUNTIME (audit 2026-12-09): /dev/kfd only proves the amdgpu kernel
# driver and a render node only proves a GPU - the rocm / vulkan llama.cpp
# builds also need their user-space libraries. Same detection as
# deploy/install_linux.sh, but this user-level installer installs no distro
# packages: it only prints hints. The ldconfig output is captured first so
# an early-exiting `grep -q` (SIGPIPE) cannot trip pipefail.
hm_ldconfig_has() {
  local lib="$1" ldc out
  for ldc in ldconfig /sbin/ldconfig /usr/sbin/ldconfig; do
    if command -v "$ldc" >/dev/null 2>&1; then
      out="$("$ldc" -p 2>/dev/null)" || out=""
      [[ "$out" == *"$lib"* ]] && return 0
      return 1
    fi
  done
  return 1
}

hm_has_rocm_userspace() {
  command -v rocminfo >/dev/null 2>&1 || return 1
  [ -d /opt/rocm ] && return 0
  hm_ldconfig_has libamdhip64
}

hm_has_render_node() {
  compgen -G "/dev/dri/renderD*" >/dev/null 2>&1
}

hm_has_vulkan_runtime() {
  hm_ldconfig_has libvulkan.so.1
}

hm_has_nvidia_gpu() {
  local _nv=""
  command -v nvidia-smi >/dev/null 2>&1 || return 1
  _nv="$(nvidia-smi --query-gpu=name --format=csv,noheader 2>/dev/null)" || return 1
  [[ "$_nv" =~ [[:alnum:]] ]] && [[ "$_nv" != ERROR:* ]]
}

# Prints the backend a fresh install should default to: cuda | rocm | vulkan | cpu.
hm_detect_backend() {
  if hm_has_nvidia_gpu; then
    echo "cuda"
  elif hm_has_rocm_userspace; then
    echo "rocm"
  elif hm_has_render_node && hm_has_vulkan_runtime; then
    echo "vulkan"
  else
    echo "cpu"
  fi
}

hm_print_vulkan_runtime_hint() {
  echo "   Install the Vulkan runtime, then re-run this step:"
  echo "     Debian/Ubuntu: sudo apt-get install libvulkan1 mesa-vulkan-drivers"
  echo "     Fedora:        sudo dnf install vulkan-loader mesa-vulkan-drivers"
  echo "     Arch:          sudo pacman -S --needed vulkan-icd-loader vulkan-radeon   (Intel: vulkan-intel)"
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
    BACKEND="$(hm_detect_backend)"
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
  if hm_has_rocm_userspace; then
    hm_rocm=1
  fi
  local hm_render=0
  if hm_has_render_node; then
    hm_render=1
  fi
  local hm_vk_rt=0
  if hm_has_vulkan_runtime; then
    hm_vk_rt=1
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
    echo "   AMD GPU with ROCm user-space detected (rocminfo + /opt/rocm or libamdhip64)."
    echo "   ROCm recommended ([V] Vulkan also works on AMD GPUs)."
    echo ""
    default_choice="R"
  elif [ "$hm_render" -eq 1 ] && [ "$hm_vk_rt" -eq 1 ]; then
    if [ -e /dev/kfd ]; then
      echo "   [HINT] /dev/kfd exists but the ROCm user-space is missing (rocminfo +"
      echo "          /opt/rocm or libamdhip64) - ROCm would not run; Vulkan works."
    fi
    echo "   No NVIDIA GPU detected - Vulkan recommended for AMD/Intel (or [P] for CPU)."
    echo ""
    default_choice="V"
  elif [ "$hm_render" -eq 1 ]; then
    echo "   [HINT] A GPU render node exists (/dev/dri/renderD*), but the Vulkan"
    echo "          runtime (libvulkan.so.1) is missing - the Vulkan build cannot start."
    hm_print_vulkan_runtime_hint
    echo "   Defaulting to [P] CPU until the runtime is installed."
    echo ""
    default_choice="P"
  else
    echo "   [HINT] No GPU render node (/dev/dri/renderD*) found - defaulting to [P] CPU."
    echo "          (In a VM/container, pass the GPU through to use Vulkan/ROCm.)"
    echo ""
    default_choice="P"
  fi

  local be_pick=""
  read -r -p "Choose backend [V/C/R/P, default $default_choice]: " be_pick || be_pick=""
  be_pick="$(printf '%s' "${be_pick:-$default_choice}" | tr '[:lower:]' '[:upper:]' | tr -d '[:space:]')"
  case "$be_pick" in
    C|CUDA)   BACKEND="cuda" ;;
    R|ROCM)   BACKEND="rocm" ;;
    P|CPU)    BACKEND="cpu" ;;
    V|VULKAN) BACKEND="vulkan" ;;
    *)
      echo "   Unknown choice '$be_pick' - using the default [$default_choice]."
      case "$default_choice" in
        C) BACKEND="cuda" ;;
        R) BACKEND="rocm" ;;
        P) BACKEND="cpu" ;;
        *) BACKEND="vulkan" ;;
      esac
      ;;
  esac
  if [ "$BACKEND" = "rocm" ] && [ "$hm_rocm" -ne 1 ]; then
    echo "   [HINT] ROCm selected but the ROCm user-space was not found (rocminfo +"
    echo "          /opt/rocm or libamdhip64) - install ROCm or llama-server will not start."
  elif [ "$BACKEND" = "vulkan" ] && { [ "$hm_render" -ne 1 ] || [ "$hm_vk_rt" -ne 1 ]; }; then
    echo "   [HINT] Vulkan selected but no render node or no libvulkan.so.1 was found."
    hm_print_vulkan_runtime_hint
  fi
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
  local vram_src="auto-detected"
  [ -n "$VRAM_FROM_SETTINGS" ] && vram_src="kept from settings.json"
  echo "   VRAM budget: $VRAM GB ($vram_src; adjustable in Quick Start / Models tab)"
  echo ""

  local port_in=""
  read -r -p "Server port [Enter = keep $HM_PORT]: " port_in || port_in=""
  if [[ "$port_in" =~ ^[0-9]{1,5}$ ]] && [ "$((10#$port_in))" -ge 1 ] && [ "$((10#$port_in))" -le 65535 ]; then
    HM_PORT="$((10#$port_in))"
  elif [ -n "$port_in" ]; then
    echo "   [WARN] '$port_in' is not a port (1-65535) - keeping $HM_PORT."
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
    # One generator for install, update refresh and --move-to:
    # deploy/linux_install_tools.py (stdlib only, so system python3 works).
    local _de_py="${PY:-}"
    if [ -z "$_de_py" ] || [ ! -x "$_de_py" ]; then
      _de_py="$(command -v python3 2>/dev/null || true)"
    fi
    if [ -n "$_de_py" ]; then
      "$_de_py" "$SCRIPT_DIR/deploy/linux_install_tools.py" desktop --base "$SCRIPT_DIR" \
        || echo "   [WARN] Could not write the desktop entry." >&2
    else
      echo "   [WARN] No Python found - desktop entry skipped (run step 1 first)." >&2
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
  echo "   Routing decider (optional): a small CPU classifier that picks"
  echo "   direct answer vs. code run in Auto mode. It needs gliner2 + CPU torch"
  echo "   (~2.5 GB env) plus the model (~1-2 GB). When installed, Auto uses it"
  echo "   by itself. Without it, keyword rules decide."
  # REPAIR: a kept decider model means it was installed before - reinstall
  # the package without a question (a rebuilt .venv loses it).
  if compgen -G "$SCRIPT_DIR/models/decider/gliner25-decide/*" >/dev/null 2>&1; then
    echo "   Installed before - checking and repairing it now."
  elif ! ask_yn "Install the decider environment + model? [y/N] " "N"; then
    echo "   Skipped. Add it later: ./install.sh --optionals"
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
  echo "   Directory:    $SCRIPT_DIR"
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
if [ "$TARGET_EXPLICIT" -eq 1 ]; then
  echo "  Install directory: $TARGET_DIR (explicit)"
elif [ -z "$MODE" ] || [ "$MODE" = "FULL" ]; then
  echo "  Install directory: $SCRIPT_DIR (default; you will be asked after confirming)"
else
  echo "  Install directory: $SCRIPT_DIR"
fi
echo "  (For a headless systemd service, run: ./install.sh --systemd - asks for the directory, default /opt/hivemind)"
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

# Ask only for an interactive full install (after the confirmation above).
# Explicit --install-dir/--dir/HIVEMIND_INSTALL_DIR skips the prompt; optional,
# LSP and single-step modes never prompt, but honor an explicit target.
if [ "$MODE" = "FULL" ] && [ "$TARGET_EXPLICIT" -eq 0 ]; then
  TARGET_DIR="$(_ask_install_dir "$SCRIPT_DIR")"
  echo "  [..] Install directory: $TARGET_DIR"
fi
if [ "$MODE" = "FULL" ] || [ "$TARGET_EXPLICIT" -eq 1 ]; then
  _sync_to_target_dir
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
