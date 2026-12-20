#!/usr/bin/env bash
# ==============================================================================
#  HiveMind - Update shim (1:1 parity with update.bat)
#  Resolves Python and hands over to deploy/updater.py, then atomically swaps
#  any staged .update_new.sh on success. A systemd install (hivemind.service
#  runs this folder) is updated as the service user with the service stopped.
#  A root-owned local folder without systemd retries once via sudo; normal
#  user-owned local installs update directly without sudo.
# ==============================================================================
set -uo pipefail

# the sudo re-run below passes the first caller's folder on: keep it
export HIVEMIND_CALL_CWD="${HIVEMIND_CALL_CWD:-$PWD}"
_src_path="${BASH_SOURCE[0]}"
_real_src="$(readlink -f "$_src_path" 2>/dev/null || printf '%s' "$_src_path")"
SCRIPT_DIR="$(cd "$(dirname "$_real_src")" && pwd -P)"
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

# SYSTEMD (2026-12-09): when hivemind.service runs THIS folder, a plain user
# cannot write the service-owned tree, and `sudo ./update.sh` used to leave
# root-owned files, a root-built .venv and caches under /root. So: elevate,
# stop the service, run the updater AS the service user with the unit's
# environment (HOME, UV/HF/Playwright caches, PATH), repair root-owned
# leftovers, and restart the service only after a successful update.
_SVC_INFO=()
if [ "$(uname -s 2>/dev/null)" = "Linux" ] && [ -f /etc/systemd/system/hivemind.service ] \
   && [ "${HIVEMIND_UPDATE_AS_SERVICE:-}" != "1" ]; then
  mapfile -t _SVC_INFO < <("$PY" "$SCRIPT_DIR/deploy/linux_install_tools.py" unit-info --base "$SCRIPT_DIR" 2>/dev/null)
