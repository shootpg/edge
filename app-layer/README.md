# 2K0300 Application Layer MVP

This directory contains the first application-layer skeleton for the contest project. It intentionally stays outside the OpenWrt kernel/package tree for this phase, so the v160 eMMC/rootfs baseline and the already verified WiFi, DTS, PHY, SDIO and boot paths are not touched.

## Phase-1 Scope

- VM side: OpenClaw/IM will eventually convert QQ/WeChat natural language into structured JSON commands. For now, `vm_mock/mock_control.py` simulates that output.
- Board side: `edge_agent` is a lightweight Python agent. It receives JSON over MQTT, dispatches only whitelisted commands, collects telemetry, and writes JSONL command logs.
- IoT side: `iot_engine` listens to sensor MQTT data, filters spikes, keeps a sliding average, stores readings in SQLite, and emits alert payloads.
- Not included in this phase: fan control, eMMC partition changes, U-Boot changes, AIC/WiFi/DTS/PHY/SDIO/high-throughput changes.

## Directory Layout

```text
app-layer/
  edge_agent/              # board-side lightweight command and telemetry agent
  openclaw_adapter/        # VM-side OpenClaw/IM adapter and parser boundary
  vm_mock/                 # VM-side mock OpenClaw command publisher
  iot_engine/              # MQTT sensor processing engine
  config/                  # example configs
  scripts/                 # small local helpers
```

## JSON Command Contract

Commands are JSON objects:

```json
{
  "request_id": "demo-001",
  "source": "openclaw-adapter",
  "command": "status",
  "args": {}
}
```

Allowed commands:

- `status`: returns telemetry from `/proc/stat`, `/proc/net/dev`, thermal zones, `ifstatus`, `iwinfo`, and `ethtool`.
- `block_ip`: validates `args.ip`, then creates an OpenWrt firewall rule through fixed `uci` argv commands.
- `unblock_ip`: validates `args.ip`, searches matching edge-agent firewall rules, and removes them.
- `list_clients`: reads `/tmp/dhcp.leases` and WiFi station dump.
- `network_audit`: collects LAN/WAN/device/route/WiFi/Ethernet diagnostics.
- `device_monitor_status`: returns the local device-offline monitor state.
- `set_device_monitor`: updates the monitor config (`enabled`, `grace_sec`, `poll_interval_sec`, `watch_all`, `watched_macs`, `notify_targets`) and requires an agent restart to take effect.
- `list_device_events`: returns recent abnormal device-offline alert records.

The agent never executes a JSON-provided shell string. Every system action is mapped to a fixed Python handler and fixed argv arrays.

## Device Offline Alerts

The board-side `edge_agent` now includes an optional lightweight device monitor for "接入设备异常下线/离线提醒" and "设备重新上线提醒". It is disabled by default and can be enabled from LuCI `Status -> 智能网关 Edge -> 设备上下线提醒` or by command:

```sh
/usr/libexec/edge-agent-command set_device_monitor enable
/usr/libexec/edge-agent-command set_device_monitor grace_sec 90
/usr/libexec/edge-agent-command device_monitor_status 20
/usr/libexec/edge-agent-command list_device_events 20
```

Configuration lives in `/etc/edge-agent/config.json`:

```json
{
  "device_monitor": {
    "enabled": true,
    "grace_sec": 90.0,
    "poll_interval_sec": 30.0,
    "watch_all": true,
    "watched_macs": [],
    "notify_targets": [],
    "state_path": "/tmp/edge-agent/device-monitor.json",
    "events_path": "/tmp/edge-agent/device-events.jsonl"
  }
}
```

Data sources are intentionally read-only and low frequency: `/tmp/dhcp.leases`, `hostapd get_clients`, `iwinfo assoclist`, and `iw station dump`. The monitor keeps the previous online set in memory and persists the latest device session timestamps in the state file. It records `online_since` when a device comes online; current online duration is computed as `now - online_since`. After an online -> offline transition, it waits `grace_sec`, writes a `device_offline` event with `online_duration_sec`, and when the device comes back it writes a `device_online` event with a fresh `online_since` and `offline_duration_sec`. It does not execute control actions, does not auto-blacklist, and does not touch WiFi/kernel/high-throughput paths.

