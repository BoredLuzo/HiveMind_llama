#!/usr/bin/env bash
# ==============================================================================
#  HiveMind - Update shim (1:1 parity with update.bat)
#  Resolves Python and hands over to deploy/updater.py, then atomically swaps
#  any staged .update_new.sh on success.
# ==============================================================================
set -uo pipefail

export HIVEMIND_CALL_CWD="$PWD"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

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
  echo "  [ERROR] No Python found. Run ./install.sh first, then retry the update."
  exit 1
fi

"$PY" "$SCRIPT_DIR/deploy/updater.py" "$@"
UPD_RC=$?
if [ "$UPD_RC" -ne 0 ]; then
  exit "$UPD_RC"
fi

# FINAL SELF-SWAP: single physical line so replacing update.sh never corrupts the running script.
if [ -f "$SCRIPT_DIR/.update_new.sh" ]; then mv -f "$SCRIPT_DIR/.update_new.sh" "$SCRIPT_DIR/update.sh" && chmod +x "$SCRIPT_DIR/update.sh"; fi; exit "$UPD_RC"
