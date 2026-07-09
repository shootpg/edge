#!/bin/sh
set -eu

ROOT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
BROKER="${BROKER:-192.0.2.20}"
TARGET_IP="${TARGET_IP:-192.0.2.123}"
MODE="${MODE:-parse}"

run_text() {
	local text="$1"
	if [ "$MODE" = "mqtt" ]; then
		python3 -m openclaw_adapter --config "$ROOT_DIR/config/openclaw-adapter.example.json" \
			send --text "$text" --broker "$BROKER" --wait-response
	else
		python3 -m openclaw_adapter --config "$ROOT_DIR/config/openclaw-adapter.example.json" \
			parse --text "$text"
	fi
}

cd "$ROOT_DIR"
run_text "查看网关状态"
run_text "列出当前在线设备"
run_text "执行一次网络审计"
run_text "拉黑 ${TARGET_IP}"
run_text "解除 ${TARGET_IP}"

python3 -m openclaw_adapter --config "$ROOT_DIR/config/openclaw-adapter.example.json" parse --event-json \
	'{"platform":"qq","conversation_id":"demo-group","sender":"captain","message_id":"demo-001","text":"查看网关状态"}'