Local files:

- State: `/tmp/edge-agent/device-monitor.json`
- Events: `/tmp/edge-agent/device-events.jsonl`

LuCI shows the enable/disable switch, grace/interval values, pending/alert counts, current online durations, and recent online/offline alert rows. `app_status` and `edge-agent-status` also include the same `device_monitor` block.

## VM OpenClaw Adapter

`openclaw_adapter` is the VM-side boundary for QQ/WeChat/OpenClaw events. It accepts natural-language text or an IM event JSON object, parses it into the same edge command contract, and can publish it to MQTT.

Native OpenClaw dashboard:

```sh
cd <repo-root>/app-layer
scripts/register_openclaw_mcp.sh
openclaw dashboard --yes --no-open
```

Open the native OpenClaw dashboard from the VM or another host that can reach the VM:

```text
http://192.0.2.20:18789/
```

If token auth is requested, get the token from the VM and append it as a URL fragment:

```sh
openclaw config get gateway.auth.token
```

```text
http://192.0.2.20:18789/#token=<token>
```

This registers the project as a native OpenClaw MCP server named `smart-gateway-edge`. The native OpenClaw dashboard remains the official UI; this project contributes tools that OpenClaw can call:

- `smart_gateway_status`
- `smart_gateway_app_status`
- `smart_gateway_list_clients`
- `smart_gateway_device_offline_events`
- `smart_gateway_device_monitor_status`
- `smart_gateway_network_audit`
- `smart_gateway_block_ip`
- `smart_gateway_unblock_ip`
- `smart_gateway_disconnect_wifi`

The MCP server runs on the VM and forwards calls through MQTT to the board-side `edge-agent`. The board still only executes whitelist commands, and `dry_run=true` remains controlled by `/etc/edge-agent/config.json` on the board.

MCP verification:

```sh
openclaw mcp reload
openclaw mcp probe smart-gateway-edge --json
openclaw mcp doctor smart-gateway-edge --probe
```

VM-side debug console:

```sh
cd <repo-root>/app-layer
scripts/run_openclaw_console.sh
```

Open the debug console from the VM or another host that can reach the VM:

```text
http://192.0.2.20:8088/
```

This is not the native OpenClaw UI. It is a project-local debug page for parser/MQTT testing and provides:

- A chat page for natural-language gateway commands.
- A settings page for parser mode, LLM endpoint/model, API key environment variable, and MQTT broker topics.
- Rules mode by default, so no model is required for the current demo.
- LLM mode when `parser.mode=llm`; set the real key in the shell before starting the console, for example `export OPENCLAW_LLM_API_KEY=...`.

The local console config is written to `config/openclaw-adapter.local.json`, which is intentionally excluded from release archives.

## QQ/WeChat IM Adapter

`im_adapter` is the VM-side bridge for QQ/WeChat robots. The preferred contest/demo path is OpenClaw's native QQBot channel, so QQ messages enter OpenClaw first and OpenClaw can call the `smart-gateway-edge` MCP tools. A user can add/search the bot in QQ after the bot is created and published in the QQ open platform.

Recommended native OpenClaw QQBot setup:

```sh
cd <repo-root>/app-layer
scripts/setup_openclaw_qqbot.sh
```

The script installs `@tencent-connect/openclaw-qqbot`, prompts for the QQBot AppSecret with hidden input, adds the `qqbot` channel, restarts the Gateway, and probes channel status. You can also run the equivalent OpenClaw commands manually:

```sh
openclaw plugins install @tencent-connect/openclaw-qqbot@latest
openclaw channels add --channel qqbot --token "<AppID>:<AppSecret>"
openclaw gateway restart
openclaw channels status --probe
```

Security note: do not commit AppSecret into this repository. If a screenshot or chat log exposes it, reset the AppSecret in the QQ/OpenClaw bot page before the final demo.

After QQBot is bound, ask the robot in QQ:

```text
查看网关状态
列出当前在线设备
查看黑名单和告警
查看最近设备异常下线提醒
禁止 192.0.2.123 上网
断开 WiFi 192.0.2.123
解除 192.0.2.123
```

