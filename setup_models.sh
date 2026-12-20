#!/usr/bin/env bash
# ==============================================================================
#  HiveMind - Model Setup (1:1 parity with setup_models.bat)
#  Download, register, or add custom GGUF models + apply model defaults.
# ==============================================================================
set -uo pipefail

CALL_CWD="$PWD"
_src_path="${BASH_SOURCE[0]}"
_real_src="$(readlink -f "$_src_path" 2>/dev/null || printf '%s' "$_src_path")"
SCRIPT_DIR="$(cd "$(dirname "$_real_src")" && pwd -P)"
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
echo "  |    Download / register GGUF models                          |"
echo "  +=============================================================+"
echo ""
echo "  Registers and downloads the GGUF models used by HiveMind."
echo "  Target folder: argument 1 > env HIVEMIND_MODELS_DIR > default ./models"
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
  echo "  [ERROR] Python not found. Please run ./install.sh first."
  pause_if_interactive
  exit 1
fi

# Resolve models folder: $1 > HIVEMIND_MODELS_DIR > interactive prompt (default: settings.json models_dir > ./models)
MODELS_DIR="${1:-}"
if [ -z "$MODELS_DIR" ] && [ -n "${HIVEMIND_MODELS_DIR:-}" ]; then
  MODELS_DIR="$HIVEMIND_MODELS_DIR"
fi

if [ -z "$MODELS_DIR" ]; then
  DEFAULT_DIR="$SCRIPT_DIR/models"
  if [ -f "$SCRIPT_DIR/settings.json" ]; then
    _cfg_dir="$("$PY" -c "import json; d=json.load(open('settings.json', encoding='utf-8')); print((d.get('models_dir') or '').strip())" 2>/dev/null || true)"
    if [ -n "$_cfg_dir" ]; then
      DEFAULT_DIR="$_cfg_dir"
    fi
  fi
  echo "  Where should models be downloaded / searched?"
  echo "  Existing GGUFs in that folder get registered automatically."
  echo ""
  read -r -p "  Folder [Enter = $DEFAULT_DIR]: " DIR_IN || DIR_IN=""
  MODELS_DIR="${DIR_IN:-$DEFAULT_DIR}"
fi

# Strip accidental surrounding quotes (single or double) and expand leading ~
MODELS_DIR="${MODELS_DIR%\"}"
MODELS_DIR="${MODELS_DIR#\"}"
MODELS_DIR="${MODELS_DIR%\'}"
MODELS_DIR="${MODELS_DIR#\'}"
case "$MODELS_DIR" in
  "~")   MODELS_DIR="$HOME" ;;
  "~/"*) MODELS_DIR="$HOME/${MODELS_DIR#~/}" ;;
