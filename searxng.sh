#!/usr/bin/env bash
# ==============================================================================
#  HiveMind - SearXNG Manager (1:1 parity with searxng.bat)
#  Usage: ./searxng.sh [install|start|stop|restart|status|external] [port-or-url]
# ==============================================================================
set -uo pipefail

_src_path="${BASH_SOURCE[0]}"
_real_src="$(readlink -f "$_src_path" 2>/dev/null || printf '%s' "$_src_path")"
SCRIPT_DIR="$(cd "$(dirname "$_real_src")" && pwd -P)"
cd "$SCRIPT_DIR"

if [ ! -d "$SCRIPT_DIR/searxng-config" ]; then
  echo ""
  echo "  [ERROR] 'searxng-config' is missing next to searxng.sh."
  echo "          Restore it from the release zip or the git checkout."
  exit 1
fi

echo ""
echo "  +=============================================================+"
echo "  |    HIVEMIND - SEARXNG MANAGER                               |"
echo "  |    Search engine (Docker container)                         |"
echo "  +=============================================================+"
echo ""
echo "  Usage:  ./searxng.sh [install|start|stop|restart|status|external] [port-or-url]"
echo ""

PY=""
if [ -x "$SCRIPT_DIR/.venv/bin/python" ]; then
  PY="$SCRIPT_DIR/.venv/bin/python"
elif command -v python3.14 >/dev/null 2>&1; then
  PY="$(command -v python3.14)"
elif command -v python3 >/dev/null 2>&1; then
  PY="$(command -v python3)"
fi

ACTION="$(printf '%s' "${1:-status}" | tr '[:upper:]' '[:lower:]')"
ARG2="${2:-}"

if [ "$ACTION" = "external" ]; then
  HM_EXT="$ARG2"
  if [ -z "$HM_EXT" ]; then
    read -r -p "  SearXNG URL (e.g. http://localhost:8888): " HM_EXT || HM_EXT=""
  fi
  if [ -z "$HM_EXT" ]; then
    echo "  [ERROR] No SearXNG URL given."
    exit 1
  fi
  if [ -z "$PY" ]; then
    echo "  [ERROR] Python not found - run ./install.sh first."
    exit 1
  fi
  echo "  Pointing HiveMind at: $HM_EXT"
  if ! HM_EXT="$HM_EXT" "$PY" -c "import os; from settings import load_settings, save_settings; s = load_settings(); s['searxng_host'] = os.environ['HM_EXT']; save_settings(s); print('   searxng_host -> ' + s['searxng_host'])"; then
    echo "  [ERROR] Could not write settings.json."
    exit 1
  fi
  echo "  [OK] searxng_host set to $HM_EXT."
  exit 0
fi

# Resolve port: arg2 > SEARXNG_PORT env > settings.json > 8888
HM_PORT="${ARG2:-${SEARXNG_PORT:-}}"
if [ -z "$HM_PORT" ] && [ -f "$SCRIPT_DIR/settings.json" ] && [ -n "$PY" ]; then
  HM_PORT="$("$PY" -c "import json, re; s=json.load(open('settings.json', encoding='utf-8')).get('searxng_host',''); m=re.search(r'(?:localhost|127\.0\.0\.1):(\d+)', str(s)); print(m.group(1) if m else '')" 2>/dev/null || true)"
fi
HM_PORT="${HM_PORT:-8888}"
if ! printf '%s' "$HM_PORT" | grep -Eq '^[0-9]+$' || [ "$HM_PORT" -lt 1 ] || [ "$HM_PORT" -gt 65535 ]; then
  echo "  [ERROR] Invalid SearXNG port: $HM_PORT (expected 1-65535)."
  exit 1
fi

if ! command -v docker >/dev/null 2>&1 || ! docker info >/dev/null 2>&1; then
  echo "  [ERROR] Docker is not reachable."
  echo "          Start Docker (e.g. sudo systemctl start docker) and ensure your"
  echo "          user is in the 'docker' group (sudo usermod -aG docker \$USER)."
  echo ""
  echo "          No Docker? Point HiveMind at an existing SearXNG instead:"
  echo "            ./searxng.sh external http://HOST:PORT"
  exit 1
fi

cd "$SCRIPT_DIR/searxng-config"

seed_templates() {
  if [ ! -f "docker-compose.yml" ]; then
    if [ -f "docker-compose.yml.example" ]; then
      cp "docker-compose.yml.example" "docker-compose.yml"
      echo "  [..] docker-compose.yml seeded from template."
    else
      echo "  [ERROR] docker-compose.yml.example missing."
      return 1
    fi
  fi
  if [ ! -f "settings.yml" ]; then
    if [ -f "settings.yml.example" ]; then
      cp "settings.yml.example" "settings.yml"
      echo "  [..] settings.yml seeded from template."
    else
      echo "  [ERROR] settings.yml.example missing."
      return 1
    fi
  fi
  return 0
}

