#!/usr/bin/env bash
# ==============================================================================
#  deploy/check_optionals.sh - offer optional components after an update
#  1:1 parity with deploy/check_optionals.bat (Linux / POSIX).
# ==============================================================================
set -uo pipefail

_src_path="${BASH_SOURCE[0]}"
_real_src="$(readlink -f "$_src_path" 2>/dev/null || printf '%s' "$_src_path")"
SCRIPT_DIR="$(cd "$(dirname "$_real_src")/.." && pwd -P)"
cd "$SCRIPT_DIR"

DRY_RUN=0
if [ "${1:-}" = "--dry-run" ]; then
  DRY_RUN=1
fi

PY=""
if [ -x "$SCRIPT_DIR/.venv/bin/python" ]; then
  PY="$SCRIPT_DIR/.venv/bin/python"
elif command -v python3.14 >/dev/null 2>&1; then
  PY="$(command -v python3.14)"
elif command -v python3 >/dev/null 2>&1; then
  PY="$(command -v python3)"
fi

UV_EXE=""
if command -v uv >/dev/null 2>&1; then
  UV_EXE="$(command -v uv)"
elif [ -x "$HOME/.local/bin/uv" ]; then
  UV_EXE="$HOME/.local/bin/uv"
elif [ -x "/usr/local/bin/uv" ]; then
  UV_EXE="/usr/local/bin/uv"
fi

MISS_STT=0
MISS_TTS=0
MISS_DEC=0
MISS_BROWSER=0

_CACHE_HOME="$HOME"
if [ "$(id -u)" -eq 0 ]; then
  if [ -n "${HIVEMIND_ORIG_HOME:-}" ] && [ -d "$HIVEMIND_ORIG_HOME" ]; then
    _CACHE_HOME="$HIVEMIND_ORIG_HOME"
  elif [ -n "${SUDO_USER:-}" ]; then
    _su_home="$(getent passwd "$SUDO_USER" 2>/dev/null | cut -d: -f6)"
    if [ -n "$_su_home" ] && [ -d "$_su_home" ]; then
      _CACHE_HOME="$_su_home"
    fi
  fi
fi

# --- speech to text: binaries + at least one model ---
STT_ROOT="${HIVEMIND_STT_DIR:-$SCRIPT_DIR/stt}"
case "$STT_ROOT" in "~") STT_ROOT="$_CACHE_HOME" ;; "~/"*) STT_ROOT="$_CACHE_HOME/${STT_ROOT:2}" ;; esac
HAVE_STT_BIN=0
HAVE_STT_MODEL=0
if [ -d "$STT_ROOT/bin" ] && [ -n "$({ find "$STT_ROOT/bin" -maxdepth 2 -type f -executable 2>/dev/null || true; } | head -n 1)" ]; then
  HAVE_STT_BIN=1
fi
if [ -d "$STT_ROOT/models" ] && [ -n "$({ find "$STT_ROOT/models" -maxdepth 2 -type f 2>/dev/null || true; } | head -n 1)" ]; then
  HAVE_STT_MODEL=1
fi
if [ "$HAVE_STT_BIN" -eq 0 ] || [ "$HAVE_STT_MODEL" -eq 0 ]; then
  MISS_STT=1
fi

# --- text to speech: Pocket TTS cache OR Underdog Woof weights ---
HF_CACHE="${HF_HOME:-$_CACHE_HOME/.cache/huggingface}/hub"
HF_ROOT_CACHE="$HOME/.cache/huggingface/hub"
HF_LOCAL_CACHE="$SCRIPT_DIR/.cache/huggingface/hub"
WOOF_ROOT="${HIVEMIND_WOOF_DIR:-$SCRIPT_DIR/voice_models/underdog_woof}"
case "$WOOF_ROOT" in "~") WOOF_ROOT="$_CACHE_HOME" ;; "~/"*) WOOF_ROOT="$_CACHE_HOME/${WOOF_ROOT:2}" ;; esac
HAVE_TTS=0
if compgen -G "$HF_CACHE/models--kyutai--pocket-tts*" >/dev/null 2>&1 \
  || compgen -G "$HF_ROOT_CACHE/models--kyutai--pocket-tts*" >/dev/null 2>&1 \
  || compgen -G "$HF_LOCAL_CACHE/models--kyutai--pocket-tts*" >/dev/null 2>&1; then
  HAVE_TTS=1
