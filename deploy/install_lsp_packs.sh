#!/usr/bin/env bash
# ==============================================================================
#  deploy/install_lsp_packs.sh - optional language-server packs (Linux)
#  1:1 parity with deploy/install_lsp_packs.bat
#
#  Usage:  deploy/install_lsp_packs.sh            (interactive)
#          deploy/install_lsp_packs.sh 1 2 3      (packs by number or A/all)
#          deploy/install_lsp_packs.sh --list
# ==============================================================================
set -uo pipefail

_src_path="${BASH_SOURCE[0]}"
_real_src="$(readlink -f "$_src_path" 2>/dev/null || printf '%s' "$_src_path")"
SCRIPT_DIR="$(cd "$(dirname "$_real_src")/.." && pwd -P)"
cd "$SCRIPT_DIR"

export PATH="$SCRIPT_DIR/.venv/bin:$HOME/.npm-global/bin:$HOME/.local/bin:$HOME/.cargo/bin:$HOME/go/bin:/usr/local/bin:$PATH"

PY=""
if [ -x "$SCRIPT_DIR/.venv/bin/python" ]; then
  PY="$SCRIPT_DIR/.venv/bin/python"
elif command -v python3.14 >/dev/null 2>&1; then
  PY="$(command -v python3.14)"
elif command -v python3 >/dev/null 2>&1; then
  PY="$(command -v python3)"
fi

list_packs() {
  echo ""
  echo "   [1] Python        pyright (or python-lsp-server via uv)"
  echo "   [2] TS / JS       typescript@5 + typescript-language-server"
  echo "   [3] Web           JSON / YAML / HTML / CSS"
  echo "   [4] Shell         bash-language-server"
  echo "   [5] Rust          rustup component add rust-analyzer"
  echo "   [6] C / C++       clangd (via system package manager)"
  echo ""
  echo "   Not offered: Go (needs Go toolchain + gopls), Lua (native LuaLS binary)."
  echo ""
}

if [ "${1:-}" = "--list" ]; then
  list_packs
  exit 0
fi

