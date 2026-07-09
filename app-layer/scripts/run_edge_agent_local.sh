#!/bin/sh
set -eu

ROOT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
cd "$ROOT_DIR"

exec python3 -m edge_agent --config "$ROOT_DIR/config/edge-agent.example.json" "$@"
