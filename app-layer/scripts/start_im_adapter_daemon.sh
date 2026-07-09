#!/bin/sh
set -eu

ROOT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
CONFIG_PATH="${1:-config/im-adapter.local.json}"
LOG_PATH="${LOG_PATH:-/tmp/smart-gateway-edge-im-adapter.log}"

pkill -f '[p]ython3 -m im_adapter' 2>/dev/null || true

setsid -f sh -c "cd '$ROOT_DIR' && exec python3 -m im_adapter --config '$CONFIG_PATH' >>'$LOG_PATH' 2>&1"
sleep 1
pgrep -af 'python3 -m im_adapter' | sed -n '1,20p'
echo "Log: $LOG_PATH"