OpenClaw should use the registered MCP server named `smart-gateway-edge` to call the board through MQTT. Verify the MCP side before QQ testing:

```sh
openclaw mcp doctor smart-gateway-edge --probe
openclaw mcp probe smart-gateway-edge --json
```

The custom HTTP adapter below is now a fallback path for local protocol testing or non-OpenClaw robot bridges.

Current behavior:

- Message input: official QQBot HTTP callback at `/qqbot`, plus OneBot private/group message events at `/onebot`.
- Parser: reuses `openclaw_adapter` rules/LLM parser config.
- Backend: publishes the same whitelisted JSON command contract to the board through MQTT.
- Read-only commands run immediately: status, app status, clients, network audit.
- Device online/offline alert queries run immediately: "查看上下线提醒", "查看离线提醒", "查看异常下线记录".
- Control commands require confirmation by default: block IP, unblock IP, disconnect WiFi.
- Replies are dry-run by default, printed in the VM terminal. Set `qqbot.dry_run_reply=false` or `onebot.dry_run_reply=false` after credentials/API endpoints are ready.

Active push notifications are also supported by the fallback `im_adapter` notifier. The board only writes local offline events; the VM polls `list_device_events` and sends new events to configured targets. Default is disabled:

```json
{
  "notifications": {
    "enabled": true,
    "poll_interval_sec": 30.0,
    "send_existing_on_start": false,
    "targets": [
      {
        "type": "openclaw",
        "channel": "qqbot",
        "account": "default",
        "target": "<QQBot group/user target>",
        "dry_run": false
      }
    ]
  }
}
```

OpenClaw CLI supports active send for QQBot:

```sh
openclaw message send --channel qqbot --target "<target>" --message "智能网关 Edge test"
openclaw channels capabilities --channel qqbot
```

On this VM, QQBot reports `Actions: send, broadcast`; after the QQ group owner enables "机器人主动在群聊内发言", active group push is available. OpenClaw QQBot expects `qqbot:group:<groupid>` for a group or `qqbot:c2c:<openid>` for a private chat. Use `openclaw directory ...` or `openclaw channels resolve ...` to find the QQBot group/user identifier, then place it in `notifications.targets[0].target`. If using the direct official QQBot API path instead of OpenClaw CLI, configure a target with `"type":"qqbot"` and one of `group_openid`, `openid`, or `channel_id`.

Start the adapter on the VM:

```sh
cd <repo-root>/app-layer
scripts/run_im_adapter.sh
```

Health check:

```sh
curl -sS http://127.0.0.1:8090/health
```

Official QQBot setup:

1. Create a bot in the QQ open platform and get `app_id` and `app_secret`.
2. Configure these fields in `config/im-adapter.example.json` or copy it to a local config:

```json
{
  "qqbot": {
    "app_id": "<QQBot AppID>",
    "app_secret": "<QQBot AppSecret>",
    "dry_run_reply": true
  }
}
```

3. Expose the VM callback URL through HTTPS. Official QQBot callbacks require HTTPS and the callback port is limited to common service ports such as `80`, `443`, `8080`, or `8443`.
4. Set the QQBot callback URL to:

```text
https://<your-public-domain-or-tunnel>/qqbot
```

5. After callback validation succeeds, set `qqbot.dry_run_reply=false` so replies are sent through the official QQBot OpenAPI.

Local QQBot curl simulation, no QQ login required:

```sh
curl -sS -X POST http://127.0.0.1:8090/qqbot \
  -H 'Content-Type: application/json' \
  -d '{"op":0,"t":"C2C_MESSAGE_CREATE","id":"evt-1","d":{"id":"msg-1","openid":"user-openid-demo","content":"查看网关状态"}}'

curl -sS -X POST http://127.0.0.1:8090/qqbot \
  -H 'Content-Type: application/json' \
  -d '{"op":0,"t":"GROUP_AT_MESSAGE_CREATE","id":"evt-2","d":{"id":"msg-2","group_openid":"group-openid-demo","author":{"member_openid":"member-openid-demo"},"content":"网关 在线设备"}}'

curl -sS -X POST http://127.0.0.1:8090/qqbot \
  -H 'Content-Type: application/json' \
  -d '{"op":0,"t":"C2C_MESSAGE_CREATE","id":"evt-3","d":{"id":"msg-3","openid":"user-openid-demo","content":"禁止 192.0.2.123 上网"}}'
```

