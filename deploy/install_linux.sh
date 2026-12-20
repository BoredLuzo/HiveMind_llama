#!/usr/bin/env bash
# HiveMind Linux systemd installer: system deps + venv + llama.cpp + systemd service.
# For an interactive local user install (no sudo), run ./install.sh instead.
# Usage: sudo deploy/install_linux.sh [--install-dir DIR] [--log-dir DIR] [--models-dir DIR] [--service-user USER] [--autofit|--8gb] [--voice|--tts|--woof|--both]
set -euo pipefail

CALL_CWD="$PWD"
_src_path="${BASH_SOURCE[0]}"
_real_src="$(readlink -f "$_src_path" 2>/dev/null || printf '%s' "$_src_path")"
SCRIPT_DIR="$(cd "$(dirname "$_real_src")" && pwd -P)"
# The script lives in deploy/ in the repo, but every sync path below is
# relative to the repo root. Documented usage is `sudo deploy/install_linux.sh`.
if [ -f "$SCRIPT_DIR/../pyproject.toml" ] && [ ! -f "$SCRIPT_DIR/pyproject.toml" ]; then
  SCRIPT_DIR="$(cd "$SCRIPT_DIR/.." && pwd -P)"
fi

_expand_and_resolve_path() {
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

INSTALL_DIR="${HIVEMIND_INSTALL_DIR:-/opt/hivemind}"
SERVICE_FILE="/etc/systemd/system/hivemind.service"
LOG_DIR="${HIVEMIND_LOG_DIR:-/var/log/hivemind}"
MODELS_DIR_ARG="${HIVEMIND_MODELS_DIR:-}"
SVC_USER="${HIVEMIND_SERVICE_USER:-hivemind}"
# VOICE=1 (or --voice) also downloads the optional speech-to-text engine
# + model (English, CPU only, ~420 MB). Default: skip.
VOICE="${HIVEMIND_VOICE:-0}"
TTS="${HIVEMIND_TTS:-0}"
WOOF="${HIVEMIND_WOOF:-0}"
PROFILE="${HIVEMIND_PROFILE:-}"
PROFILE_EXPLICIT=0
if [ -n "$PROFILE" ]; then
  PROFILE_EXPLICIT=1
fi
while [ $# -gt 0 ]; do
  case "$1" in
    --dir|--install-dir)
      shift
      if [ $# -eq 0 ] || [ -z "$1" ]; then
        echo "Error: --install-dir requires a directory path." >&2
        exit 2
      fi
      INSTALL_DIR="$1"
      ;;
    --install-dir=*|--dir=*)
      INSTALL_DIR="${1#*=}"
      if [ -z "$INSTALL_DIR" ]; then
        echo "Error: --install-dir requires a directory path." >&2
        exit 2
      fi
      ;;
    --log-dir)
      shift
      if [ $# -eq 0 ] || [ -z "$1" ]; then
        echo "Error: --log-dir requires a directory path." >&2
        exit 2
      fi
      LOG_DIR="$1"
      ;;
    --log-dir=*)
      LOG_DIR="${1#*=}"
      if [ -z "$LOG_DIR" ]; then
        echo "Error: --log-dir requires a directory path." >&2
        exit 2
      fi
      ;;
    --models-dir)
      shift
      if [ $# -eq 0 ] || [ -z "$1" ]; then
        echo "Error: --models-dir requires a directory path." >&2
        exit 2
      fi
      MODELS_DIR_ARG="$1"
      ;;
    --models-dir=*)
      MODELS_DIR_ARG="${1#*=}"
      if [ -z "$MODELS_DIR_ARG" ]; then
        echo "Error: --models-dir requires a directory path." >&2
        exit 2
      fi
      ;;
    --service-user)
      shift
      if [ $# -eq 0 ] || [ -z "$1" ]; then
        echo "Error: --service-user requires a username." >&2
        exit 2
      fi
      SVC_USER="$1"
      ;;
    --service-user=*)
      SVC_USER="${1#*=}"
      if [ -z "$SVC_USER" ]; then
        echo "Error: --service-user requires a username." >&2
        exit 2
      fi
      ;;
    --voice) VOICE=1 ;;
    --tts) TTS=1 ;;
    --woof) WOOF=1 ;;
    --both) VOICE=1; WOOF=1 ;;
    --autofit) PROFILE="autofit"; PROFILE_EXPLICIT=1 ;;
    --8gb|--reference-8gb) PROFILE="8gb"; PROFILE_EXPLICIT=1 ;;
    --help|-h)
      cat <<'EOF'
Usage: sudo deploy/install_linux.sh [OPTIONS]

Options:
  --install-dir, --dir DIR   Target installation directory (default: /opt/hivemind)
  --log-dir DIR              Log directory (default: /var/log/hivemind)
  --models-dir DIR           Custom GGUF models directory (optional)
  --service-user USER        Systemd service user (default: hivemind)
  --autofit | --8gb          Hardware settings profile (default: autofit)
  --voice | --tts | --woof   Optional speech-to-text / text-to-speech setup
  --both                     Install speech-to-text + Underdog Woof TTS
  -h, --help                 Show this help
EOF
      exit 0
      ;;
    *)
      echo "Error: unknown option '$1' (run with --help for usage)." >&2
      exit 2
      ;;
  esac
  shift
done

