#!/bin/sh
set -eu

ROOT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
BROKER="${BROKER:-192.0.2.20}"
BOARD_HOST="${BOARD_HOST:-192.0.2.10}"
TARGET_IP="${TARGET_IP:-192.0.2.123}"
KNOWN_HOSTS="${KNOWN_HOSTS:-/tmp/2k0300-app-layer-known_hosts}"
BROKER_LOG="${BROKER_LOG:-/tmp/2k0300-demo-broker.log}"
BROKER_PID_FILE="${BROKER_PID_FILE:-/tmp/2k0300-demo-broker.pid}"
SSH_OPTS="-o UserKnownHostsFile=${KNOWN_HOSTS} -o StrictHostKeyChecking=no"

log() {
	printf '\n== %s ==\n' "$*"
}

broker_listening() {
	ss -ltn 2>/dev/null | awk '{print $4}' | grep -q "${BROKER}:1883$"
}

start_broker() {
	if broker_listening; then
		echo "MQTT broker already listening on ${BROKER}:1883"
		return
	fi

	log "Starting VM MQTT broker"
	(
		cd "$ROOT_DIR"
		exec scripts/run_vm_lan_broker.sh
	) >"$BROKER_LOG" 2>&1 &
	echo "$!" >"$BROKER_PID_FILE"

	for _ in $(seq 1 20); do
		if broker_listening; then
			echo "MQTT broker listening on ${BROKER}:1883"
			return
		fi
		sleep 0.5
	done

	echo "MQTT broker did not start; log follows:" >&2
	tail -80 "$BROKER_LOG" >&2 || true
	exit 1
}

board_ssh() {
	ssh $SSH_OPTS "root@${BOARD_HOST}" "$@"
}

wait_board_services() {
	log "Checking board services"
	board_ssh '/etc/init.d/edge-agent restart; /etc/init.d/iot-engine restart; sleep 4; /etc/init.d/edge-agent status; /etc/init.d/iot-engine status'
}

wait_command_path() {
	log "Waiting for OpenClaw command path"
	for _ in $(seq 1 12); do
		if python3 -m openclaw_adapter --config "$ROOT_DIR/config/openclaw-adapter.example.json" send --text "列出当前在线设备" --broker "$BROKER" --wait-response --timeout 3 --quiet; then
			echo "MQTT command path ready"
			return
		fi
		sleep 2
	done

	echo "MQTT command path is not ready; edge-agent may still be reconnecting" >&2
	exit 1
}

run_text() {
	local text="$1"
	local attempt
	log "OpenClaw adapter: ${text}"
	for attempt in 1 2 3; do
		if python3 -m openclaw_adapter --config "$ROOT_DIR/config/openclaw-adapter.example.json" send --text "$text" --broker "$BROKER" --wait-response --timeout 10; then
			return
		fi
		echo "MQTT response timed out, retry ${attempt}/3..." >&2
		sleep 3
	done
	echo "OpenClaw adapter command failed after retries: ${text}" >&2
	exit 1
}

publish_iot_samples() {
	log "Publishing IoT sensor samples"
	python3 - "$BROKER" <<'PY'
import json
import sys
import time
import paho.mqtt.client as mqtt

broker = sys.argv[1]
samples = [
    ("2k0300/iot/sensors/demo-temp", {"sensor_id": "demo-temp", "value": 38.0, "unit": "C"}),
    ("2k0300/iot/sensors/demo-temp", {"sensor_id": "demo-temp", "value": 89.0, "unit": "C"}),
    ("2k0300/iot/sensors/demo-humidity", {"sensor_id": "demo-humidity", "value": 63.5, "unit": "%"}),
]

client = mqtt.Client(callback_api_version=mqtt.CallbackAPIVersion.VERSION2)
client.connect(broker, 1883, 60)
client.loop_start()
for topic, payload in samples:
    client.publish(topic, json.dumps(payload, ensure_ascii=False), qos=0)
    print(topic, json.dumps(payload, ensure_ascii=False))
    time.sleep(0.5)
client.loop_stop()
client.disconnect()
PY
}

show_summary() {
	log "Board summary"
	board_ssh "/usr/libexec/edge-agent-status 6 | grep -E '\"running\"|\"telemetry_stale\"|\"dry_run\"|\"ip\"|natural_text|network_audit|block_ip|unblock_ip' | tail -80; echo ---IOT---; /usr/libexec/edge-agent-iot-status 10 | grep -E 'readings|alerts|sensors|demo-temp|demo-humidity|noise_spike|high_threshold' | head -80; echo ---FWRULES---; uci show firewall | grep edge_agent_block || true; nft list ruleset 2>/dev/null | grep edge_agent_block || true"
	echo
	echo "LuCI: http://${BOARD_HOST}/cgi-bin/luci/admin/status/edge-agent"
	echo "Broker log: ${BROKER_LOG}"
}

start_broker
wait_board_services
wait_command_path
run_text "查看网关状态"
run_text "列出当前在线设备"
run_text "执行一次网络审计"
run_text "拉黑 ${TARGET_IP}"
run_text "解除 ${TARGET_IP}"
publish_iot_samples
sleep 3
show_summary