The control example returns a confirmation code. It does not change the board until the same conversation replies:

```text
确认 <确认码>
```

OneBot fallback, no official QQBot account required:

```sh
curl -sS http://127.0.0.1:8090/health

curl -sS -X POST http://127.0.0.1:8090/onebot \
  -H 'Content-Type: application/json' \
  -d '{"post_type":"message","message_type":"private","user_id":10001,"message_id":1,"raw_message":"查看网关状态"}'

curl -sS -X POST http://127.0.0.1:8090/onebot \
  -H 'Content-Type: application/json' \
  -d '{"post_type":"message","message_type":"group","group_id":20001,"user_id":10001,"message_id":2,"raw_message":"网关 在线设备"}'

curl -sS -X POST http://127.0.0.1:8090/onebot \
  -H 'Content-Type: application/json' \
  -d '{"post_type":"message","message_type":"private","user_id":10001,"message_id":3,"raw_message":"禁止 192.0.2.123 上网"}'
```

OneBot-side setup:

1. Install and log in to NapCatQQ or Lagrange.OneBot.
2. Enable OneBot v11 reverse HTTP event reporting.
3. If the robot runs on the same VM, set the reverse HTTP URL to:

```text
http://127.0.0.1:8090/onebot
```

4. If the robot runs on the host or another machine, set `config/im-adapter.example.json` server host to `0.0.0.0`, restart the adapter, then use:

```text
http://<VM-IP>:8090/onebot
```

5. Configure the OneBot HTTP API base in `onebot.api_base`, then set `onebot.dry_run_reply=false` so replies are sent back to QQ.

Typical QQ messages:

```text
查看网关状态
网关 在线设备
查看黑名单和告警
禁止 192.0.2.123 上网
断开 WiFi 192.0.2.123
解除 192.0.2.123
```

This first IM milestone connects QQ messages to the same OpenClaw adapter command boundary and MQTT edge-agent path. A later backend mode can call a native OpenClaw chat/session API before command dispatch, but the board-side execution contract should remain unchanged.

Rules-only parse:

```sh
cd <repo-root>/app-layer
python3 -m openclaw_adapter parse --text '查看网关状态'
python3 -m openclaw_adapter parse --text '拉黑 192.0.2.123'
python3 -m openclaw_adapter parse --event-json '{"platform":"qq","conversation_id":"demo-group","sender":"captain","message_id":"demo-001","text":"列出当前在线设备"}'
```

Publish to the board through MQTT:

```sh
python3 -m openclaw_adapter send --text '查看网关状态' --broker 192.0.2.20 --wait-response
python3 -m openclaw_adapter send --event-json '{"platform":"wechat","conversation_id":"demo-room","sender":"tester","text":"列出当前在线设备"}' --broker 192.0.2.20 --wait-response
```

Batch demo:

```sh
scripts/demo_openclaw_adapter.sh
MODE=mqtt BROKER=192.0.2.20 TARGET_IP=192.0.2.123 scripts/demo_openclaw_adapter.sh
```

The default parser mode is `rules`, so the demo works offline. To integrate a large-model parser later, edit `config/openclaw-adapter.example.json`, set `parser.mode` to `llm`, and provide an HTTP JSON endpoint. The adapter validates the model output against the fixed command whitelist before publishing anything to the board.

## Mock OpenClaw Natural-Language Parser

`vm_mock/mock_control.py` can either publish an explicit command or simulate the OpenClaw/IM parser with `--text`:

```sh
cd <repo-root>/app-layer
python3 vm_mock/mock_control.py --text '查看网关状态' --print-only
python3 vm_mock/mock_control.py --text '列出当前在线设备' --print-only
python3 vm_mock/mock_control.py --text '执行一次网络审计' --print-only
python3 vm_mock/mock_control.py --text '拉黑 192.0.2.123' --print-only
python3 vm_mock/mock_control.py --text '解除 192.0.2.123' --print-only
```