INSTALL_DIR="$(_expand_and_resolve_path "$INSTALL_DIR")"
LOG_DIR="$(_expand_and_resolve_path "$LOG_DIR")"
if [ -n "$MODELS_DIR_ARG" ]; then
  MODELS_DIR_ARG="$(_expand_and_resolve_path "$MODELS_DIR_ARG")"
fi

# TARGET-GUARD (audit 2026-12-09): `--dir /` or `--dir /usr` used to feed
# `rsync --delete` and `chown -R` with a system root (and slipped past the
# nesting check in step [3/8]). Refuse system roots and $HOME itself, and
# only accept an existing non-empty target that already is a HiveMind
# install (install dir) or a HiveMind log dir. Runs before any sync/chown.
_guard_target_dir() {
  local kind="$1" dir="$2" root home_dir
  local -a system_roots=(/bin /boot /dev /etc /home /lib /lib64 /opt /proc /root
                         /run /sbin /srv /sys /tmp /usr /var /var/log /var/lib)
  if [ -z "$dir" ] || [ "$dir" = "/" ]; then
    echo "Error: refusing to use '/' as the $kind directory." >&2
    exit 1
  fi
  for root in "${system_roots[@]}"; do
    if [ "$dir" = "$root" ]; then
      echo "Error: refusing to use the system directory '$dir' as the $kind directory." >&2
      echo "       Pick a dedicated subdirectory instead (e.g. $root/hivemind)." >&2
      exit 1
    fi
  done
  for home_dir in "${HOME:-}" "${SUDO_USER:+$(getent passwd "$SUDO_USER" 2>/dev/null | cut -d: -f6)}"; do
    [ -n "$home_dir" ] || continue
    if [ "$dir" = "$(_expand_and_resolve_path "$home_dir")" ]; then
      echo "Error: refusing to use the home directory '$dir' itself as the $kind directory." >&2
      echo "       Pick a dedicated subdirectory instead (e.g. $dir/hivemind)." >&2
      exit 1
    fi
  done
  if [ -e "$dir" ] && [ ! -d "$dir" ]; then
    echo "Error: $kind directory '$dir' exists but is not a directory." >&2
    exit 1
  fi
  if [ -d "$dir" ] && [ -n "$(ls -A "$dir" 2>/dev/null)" ]; then
    case "$kind" in
      install)
        if [ -f "$dir/server.py" ] && [ -f "$dir/core/version.py" ]; then
          return 0
        fi
        echo "Error: install directory '$dir' is not empty and is not a HiveMind install" >&2
        echo "       (no server.py + core/version.py). rsync --delete would wipe its contents." >&2
        ;;
      *)
        if [ -f "$dir/hivemind.log" ]; then
          return 0
        fi
        echo "Error: log directory '$dir' is not empty and holds no hivemind.log." >&2
        echo "       chown -R would hand its contents to the service user." >&2
        ;;
    esac
    exit 1
  fi
  return 0
}
_guard_target_dir install "$INSTALL_DIR"
_guard_target_dir log "$LOG_DIR"

if [ -z "$PROFILE" ]; then
  PROFILE="autofit"
fi
if [ "$PROFILE" = "reference" ] || [ "$PROFILE" = "reference-8gb" ]; then
  PROFILE="8gb"
fi