elif [ -f "$WOOF_ROOT/woof_int8.npz" ]; then
  HAVE_TTS=1
fi
if [ "$HAVE_TTS" -eq 0 ]; then
  MISS_TTS=1
fi

# --- routing decider ---
MODELS_ROOT="${HIVEMIND_MODELS_DIR:-$SCRIPT_DIR/models}"
case "$MODELS_ROOT" in "~") MODELS_ROOT="$_CACHE_HOME" ;; "~/"*) MODELS_ROOT="$_CACHE_HOME/${MODELS_ROOT:2}" ;; esac
HAVE_DEC=0
if [ -d "$MODELS_ROOT/decider/gliner25-decide" ] && [ -n "$(ls -A "$MODELS_ROOT/decider/gliner25-decide" 2>/dev/null)" ]; then
  HAVE_DEC=1
elif [ -d "$SCRIPT_DIR/models/decider/gliner25-decide" ] && [ -n "$(ls -A "$SCRIPT_DIR/models/decider/gliner25-decide" 2>/dev/null)" ]; then
  HAVE_DEC=1
elif compgen -G "$HF_CACHE/models--fastino--GLiNER2.5-Decide*" >/dev/null 2>&1 \
  || compgen -G "$HF_ROOT_CACHE/models--fastino--GLiNER2.5-Decide*" >/dev/null 2>&1 \
  || compgen -G "$HF_LOCAL_CACHE/models--fastino--GLiNER2.5-Decide*" >/dev/null 2>&1; then
  HAVE_DEC=1
fi
HAVE_DEC_PKG=0
if [ -n "$PY" ] && "$PY" -c "import torch, gliner2; from gliner2 import AutoExtractor" >/dev/null 2>&1; then
  HAVE_DEC_PKG=1
fi
if [ "$HAVE_DEC" -eq 0 ] || [ "$HAVE_DEC_PKG" -eq 0 ]; then
  MISS_DEC=1
fi

# --- browser tool (Playwright Chromium) ---
HAVE_PW_PKG=0
if [ -n "$PY" ] && "$PY" -c "import playwright" >/dev/null 2>&1; then
  HAVE_PW_PKG=1
fi
HAVE_BROWSER=0
if [ -n "$PY" ] && "$PY" -c "import os; import playwright.sync_api as sa; p = sa.sync_playwright().start(); ok = os.path.exists(p.chromium.executable_path); p.stop(); raise SystemExit(0 if ok else 1)" >/dev/null 2>&1; then
  HAVE_BROWSER=1
elif compgen -G "${PLAYWRIGHT_BROWSERS_PATH:-$_CACHE_HOME/.cache/ms-playwright}/chromium*" >/dev/null 2>&1 \
  || compgen -G "$HOME/.cache/ms-playwright/chromium*" >/dev/null 2>&1 \
  || compgen -G "$SCRIPT_DIR/.cache/ms-playwright/chromium*" >/dev/null 2>&1; then
  HAVE_BROWSER=1
fi
if [ "$HAVE_BROWSER" -eq 0 ] || [ "$HAVE_PW_PKG" -eq 0 ]; then
  MISS_BROWSER=1
fi

# Knows every installed model? Asks for an update only when one is needed.
check_engine() {
  [ -n "$PY" ] && [ -f deploy/check_engine.py ] || return 0
  if [ "$DRY_RUN" -eq 1 ]; then "$PY" deploy/check_engine.py --dry-run; else "$PY" deploy/check_engine.py; fi
}