esac
if [[ "$MODELS_DIR" != /* ]]; then
  MODELS_DIR="$CALL_CWD/$MODELS_DIR"
fi
echo "  Target folder: $MODELS_DIR"
if [ ! -d "$MODELS_DIR" ]; then
  echo "  Folder does not exist - it will be created."
  mkdir -p "$MODELS_DIR" 2>/dev/null || true
fi
if [ ! -d "$MODELS_DIR" ]; then
  echo "  [ERROR] Could not create the models folder: $MODELS_DIR"
  echo "  Check the path and permissions."
  pause_if_interactive
  exit 1
fi
echo ""

STEP_OK=1
STEPS=0

while true; do
  echo ""
  echo "  WHAT CAN BE INSTALLED"
  echo "  ===================================================================="
  echo ""
  "$PY" "$SCRIPT_DIR/deploy/fetch_models.py" --print-essential
  echo "  HOW TO PROCEED"
  echo "  ===================================================================="
  echo ""
  echo "    [E]  essential set - recommended starter default models"
  echo "    [S]  pick single models from the full catalog"
  echo "    [D]  everything missing from the catalog"
  echo "    [C]  add your own model, with a config (deploy/add_model.py)"
  echo "    [R]  register an existing models folder, no download"
  echo "    [A]  abort"
  echo ""
  echo "    Vision projectors and MTP drafters are downloaded with their model."
  echo ""

  PICK=""
  read -r -p "  Your choice [E/S/D/C/R/A]: " PICK || PICK="A"
  PICK="$(printf '%s' "$PICK" | tr '[:lower:]' '[:upper:]' | tr -d '[:space:]')"
  echo ""

  case "$PICK" in
    D)
      if ! "$PY" "$SCRIPT_DIR/deploy/fetch_models.py" --models-dir "$MODELS_DIR" --only-missing; then
        STEP_OK=0
        echo "  [WARN] Model download returned errors - see above."
      fi
      ;;
    E)
      echo "  Essential set only. Answering \"n\" to a model skips it completely."
      echo ""
      if ! "$PY" "$SCRIPT_DIR/deploy/fetch_models.py" --models-dir "$MODELS_DIR" --only-missing --essential; then
        STEP_OK=0
        echo "  [WARN] Essential model download returned errors - see above."
      fi
      ;;
    S)
      echo "  SINGLE MODELS"
      echo "  ===================================================================="
      echo ""
      "$PY" "$SCRIPT_DIR/deploy/fetch_models.py" --print-catalog
      echo "  Enter the numbers, comma-separated (e.g. 1,4)."
      echo "  Empty input = register the folder only, no download."
      echo ""
      SEL=""
      read -r -p "  Numbers: " SEL || SEL=""
      SEL="$(printf '%s' "$SEL" | tr ' ' ',' | tr -s ',' | sed 's/^,//;s/,$//')"
      if [ -z "$SEL" ]; then
        if ! "$PY" "$SCRIPT_DIR/deploy/fetch_models.py" --models-dir "$MODELS_DIR" --scan-only; then
          STEP_OK=0
          echo "  [WARN] Model folder scan returned errors - see above."
        fi
      else
        if ! "$PY" "$SCRIPT_DIR/deploy/fetch_models.py" --models-dir "$MODELS_DIR" --only "$SEL"; then
          STEP_OK=0
          echo "  [WARN] Model download returned errors - see above."
        fi
      fi
      ;;
    C)
      echo "  --------------------------------------------------------------"
      echo "   Custom model: interactive assistant for adding your own model"
      echo "   WITH a config (capabilities, context, launch settings)."
      echo "   Writes: models.json + model_configs/models/<name>.json"
      echo "   Optional: assign it to an agent role in settings.json."
      echo "  --------------------------------------------------------------"
      echo ""
      if ! "$PY" "$SCRIPT_DIR/deploy/add_model.py" "$MODELS_DIR"; then
        STEP_OK=0
        echo "  [WARN] Custom model setup returned errors or was aborted."
      fi
      ;;
    R)
      if ! "$PY" "$SCRIPT_DIR/deploy/fetch_models.py" --models-dir "$MODELS_DIR" --scan-only; then
        STEP_OK=0
        echo "  [WARN] Model folder scan returned errors - see above."
      fi
      ;;
    A|"")
      # after a finished step the roles still have to be assigned below
      [ "$STEPS" -gt 0 ] && break
      echo "  Aborted - nothing was downloaded."
      pause_if_interactive
      exit 0
      ;;
    *)
      echo "  [WARN] Unknown choice '$PICK' - please pick E, S, D, C, R, or A."
      continue
      ;;
  esac
  STEPS=$((STEPS + 1))

  echo ""
  echo "  --------------------------------------------------------------------"
  echo "   Step finished. What now?"
  echo ""
  echo "     [M]  download more models (back to the list)"
  echo "     [P]  proceed (finish this step)"
  echo "  --------------------------------------------------------------------"
  echo ""
  NEXT_ACT=""
  read -r -p "  Your choice [M/P]: " NEXT_ACT || NEXT_ACT="P"
  NEXT_ACT="$(printf '%s' "$NEXT_ACT" | tr '[:lower:]' '[:upper:]' | tr -d '[:space:]')"
  if [ "$NEXT_ACT" != "M" ]; then
    break
  fi
done

if [ -f "$SCRIPT_DIR/deploy/apply_model_defaults.py" ]; then
  echo ""
  echo "  [..] Updating default model slots in settings.json..."
  if ! "$PY" "$SCRIPT_DIR/deploy/apply_model_defaults.py"; then
    echo "  [WARN] apply_model_defaults.py failed - agent roles were not"
    echo "         auto-configured. Models are still usable; pick them in"
    echo "         Settings -> Models or run ./setup_models.sh again."
  fi
fi

echo ""
if [ "$STEP_OK" = "0" ]; then
  echo "  Finished with warnings. Check messages above before starting HiveMind."
else
  echo "  Done. models.json was populated from the models folder."
fi
echo "  Then start HiveMind with ./start_hivemind.sh"
echo ""
pause_if_interactive
exit 0
