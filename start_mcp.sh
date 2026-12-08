#!/usr/bin/env bash
# ==============================================================================
#  HiveMind - MCP HTTP Server (1:1 parity with start_mcp.bat)
#  Binds to 127.0.0.1:8090 (override via MCP_HTTP_BIND / MCP_HTTP_TOKEN).
# ==============================================================================
set -uo pipefail

_src_path="${BASH_SOURCE[0]}"
_real_src="$(readlink -f "$_src_path" 2>/dev/null || printf '%s' "$_src_path")"
SCRIPT_DIR="$(cd "$(dirname "$_real_src")" && pwd -P)"
cd "$SCRIPT_DIR"

AUTO_YES=0
MCP_ARGS=()
for arg in "$@"; do
  case "$arg" in
    -y|--yes) AUTO_YES=1 ;;
    *) MCP_ARGS+=("$arg") ;;
  esac
done

echo ""
echo "  +=============================================================+"
echo "  |    HIVEMIND - MCP HTTP SERVER                               |"
echo "  |    AI tool server on 127.0.0.1:8090                         |"
echo "  +=============================================================+"
echo ""
echo "  What this does:"
echo "    - Starts the HiveMind MCP server on http://127.0.0.1:8090."
echo "    - Bound to localhost only, secured by the Host-Header guard."
echo "    - Access tiers are controlled via MCP_ALLOW_* env vars."
echo ""

if [ "$AUTO_YES" -eq 0 ]; then
  ans=""
  read -r -p "Start the MCP server now? [Y/N] " ans || ans="N"
  ans="$(printf '%s' "$ans" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')"
  if [ "$ans" != "y" ] && [ "$ans" != "yes" ]; then
    echo ""
    echo "  Aborted - server not started."
    echo ""
    exit 0
  fi
  echo ""
fi

PY=""
if [ -x "$SCRIPT_DIR/.venv/bin/python" ]; then
  PY="$SCRIPT_DIR/.venv/bin/python"
elif command -v python3.14 >/dev/null 2>&1; then
  PY="$(command -v python3.14)"
elif command -v python3 >/dev/null 2>&1; then
  PY="$(command -v python3)"
fi

if [ -z "$PY" ]; then
  echo "  [ERROR] Python not found - run ./install.sh first."
  exit 1
fi

MCP_PORT="${MCP_HTTP_PORT:-8090}"
echo "  [..] Starting MCP HTTP server on port $MCP_PORT (127.0.0.1)..."
"$PY" "$SCRIPT_DIR/infra/mcp_server.py" --http --port "$MCP_PORT" ${MCP_ARGS[@]+"${MCP_ARGS[@]}"}
RC=$?
if [ "$RC" -ne 0 ]; then
  echo ""
  echo "  [ERROR] MCP server exited with code $RC."
fi
exit "$RC"