refresh_browser() {
  [ "$HAVE_BROWSER" -eq 1 ] && [ "$DRY_RUN" -eq 0 ] && [ -n "$PY" ] || return 0
  echo ""
  echo "  --- browser engine -------------------------------------------"
  "$PY" -m playwright install chromium || echo "   [WARN] Browser refresh failed - the browser tool stays off."
}

MISS_COUNT=$((MISS_STT + MISS_TTS + MISS_DEC + MISS_BROWSER))

echo ""
echo "  =========================================================="
echo "   Optional components"
echo "  =========================================================="
echo ""
if [ "$MISS_COUNT" -eq 0 ]; then
  echo "   Everything optional is already installed:"
  echo "     speech to text, text to speech, routing decider, browser tool."
  echo ""
  check_engine
  refresh_browser
  echo ""
  exit 0
fi

[ "$MISS_STT" -eq 1 ]     && echo "   [missing] speech to text    - local Whisper/Parakeet binaries + model"
[ "$MISS_TTS" -eq 1 ]     && echo "   [missing] text to speech    - Underdog Woof (~41 MB) or Pocket TTS"
[ "$MISS_DEC" -eq 1 ]     && echo "   [missing] routing decider   - GLiNER2 model + gliner2[local]/PyTorch (~2.5 GB)"
[ "$MISS_BROWSER" -eq 1 ] && echo "   [missing] browser tool      - Playwright Chromium"
echo ""
check_engine
echo ""

if [ "$DRY_RUN" -eq 1 ]; then
  echo "   [dry run] nothing installed, $MISS_COUNT component(s) missing."
  echo ""
  exit 0
fi

# REPAIR: a component counts as "had" when part of it is still there (model
# kept in models/, package lost with a rebuilt .venv). Those come back
# without a question; only components never installed are asked.
REP_STT=0
REP_DEC=0
REP_BROWSER=0
[ "$MISS_STT" -eq 1 ] && { [ "$HAVE_STT_BIN" -eq 1 ] || [ "$HAVE_STT_MODEL" -eq 1 ]; } && REP_STT=1
[ "$MISS_DEC" -eq 1 ] && { [ "$HAVE_DEC" -eq 1 ] || [ "$HAVE_DEC_PKG" -eq 1 ]; } && REP_DEC=1
# The playwright package comes with HiveMind itself, so only a Chromium that
# is still there shows that the browser tool was installed before.
[ "$MISS_BROWSER" -eq 1 ] && [ "$HAVE_BROWSER" -eq 1 ] && REP_BROWSER=1
[ "$REP_STT" -eq 1 ]     && echo "   [repair] speech to text was installed before and is incomplete."
[ "$REP_DEC" -eq 1 ]     && echo "   [repair] routing decider was installed before and is incomplete."
[ "$REP_BROWSER" -eq 1 ] && echo "   [repair] browser tool was installed before and is incomplete."

# $1 = text, $2 = answer when nothing can be read; prints it lower case
ask() {
  local _a=""
  read -r -p "$1" _a || _a="$2"
  printf '%s' "${_a:-$2}" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]'
}

if [ $((REP_STT + REP_DEC + REP_BROWSER)) -lt "$MISS_COUNT" ]; then
  case "$(ask "Install the missing components? [y] all  [s] select  [N] none: " n)" in
    y|yes) ;;
    s)
      _is_yes() { case "$1" in y|yes) return 0 ;; *) return 1 ;; esac; }
      [ "$MISS_STT" -gt "$REP_STT" ] && ! _is_yes "$(ask "  Install speech to text? [y/N] " n)" && MISS_STT=0
      [ "$MISS_TTS" -eq 1 ] && ! _is_yes "$(ask "  Install text to speech? [y/N] " n)" && MISS_TTS=0
      [ "$MISS_DEC" -gt "$REP_DEC" ] && ! _is_yes "$(ask "  Install routing decider? [y/N] " n)" && MISS_DEC=0
      [ "$MISS_BROWSER" -gt "$REP_BROWSER" ] && ! _is_yes "$(ask "  Install browser tool? [y/N] " n)" && MISS_BROWSER=0
      ;;
    *)
      echo ""
      echo "   Skipped. Add them later: ./deploy/check_optionals.sh"
      MISS_STT=$REP_STT
      MISS_TTS=0
      MISS_DEC=$REP_DEC
      MISS_BROWSER=$REP_BROWSER
      ;;
  esac
