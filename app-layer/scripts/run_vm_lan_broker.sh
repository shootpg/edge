#!/bin/sh
set -eu

ROOT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"

if command -v amqtt >/dev/null 2>&1; then
  exec amqtt -c "$ROOT_DIR/config/vm-lan-amqtt.yaml"
fi

if [ -x "$HOME/.local/bin/amqtt" ]; then
  exec "$HOME/.local/bin/amqtt" -c "$ROOT_DIR/config/vm-lan-amqtt.yaml"
fi

echo "amqtt is not installed. Try: python3 -m pip install --user --break-system-packages amqtt" >&2
exit 1