The parser recognizes status, client list, network audit, block, and unblock intents. It emits the same JSON contract as the explicit command mode and includes `natural_text` plus parser metadata so the demo can show the IM-to-JSON conversion step.

Batch print-only demo:

```sh
scripts/demo_openclaw_text.sh
```

End-to-end MQTT demo, when the VM broker is running:

```sh
MODE=mqtt BROKER=192.0.2.20 TARGET_IP=192.0.2.123 scripts/demo_openclaw_text.sh
```

Full contest-style showcase:

```sh
scripts/run_demo_showcase.sh
```

It starts the VM MQTT broker if needed, restarts board-side `edge-agent` and `iot-engine`, waits until the MQTT command/response path is ready, sends OpenClaw adapter natural-language commands, publishes IoT sensor samples, and prints the LuCI URL plus a compact status summary. The demo keeps `dry_run=true` by default, so block/unblock actions are logged and shown without cutting off the client.

For script probes that only need a return code, suppress request/response JSON:

```sh
python3 -m openclaw_adapter send --text '列出当前在线设备' --broker 192.0.2.20 --wait-response --quiet
```

## Start MQTT Broker on the VM

Ubuntu/Debian VM:

```sh
sudo apt update
sudo apt install -y mosquitto mosquitto-clients python3-pip
python3 -m pip install --user paho-mqtt
sudo systemctl enable --now mosquitto
```

Quick broker check:

```sh
mosquitto_sub -h 127.0.0.1 -t '2k0300/#' -v
```

If system packages are not available, this MVP also includes an `amqtt` config:

```sh
python3 -m pip install --user --break-system-packages paho-mqtt amqtt
cd <repo-root>/app-layer
scripts/run_local_broker.sh
```

If the board reaches the VM through `192.0.2.20`, keep that address in `config/edge-agent.example.json`; otherwise edit the `mqtt.host` value.

For board-to-VM testing with the bundled `amqtt` broker:

```sh
cd <repo-root>/app-layer
scripts/run_vm_lan_broker.sh
```

Local VM-only loopback test:

```sh
cd <repo-root>/app-layer
scripts/run_local_broker.sh
python3 -m edge_agent --config config/local-edge-agent.json mqtt
python3 vm_mock/mock_control.py status --broker 127.0.0.1 --wait-response --no-command-probe
python3 vm_mock/mock_control.py block_ip --ip 192.0.2.123 --broker 127.0.0.1 --wait-response
python3 vm_mock/mock_control.py unblock_ip --ip 192.0.2.123 --broker 127.0.0.1 --wait-response
```

## Run Edge Agent on the Board

Current board-side app baseline is router/NAT mode:

```text
WAN: eth0 DHCP from upstream, currently 192.0.2.10/24 in the lab
LAN: WiFi/AP on br-lan, 192.0.2.1/24
DHCP: board assigns WiFi clients 192.0.2.100-199
Firewall: lan -> wan NAT, WAN TCP 22/80/443 open for development management
```

To reapply this baseline from the VM:

```sh
cd <repo-root>/app-layer
BOARD_HOST=192.0.2.10 scripts/configure_board_router_nat.sh
```

Copy or mount `app-layer` to the OpenWrt v160 rootfs, then install Python MQTT support:

```sh
opkg update
opkg install python3 python3-paho-mqtt
```

On the current v160 board image used during MVP testing, `opkg` was not present and `scp` failed because the board has no SFTP server. Use tar-over-SSH deployment from the VM instead; it also vendors the pure Python `paho/` package into `/root/app-layer`:

```sh
cd <repo-root>/app-layer
BOARD_HOST=192.0.2.10 scripts/deploy_to_board.sh
```

Create board config:

```sh
mkdir -p /etc/edge-agent
cp app-layer/config/board-edge-agent.json /etc/edge-agent/config.json
```

For first tests, keep:

```json
"dry_run": true
```

Start the agent:

```sh
cd app-layer
python3 -m edge_agent --config /etc/edge-agent/config.json mqtt
```

Direct board-side smoke test:

```sh
cd /root/app-layer
python3 -m edge_agent --config config/board-edge-agent.json once --json '{"request_id":"board-status","command":"status","args":{"include_commands":true}}'
python3 -m edge_agent --config config/board-edge-agent.json state --tail 5
```

Install as an OpenWrt procd service:

```sh
cd /root/app-layer
scripts/install_board_service.sh
/etc/init.d/edge-agent start
/etc/init.d/edge-agent status
/etc/init.d/edge-agent stop
/etc/init.d/iot-engine start
/etc/init.d/iot-engine status
/etc/init.d/iot-engine stop
```

The installer copies `config/board-edge-agent.json` to `/etc/edge-agent/config.json` if no config exists. It does not enable boot autostart unless run with `ENABLE_SERVICE=1`; the current router/NAT lab board has `edge-agent` enabled manually after MQTT offline reconnect was added, so LuCI status data refreshes after reboot even if the VM broker is not ready yet.
It also copies `config/iot-engine.example.json` to `/etc/edge-agent/iot-engine.json` and installs `/etc/init.d/iot-engine`. The current router/NAT lab board has `iot-engine` enabled manually too; it keeps running while the VM broker is offline and reconnects when the broker returns.
It also installs a LuCI read-only status page at `Status -> 智能网关 Edge` when LuCI directories are present.
The current LuCI page shows gateway status, interface counters, online clients, blacklist state, IoT sensor summaries, alert records, Chinese operation logs, and a network audit button. Control buttons still route through `/usr/libexec/edge-agent-command` and the Python whitelist dispatcher.

LuCI/API bridge state files:

```text
/tmp/edge-agent/telemetry.json      # latest telemetry snapshot
/tmp/edge-agent/commands.jsonl      # command audit log
/tmp/edge-agent/blacklist.json      # block/unblock state
/tmp/edge-agent/iot.sqlite3         # IoT sensor readings and alerts
```

Use `python3 -m edge_agent --config /etc/edge-agent/config.json state --tail 20` to print a single JSON document that LuCI or rpcd can consume.
The board installer also installs `/usr/libexec/edge-agent-status` and `/usr/libexec/edge-agent-iot-status`, tiny wrappers for LuCI/rpcd integration. LuCI control buttons call `/usr/libexec/edge-agent-command`, which accepts `block_ip`, `unblock_ip`, and `network_audit`, then routes the request through the edge-agent whitelist dispatcher.

After the command path is verified, set `"dry_run": false` to allow `block_ip` and `unblock_ip` to update firewall UCI rules.

## Test Without MQTT

From the VM or board:

```sh
cd <repo-root>/app-layer
python3 -m edge_agent --config config/edge-agent.example.json once --json '{"request_id":"local-status","command":"status","args":{"include_commands":false}}'
python3 -m edge_agent --config config/edge-agent.example.json once --json '{"request_id":"local-block","command":"block_ip","args":{"ip":"192.0.2.123"}}'
python3 -m edge_agent --config config/edge-agent.example.json once --json '{"request_id":"local-unblock","command":"unblock_ip","args":{"ip":"192.0.2.123"}}'
```

Command logs are written to `/tmp/edge-agent/commands.jsonl` by default.

## Test Through MQTT

Terminal 1, on the board:

```sh
cd app-layer
python3 -m edge_agent --config /etc/edge-agent/config.json mqtt
```

Terminal 2, on the VM:

```sh
cd <repo-root>/app-layer
python3 vm_mock/mock_control.py status --broker 192.0.2.20 --wait-response
python3 vm_mock/mock_control.py --text '查看网关状态' --broker 192.0.2.20 --wait-response
python3 vm_mock/mock_control.py --text '列出当前在线设备' --broker 192.0.2.20 --wait-response
python3 vm_mock/mock_control.py block_ip --ip 192.0.2.123 --broker 192.0.2.20 --wait-response
python3 vm_mock/mock_control.py unblock_ip --ip 192.0.2.123 --broker 192.0.2.20 --wait-response
python3 vm_mock/mock_control.py network_audit --broker 192.0.2.20 --wait-response
```

To inspect payloads manually:

```sh
mosquitto_sub -h 192.0.2.20 -t '2k0300/#' -v
```

