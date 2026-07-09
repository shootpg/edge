#!/bin/sh
set -eu

ROOT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
CONFIG="${CONFIG:-$ROOT_DIR/config/openclaw-adapter.local.json}"
NAME="${NAME:-smart-gateway-edge}"

if ! command -v openclaw >/dev/null 2>&1; then
	echo "openclaw command not found. Install native OpenClaw first:" >&2
	echo "  curl -fsSL https://openclaw.ai/install.sh | bash" >&2
	echo "  openclaw onboard --install-daemon" >&2
	exit 1
fi

if [ ! -f "$CONFIG" ]; then
	cp "$ROOT_DIR/config/openclaw-adapter.example.json" "$CONFIG"
fi

SERVER_JSON="$(python3 - "$ROOT_DIR" "$CONFIG" <<'PY'
import json
import sys

root, config = sys.argv[1:3]
print(json.dumps({
    "command": "python3",
    "args": [
        "-m",
        "openclaw_adapter.mcp_server",
        "--config",
        config,
        "--timeout",
        "10"
    ],
    "cwd": root,
    "timeout": 20
}, ensure_ascii=False))
PY
)"

openclaw mcp set "$NAME" "$SERVER_JSON"
openclaw mcp doctor "$NAME" --probe || true

echo
echo "Registered native OpenClaw MCP server: $NAME"
echo "Open native dashboard with:"
echo "  openclaw dashboard"
echo "Then check the MCP/tools page and ask OpenClaw to call 智能网关 Edge tools."

