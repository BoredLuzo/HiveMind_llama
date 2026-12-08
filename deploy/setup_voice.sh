#!/usr/bin/env bash
# ==============================================================================
#  deploy/setup_voice.sh - optional voice downloads (speech in / speech out)
#  1:1 parity with deploy/setup_voice.bat
#
#  Usage:  deploy/setup_voice.sh [model] [--tts|--woof|--both] [--help|-h]
#  Models: parakeet-q4k (default, 396 MB) | base (141 MB) | tiny (74 MB) | small (465 MB)
# ==============================================================================
set -uo pipefail

_src_path="${BASH_SOURCE[0]}"
_real_src="$(readlink -f "$_src_path" 2>/dev/null || printf '%s' "$_src_path")"
SCRIPT_DIR="$(cd "$(dirname "$_real_src")/.." && pwd -P)"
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
  echo "  [ERROR] No Python found. Run ./install.sh first."
  exit 1
fi

for _d in "$HOME/.local/bin" "/usr/local/bin"; do
  if [ -x "$_d/uvx" ] && ! command -v uvx >/dev/null 2>&1; then
    export PATH="$_d:$PATH"
  fi
done

MODEL=""
DOTTS=0
DOWOOF=0
DOBOTH=0
DOHELP=0
EXPLICIT_MODEL=0

for arg in "$@"; do
  case "$arg" in
    --help|-h) DOHELP=1 ;;
    --tts)     DOTTS=1 ;;
    --woof)    DOWOOF=1 ;;
    --both)    DOTTS=1; DOBOTH=1 ;;
    *)
      MODEL="$arg"
      EXPLICIT_MODEL=1
      ;;
  esac
done

if [ "$DOHELP" -eq 1 ]; then
  cat <<'EOF'
Usage: deploy/setup_voice.sh [model] [--tts|--woof|--both]

Models (speech to text):
  parakeet-q4k   (default, ~396 MB, English)
  base           (~141 MB)
  tiny           (~74 MB)
  small          (~465 MB)

Options:
  --woof         Install Underdog Woof CPU TTS (~41 MB, no HF login)
  --tts          Pre-warm Pocket TTS (PyTorch CPU ~200 MB, gated HF model)
  --both         Install speech-to-text AND Pocket TTS
  -h, --help     Show this help
EOF
  exit 0
fi

if [ -z "$MODEL" ]; then
  MODEL="parakeet-q4k"
fi

DOSTT=1
if [ "$DOBOTH" -eq 0 ] && [ "$EXPLICIT_MODEL" -eq 0 ]; then
  if [ "$DOTTS" -eq 1 ] || [ "$DOWOOF" -eq 1 ]; then
    DOSTT=0
  fi
fi

echo ""
echo "  +-----------------------------------------------------------+"
echo "   HiveMind voice setup"
echo "  +-----------------------------------------------------------+"
echo ""

if [ "$DOSTT" -eq 1 ]; then
  echo "  [1/2] Speech to text - engine + model: $MODEL"
  echo ""
  if [ -f "$SCRIPT_DIR/requirements-voice.txt" ] && ! "$PY" -c "import soundfile, numpy" >/dev/null 2>&1; then
    echo "  [..] Installing voice Python dependencies (requirements-voice.txt)..."
    if command -v uv >/dev/null 2>&1; then
      uv pip install --python "$PY" -r "$SCRIPT_DIR/requirements-voice.txt" --quiet \
        || echo "  [WARN] Could not install requirements-voice.txt via uv."
    else
      "$PY" -m pip install -r "$SCRIPT_DIR/requirements-voice.txt" --quiet \
        || echo "  [WARN] Could not install requirements-voice.txt via pip."
    fi
  fi
  if ! "$PY" "$SCRIPT_DIR/deploy/fetch_whisper.py" --model "$MODEL"; then
    echo "  [WARN] Speech-to-text download failed - retry via Settings -> Voice."
  fi
  echo ""
else
  echo "  [1/2] Speech to text - skipped"
  echo ""
fi

if [ "$DOTTS" -eq 0 ] && [ "$DOWOOF" -eq 0 ]; then
  echo "  [2/2] Text to speech - skipped"
  echo ""
  exit 0
fi

if [ "$DOTTS" -eq 1 ]; then
  echo "  [2/2] Text to speech - Pocket TTS, voice anna"
  echo ""
  if ! command -v uvx >/dev/null 2>&1; then
    echo "   [WARN] Could not prepare the Pocket TTS environment (uvx not on PATH)."
    echo "          You can retry later from Settings -> Voice."
  else
    echo "   Pre-installing the isolated environment - PyTorch CPU, about 200 MB..."
    if ! uvx --python 3.12 --index-url https://download.pytorch.org/whl/cpu --extra-index-url https://pypi.org/simple --index-strategy unsafe-best-match --from pocket-tts python -c "import pocket_tts" >/dev/null 2>&1; then
      echo "   [WARN] Could not prepare the Pocket TTS environment."
      echo "          Needs 'uv' on PATH. You can retry later from the UI."
    else
      echo "   [OK] Environment ready."
      echo ""
      echo "   Fetching the gated model (one-time Hugging Face login if not done)..."
      _tts_wav="$(mktemp "${TMPDIR:-/tmp}/hivemind_tts_check.XXXXXXXX.wav")"
      if uvx --python 3.12 --index-url https://download.pytorch.org/whl/cpu --extra-index-url https://pypi.org/simple --index-strategy unsafe-best-match pocket-tts generate --text "Voice setup complete." --output-path "$_tts_wav" >/dev/null 2>&1; then
        echo "   [OK] Model ready."
        rm -f "$_tts_wav"
      else
        rm -f "$_tts_wav"
        echo "   [WARN] The model could not be fetched."
        echo ""
        echo "          Pocket TTS is gated. Three steps, once:"
        echo "            1. Accept the terms: https://huggingface.co/kyutai/pocket-tts"
        echo "            2. Create a Read token: https://huggingface.co/settings/tokens"
        echo "            3. Log in here - the token input stays hidden."
        echo ""
        ans=""
        read -r -p "Log in to Hugging Face now? [y/N] " ans || ans="n"
        ans="$(printf '%s' "$ans" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')"
        if [ "$ans" = "y" ] || [ "$ans" = "yes" ]; then
          uvx --from huggingface_hub hf auth login || true
          _tts_wav2="$(mktemp "${TMPDIR:-/tmp}/hivemind_tts_check.XXXXXXXX.wav")"
          if uvx --python 3.12 --index-url https://download.pytorch.org/whl/cpu --extra-index-url https://pypi.org/simple --index-strategy unsafe-best-match pocket-tts generate --text "Voice setup complete." --output-path "$_tts_wav2" >/dev/null 2>&1; then
            echo "   [OK] Model ready."
          else
            echo "   [WARN] Still could not fetch the model - verify token & license acceptance."
          fi
          rm -f "$_tts_wav2"
        fi
      fi
    fi
  fi
  echo ""
fi

if [ "$DOWOOF" -eq 1 ]; then
  echo "  [2/2] Text to speech - Underdog Woof (CPU NumPy, ~41 MB, no HF login)"
  echo ""
  if ! "$PY" "$SCRIPT_DIR/deploy/fetch_woof.py"; then
    echo "   [WARN] Underdog Woof download failed - retry via Settings -> Voice."
  fi
  echo ""
fi

echo "  [OK] Voice setup finished."
exit 0
