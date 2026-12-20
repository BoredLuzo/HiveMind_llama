#!/usr/bin/env bash
# ==============================================================================
#  HiveMind - llama.cpp Update (1:1 parity with update_llama.bat)
# ==============================================================================
set -uo pipefail

_src_path="${BASH_SOURCE[0]}"
_real_src="$(readlink -f "$_src_path" 2>/dev/null || printf '%s' "$_src_path")"
SCRIPT_DIR="$(cd "$(dirname "$_real_src")" && pwd -P)"
cd "$SCRIPT_DIR"

echo ""
echo "  +=============================================================+"
echo "  |    HIVEMIND - llama.cpp UPDATE                              |"
echo "  |    Download a new llama.cpp build                           |"
echo "  +=============================================================+"
echo ""
echo "  What this does:"
echo "    - Detects your GPU (NVIDIA vs. AMD/Intel) for the right default."
echo "    - Downloads llama.cpp for the selected backend (CUDA for NVIDIA,"
echo "      Vulkan/ROCm for AMD/Intel, or CPU) into ./llama: the newest build,"
echo "      or the tested one if llama_update_channel is set to pinned."
echo "    - Old builds are kept - delete old llama-bXXXX-* folders"
echo "      manually to free disk space."
echo ""

PY=""
if [ -x "$SCRIPT_DIR/.venv/bin/python" ]; then
  PY="$SCRIPT_DIR/.venv/bin/python"
elif command -v python3.14 >/dev/null 2>&1; then
  PY="$(command -v python3.14)"
elif command -v python3 >/dev/null 2>&1; then
  PY="$(command -v python3)"
fi

if [ -z "$PY" ]; then
  echo "  [ERROR] Python not found. Please run ./install.sh first."
  exit 1
fi

if pgrep -x llama-server >/dev/null 2>&1; then
  echo "  [ERROR] llama-server is currently running."
  echo "          Run ./stop_llama.sh first, then retry ./update_llama.sh."
  exit 1
fi

BACKEND="vulkan"
_CFG_BACKEND=""
if [ -f "$SCRIPT_DIR/settings.json" ]; then
  _b="$("$PY" -c "import json; d=json.load(open('settings.json', encoding='utf-8')); print(d.get('gpu_backend') or '')" 2>/dev/null || true)"
  case "$_b" in
    cuda|rocm|cpu|vulkan) BACKEND="$_b"; _CFG_BACKEND="$_b" ;;
  esac
fi

HM_NVIDIA=0
if command -v nvidia-smi >/dev/null 2>&1; then
  _nv_out="$(nvidia-smi --query-gpu=name --format=csv,noheader 2>/dev/null || true)"
  if [ -n "$_nv_out" ] && ! printf '%s\n' "$_nv_out" | grep -qiE 'ERROR:|Failed|No devices'; then
    HM_NVIDIA=1
  fi
fi

DEFAULT_KEY="V"
if [ -n "$_CFG_BACKEND" ]; then
  case "$_CFG_BACKEND" in
    cuda)   DEFAULT_KEY="C" ;;
    rocm)   DEFAULT_KEY="R" ;;
    cpu)    DEFAULT_KEY="P" ;;
    vulkan) DEFAULT_KEY="V" ;;
  esac
elif [ "$HM_NVIDIA" -eq 1 ]; then
  echo "  NVIDIA GPU detected."
  DEFAULT_KEY="C"
else
  echo "  No NVIDIA GPU detected - Vulkan recommended for AMD/Intel."
  DEFAULT_KEY="V"
fi

echo "  Current configured backend: $BACKEND"
pick=""
read -r -p "  Backend [C]UDA / [V]ulkan / [R]OCm / [P]ure CPU (default $DEFAULT_KEY): " pick || pick=""
pick="$(printf '%s' "${pick:-$DEFAULT_KEY}" | tr '[:lower:]' '[:upper:]' | tr -d '[:space:]')"
case "$pick" in
  C|CUDA)   BACKEND="cuda" ;;
  R|ROCM)   BACKEND="rocm" ;;
  P|CPU)    BACKEND="cpu" ;;
  V|VULKAN) BACKEND="vulkan" ;;
  *)
    case "$DEFAULT_KEY" in
      C) BACKEND="cuda" ;;
      R) BACKEND="rocm" ;;
      P) BACKEND="cpu" ;;
      *) BACKEND="vulkan" ;;
    esac
    ;;
esac

echo ""
echo "  [..] Updating llama.cpp ($BACKEND, configured update channel)..."
echo "   Target: $SCRIPT_DIR/llama/"
if ! "$PY" "$SCRIPT_DIR/deploy/fetch_llamacpp.py" --backend "$BACKEND" --force --save-backend "$@"; then
  echo ""
  echo "  [ERROR] Update failed. See the message above."
  exit 1
fi

echo ""
echo "  [OK] Done. Old builds stay in llama/ - delete old llama-bXXXX-*"
echo "       folders manually to free disk space."
echo ""
exit 0