# GPU-RUNTIME (audit 2026-12-09): /dev/kfd only proves the amdgpu kernel
# driver - without the ROCm user-space the rocm llama.cpp build cannot load
# libamdhip64. Likewise a render node without libvulkan.so.1 cannot run the
# vulkan build. Probe the user-space libraries, not just the device nodes.
# `ldconfig -p` output is captured first: piping it into `grep -q` can trip
# pipefail via SIGPIPE.
_ldconfig_has() {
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
_has_rocm_userspace() {
  command -v rocminfo >/dev/null 2>&1 || return 1
  [ -d /opt/rocm ] && return 0
  _ldconfig_has libamdhip64
}
_has_render_node() {
  compgen -G "/dev/dri/renderD*" >/dev/null 2>&1
}

GPU_BACKEND_EXPLICIT=0
if [ -n "${HIVEMIND_GPU_BACKEND:-}" ]; then
  LLAMA_BACKEND="$HIVEMIND_GPU_BACKEND"
  GPU_BACKEND_EXPLICIT=1
elif command -v nvidia-smi >/dev/null 2>&1 \
     && _nv_gpus="$(nvidia-smi --query-gpu=name --format=csv,noheader 2>/dev/null)" \
     && [[ "$_nv_gpus" =~ [[:alnum:]] ]]; then
  LLAMA_BACKEND="cuda"
elif _has_rocm_userspace; then
  LLAMA_BACKEND="rocm"
elif _has_render_node; then
  if [ -e /dev/kfd ]; then
    echo "  [WARN] /dev/kfd exists but the ROCm user-space (rocminfo + /opt/rocm or libamdhip64) is missing - using vulkan." >&2
  fi
  LLAMA_BACKEND="vulkan"
else
  if [ -e /dev/kfd ]; then
    echo "  [WARN] /dev/kfd exists but the ROCm user-space is missing and there is no /dev/dri/renderD* node - using cpu." >&2
  fi
  LLAMA_BACKEND="cpu"
fi

echo "=== HiveMind Linux Installation (backend: $LLAMA_BACKEND, profile: $PROFILE) ==="

if [ "$(id -u)" -ne 0 ]; then
  echo "Error: run as root (sudo $0) - or run ./install.sh for a local user installation."
  exit 1
fi

if [ ! -d /run/systemd/system ]; then
  echo "  [WARN] systemd is not running on this host - --systemd installs the unit but cannot enable/start it." >&2
  echo "         Use ./install.sh for a normal local install without systemd." >&2
fi

if [ "$PROFILE" != "autofit" ] && [ "$PROFILE" != "8gb" ]; then
  echo "Error: HIVEMIND_PROFILE must be autofit or 8gb (got: $PROFILE)"
  exit 1
fi

if [ "$LLAMA_BACKEND" != "vulkan" ] && [ "$LLAMA_BACKEND" != "cpu" ] && [ "$LLAMA_BACKEND" != "rocm" ] && [ "$LLAMA_BACKEND" != "cuda" ]; then
  echo "Error: HIVEMIND_GPU_BACKEND must be vulkan, cpu, rocm or cuda (got: $LLAMA_BACKEND)"
  exit 1
fi

if ! id -u "$SVC_USER" &>/dev/null; then
  echo "[1/8] Creating $SVC_USER user..."
  useradd --system --shell /usr/sbin/nologin --home-dir "$INSTALL_DIR" "$SVC_USER"
else
  echo "[1/8] User $SVC_USER already exists."
  _cur_home=""
  if _ent="$(getent passwd "$SVC_USER" 2>/dev/null)"; then
    _cur_home="$(printf '%s\n' "$_ent" | cut -d: -f6)"
  fi
  if [ -n "$_cur_home" ] && [ "$_cur_home" != "$INSTALL_DIR" ]; then
    usermod -d "$INSTALL_DIR" "$SVC_USER" || echo "  [WARN] could not update $SVC_USER home dir to $INSTALL_DIR" >&2
  fi
fi
SVC_GROUP="$(id -gn "$SVC_USER" 2>/dev/null || printf '%s' "$SVC_USER")"
for _grp in render video; do
  if getent group "$_grp" >/dev/null 2>&1; then
    usermod -aG "$_grp" "$SVC_USER" || echo "  [WARN] could not add $SVC_USER to $_grp group" >&2
  fi
done

# TRAVERSE-PREFLIGHT (audit 2026-12-17): custom systemd install/log/models dirs
# under a private home (e.g. /home/alice/hivemind) fail at service start when
# the service user cannot traverse the existing parent. Detect that now, before
# packages or files are installed, and fail with an actionable hint.
_check_svc_traverse() {
  local kind="$1" dir="$2" probe ok=0
  probe="$dir"
  if [ -e "$probe" ] && [ "$probe" != "/" ]; then
    probe="$(dirname "$probe")"
  fi
  while [ ! -e "$probe" ] && [ "$probe" != "/" ]; do
    probe="$(dirname "$probe")"
  done
  if command -v runuser >/dev/null 2>&1 && runuser -u "$SVC_USER" -- test -x "$probe" 2>/dev/null; then
    ok=1
  elif su -s /bin/sh "$SVC_USER" -c 'test -x "$1"' sh "$probe" 2>/dev/null; then
    ok=1
  fi
  if [ "$ok" -ne 1 ]; then
    echo "Error: service user '$SVC_USER' cannot traverse '$probe' for the $kind directory (missing execute permission)." >&2
    echo "       Choose a $kind directory under /opt or /srv (e.g. /opt/hivemind, /srv/hivemind)," >&2
    echo "       or grant access first: sudo setfacl -m u:$SVC_USER:x '$probe' (or chmod o+x)." >&2
    exit 1
  fi
}
_check_svc_traverse install "$INSTALL_DIR"
_check_svc_traverse log "$LOG_DIR"
if [ -n "$MODELS_DIR_ARG" ]; then
  _check_svc_traverse models "$MODELS_DIR_ARG"
fi

echo "[2/8] Installing system dependencies..."
# UV-CONSISTENCY (2026-09-09): uv provisions the interpreter and the venv,
# so the host only needs curl. python3/pip stay installed where the distro
# pulls them in anyway - they are the legacy fallback in step [4/8].
# OFFLINE (audit r4): a package-manager failure must not abort the whole
# install - with curl already present (or the python3+pip fallback in
# step [4/8]) an air-gapped re-run still completes. Warn loudly instead.
# VULKAN-RUNTIME (audit 2026-12-09): the vulkan llama.cpp build needs the
# Vulkan loader + a Mesa ICD; a minimal server image ships neither.
_apt_vk=()
_dnf_vk=()
_pac_vk=()
if [ "$LLAMA_BACKEND" = "vulkan" ]; then
  _apt_vk=(libvulkan1 mesa-vulkan-drivers)
  _dnf_vk=(vulkan-loader mesa-vulkan-drivers)
  _pac_vk=(vulkan-icd-loader vulkan-radeon vulkan-intel)
fi
if command -v apt-get >/dev/null 2>&1; then
  apt-get update -qq || echo "  [WARN] apt-get update failed (offline?) - continuing" >&2
  apt-get install -y -qq curl ca-certificates python3 python3-venv python3-pip ${_apt_vk[@]+"${_apt_vk[@]}"} \
    || echo "  [WARN] apt-get install failed (offline?) - continuing" >&2
elif command -v dnf >/dev/null 2>&1; then
  dnf install -y curl python3 python3-pip ${_dnf_vk[@]+"${_dnf_vk[@]}"} \
    || echo "  [WARN] dnf install failed (offline?) - continuing" >&2
elif command -v pacman >/dev/null 2>&1; then
  # No -Sy database refresh here: a refresh without a full upgrade is a partial
  # upgrade, which Arch does not support. Install against the synced db.
  pacman -S --needed --noconfirm curl python python-pip ${_pac_vk[@]+"${_pac_vk[@]}"} \
    || echo "  [WARN] pacman install failed (offline?) - continuing" >&2
else
  echo "  (unknown package manager — install curl manually)"
fi
if [ "$LLAMA_BACKEND" = "vulkan" ]; then
  _vk_problem=""
  if ! _has_render_node; then
    _vk_problem="no /dev/dri/renderD* GPU render node"
  elif ! _ldconfig_has libvulkan.so.1; then
    _vk_problem="the Vulkan runtime (libvulkan.so.1) is not installed"
  fi
  if [ -n "$_vk_problem" ]; then
    if [ "$GPU_BACKEND_EXPLICIT" = "1" ]; then
      echo "  [WARN] HIVEMIND_GPU_BACKEND=vulkan but $_vk_problem - llama.cpp may fail to start." >&2
    else
      echo "  [WARN] vulkan backend unusable: $_vk_problem - falling back to cpu." >&2
      echo "         Install the Vulkan runtime (apt: libvulkan1 mesa-vulkan-drivers |" >&2
      echo "         dnf: vulkan-loader mesa-vulkan-drivers | pacman: vulkan-icd-loader vulkan-radeon vulkan-intel)" >&2
      echo "         and re-run with HIVEMIND_GPU_BACKEND=vulkan to use the GPU." >&2
      LLAMA_BACKEND="cpu"
    fi
  fi
fi
echo "  GPU backend: $LLAMA_BACKEND"

_UV_BIN="$(command -v uv 2>/dev/null)" || _UV_BIN=""
if [ -x "/usr/local/bin/uv" ]; then
  _UV_BIN="/usr/local/bin/uv"
  export PATH="/usr/local/bin:$PATH"
fi
if [ -z "$_UV_BIN" ] || [[ "$_UV_BIN" == /root/* ]] || [ ! -x /usr/local/bin/uvx ]; then
  echo "  Installing uv (astral.sh) into /usr/local/bin (accessible to service user)..."
  # OFFLINE (audit r4): a failed curl|sh used to abort the whole installer
  # (pipefail + set -e). Fall through instead - step [4/8] has a
  # python3+pip fallback.
  if ! curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR="/usr/local/bin" sh; then
    echo "  [WARN] uv could not be installed (offline?) - step [4/8] falls back to python3+pip." >&2
  fi
  export PATH="/usr/local/bin:$HOME/.local/bin:$PATH"
fi
# UV-PATH (2026-10-17): uv is installed to /usr/local/bin, which a normal
# login shell has on PATH - but a sudo session with a hardened secure_path, a
# container, or a shell that was already open before the install may not see
# it. Do not fail silently (or half-installed): name the problem and the fix.
if command -v uv >/dev/null 2>&1; then
  uv --version
else
  echo "  [WARN] uv is installed but NOT on this shell's PATH."
  echo "         Open a new shell (or: export PATH=\"\$PATH:/usr/local/bin\") and"
  echo "         re-run this installer. Step [4/8] falls back to python3+pip now."
fi

echo "[3/8] Syncing installation to $INSTALL_DIR ..."
if [ "$SCRIPT_DIR" != "$INSTALL_DIR" ]; then
  if [[ "$INSTALL_DIR" == "$SCRIPT_DIR"/* ]] || [[ "$SCRIPT_DIR" == "$INSTALL_DIR"/* ]]; then
    echo "Error: INSTALL_DIR ($INSTALL_DIR) and source dir ($SCRIPT_DIR) must not be nested inside each other." >&2
    exit 1
  fi
  mkdir -p "$INSTALL_DIR"
  # COPY-WITHOUT-STATE (audit 2026-10-17): a plain `cp -r .` from a developer
  # checkout copied settings.json (the local workspace path!), sessions/ and
  # logs/ into /opt/hivemind - the install then looked like someone else's
  # machine. rsync keeps the tree but skips user state and heavy build dirs.
  # RE-RUN-DATA (2026-11-04): with --delete every not-excluded destination
  # file missing from the source is deleted. The exclude list therefore
  # covers all runtime/user data (models, llama builds, caches, chats, state).
  # model_configs/ is SOURCE code and must stay installed; only the runtime
  # tag map is protected.
  if command -v rsync >/dev/null 2>&1; then
    rsync -a --delete \
      --exclude '.git' --exclude '.venv' --exclude '__pycache__' \
      --exclude '/sessions' --exclude '/logs' --exclude '/stt' \
      --exclude '/models' --exclude '/llama' --exclude '/.cache' \
      --exclude '/.local' --exclude '/voice_models' --exclude '/tts-venv' \
      --exclude 'node_modules' --exclude 'settings.json' --exclude 'presets.json' \
      --exclude 'gateway.toml' --exclude '/model_configs/gguf_filename_tags.json' \
      --exclude '/model_configs/learned' \
      --exclude '/model_configs/user' --exclude '/model_configs/learning_logs' \
      --exclude '/infra/sessions' \
      --exclude '/models.json' --exclude '/memory.json' --exclude '/vision_model.json' \
      --exclude '/routing_weights.json' --exclude '/soul.json' --exclude '/automations.json' \
      --exclude '/memories_db.json' --exclude '/gateway_state.json' \
      --exclude '/gateway_audit.jsonl' --exclude '/gateway.disabled' \
      --exclude '/runtime_models.json' --exclude '/token_stats.json' \
      --exclude '/run_counter.json' --exclude '/.env' \
      --exclude '/custom_prompts' --exclude '/.hive_uploads' --exclude '/learning_logs' \
      --exclude '/learning/sessions' --exclude '/context/projects' \
      --exclude '/default_workspace' \
      --exclude '/context/last_workspace.json' --exclude '/context/decider_cache.json' \
      --exclude '/searxng-config/settings.yml' --exclude '/searxng-config/docker-compose.yml' \
      --exclude '/bench/results' --exclude '/bench/.work' \
      --exclude '/_update_tmp' --exclude '/update_backup_*' \
      --exclude '/gateway.pid' --exclude '/gateway.lock' \
      --exclude '/gateway_state.*' --exclude '/gateway_audit.jsonl.*' \
      --exclude '/update_removed_*' \
      --exclude '/update_manifest_installed.txt' \
      --exclude 'BUILD_INFO.txt' \
      "$SCRIPT_DIR"/ "$INSTALL_DIR"/
  else
    tar -C "$SCRIPT_DIR" \
      --exclude='./.git' --exclude='./.venv' --exclude='__pycache__' \
      --exclude='./sessions' --exclude='./logs' --exclude='./stt' \
      --exclude='./models' --exclude='./llama' --exclude='./.cache' \
      --exclude='./.local' --exclude='./voice_models' --exclude='./tts-venv' \
      --exclude='./node_modules' --exclude='./settings.json' \
      --exclude='./presets.json' --exclude='./gateway.toml' \
      --exclude='./model_configs/gguf_filename_tags.json' \
      --exclude='./model_configs/learned' \
      --exclude='./model_configs/user' --exclude='./model_configs/learning_logs' \
      --exclude='./infra/sessions' \
      --exclude='./models.json' --exclude='./memory.json' --exclude='./vision_model.json' \
      --exclude='./routing_weights.json' --exclude='./soul.json' --exclude='./automations.json' \
      --exclude='./memories_db.json' --exclude='./gateway_state.json' \
      --exclude='./gateway_audit.jsonl' --exclude='./gateway.disabled' \
      --exclude='./runtime_models.json' --exclude='./token_stats.json' \
      --exclude='./run_counter.json' --exclude='./.env' \
      --exclude='./custom_prompts' --exclude='./.hive_uploads' --exclude='./learning_logs' \
      --exclude='./learning/sessions' --exclude='./context/projects' \
      --exclude='./default_workspace' \
      --exclude='./context/last_workspace.json' --exclude='./context/decider_cache.json' \
      --exclude='./searxng-config/settings.yml' --exclude='./searxng-config/docker-compose.yml' \
      --exclude='./bench/results' --exclude='./bench/.work' \
      --exclude='./_update_tmp' --exclude='./update_backup_*' \
      --exclude='./gateway.pid' --exclude='./gateway.lock' \
      --exclude='./gateway_state.*' --exclude='./gateway_audit.jsonl.*' \
      --exclude='./update_removed_*' \
      --exclude='./update_manifest_installed.txt' \
      --exclude='./BUILD_INFO.txt' \
      -cf - . | tar -C "$INSTALL_DIR" -xf -
  fi
fi

echo "[4/8] Creating venv + installing Python dependencies..."
cd "$INSTALL_DIR"
_uv_sync_ok=0
if command -v uv >/dev/null 2>&1 && [ -f pyproject.toml ]; then
  # Primary path: managed Python 3.14 + locked dependency sync (same flow as
  # the Windows installer).
  # UV-OWNERSHIP (audit r4): uv venvs symlink the interpreter into uv's
  # managed runtime dir - which defaults to the invoking user's home. Run as
  # root, that is /root (mode 0700), and the hivemind service user could not
  # execute .venv/bin/python at all. Provision under $INSTALL_DIR (chowned to
  # hivemind in step [6/8], protected from rsync --delete via /.cache).
  if UV_CACHE_DIR="$INSTALL_DIR/.cache/uv" UV_PYTHON_INSTALL_DIR="$INSTALL_DIR/.cache/uv/python" uv python install 3.14 \
     && UV_NO_DEV=1 UV_PYTHON=3.14 UV_CACHE_DIR="$INSTALL_DIR/.cache/uv" UV_PYTHON_INSTALL_DIR="$INSTALL_DIR/.cache/uv/python" uv sync --all-extras --frozen --inexact; then
    _uv_sync_ok=1
  else
    # OFFLINE (audit r4): a uv failure (no network, lock mismatch) used to
    # abort the whole install via set -e even though the pip fallback works.
    echo "  [WARN] uv sync failed (offline? lock mismatch?) - falling back to python3+pip." >&2
  fi
fi
if [ "$_uv_sync_ok" != "1" ]; then
  if [ -f requirements.txt ]; then
    # Legacy fallback: system python3 + pip + requirements.txt (requires Python >= 3.12).
    if ! python3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)" 2>/dev/null; then
      echo "  [ERROR] System python3 is older than 3.12 and uv sync failed." >&2
      echo "          Install Python 3.12+ or ensure uv can reach astral.sh/PyPI." >&2
      exit 1
    fi
    python3 -m venv "$INSTALL_DIR/.venv"
    "$INSTALL_DIR/.venv/bin/python" -m pip install --upgrade pip -q
    "$INSTALL_DIR/.venv/bin/python" -m pip install -r "$INSTALL_DIR/requirements.txt" -q
  elif [ -x "$INSTALL_DIR/.venv/bin/python" ]; then
    echo "  [WARN] keeping the existing .venv (uv failed and there is no requirements.txt)."
  else
    echo "Error: neither pyproject.toml nor requirements.txt found in $INSTALL_DIR"
    exit 1
  fi
fi
if [ -x "$INSTALL_DIR/.venv/bin/python" ] && "$INSTALL_DIR/.venv/bin/python" -c "import playwright" >/dev/null 2>&1; then
  "$INSTALL_DIR/.venv/bin/python" -m playwright install-deps chromium \
    || echo "  [WARN] playwright install-deps chromium failed (non-Debian distro or offline?) - continuing" >&2
  HOME="$INSTALL_DIR" PLAYWRIGHT_BROWSERS_PATH="$INSTALL_DIR/.cache/ms-playwright" \
    "$INSTALL_DIR/.venv/bin/python" -m playwright install chromium \
    || echo "  [WARN] playwright chromium install failed - browser tool stays off" >&2
fi

echo "[4b/8] Configuring hardware settings profile ($PROFILE)..."
if [ ! -f "$INSTALL_DIR/settings.json" ] || [ "$PROFILE_EXPLICIT" = "1" ]; then
  _af_args=(--profile "$PROFILE" --backend "$LLAMA_BACKEND" --settings "$INSTALL_DIR/settings.json")
  if [ "$PROFILE_EXPLICIT" = "1" ]; then
    _af_args+=(--force)
  fi
  if ! "$INSTALL_DIR/.venv/bin/python" "$INSTALL_DIR/deploy/hardware_autofit.py" "${_af_args[@]}"; then
    echo "  [WARN] hardware autofit skipped - HiveMind will use defaults on first start" >&2
  fi
else
  echo "  (existing $INSTALL_DIR/settings.json preserved; pass --autofit or --8gb to override)"
fi

echo "[5/8] Fetching llama.cpp (backend: $LLAMA_BACKEND)..."
cd "$INSTALL_DIR"
if ! "$INSTALL_DIR/.venv/bin/python" deploy/fetch_llamacpp.py --backend "$LLAMA_BACKEND" --upgrade; then
  echo "  [WARN] llama.cpp download failed — install manually into $INSTALL_DIR/llama/"
  echo "         (github.com/ggml-org/llama.cpp/releases → ubuntu-x64 asset, extract,"
  echo "          chmod +x the llama-server binary inside a llama-bXXXX-... folder)"
fi

# ── VOICE (optional, 1.4) - skipped unless --voice / --tts / --both ─────────
# Own step because it downloads ~620 MB and needs the voice extras. Anything
# skipped here can be added later WITHOUT re-running the installer:
#   sudo -u hivemind bash -lc 'cd /opt/hivemind && ./.venv/bin/python deploy/fetch_whisper.py --model parakeet-q4k'
echo "[5b/8] Voice (optional)..."
if [ "${VOICE}" = "1" ]; then
    echo "[voice] fetching the speech-to-text engine + model (English, CPU)..."
    if "$INSTALL_DIR/.venv/bin/python" -c "import soundfile, numpy" 2>/dev/null; then
        _VOICE_PY="$INSTALL_DIR/.venv/bin/python"
    else
        echo "[voice] audio packages missing - installing requirements-voice.txt..."
        if command -v uv >/dev/null 2>&1; then
            if ! uv pip install --python "$INSTALL_DIR/.venv/bin/python" -q -r "$INSTALL_DIR/requirements-voice.txt"; then
                echo "[voice] [WARN] requirements-voice.txt could not be installed (uv) -" >&2
                echo "        speech INPUT will fail until it succeeds (the Voice card retries)." >&2
            fi
        elif ! "$INSTALL_DIR/.venv/bin/pip" install -q -r "$INSTALL_DIR/requirements-voice.txt"; then
            echo "[voice] [WARN] requirements-voice.txt could not be installed -" >&2
            echo "        speech INPUT will fail until it succeeds (the Voice card retries)." >&2
        fi
        _VOICE_PY="$INSTALL_DIR/.venv/bin/python"
    fi
    if ! "$_VOICE_PY" deploy/fetch_whisper.py --model parakeet-q4k; then
        echo "[voice] download failed - the Voice card can retry it later" >&2
    fi
else
    echo "  (speech to text skipped - add later: deploy/fetch_whisper.py)"
fi

if [ "${TTS}" = "1" ]; then
    echo "[tts] preparing the Pocket TTS environment (PyTorch in uv's cache)..."
    # run as the SERVICE user: uv's cache must be the hivemind user's, not root's
    # (otherwise the first spoken answer re-downloads 200 MB as hivemind).
    _TTS_ENV=(env HOME="$INSTALL_DIR" UV_CACHE_DIR="$INSTALL_DIR/.cache/uv"
                 UV_PYTHON_INSTALL_DIR="$INSTALL_DIR/.cache/uv/python"
                 HF_HOME="$INSTALL_DIR/.cache/huggingface")
    if ! "${_TTS_ENV[@]}" uvx --python 3.12 --index-url https://download.pytorch.org/whl/cpu --extra-index-url https://pypi.org/simple --index-strategy unsafe-best-match \
            --from pocket-tts python -c "import pocket_tts"; then
        echo "[tts] environment prep failed - the UI can retry on first use" >&2
    else
        echo "[tts] fetching the model (needs a Hugging Face token)..."
        _TTS_WAV="$(mktemp "${TMPDIR:-/tmp}/hivemind_tts_check.XXXXXXXX.wav")"
        if "${_TTS_ENV[@]}" uvx --python 3.12 --index-url https://download.pytorch.org/whl/cpu --extra-index-url https://pypi.org/simple --index-strategy unsafe-best-match \
                pocket-tts generate --text "Voice setup complete." \
                --output-path "$_TTS_WAV"; then
            rm -f "$_TTS_WAV"
        else
            rm -f "$_TTS_WAV"
            echo "[tts] model fetch failed. The model is gated:"
            echo "      add Environment=HF_TOKEN=hf_... to $SERVICE_FILE"
            echo "      after accepting https://huggingface.co/kyutai/pocket-tts" >&2
        fi
    fi
else
    echo "  (text to speech skipped - add later from Settings -> Voice)"
fi

if [ "${WOOF}" = "1" ]; then
    echo "[tts] fetching Underdog Woof CPU TTS (~41 MB, no Hugging Face login)..."
    if ! "$INSTALL_DIR/.venv/bin/python" deploy/fetch_woof.py; then
        echo "[tts] Underdog Woof download failed - retry later via Settings -> Voice" >&2
    fi
fi

_TTS_BACKEND=""
if [ "${WOOF}" = "1" ]; then
    _TTS_BACKEND="woof"
elif [ "${TTS}" = "1" ]; then
    _TTS_BACKEND="pocket"
fi
if [ -n "$_TTS_BACKEND" ] && [ -x "$INSTALL_DIR/.venv/bin/python" ]; then
    "$INSTALL_DIR/.venv/bin/python" -c "
import json, pathlib, sys
p = pathlib.Path(sys.argv[1])
data = {}
if p.is_file():
    try:
        data = json.loads(p.read_text(encoding='utf-8'))
        if not isinstance(data, dict):
            data = {}
    except Exception:
        data = {}
data['tts_backend'] = sys.argv[2]
p.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
" "$INSTALL_DIR/settings.json" "$_TTS_BACKEND" \
      || echo "  [WARN] could not persist tts_backend=$_TTS_BACKEND in settings.json" >&2
fi

if [ -n "$MODELS_DIR_ARG" ]; then
  mkdir -p "$MODELS_DIR_ARG"
  if [ -x "$INSTALL_DIR/.venv/bin/python" ]; then
    "$INSTALL_DIR/.venv/bin/python" -c "
import json, pathlib, sys
p = pathlib.Path(sys.argv[1])
data = {}
if p.is_file():
    try:
        data = json.loads(p.read_text(encoding='utf-8'))
        if not isinstance(data, dict):
            data = {}
    except Exception:
        data = {}
data['models_dir'] = sys.argv[2]
p.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
" "$INSTALL_DIR/settings.json" "$MODELS_DIR_ARG" \
      || echo "  [WARN] could not persist models_dir=$MODELS_DIR_ARG in settings.json" >&2
  fi
fi

echo "[6/8] Creating log directory..."
mkdir -p "$LOG_DIR"
find "$INSTALL_DIR" -maxdepth 2 -name '*.sh' -exec chmod +x {} +
chown -R "$SVC_USER:$SVC_GROUP" "$INSTALL_DIR" "$LOG_DIR"
if [ -n "$MODELS_DIR_ARG" ] && [ -d "$MODELS_DIR_ARG" ]; then
  chown "$SVC_USER:$SVC_GROUP" "$MODELS_DIR_ARG" 2>/dev/null || echo "  [WARN] could not chown $MODELS_DIR_ARG to $SVC_USER" >&2
fi
# `sh` fills $0 so the path lands in $1 (with `--` su consumed the marker
# and the path became $0 - the check always failed).
if ! su -s /bin/sh "$SVC_USER" -c 'test -x "$1"' sh "$INSTALL_DIR" 2>/dev/null; then
  echo "  [WARN] Service user '$SVC_USER' cannot traverse parent directories of '$INSTALL_DIR'!" >&2
  echo "         systemd will fail with status=200/CHDIR unless parent dirs grant execute (+x)," >&2
  echo "         e.g. 'chmod o+x \"$(dirname "$INSTALL_DIR")\"' or 'setfacl -m u:$SVC_USER:x \"$(dirname "$INSTALL_DIR")\"'." >&2
fi

echo "[7/8] Installing systemd service..."
_MEM_MAX_GB="48G"
if [ -r /proc/meminfo ]; then
  _mem_kb=""
  while read -r _k _v _rest; do
    if [ "$_k" = "MemTotal:" ]; then
      _mem_kb="$_v"
      break
    fi
  done < /proc/meminfo
  if [ -n "$_mem_kb" ] && [ "$_mem_kb" -gt 67108864 ] 2>/dev/null; then
    _mem_cap=$(( _mem_kb * 85 / 100 / 1048576 ))
    if [ "$_mem_cap" -gt 48 ]; then
      _MEM_MAX_GB="${_mem_cap}G"
    fi
  fi
fi
"$INSTALL_DIR/.venv/bin/python" -c "
import pathlib, sys

tpl_path, out_path, install_dir, log_dir, svc_user, svc_group, backend, mem_max, models_dir = sys.argv[1:10]

def sd_esc(val: str) -> str:
    return val.replace('\\\\', '\\\\\\\\').replace('\"', '\\\\\"').replace('%', '%%')

def sd_env(key: str, val: str) -> str:
    return f'Environment=\"{key}={sd_esc(val)}\"'

lines = pathlib.Path(tpl_path).read_text(encoding='utf-8').splitlines()
out = []
for ln in lines:
    if ln.startswith('User='):
        out.append(f'User={svc_user}')
    elif ln.startswith('Group='):
        out.append(f'Group={svc_group}')
    elif ln.startswith('WorkingDirectory='):
        out.append(f'WorkingDirectory={install_dir.replace(\"%\", \"%%\")}')
    elif ln.startswith('ExecStart='):
        out.append(f'ExecStart=\"{sd_esc(install_dir + \"/.venv/bin/python\")}\" run.py')
    elif ln.startswith('Environment=PATH='):
        path_val = f'{install_dir}/.venv/bin:{install_dir}/.local/bin:{install_dir}/.npm-global/bin:/usr/local/bin:/usr/bin:/bin'
        out.append(sd_env('PATH', path_val))
    elif ln.startswith('Environment=HOME='):
        out.append(sd_env('HOME', install_dir))
    elif ln.startswith('Environment=UV_CACHE_DIR='):
        out.append(sd_env('UV_CACHE_DIR', f'{install_dir}/.cache/uv'))
    elif ln.startswith('Environment=UV_PYTHON_INSTALL_DIR='):
        out.append(sd_env('UV_PYTHON_INSTALL_DIR', f'{install_dir}/.cache/uv/python'))
    elif ln.startswith('Environment=HF_HOME='):
        out.append(sd_env('HF_HOME', f'{install_dir}/.cache/huggingface'))
    elif ln.startswith('Environment=PLAYWRIGHT_BROWSERS_PATH='):
        out.append(sd_env('PLAYWRIGHT_BROWSERS_PATH', f'{install_dir}/.cache/ms-playwright'))
    elif ln.startswith('#Environment=HIVEMIND_GPU_BACKEND='):
        out.append(sd_env('HIVEMIND_GPU_BACKEND', backend))
        if models_dir:
            out.append(sd_env('HIVEMIND_MODELS_DIR', models_dir))
    elif ln.startswith('MemoryMax='):
        out.append(f'MemoryMax={mem_max}')
    elif ln.startswith('StandardOutput=append:'):
        out.append(f'StandardOutput=append:{log_dir.replace(\"%\", \"%%\")}/hivemind.log')
    elif ln.startswith('StandardError=append:'):
        out.append(f'StandardError=append:{log_dir.replace(\"%\", \"%%\")}/hivemind.log')
    else:
        out.append(ln)
pathlib.Path(out_path).write_text('\n'.join(out) + '\n', encoding='utf-8')
" "$INSTALL_DIR/deploy/hivemind.service" "$SERVICE_FILE" "$INSTALL_DIR" "$LOG_DIR" "$SVC_USER" "$SVC_GROUP" "$LLAMA_BACKEND" "$_MEM_MAX_GB" "$MODELS_DIR_ARG"
# NON-SYSTEMD (audit r4): in a container/WSL1 without a running systemd,
# `systemctl` used to fail here via set -e AFTER everything else succeeded -
# a complete install that reported itself broken. Detect instead of crash.
if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
  systemctl daemon-reload

  echo "[8/8] Enabling service..."
  systemctl enable hivemind.service
else
  echo "[8/8] [WARN] systemd is not running (container?) - the unit is installed"
  echo "      at $SERVICE_FILE but was NOT enabled. Start manually with:"
  echo "      cd \"$INSTALL_DIR\" && sudo -H -u \"$SVC_USER\" env HOME=\"$INSTALL_DIR\" UV_CACHE_DIR=\"$INSTALL_DIR/.cache/uv\" HF_HOME=\"$INSTALL_DIR/.cache/huggingface\" PLAYWRIGHT_BROWSERS_PATH=\"$INSTALL_DIR/.cache/ms-playwright\" ./.venv/bin/python run.py"
fi

echo ""
echo "=== Installation complete ==="
echo ""
echo "Commands:"
echo "  sudo systemctl start hivemind    # Start"
echo "  sudo systemctl stop hivemind     # Stop"
echo "  sudo systemctl restart hivemind  # Restart"
echo "  sudo systemctl status hivemind   # Status"
echo "  tail -f \"$LOG_DIR/hivemind.log\"    # Live log"
echo "  journalctl -u hivemind           # Service start/stop messages"
echo "  cd \"$INSTALL_DIR\" && sudo ./update.sh            # Update (stops/updates/restarts the service)"
echo "  cd \"$INSTALL_DIR\" && sudo ./install.sh --move-to DIR  # Move the install incl. data"
echo ""
echo "Configuration ($SERVICE_FILE):"
echo "  - InstallDir=$INSTALL_DIR"
echo "  - Environment=HIVEMIND_GPU_BACKEND=$LLAMA_BACKEND  (vulkan | cuda | rocm | cpu)"
echo "  - MemoryMax=$_MEM_MAX_GB (adjust in $SERVICE_FILE for your RAM)"
echo ""
echo "Models: copy GGUFs into the models folder or run the interactive menu as $SVC_USER:"
echo "  sudo -H -u \"$SVC_USER\" bash -lc 'cd \"\$1\" && ./setup_models.sh' _ \"$INSTALL_DIR\""
echo "Optional parts later (voice, routing decider, browser tool):"
echo "  sudo -H -u \"$SVC_USER\" bash -lc 'cd \"\$1\" && ./deploy/check_optionals.sh' _ \"$INSTALL_DIR\""
echo "After editing the unit: sudo systemctl daemon-reload && sudo systemctl restart hivemind"
