#!/bin/sh
set -eu

ROOT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
HOST="${HOST:-0.0.0.0}"
PORT="${PORT:-8088}"
CONFIG="${CONFIG:-$ROOT_DIR/config/openclaw-adapter.local.json}"

cd "$ROOT_DIR"
exec python3 -m openclaw_adapter.web --host "$HOST" --port "$PORT" --config "$CONFIG"