PICK=""
if [ $# -gt 0 ]; then
  PICK="$*"
else
  list_packs
  read -r -p "Pack numbers (e.g. 1,2,3 or A = all - Enter = skip): " PICK || PICK=""
fi

PICK="$(printf '%s' "$PICK" | tr ',' ' ')"
EXPANDED=()
for tok in $PICK; do
  low="$(printf '%s' "$tok" | tr '[:upper:]' '[:lower:]')"
  if [ "$low" = "a" ] || [ "$low" = "all" ]; then
    EXPANDED+=(1 2 3 4 5 6)
  else
    EXPANDED+=("$tok")
  fi
done

if [ "${#EXPANDED[@]}" -eq 0 ]; then
  echo "   Nothing selected."
  list_packs
  exit 0
fi

NPM_OK=0
if command -v npm >/dev/null 2>&1; then
  NPM_OK=1
  _npm_prefix="$(npm prefix -g 2>/dev/null || true)"
  if [ -n "$_npm_prefix" ] && [ ! -w "$_npm_prefix" ] && [ ! -w "$_npm_prefix/lib/node_modules" ]; then
    export NPM_CONFIG_PREFIX="$HOME/.npm-global"
    mkdir -p "$HOME/.npm-global/bin"
    echo "  [INFO] Global npm prefix ($_npm_prefix) is not writable - using $NPM_CONFIG_PREFIX"
  fi
fi

npm_install_global() {
  local prefix=""
  prefix="$(npm prefix -g 2>/dev/null || true)"
  if [ "$(id -u)" -eq 0 ] || { [ -n "$prefix" ] && { [ -w "$prefix/lib/node_modules" ] || [ -w "$prefix" ]; }; }; then
    npm install -g "$@"
  elif command -v sudo >/dev/null 2>&1; then
    echo "   [INFO] Global npm prefix ($prefix) is not writable - using sudo npm install -g..."
    sudo npm install -g "$@"
  else
    local user_prefix="$HOME/.npm-global"
    mkdir -p "$user_prefix"
    echo "   [INFO] Global npm prefix ($prefix) is not writable - installing into $user_prefix"
    echo "   [HINT] Add $user_prefix/bin to your shell PATH if not already present."
    npm install -g --prefix "$user_prefix" "$@"
  fi
}

echo ""
echo "  Installing language-server packs: ${EXPANDED[*]}"
echo ""

for p in "${EXPANDED[@]}"; do
  case "$p" in
    1)
      echo "  --- [1] Python -----------------------------------------------"
      if [ "$NPM_OK" -eq 1 ]; then
        if npm_install_global pyright; then
          continue
        fi
        echo "   [WARN] npm pyright install failed - trying Python-native pyright/pylsp via uv."
      else
        echo "   [INFO] npm not found - trying Python-native pyright/pylsp into .venv via uv."
      fi
      if [ -n "$PY" ] && command -v uv >/dev/null 2>&1 && [ -x "$SCRIPT_DIR/.venv/bin/python" ]; then
        uv pip install --python "$PY" pyright || uv pip install --python "$PY" python-lsp-server \
          || echo "   [WARN] Python LSP install failed."
      else
        echo "   [SKIP] Neither npm nor uv+.venv available."
      fi
      ;;
    2)
      echo "  --- [2] TypeScript / JavaScript ------------------------------"
      if [ "$NPM_OK" -eq 0 ]; then
        echo "   [SKIP] npm not found - install Node.js first."
      else
        npm_install_global "typescript@5" typescript-language-server || echo "   [WARN] TypeScript pack install failed."
      fi
      ;;
    3)
      echo "  --- [3] Web (JSON / YAML / HTML / CSS) ------------------------"
      if [ "$NPM_OK" -eq 0 ]; then
        echo "   [SKIP] npm not found - install Node.js first."
      else
        npm_install_global vscode-langservers-extracted yaml-language-server || echo "   [WARN] Web pack install failed."
      fi
      ;;
    4)
      echo "  --- [4] Shell (bash) ----------------------------------------"
      if [ "$NPM_OK" -eq 0 ]; then
        echo "   [SKIP] npm not found - install Node.js first."
      else
        npm_install_global bash-language-server || echo "   [WARN] bash-language-server install failed."
      fi
      ;;
    5)
      echo "  --- [5] Rust (rust-analyzer) --------------------------------"
      if ! command -v rustup >/dev/null 2>&1; then
        echo "   [SKIP] rustup not found - install Rust first (https://rustup.rs)."
      else
        if [ -z "$(rustup toolchain list 2>/dev/null || true)" ]; then
          echo "   [..] No Rust toolchain configured yet - installing stable..."
          rustup default stable || true
        fi
        rustup component add rust-analyzer || echo "   [WARN] rust-analyzer install failed."
      fi
      ;;
    6)
      echo "  --- [6] C / C++ (clangd) ------------------------------------"
      if command -v clangd >/dev/null 2>&1; then
        echo "   [OK] clangd already installed: $(command -v clangd)"
      elif command -v apt-get >/dev/null 2>&1; then
        if [ "$(id -u)" -eq 0 ]; then
          apt-get update -qq && apt-get install -y clangd || echo "   [WARN] clangd install failed."
        elif command -v sudo >/dev/null 2>&1; then
          sudo apt-get update -qq && sudo apt-get install -y clangd || echo "   [WARN] clangd install failed."
        else
          echo "   [SKIP] Run: sudo apt install clangd"
        fi
      elif command -v dnf >/dev/null 2>&1; then
        if [ "$(id -u)" -eq 0 ]; then
          dnf install -y clang-tools-extra || echo "   [WARN] clangd install failed."
        elif command -v sudo >/dev/null 2>&1; then
          sudo dnf install -y clang-tools-extra || echo "   [WARN] clangd install failed."
        else
          echo "   [SKIP] Run: sudo dnf install clang-tools-extra"
        fi
      elif command -v pacman >/dev/null 2>&1; then
        if [ "$(id -u)" -eq 0 ]; then
          pacman -S --needed --noconfirm clang || echo "   [WARN] clangd install failed."
        elif command -v sudo >/dev/null 2>&1; then
          sudo pacman -S --needed --noconfirm clang || echo "   [WARN] clangd install failed."
        else
          echo "   [SKIP] Run: sudo pacman -S clang"
        fi
      else
        echo "   [SKIP] Unknown package manager - install clangd manually."
      fi
      ;;
    *)
      echo "   [WARN] Unknown pack '$p' - valid numbers are 1-6. Skipping."
      ;;
  esac
done

echo ""
echo "  ------------------------------------------------------------"
echo "   Checking which language servers actually answer"
echo "  ------------------------------------------------------------"
echo ""
if [ -n "$PY" ]; then
  "$PY" "$SCRIPT_DIR/deploy/lsp_selftest.py" || true
else
  echo "   [WARN] No Python interpreter found - skipping deploy/lsp_selftest.py."
fi
echo ""
echo "   Executable check without a server start:"
echo "     ./.venv/bin/python deploy/lsp_selftest.py <lang>"
echo "   Go users: install the Go toolchain, then:"
echo "     go install golang.org/x/tools/gopls@latest"
echo "   Restart HiveMind afterwards - a running engine keeps its old PATH."
echo ""
exit 0