fi

if [ "$MISS_STT" -eq 1 ]; then
  echo ""
  echo "  --- speech to text -----------------------------------------"
  HIVEMIND_NO_PAUSE=1 bash "$SCRIPT_DIR/deploy/setup_voice.sh" || true
fi

if [ "$MISS_TTS" -eq 1 ]; then
  echo ""
  echo "  --- text to speech -----------------------------------------"
  echo "   [W] Underdog Woof (recommended, ~41 MB, no Hugging Face login)"
  echo "   [P] Pocket TTS    (gated Hugging Face model)"
  if [ "$(ask "   Provider [W/P, default W]: " w)" = "p" ]; then
    HIVEMIND_NO_PAUSE=1 bash "$SCRIPT_DIR/deploy/setup_voice.sh" --tts || true
  else
    HIVEMIND_NO_PAUSE=1 bash "$SCRIPT_DIR/deploy/setup_voice.sh" --woof || true
  fi
fi

if [ "$MISS_DEC" -eq 1 ] && [ -n "$PY" ]; then
  echo ""
  echo "  --- routing decider ----------------------------------------"
  if [ "$HAVE_DEC_PKG" -eq 0 ] && [ -f "requirements-decider.txt" ]; then
    if [ -n "$UV_EXE" ]; then
      "$UV_EXE" pip install --python "$PY" --index-url https://download.pytorch.org/whl/cpu torch --quiet \
        || "$UV_EXE" pip install --python "$PY" torch --quiet || true
      "$UV_EXE" pip install --python "$PY" --index-url https://download.pytorch.org/whl/cpu --extra-index-url https://pypi.org/simple --index-strategy unsafe-best-match -r requirements-decider.txt \
        || "$UV_EXE" pip install --python "$PY" -r requirements-decider.txt || true
      if ! "$PY" -c "import torch, gliner2; from gliner2 import AutoExtractor" >/dev/null 2>&1; then
        echo "   [INFO] Decider import check failed after fast install - repairing with --reinstall..."
        "$UV_EXE" pip install --reinstall --python "$PY" --index-url https://download.pytorch.org/whl/cpu --extra-index-url https://pypi.org/simple --index-strategy unsafe-best-match -r requirements-decider.txt \
          || "$UV_EXE" pip install --reinstall --python "$PY" -r requirements-decider.txt || true
      fi
    else
      "$PY" -m pip install --index-url https://download.pytorch.org/whl/cpu torch --quiet || true
      "$PY" -m pip install -r requirements-decider.txt || true
    fi
  fi
  # without the package the ~1.9 GB model would be of no use
  if [ "$HAVE_DEC_PKG" -eq 0 ] && [ -f "requirements-decider.txt" ] \
    && ! "$PY" -c "import torch, gliner2; from gliner2 import AutoExtractor" >/dev/null 2>&1; then
    echo "   [WARN] routing decider package install failed - the model was not downloaded."
    echo "          Check the messages above, then run ./deploy/check_optionals.sh again."
  elif [ "$HAVE_DEC" -eq 0 ] && [ -f "deploy/fetch_decider.py" ]; then
    "$PY" deploy/fetch_decider.py || true
  fi
fi

if [ "$MISS_BROWSER" -eq 1 ] && [ -n "$PY" ]; then
  echo ""
  echo "  --- browser tool -------------------------------------------"
  "$PY" -m playwright install chromium || echo "   [WARN] Chromium install failed - retry manually."
fi
refresh_browser
echo ""
exit 0
