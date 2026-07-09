#!/bin/sh
set -eu

ROOT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
BOARD_HOST="${BOARD_HOST:-192.0.2.10}"
BOARD_USER="${BOARD_USER:-root}"
BOARD_DIR="${BOARD_DIR:-/root/app-layer}"
KNOWN_HOSTS="${KNOWN_HOSTS:-/tmp/2k0300-app-layer-known_hosts}"
SSH_OPTS="-o UserKnownHostsFile=$KNOWN_HOSTS -o StrictHostKeyChecking=no"

PAHO_DIR="$(python3 - <<'PY'
import pathlib
try:
    import paho
except Exception:
    raise SystemExit(1)
print(pathlib.Path(paho.__file__).resolve().parent)
PY
)"

tmp_app="$(mktemp /tmp/app-layer-src.XXXXXX.tar)"
tmp_paho="$(mktemp /tmp/paho-runtime.XXXXXX.tar)"
trap 'rm -f "$tmp_app" "$tmp_paho"' EXIT

cd "$ROOT_DIR"
tar \
  --exclude='__pycache__' \
  --exclude='.venv' \
  --exclude='*.sqlite3' \
  --exclude='*.jsonl' \
  --exclude='config/openclaw-adapter.local.json' \
  -cf "$tmp_app" .
tar -C "$(dirname "$PAHO_DIR")" -cf "$tmp_paho" "$(basename "$PAHO_DIR")"

ssh $SSH_OPTS "$BOARD_USER@$BOARD_HOST" "rm -rf '$BOARD_DIR' && mkdir -p '$BOARD_DIR' && cat > /tmp/app-layer-src.tar" < "$tmp_app"
ssh $SSH_OPTS "$BOARD_USER@$BOARD_HOST" "cat > /tmp/paho-runtime.tar" < "$tmp_paho"
ssh $SSH_OPTS "$BOARD_USER@$BOARD_HOST" "tar -C '$BOARD_DIR' -xf /tmp/app-layer-src.tar && tar -C '$BOARD_DIR' -xf /tmp/paho-runtime.tar && rm -f /tmp/app-layer-src.tar /tmp/paho-runtime.tar && find '$BOARD_DIR' -maxdepth 2 -type f | sort | sed -n '1,80p'"