## IoT Data Engine

Local SQLite test:

```sh
cd <repo-root>/app-layer
python3 -m iot_engine --db-path /tmp/edge-agent/iot.sqlite3 ingest-json '{"sensor_id":"temp-1","value":42.5,"unit":"C"}'
python3 -m iot_engine --db-path /tmp/edge-agent/iot.sqlite3 ingest-json '{"sensor_id":"temp-1","value":98.0,"unit":"C"}'
sqlite3 /tmp/edge-agent/iot.sqlite3 'select sensor_id, raw_value, cleaned_value, avg_value, alert from sensor_readings;'
python3 -m iot_engine --db-path /tmp/edge-agent/iot.sqlite3 summary --limit 20
```

MQTT mode:

```sh
python3 -m iot_engine --mqtt-host 192.0.2.20 mqtt
mosquitto_pub -h 192.0.2.20 -t 2k0300/iot/sensors/temp-1 -m '{"sensor_id":"temp-1","value":42.5,"unit":"C"}'
```

Board service mode:

```sh
/etc/init.d/iot-engine start
/etc/init.d/iot-engine enable
/usr/libexec/edge-agent-iot-status 20
```

Without `mosquitto_pub`, publish a test reading with Python:

```sh
python3 - <<'PY'
import json
import paho.mqtt.client as mqtt
client = mqtt.Client(callback_api_version=mqtt.CallbackAPIVersion.VERSION2)
client.connect("127.0.0.1", 1883, 60)
client.publish("2k0300/iot/sensors/temp-1", json.dumps({"sensor_id": "temp-1", "value": 42.5, "unit": "C"}))
client.disconnect()
PY
```

## OpenWrt Package And Release

The board-side app can now be packaged from:

```text
<repo-root>/openwrt/package/smart-gateway-edge
```

Package contents:

- `/usr/lib/smart-gateway-edge/edge_agent`
- `/usr/lib/smart-gateway-edge/iot_engine`
- `/etc/init.d/edge-agent`
- `/etc/init.d/iot-engine`
- `/usr/libexec/edge-agent-status`
- `/usr/libexec/edge-agent-command`
- `/usr/libexec/edge-agent-iot-status`
- LuCI page, menu, and rpcd ACL for `Status -> 智能网关 Edge`
- `/etc/edge-agent/config.json`
- `/etc/edge-agent/iot-engine.json`

Build check from the OpenWrt tree:

```sh
cd <repo-root>/openwrt
make package/smart-gateway-edge/{clean,prepare} V=s
make package/smart-gateway-edge/compile V=s
```

The current build tree may still warn that `.config` is out of sync. If full `compile` stops in an unrelated kernel package, fix or refresh the build config first; the `smart-gateway-edge` package itself is source-only Python and LuCI files.

Create an application-layer release archive:

```sh
cd <repo-root>
app-layer/scripts/create_release_archive.sh
```

The archive includes `app-layer/` and `openwrt/package/smart-gateway-edge/`, plus a manifest and SHA256 file under `releases/`.

## MVP Implementation Plan

1. Done: router/NAT board baseline, VM MQTT broker, board `edge-agent`, board `iot-engine`, LuCI 智能网关 Edge page, and OpenClaw adapter natural-language commands are running with `dry_run=true`.
2. Done: controlled real firewall block/unblock was verified once against a known LAN client, then restored to `dry_run=true` for safer demo runs.
3. Current demo path: run `scripts/run_demo_showcase.sh` to verify OpenClaw adapter -> MQTT -> board whitelist dispatcher -> telemetry/IoT/LuCI summary in one command.
4. Done: VM-side `openclaw_adapter` now accepts natural text or OpenClaw/IM event JSON, supports rules mode plus an LLM HTTP parser boundary, and validates all output against the fixed command whitelist.
5. Done: `openwrt/package/smart-gateway-edge` and `scripts/create_release_archive.sh` provide the board package skeleton and reproducible app-layer release archive.
6. Next recommended phase: add a contest demo report/export command that captures network baseline, service status, OpenClaw command logs, IoT alert summary, and package/release hashes in one JSON file.