write_secrets_and_port() {
  local port="$1"
  local only_if_placeholder="${2:-0}"
  if [ -z "$PY" ]; then
    echo "  [ERROR] Python not found for config update."
    return 1
  fi
  HM_PORT="$port" HM_ONLY_PLACEHOLDER="$only_if_placeholder" "$PY" -c "
import os, pathlib, re, secrets
only_ph = os.environ.get('HM_ONLY_PLACEHOLDER') == '1'
port = os.environ['HM_PORT']
files = [pathlib.Path('docker-compose.yml'), pathlib.Path('settings.yml')]
need_secret = not only_ph
if only_ph:
    need_secret = any(f.is_file() and 'CHANGE_ME_42f0b9c1' in f.read_text(encoding='utf-8') for f in files)
if need_secret:
    hx = secrets.token_hex(16)
    for f in files:
        if f.is_file():
            c = f.read_text(encoding='utf-8')
            c = re.sub(r'SEARXNG_SECRET=.*', 'SEARXNG_SECRET=' + hx, c)
            c = re.sub(r'secret_key: \".*\"', 'secret_key: \"' + hx + '\"', c)
            f.write_text(c, encoding='utf-8')
if not only_ph:
    dc = pathlib.Path('docker-compose.yml')
    if dc.is_file():
        c = dc.read_text(encoding='utf-8')
        c = re.sub(r'127\.0\.0\.1:\d+:8080', f'127.0.0.1:{port}:8080', c)
        c = re.sub(r'SEARXNG_BASE_URL=http://localhost:\d+', f'SEARXNG_BASE_URL=http://localhost:{port}', c)
        dc.write_text(c, encoding='utf-8')
"
}

run_compose() {
  if docker compose version >/dev/null 2>&1; then
    docker compose "$@"
  elif command -v docker-compose >/dev/null 2>&1; then
    docker-compose "$@"
  else
    echo "  [ERROR] Neither 'docker compose' nor 'docker-compose' found."
    return 1
  fi
}

case "$ACTION" in
  install)
    if [ -z "${HIVEMIND_NO_PAUSE:-}" ]; then
      ans=""
      read -r -p "Install and start SearXNG on port $HM_PORT (new secret + image rebuild)? [Y/N] " ans || ans="N"
      ans="$(printf '%s' "$ans" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')"
      if [ "$ans" != "y" ] && [ "$ans" != "yes" ]; then
        echo "  Aborted - nothing was changed."
        exit 0
      fi
    fi
    seed_templates || exit 1
    echo "  [..] Generating secrets and updating port ($HM_PORT)..."
    write_secrets_and_port "$HM_PORT" 0 || exit 1
    if [ -n "$PY" ]; then
      (cd "$SCRIPT_DIR" && HM_PORT="$HM_PORT" "$PY" -c "import os; from settings import load_settings, save_settings; s = load_settings(); s['searxng_host'] = 'http://localhost:' + os.environ['HM_PORT']; save_settings(s); print('   searxng_host -> ' + s['searxng_host'])") \
        || echo "  [WARN] Could not update settings.json searxng_host."
    fi
    echo "  [..] Building image + starting container (port $HM_PORT)..."
    run_compose -f docker-compose.yml up -d --build --renew-anon-volumes --force-recreate || exit 1
    echo "  [OK] SearXNG running at http://localhost:$HM_PORT"
    ;;
  start)
    seed_templates || exit 1
    write_secrets_and_port "$HM_PORT" 1 || true
    if ! docker start hivemind-searxng >/dev/null 2>&1; then
      echo "  [INFO] Container does not exist - creating it..."
      run_compose -f docker-compose.yml up -d --build --renew-anon-volumes --force-recreate || exit 1
    fi
    echo "  [OK] SearXNG started."
    ;;
  stop)
    docker stop hivemind-searxng >/dev/null 2>&1 && echo "  [OK] SearXNG stopped." || echo "  [INFO] SearXNG was not running."
    ;;
  restart)
    docker restart hivemind-searxng >/dev/null 2>&1 && echo "  [OK] SearXNG restarted." || {
      echo "  [INFO] Container not found - recreating..."
      seed_templates || exit 1
      write_secrets_and_port "$HM_PORT" 1 || true
      run_compose -f docker-compose.yml up -d --build --renew-anon-volumes --force-recreate || exit 1
    }
    ;;
  status)
    docker ps -a --filter "name=hivemind-searxng" --format "table {{.Names}}\t{{.Status}}\t{{.Ports}}"
    ;;
  *)
    echo "  [ERROR] Unknown action: $ACTION"
    exit 1
    ;;
esac
exit 0
