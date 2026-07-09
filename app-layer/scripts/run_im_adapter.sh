#!/bin/sh
set -eu

cd "$(dirname "$0")/.."
if [ "$#" -gt 0 ]; then
	CONFIG_PATH="$1"
elif [ -f config/im-adapter.local.json ]; then
	CONFIG_PATH="config/im-adapter.local.json"
else
	CONFIG_PATH="config/im-adapter.example.json"
fi
exec python3 -m im_adapter --config "$CONFIG_PATH"
