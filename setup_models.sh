#!/usr/bin/env bash
# ==============================================================================
#  HiveMind - Model Setup (1:1 parity with setup_models.bat)
#  Download, register, or add custom GGUF models + apply model defaults.
# ==============================================================================
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

pause_if_interactive() {
  if [ -z "${HIVEMIND_NO_PAUSE:-}" ] && [ -t 0 ]; then
    echo ""
    read -r -p "Press Enter to continue..." _ || true
  fi
}

echo ""
echo "  +=============================================================+"
echo "  |    HIVEMIND - MODEL SETUP                                   |"
echo "  |    Download or register GGUF models for llama.cpp           |"
echo "  +=============================================================+"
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

if [ -z "$PY" ]; then
  echo "  [ERROR] Python not found. Run ./install.sh first."
  pause_if_interactive
  exit 1
fi

# Resolve default models folder: settings.json models_dir > HIVEMIND_MODELS_DIR > ./models
DEFAULT_DIR="$SCRIPT_DIR/models"
if [ -n "${HIVEMIND_MODELS_DIR:-}" ]; then
  DEFAULT_DIR="$HIVEMIND_MODELS_DIR"
fi
if [ -f "$SCRIPT_DIR/settings.json" ]; then
  _cfg_dir="$("$PY" -c "import json; d=json.load(open('settings.json', encoding='utf-8')); print((d.get('models_dir') or '').strip())" 2>/dev/null || true)"
  if [ -n "$_cfg_dir" ]; then
    DEFAULT_DIR="$_cfg_dir"
  fi
fi

echo "  Where should models be stored / scanned?"
echo "  (Existing .gguf files in this folder are registered automatically.)"
echo ""
read -r -p "  Models folder [Enter = $DEFAULT_DIR]: " DIR_IN || DIR_IN=""
MODELS_DIR="${DIR_IN:-$DEFAULT_DIR}"
# Expand leading ~ if typed
MODELS_DIR="${MODELS_DIR/#\~/$HOME}"
echo ""
echo "  Target folder: $MODELS_DIR"
echo ""

# Show hardware tier + numbered catalog
"$PY" "$SCRIPT_DIR/deploy/fetch_models.py" --list-only
echo ""
echo "  Options:"
echo "    [E] Essential starter models (recommended for first setup)"
echo "    [S] Select individual models by number (e.g. 1,4,7)"
echo "    [D] Download ALL catalog models"
echo "    [C] Custom - add a Hugging Face GGUF model (deploy/add_model.py)"
echo "    [R] Register existing GGUFs in folder only (no download)"
echo "    [A] Abort"
echo ""

PICK=""
read -r -p "  Choose [E/S/D/C/R/A]: " PICK || PICK="A"
PICK="$(printf '%s' "$PICK" | tr '[:lower:]' '[:upper:]' | tr -d '[:space:]')"
echo ""

RC=0
case "$PICK" in
  E)
    "$PY" "$SCRIPT_DIR/deploy/fetch_models.py" --essential --dir "$MODELS_DIR"
    RC=$?
    ;;
  S)
    SEL=""
    read -r -p "  Model numbers (e.g. 1,4,7): " SEL || SEL=""
    SEL="$(printf '%s' "$SEL" | tr ' ' ',' | tr -s ',' | sed 's/^,//;s/,$//')"
    if [ -z "$SEL" ]; then
      echo "  No models selected - aborted."
      pause_if_interactive
      exit 0
    fi
    "$PY" "$SCRIPT_DIR/deploy/fetch_models.py" --only "$SEL" --dir "$MODELS_DIR"
    RC=$?
    ;;
  D)
    "$PY" "$SCRIPT_DIR/deploy/fetch_models.py" --dir "$MODELS_DIR"
    RC=$?
    ;;
  C)
    "$PY" "$SCRIPT_DIR/deploy/add_model.py" --dir "$MODELS_DIR"
    RC=$?
    ;;
  R)
    "$PY" "$SCRIPT_DIR/deploy/fetch_models.py" --scan-only --dir "$MODELS_DIR"
    RC=$?
    ;;
  A|"")
    echo "  Aborted - nothing was downloaded."
    pause_if_interactive
    exit 0
    ;;
  *)
    echo "  [WARN] Unknown choice '$PICK' - aborted."
    pause_if_interactive
    exit 1
    ;;
esac

if [ "$RC" -ne 0 ]; then
  echo ""
  echo "  [WARN] Model setup finished with exit code $RC."
  pause_if_interactive
  exit "$RC"
fi

if [ -f "$SCRIPT_DIR/deploy/apply_model_defaults.py" ]; then
  echo ""
  echo "  [..] Updating default model slots in settings.json..."
  "$PY" "$SCRIPT_DIR/deploy/apply_model_defaults.py" \
    || echo "  [WARN] Could not apply model defaults automatically."
fi

echo ""
echo "  [OK] Model setup finished."
pause_if_interactive
exit 0