fi
if [ ${#_SVC_INFO[@]} -ge 2 ]; then
  if [ "$(id -u)" -ne 0 ]; then
    if ! command -v sudo >/dev/null 2>&1; then
      echo "  [ERROR] This install runs as hivemind.service - re-run this update as root." >&2
      exit 1
    fi
    echo "  [..] This install runs as hivemind.service - re-running the update with sudo."
    exec sudo env HIVEMIND_CALL_CWD="$HIVEMIND_CALL_CWD" bash "$SCRIPT_DIR/update.sh" "$@"
  fi
  SVC_USER="${_SVC_INFO[0]}"
  SVC_GROUP="${_SVC_INFO[1]}"
  _SVC_ENV=("${_SVC_INFO[@]:2}")
  _UPD_ARGS=("$@")
  _ZIP_TMP=""
  # A local zip in the admin's home is usually unreadable for the service
  # user: hand it over through a private temp copy.
  if [ ${#_UPD_ARGS[@]} -ge 2 ] && [ "${_UPD_ARGS[0],,}" = "--zip" ]; then
    _zip_src="${_UPD_ARGS[1]}"
    case "$_zip_src" in
      /*) ;;
      *) _zip_src="$HIVEMIND_CALL_CWD/$_zip_src" ;;
    esac
    if [ -f "$_zip_src" ]; then
      _ZIP_TMP="$(mktemp -d)" || { echo "  [ERROR] mktemp failed." >&2; exit 1; }
      cp -f "$_zip_src" "$_ZIP_TMP/release.zip" || { echo "  [ERROR] could not stage $_zip_src" >&2; rm -rf "$_ZIP_TMP"; exit 1; }
      chown -R "$SVC_USER:$SVC_GROUP" "$_ZIP_TMP"
      _UPD_ARGS[1]="$_ZIP_TMP/release.zip"
    fi
  fi
  _SVC_WAS_ACTIVE=0
  if systemctl is-active --quiet hivemind.service 2>/dev/null; then
    _SVC_WAS_ACTIVE=1
    echo "  [..] Stopping hivemind.service for the update..."
    if ! systemctl stop hivemind.service; then
      echo "  [ERROR] Could not stop hivemind.service - nothing was updated." >&2
      [ -n "$_ZIP_TMP" ] && rm -rf "$_ZIP_TMP"
      exit 1
    fi
  fi
  # Earlier `sudo ./update.sh` runs left root-owned files the service user
  # can neither update nor prune.
  find "$SCRIPT_DIR" -xdev -user 0 -exec chown -h "$SVC_USER:$SVC_GROUP" {} + 2>/dev/null || true
  echo "  [..] Running the update as service user '$SVC_USER'."
  if command -v runuser >/dev/null 2>&1; then
    runuser -u "$SVC_USER" -- env ${_SVC_ENV[@]+"${_SVC_ENV[@]}"} \
      HIVEMIND_CALL_CWD="$HIVEMIND_CALL_CWD" HIVEMIND_UPDATE_AS_SERVICE=1 \
      "$PY" "$SCRIPT_DIR/deploy/updater.py" ${_UPD_ARGS[@]+"${_UPD_ARGS[@]}"}
  else
    su -s /bin/sh "$SVC_USER" -c 'exec "$@"' sh env ${_SVC_ENV[@]+"${_SVC_ENV[@]}"} \
      HIVEMIND_CALL_CWD="$HIVEMIND_CALL_CWD" HIVEMIND_UPDATE_AS_SERVICE=1 \
      "$PY" "$SCRIPT_DIR/deploy/updater.py" ${_UPD_ARGS[@]+"${_UPD_ARGS[@]}"}
  fi
  UPD_RC=$?
  [ -n "$_ZIP_TMP" ] && rm -rf "$_ZIP_TMP"
  if [ "$UPD_RC" -ne 0 ]; then
    if [ "$_SVC_WAS_ACTIVE" -eq 1 ]; then
      echo "  [NOTE] hivemind.service was left STOPPED: the update did not finish." >&2
      echo "         Restore from the update_backup_* folder if needed, then:" >&2
      echo "         sudo systemctl start hivemind" >&2
    fi
    exit "$UPD_RC"
  fi
  if [ "$_SVC_WAS_ACTIVE" -eq 1 ]; then
    echo "  [..] Starting hivemind.service..."
    systemctl start hivemind.service \
      || echo "  [WARN] could not start hivemind.service - check: sudo systemctl status hivemind" >&2
  else
    echo "  [NOTE] hivemind.service was not running - start it with: sudo systemctl start hivemind"
  fi
else
  # ROOT-OWNED / MIXED-OWNERSHIP LOCAL INSTALL (2026-12-17): a local install
  # without systemd normally updates as the logged-in user. If the folder
  # itself is not writable (created as root), OR the core files the updater
  # must replace are not writable (root-owned leftovers from an earlier
  # `sudo ./update.sh`), retry once with sudo, preserving the caller's cwd
  # and all arguments such as --zip. The root check prevents a re-exec loop;
  # normal user-owned folders never take this path.
  if [ "$(uname -s 2>/dev/null)" = "Linux" ] && [ "$(id -u)" -ne 0 ] \
     && { [ ! -w "$SCRIPT_DIR" ] || [ ! -w "$SCRIPT_DIR/update.sh" ] \
          || [ ! -w "$SCRIPT_DIR/core/version.py" ] \
          || [ ! -w "$SCRIPT_DIR/deploy/updater.py" ]; }; then
    if ! command -v sudo >/dev/null 2>&1; then
      echo "  [ERROR] The install directory '$SCRIPT_DIR' is not writable and sudo is unavailable." >&2
      echo "         Re-run the update as the directory owner or as root." >&2
      exit 1
    fi
    echo "  [..] The install directory or its update files are not writable - re-running the update with sudo."
    exec sudo env HIVEMIND_CALL_CWD="$HIVEMIND_CALL_CWD" HIVEMIND_ORIG_HOME="$HOME" HIVEMIND_ORIG_PATH="$PATH" bash "$SCRIPT_DIR/update.sh" "$@"
  fi
  "$PY" "$SCRIPT_DIR/deploy/updater.py" "$@"
  UPD_RC=$?
  if [ "$UPD_RC" -ne 0 ]; then
    exit "$UPD_RC"
  fi
fi

# FINAL SELF-SWAP: single physical line so replacing update.sh never corrupts the running script.
if [ -f "$SCRIPT_DIR/.update_new.sh" ]; then if ! { mv -f "$SCRIPT_DIR/.update_new.sh" "$SCRIPT_DIR/update.sh" && chmod +x "$SCRIPT_DIR/update.sh"; }; then echo "  [WARN] update.sh self-swap failed - the new shim is still at $SCRIPT_DIR/.update_new.sh; move it over update.sh manually (and chmod +x it)." >&2; exit 1; fi; fi; exit "$UPD_RC"
