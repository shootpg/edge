from __future__ import annotations

import json
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
import uuid
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from openclaw_adapter.__main__ import load_config as load_openclaw_config
from openclaw_adapter.mcp_server import (
    format_app_status,
    format_client_table,
    format_cpu_status,
    format_device_monitor,
    format_device_events,
    format_gateway_status,
    format_hardware_events,
    format_hardware_status,
)
from openclaw_adapter.mqtt_client import publish_command
from openclaw_adapter.parser import build_edge_command, parse_text


DEFAULT_CONFIG: dict[str, Any] = {
    "server": {
        "host": "127.0.0.1",
        "port": 8090,
        "webhook_path": "/onebot",
    },
    "onebot": {
        "api_base": "http://127.0.0.1:3000",
        "access_token": "",
        "dry_run_reply": True,
    },
    "qqbot": {
        "webhook_path": "/qqbot",
        "app_id": "",
        "app_secret": "",
        "api_base": "https://api.sgroup.qq.com",
        "token_url": "https://bots.qq.com/app/getAppAccessToken",
        "dry_run_reply": True,
    },
    "auth": {
        "allow_all": True,
        "allowed_users": [],
        "allowed_groups": [],
        "require_prefix": False,
        "prefixes": ["/edge", "网关"],
        "control_requires_confirm": True,
        "confirm_timeout_sec": 120,
    },
    "backend": {
        "mode": "edge_mqtt",
        "openclaw_config": "config/openclaw-adapter.local.json",
        "mqtt_host": "192.0.2.20",
        "mqtt_port": 1883,
        "timeout_sec": 12.0,
    },
    "notifications": {
        "enabled": False,
        "poll_interval_sec": 30.0,
        "state_path": "/tmp/smart-gateway-edge-im-notifier.json",
        "send_existing_on_start": False,
        "replay_recent_sec": 600.0,
        "targets": [],
    },
}

CONTROL_COMMANDS = {"block_ip", "unblock_ip", "disconnect_wifi", "set_hardware_monitor", "set_hardware_output"}

BRAND_REPLACEMENTS = (
    ("N" + "NNU Edge", "智能网关 Edge"),
    ("N" + "NNU OpenClaw", "智能网关 OpenClaw"),
)


def run_server(config_path: str) -> None:
    config = load_config(config_path)
    state = AdapterState(config)
    server_config = config.get("server", {})
    host = str(server_config.get("host", "127.0.0.1"))
    port = int(server_config.get("port", 8090))
    handler_class = make_handler(state)
    httpd = ThreadingHTTPServer((host, port), handler_class)
    print(
        "智能网关 Edge IM adapter listening on "
        f"http://{host}:{port}{state.webhook_path} and http://{host}:{port}{state.qqbot_webhook_path}",
        flush=True,
    )
    state.start_notifier()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("智能网关 Edge IM adapter stopped", flush=True)
    finally:
        state.stop_notifier()
        httpd.server_close()


def load_config(path: str) -> dict[str, Any]:
    config = deepcopy(DEFAULT_CONFIG)
    loaded_path = Path(path)
    if loaded_path.exists():
        loaded = json.loads(loaded_path.read_text(encoding="utf-8"))
        if not isinstance(loaded, dict):
            raise ValueError("IM adapter config must be a JSON object")
        _deep_update(config, loaded)
    return config


def _deep_update(target: dict[str, Any], source: dict[str, Any]) -> None:
    for key, value in source.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            _deep_update(target[key], value)
        else:
            target[key] = value


class AdapterState:
    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config
        self.webhook_path = str(config.get("server", {}).get("webhook_path", "/onebot"))
        self.qqbot_webhook_path = str(config.get("qqbot", {}).get("webhook_path", "/qqbot"))
        self.pending: dict[str, dict[str, Any]] = {}
        self.qqbot_access_token = ""
        self.qqbot_access_token_expires_at = 0.0
        self.notifier_stop = threading.Event()
        self.notifier_thread: threading.Thread | None = None
        self.notifier_seen_ids = self.load_notifier_seen_ids()

    def handle_onebot_event(self, event: dict[str, Any]) -> str | None:
        if event.get("post_type") not in {None, "message"}:
            return None
        text = extract_onebot_text(event)
        if not text:
            return None

        context = event_context(event)
        context["platform"] = "qq-onebot"
        if not self.is_allowed(context):
            return "未授权的 QQ/群会话，已忽略。"
        return self.handle_text_command(text, context)

    def handle_qqbot_payload(self, payload: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
        op = payload.get("op")
        if op == 13:
            return self.qqbot_validation_response(payload), None
        if op != 0:
            return {"op": 12}, None

        text = extract_qqbot_text(payload)
        if not text:
            return {"op": 12}, None
        context = qqbot_context(payload)
        if not self.is_allowed(context):
            reply = "未授权的 QQBot 会话，已忽略。"
            return {"op": 12, "reply": reply}, reply
        reply = self.handle_text_command(text, context)
        return {"op": 12, "reply": reply}, reply

    def handle_text_command(self, text: str, context: dict[str, Any]) -> str | None:
        command_text = self.strip_prefix(text)
        if command_text is None:
            return None

        confirm_reply = self.try_confirm(command_text, context)
        if confirm_reply is not None:
            return confirm_reply

        openclaw_config = self.load_openclaw_config()
        try:
            parsed = parse_text(command_text, openclaw_config.get("parser", {}))
            payload = build_edge_command(
                text=command_text,
                result=parsed,
                event={
                    "platform": context.get("platform") or "im-adapter",
                    "conversation_id": context["conversation_id"],
                    "sender": context["user_id"],
                    "message_id": context.get("message_id"),
                },
            )
            payload["source"] = "im-adapter-onebot"
        except Exception as exc:
            return f"没有识别到可执行的网关指令：{exc}"

        if self.needs_confirm(payload):
            confirm_id = str(uuid.uuid4())[:8]
            target_text = payload.get("args", {}).get("ip", "-")
            if payload.get("command") == "set_hardware_monitor":
                target_text = "外拓硬件监测"
            elif payload.get("command") == "set_hardware_output":
                output_target = payload.get("args", {}).get("target")
                target_text = "外拓报警灯继电器" if output_target == "alarm" else "外拓风扇继电器"
            self.pending[context["conversation_id"]] = {
                "confirm_id": confirm_id,
                "payload": payload,
                "expires_at": time.time() + self.confirm_timeout(),
            }
            return (
                "控制命令需要二次确认。\n"
                f"- 指令：{payload.get('command')}\n"
                f"- 目标：{target_text}\n"
                f"- 确认码：{confirm_id}\n"
                f"请在 {self.confirm_timeout()} 秒内回复：确认 {confirm_id}"
            )

        return self.execute_payload(payload)

    def qqbot_validation_response(self, payload: dict[str, Any]) -> dict[str, Any]:
        data = payload.get("d") if isinstance(payload.get("d"), dict) else {}
        plain_token = str(data.get("plain_token") or "")
        event_ts = str(data.get("event_ts") or "")
        if not plain_token or not event_ts:
            raise ValueError("QQBot validation payload requires d.plain_token and d.event_ts")
        secret = str(self.config.get("qqbot", {}).get("app_secret") or "")
        if not secret:
            raise ValueError("qqbot.app_secret is required for callback validation")
        return {
            "plain_token": plain_token,
            "signature": qqbot_validation_signature(secret, event_ts, plain_token),
        }

    def try_confirm(self, text: str, context: dict[str, Any]) -> str | None:
        match = re.fullmatch(r"(?:确认|confirm)(?:\s+(\S+))?", text.strip(), re.IGNORECASE)
        if not match:
            return None
        key = context["conversation_id"]
        pending = self.pending.get(key)
        if not pending:
            return "当前会话没有待确认的控制命令。"
        if time.time() > float(pending.get("expires_at", 0)):
            self.pending.pop(key, None)
            return "待确认命令已经超时，请重新发送控制指令。"
        expected = str(pending.get("confirm_id", ""))
        provided = match.group(1)
        if provided and provided.lower() != expected.lower():
            return f"确认码不匹配。当前待确认码：{expected}"
        self.pending.pop(key, None)
        return self.execute_payload(pending["payload"])

    def execute_payload(self, payload: dict[str, Any]) -> str:
        backend = self.backend_config()
        if str(backend.get("mode", "edge_mqtt")) != "edge_mqtt":
            raise ValueError("only backend.mode=edge_mqtt is implemented now")

        timeout = float(backend.get("timeout_sec", 12.0))
        mqtt_config = self.mqtt_config()
        command = str(payload.get("command"))
        response = publish_command(payload, mqtt_config, wait_response=True, timeout=timeout)

        if command == "status":
            clients_response = self.query_edge("list_clients", {}, timeout)
            app_response = self.query_edge("app_status", {"limit": 8}, timeout)
            return format_gateway_status(response or {}, clients_response or {}, app_response or {})
        if command == "app_status":
            return format_app_status(response or {})
        if command == "cpu_status":
            return format_cpu_status(response or {})
        if command == "list_clients":
            return format_client_table(response or {})
        if command == "list_device_events":
            return "最近设备上下线提醒：\n\n" + format_device_events(response or {})
        if command == "device_monitor_status":
            data = response.get("data") if isinstance(response, dict) else {}
            return "设备监测状态：\n\n" + format_device_monitor({"data": {"device_monitor": data if isinstance(data, dict) else {}}})
        if command == "hardware_status":
            return format_hardware_status(response or {})
        if command == "list_hardware_events":
            return "最近外拓硬件事件：\n\n" + format_hardware_events(response or {})
        if command == "set_hardware_output":
            return self.format_control_result("已下发外拓硬件输出命令", payload, response)
        if command == "set_hardware_monitor":
            return self.format_hardware_monitor_result(payload, response)
        if command == "block_ip":
            return self.format_control_result("已下发禁止上网命令", payload, response)
        if command == "unblock_ip":
            return self.format_control_result("已下发解除禁止命令", payload, response)
        if command == "disconnect_wifi":
            return self.format_control_result("已下发断开 WiFi 命令", payload, response)
        if command == "network_audit":
            return self.format_json_result("网络审计结果", response)
        return self.format_json_result("命令执行结果", response)

    def query_edge(self, command: str, args: dict[str, Any], timeout: float) -> dict[str, Any] | None:
        payload = {
            "request_id": str(uuid.uuid4()),
            "source": "im-adapter-onebot",
            "command": command,
            "args": args,
            "created_at": time.time(),
        }
        return publish_command(payload, self.mqtt_config(), wait_response=True, timeout=timeout)

    def format_control_result(self, title: str, request: dict[str, Any], response: dict[str, Any] | None) -> str:
        data = response.get("data") if isinstance(response, dict) else {}
        data = data if isinstance(data, dict) else {}
        ok = bool(response and response.get("ok"))
        lines = [
            title,
            f"- 结果：{'成功' if ok else '失败'}",
            f"- 指令：{request.get('command')}",
        ]
        if request.get("command") == "set_hardware_output":
            output_target = request.get("args", {}).get("target")
            lines.append("- 目标：{}".format("报警灯" if output_target == "alarm" else "风扇"))
            lines.append("- 动作：{}".format("打开" if request.get("args", {}).get("on") else "关闭"))
        else:
            lines.append(f"- 目标 IP：{request.get('args', {}).get('ip', '-')}")
        if data.get("mac"):
            lines.append(f"- MAC：{data.get('mac')}")
        if response and response.get("error"):
            lines.append(f"- 错误：{response.get('error')}")
        if request.get("command") == "block_ip":
            lines.append("说明：禁止上网不会断开 WiFi 连接；需要踢下线请发送“断开 WiFi <IP>”。")
        return "\n".join(lines)

    def format_hardware_monitor_result(self, request: dict[str, Any], response: dict[str, Any] | None) -> str:
        data = response.get("data") if isinstance(response, dict) else {}
        data = data if isinstance(data, dict) else {}
        config = data.get("config") if isinstance(data.get("config"), dict) else {}
        ok = bool(response and response.get("ok"))
        lines = [
            "外拓硬件设置",
            f"- 结果：{'成功' if ok else '失败'}",
        ]
        if config:
            lines.extend(
                [
                    "- 监测：{}".format("启用" if config.get("enabled") else "关闭"),
                    f"- 模式：{config.get('mode') or '-'}",
                    f"- 温度读取：{config.get('temp_reader') or 'auto'}",
                    "- 风扇阈值：{}".format(format_temp_milli(config.get("fan_on_temp_milli_c"))),
                    "- 报警灯阈值：{}".format(format_temp_milli(config.get("alarm_on_temp_milli_c"))),
                    "- 真实控制许可：{}".format("允许" if config.get("control_enabled") else "关闭"),
                ]
            )
        else:
            lines.append(f"- 请求：{json.dumps(request.get('args', {}), ensure_ascii=False)}")
        if response and response.get("error"):
            lines.append(f"- 错误：{response.get('error')}")
        lines.append("说明：真实 GPIO 输出仍要求 control_enabled=true 且 runtime.dry_run=false。")
        return "\n".join(lines)

    def format_json_result(self, title: str, response: dict[str, Any] | None) -> str:
        return title + "\n" + json.dumps(response or {}, ensure_ascii=False, indent=2, sort_keys=True)

    def send_reply(self, event: dict[str, Any], text: str) -> None:
        text = sanitize_brand_text(text)
        onebot = self.config.get("onebot", {})
        if bool(onebot.get("dry_run_reply", True)):
            print("[onebot dry-run reply]", text, flush=True)
            return

        api_base = str(onebot.get("api_base", "http://127.0.0.1:3000")).rstrip("/")
        message_type = str(event.get("message_type") or ("group" if event.get("group_id") else "private"))
        if message_type == "group":
            endpoint = api_base + "/send_group_msg"
            body = {"group_id": event.get("group_id"), "message": text}
        else:
            endpoint = api_base + "/send_private_msg"
            body = {"user_id": event.get("user_id"), "message": text}

        headers = {"Content-Type": "application/json"}
        token = str(onebot.get("access_token", ""))
        if token:
            headers["Authorization"] = f"Bearer {token}"
        request = urllib.request.Request(
            endpoint,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=8) as response:
                response.read()
        except urllib.error.URLError as exc:
            print(f"OneBot reply failed: {exc}", flush=True)

    def send_qqbot_reply(self, payload: dict[str, Any], text: str) -> None:
        text = sanitize_brand_text(text)
        qqbot = self.config.get("qqbot", {})
        if bool(qqbot.get("dry_run_reply", True)):
            print("[qqbot dry-run reply]", text, flush=True)
            return

        context = qqbot_context(payload)
        endpoint = self.qqbot_reply_endpoint(context)
        if not endpoint:
            print("QQBot reply skipped: unsupported event context", flush=True)
            return
        body: dict[str, Any] = {
            "content": trim_qq_message(text),
            "msg_type": 0,
        }
        if context.get("message_id"):
            body["msg_id"] = context["message_id"]
            body["msg_seq"] = 1
        event_id = payload.get("id")
        if event_id and context.get("event_type") in {"C2C_MSG_RECEIVE", "GROUP_MSG_RECEIVE", "FRIEND_ADD", "GROUP_ADD_ROBOT"}:
            body["event_id"] = event_id

        headers = {
            "Content-Type": "application/json",
            "Authorization": f"QQBot {self.qqbot_token()}",
        }
        request = urllib.request.Request(
            endpoint,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=8) as response:
                response.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")
            print(f"QQBot reply failed: HTTP {exc.code} {detail}", flush=True)
        except urllib.error.URLError as exc:
            print(f"QQBot reply failed: {exc}", flush=True)

    def qqbot_reply_endpoint(self, context: dict[str, Any]) -> str:
        api_base = str(self.config.get("qqbot", {}).get("api_base", "https://api.sgroup.qq.com")).rstrip("/")
        if context.get("group_openid"):
            return f"{api_base}/v2/groups/{context['group_openid']}/messages"
        if context.get("openid"):
            return f"{api_base}/v2/users/{context['openid']}/messages"
        if context.get("channel_id"):
            return f"{api_base}/channels/{context['channel_id']}/messages"
        if context.get("guild_id") and context.get("message_type") == "direct":
            return f"{api_base}/dms/{context['guild_id']}/messages"
        return ""

    def qqbot_token(self) -> str:
        now = time.time()
        if self.qqbot_access_token and now < self.qqbot_access_token_expires_at - 60:
            return self.qqbot_access_token
        qqbot = self.config.get("qqbot", {})
        app_id = str(qqbot.get("app_id") or "")
        app_secret = str(qqbot.get("app_secret") or "")
        if not app_id or not app_secret:
            raise ValueError("qqbot.app_id and qqbot.app_secret are required to send QQBot replies")
        request = urllib.request.Request(
            str(qqbot.get("token_url", "https://bots.qq.com/app/getAppAccessToken")),
            data=json.dumps({"appId": app_id, "clientSecret": app_secret}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=8) as response:
            decoded = json.loads(response.read().decode("utf-8"))
        token = str(decoded.get("access_token") or "")
        if not token:
            raise ValueError(f"QQBot token response missing access_token: {decoded}")
        self.qqbot_access_token = token
        self.qqbot_access_token_expires_at = now + float(decoded.get("expires_in") or 7200)
        return token

    def is_allowed(self, context: dict[str, Any]) -> bool:
        auth = self.config.get("auth", {})
        if bool(auth.get("allow_all", True)):
            return True
        user_id = str(context.get("user_id", ""))
        group_id = str(context.get("group_id", ""))
        users = {str(item) for item in auth.get("allowed_users", [])}
        groups = {str(item) for item in auth.get("allowed_groups", [])}
        return bool((user_id and user_id in users) or (group_id and group_id in groups))

    def strip_prefix(self, text: str) -> str | None:
        auth = self.config.get("auth", {})
        prefixes = [str(item) for item in auth.get("prefixes", []) if str(item)]
        stripped = text.strip()
        for prefix in prefixes:
            if stripped == prefix:
                return ""
            if stripped.startswith(prefix):
                return stripped[len(prefix) :].strip()
        if bool(auth.get("require_prefix", False)):
            return None
        return stripped

    def needs_confirm(self, payload: dict[str, Any]) -> bool:
        auth = self.config.get("auth", {})
        return bool(auth.get("control_requires_confirm", True)) and payload.get("command") in CONTROL_COMMANDS

    def confirm_timeout(self) -> int:
        return int(self.config.get("auth", {}).get("confirm_timeout_sec", 120))

    def load_openclaw_config(self) -> dict[str, Any]:
        config_path = str(self.backend_config().get("openclaw_config") or "")
        if config_path and Path(config_path).exists():
            return load_openclaw_config(config_path)
        return load_openclaw_config(None)

    def backend_config(self) -> dict[str, Any]:
        backend = self.config.get("backend", {})
        return backend if isinstance(backend, dict) else {}

    def mqtt_config(self) -> dict[str, Any]:
        openclaw_config = self.load_openclaw_config()
        mqtt_config = dict(openclaw_config.get("mqtt", {}))
        backend = self.backend_config()
        if backend.get("mqtt_host"):
            mqtt_config["host"] = backend.get("mqtt_host")
        if backend.get("mqtt_port"):
            mqtt_config["port"] = backend.get("mqtt_port")
        mqtt_config["client_id"] = "im-adapter-onebot-" + str(uuid.uuid4())
        return mqtt_config

    def start_notifier(self) -> None:
        notifications = self.notification_config()
        if not bool(notifications.get("enabled", False)):
            return
        targets = notifications.get("targets")
        if not isinstance(targets, list) or not targets:
            print("Device offline notifier disabled: notifications.targets is empty", flush=True)
            return
        self.notifier_thread = threading.Thread(target=self.run_notifier, name="smart-gateway-device-notifier", daemon=True)
        self.notifier_thread.start()
        print("Device offline notifier started", flush=True)

    def stop_notifier(self) -> None:
        self.notifier_stop.set()
        if self.notifier_thread and self.notifier_thread.is_alive():
            self.notifier_thread.join(timeout=2.0)

    def run_notifier(self) -> None:
        first_poll = True
        while not self.notifier_stop.is_set():
            try:
                self.poll_device_events(first_poll=first_poll)
                self.poll_hardware_events(first_poll=first_poll)
                first_poll = False
            except Exception as exc:
                print(f"Device offline notifier poll failed: {exc}", flush=True)
            interval = max(10.0, float(self.notification_config().get("poll_interval_sec", 30.0)))
            self.notifier_stop.wait(interval)

    def poll_device_events(self, first_poll: bool = False) -> None:
        notifications = self.notification_config()
        timeout = float(self.backend_config().get("timeout_sec", 12.0))
        response = self.query_edge("list_device_events", {"limit": 20}, timeout)
        data = response.get("data") if isinstance(response, dict) else {}
        events = data.get("events") if isinstance(data, dict) else []
        if not isinstance(events, list):
            return
        send_existing = bool(notifications.get("send_existing_on_start", False))
        for event in events:
            if not isinstance(event, dict):
                continue
            event_id = str(event.get("event_id") or "")
            if not event_id:
                continue
            if event_id in self.notifier_seen_ids:
                continue
            if first_poll and not send_existing and not self.should_replay_startup_event(event):
                self.notifier_seen_ids.add(event_id)
                print(f"Notifier skipped old device event: {event_id}", flush=True)
                continue
            if self.send_device_event(event):
                self.notifier_seen_ids.add(event_id)
        self.save_notifier_seen_ids()

    def poll_hardware_events(self, first_poll: bool = False) -> None:
        notifications = self.notification_config()
        timeout = float(self.backend_config().get("timeout_sec", 12.0))
        response = self.query_edge("list_hardware_events", {"limit": 20}, timeout)
        data = response.get("data") if isinstance(response, dict) else {}
        events = data.get("events") if isinstance(data, dict) else []
        if not isinstance(events, list):
            return
        send_existing = bool(notifications.get("send_existing_on_start", False))
        coalesce_wait_sec = max(0.0, float(notifications.get("hardware_coalesce_wait_sec", 5.0)))
        now = time.time()
        pending_events: list[dict[str, Any]] = []
        for event in events:
            if not isinstance(event, dict):
                continue
            event_id = str(event.get("event_id") or "")
            if not event_id:
                continue
            if event_id in self.notifier_seen_ids:
                continue
            if first_poll and not send_existing and not self.should_replay_startup_event(event):
                self.notifier_seen_ids.add(event_id)
                print(f"Notifier skipped old hardware event: {event_id}", flush=True)
                continue
            timestamp = event.get("timestamp")
            if (
                self.is_auto_threshold_or_action_event(event)
                and isinstance(timestamp, (int, float))
                and now - float(timestamp) < coalesce_wait_sec
            ):
                continue
            pending_events.append(event)
        for group in self.coalesce_hardware_events(pending_events):
            sent = False
            if len(group) == 1:
                sent = self.send_hardware_event(group[0])
            else:
                sent = self.send_hardware_event_group(group)
            if sent:
                for event in group:
                    event_id = str(event.get("event_id") or "")
                    if event_id:
                        self.notifier_seen_ids.add(event_id)
        self.save_notifier_seen_ids()

    def coalesce_hardware_events(self, events: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
        groups: list[list[dict[str, Any]]] = []
        used: set[int] = set()
        for index, event in enumerate(events):
            if index in used:
                continue
            if not self.is_auto_threshold_or_action_event(event):
                groups.append([event])
                used.add(index)
                continue
            group = [event]
            used.add(index)
            base_ts = event.get("timestamp")
            for other_index in range(index + 1, len(events)):
                if other_index in used:
                    continue
                other = events[other_index]
                if not self.is_auto_threshold_or_action_event(other):
                    continue
                other_ts = other.get("timestamp")
                if not isinstance(base_ts, (int, float)) or not isinstance(other_ts, (int, float)):
                    continue
                if abs(float(other_ts) - float(base_ts)) <= 2.0:
                    group.append(other)
                    used.add(other_index)
            groups.append(group)
        return groups

    @staticmethod
    def is_auto_threshold_or_action_event(event: dict[str, Any]) -> bool:
        event_type = str(event.get("type") or "")
        if event_type not in {
            "relay_auto_action",
            "temperature_high",
            "temperature_recovered",
            "fan_temperature_high",
            "fan_temperature_recovered",
            "alarm_temperature_high",
            "alarm_temperature_recovered",
        }:
            return False
        return str(event.get("mode") or "auto").lower() == "auto"

    def should_replay_startup_event(self, event: dict[str, Any]) -> bool:
        notifications = self.notification_config()
        replay_sec = max(0.0, float(notifications.get("replay_recent_sec", 600.0)))
        if replay_sec <= 0:
            return False
        timestamp = event.get("timestamp")
        if not isinstance(timestamp, (int, float)):
            return False
        return time.time() - float(timestamp) <= replay_sec

    def send_device_event(self, event: dict[str, Any]) -> bool:
        text = self.format_device_event_message(event)
        targets = self.notification_config().get("targets") or []
        sent = 0
        for target in targets:
            if not isinstance(target, dict):
                continue
            try:
                self.send_notification_target(target, text)
                sent += 1
                print(
                    "Device notifier sent event_id={} target_type={}".format(
                        event.get("event_id") or "-",
                        target.get("type") or "openclaw",
                    ),
                    flush=True,
                )
            except Exception as exc:
                print(f"Device offline notifier send failed: {exc}", flush=True)
        return sent > 0

    def send_hardware_event(self, event: dict[str, Any]) -> bool:
        text = self.format_hardware_event_message(event)
        targets = self.notification_config().get("targets") or []
        sent = 0
        for target in targets:
            if not isinstance(target, dict):
                continue
            try:
                self.send_notification_target(target, text)
                sent += 1
                print(
                    "Hardware notifier sent event_id={} target_type={}".format(
                        event.get("event_id") or "-",
                        target.get("type") or "openclaw",
                    ),
                    flush=True,
                )
            except Exception as exc:
                print(f"Hardware notifier send failed: {exc}", flush=True)
        return sent > 0

    def send_hardware_event_group(self, events: list[dict[str, Any]]) -> bool:
        text = self.format_hardware_event_group_message(events)
        targets = self.notification_config().get("targets") or []
        event_ids = ",".join(str(event.get("event_id") or "-") for event in events)
        sent = 0
        for target in targets:
            if not isinstance(target, dict):
                continue
            try:
                self.send_notification_target(target, text)
                sent += 1
                print(
                    "Hardware notifier sent coalesced event_ids={} target_type={}".format(
                        event_ids,
                        target.get("type") or "openclaw",
                    ),
                    flush=True,
                )
            except Exception as exc:
                print(f"Hardware notifier send failed: {exc}", flush=True)
        return sent > 0

    def send_notification_target(self, target: dict[str, Any], text: str) -> None:
        text = sanitize_brand_text(text)
        target_type = str(target.get("type") or "openclaw").lower()
        if target_type == "openclaw":
            self.send_openclaw_message(target, text)
        elif target_type == "qqbot":
            self.send_qqbot_proactive(target, text)
        elif target_type == "onebot":
            self.send_onebot_proactive(target, text)
        else:
            raise ValueError(f"unsupported notification target type: {target_type}")

    def send_openclaw_message(self, target: dict[str, Any], text: str) -> None:
        channel = str(target.get("channel") or "qqbot")
        dest = str(target.get("target") or "")
        if not dest:
            raise ValueError("openclaw notification target requires target")
        argv = [
            str(target.get("bin") or "openclaw"),
            "message",
            "send",
            "--channel",
            channel,
            "--target",
            dest,
            "--message",
            trim_qq_message(text),
            "--json",
        ]
        account = str(target.get("account") or "")
        if account:
            argv.extend(["--account", account])
        if bool(target.get("dry_run", False)):
            argv.append("--dry-run")
        completed = subprocess.run(
            argv,
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=15,
        )
        if completed.returncode != 0:
            raise RuntimeError(completed.stderr.strip() or completed.stdout.strip() or "openclaw message send failed")

    def send_qqbot_proactive(self, target: dict[str, Any], text: str) -> None:
        qqbot = self.config.get("qqbot", {})
        if bool(qqbot.get("dry_run_reply", True)) or bool(target.get("dry_run", False)):
            print("[qqbot dry-run proactive]", text, flush=True)
            return
        api_base = str(qqbot.get("api_base", "https://api.sgroup.qq.com")).rstrip("/")
        if target.get("group_openid"):
            endpoint = f"{api_base}/v2/groups/{target['group_openid']}/messages"
        elif target.get("openid"):
            endpoint = f"{api_base}/v2/users/{target['openid']}/messages"
        elif target.get("channel_id"):
            endpoint = f"{api_base}/channels/{target['channel_id']}/messages"
        else:
            raise ValueError("qqbot notification target requires group_openid, openid, or channel_id")
        self.post_json(
            endpoint,
            {"content": trim_qq_message(text), "msg_type": 0},
            {"Authorization": f"QQBot {self.qqbot_token()}"},
        )

    def send_onebot_proactive(self, target: dict[str, Any], text: str) -> None:
        onebot = self.config.get("onebot", {})
        if bool(onebot.get("dry_run_reply", True)) or bool(target.get("dry_run", False)):
            print("[onebot dry-run proactive]", text, flush=True)
            return
        api_base = str(onebot.get("api_base", "http://127.0.0.1:3000")).rstrip("/")
        if target.get("group_id"):
            endpoint = api_base + "/send_group_msg"
            body = {"group_id": target.get("group_id"), "message": text}
        elif target.get("user_id"):
            endpoint = api_base + "/send_private_msg"
            body = {"user_id": target.get("user_id"), "message": text}
        else:
            raise ValueError("onebot notification target requires group_id or user_id")
        headers = {}
        token = str(onebot.get("access_token", ""))
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self.post_json(endpoint, body, headers)

    def post_json(self, endpoint: str, body: dict[str, Any], headers: dict[str, str] | None = None) -> None:
        merged_headers = {"Content-Type": "application/json"}
        merged_headers.update(headers or {})
        body = sanitize_message_body(body)
        request = urllib.request.Request(
            endpoint,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers=merged_headers,
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=8) as response:
            response.read()

    def format_device_event_message(self, event: dict[str, Any]) -> str:
        device = event.get("device") if isinstance(event.get("device"), dict) else {}
        timestamp = event.get("timestamp")
        last_seen = event.get("last_seen")
        online_since = event.get("online_since")
        event_type = str(event.get("type") or "")
        when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(timestamp)) if isinstance(timestamp, (int, float)) else "-"
        last = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(last_seen)) if isinstance(last_seen, (int, float)) else "-"
        online_at = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(online_since)) if isinstance(online_since, (int, float)) else "-"
        if event_type == "device_online":
            is_new = bool(event.get("new_device"))
            return "\n".join(
                [
                    "智能网关 Edge 设备新接入提醒" if is_new else "智能网关 Edge 设备重新上线提醒",
                    f"- 时间：{when}",
                    f"- 主机名：{device.get('hostname') or '-'}",
                    f"- IP：{device.get('ip') or '-'}",
                    f"- MAC：{device.get('mac') or '-'}",
                    f"- 本次上线时间：{online_at}",
                    f"- 离线时长：{format_seconds(event.get('offline_duration_sec'))}" if not is_new else "- 类型：首次发现/新接入设备",
                    "说明：此提醒只记录设备上线状态，不执行任何控制命令。",
                ]
            )
        return "\n".join(
            [
                "智能网关 Edge 设备异常离线提醒",
                f"- 时间：{when}",
                f"- 主机名：{device.get('hostname') or '-'}",
                f"- IP：{device.get('ip') or '-'}",
                f"- MAC：{device.get('mac') or '-'}",
                f"- 本次上线时间：{online_at}",
                f"- 本次在线时长：{format_seconds(event.get('online_duration_sec'))}",
                f"- 最后在线：{last}",
                f"- 宽限时间：{event.get('grace_sec', '-')} 秒",
                "说明：此提醒只记录异常离线，不执行拉黑、踢下线或其他控制命令。",
            ]
        )

    def format_hardware_event_message(self, event: dict[str, Any]) -> str:
        timestamp = event.get("timestamp")
        when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(timestamp)) if isinstance(timestamp, (int, float)) else "-"
        temp = event.get("temp_milli_c")
        temp_text = "%.2f °C" % (float(temp) / 1000.0) if isinstance(temp, (int, float)) else "-"
        event_type = str(event.get("type") or "")
        title = {
            "temperature_high": "智能网关 Edge 温度过高提醒",
            "temperature_recovered": "智能网关 Edge 温度恢复提醒",
            "fan_temperature_high": "智能网关 Edge 风扇温度触发",
            "fan_temperature_recovered": "智能网关 Edge 风扇温度恢复",
            "alarm_temperature_high": "智能网关 Edge 报警灯温度触发",
            "alarm_temperature_recovered": "智能网关 Edge 报警灯温度恢复",
            "sensor_read_failed": "智能网关 Edge 温度传感器读取失败",
            "sensor_recovered": "智能网关 Edge 温度传感器恢复",
            "relay_auto_action": "智能网关 Edge 外拓继电器自动动作",
            "relay_manual_action": "智能网关 Edge 外拓继电器手动动作",
        }.get(event_type, "智能网关 Edge 外拓硬件提醒")
        lines = [
            title,
            f"- 时间：{when}",
            f"- 类型：{event_type or '-'}",
            f"- 温度：{temp_text}",
            f"- 风扇：{'开启' if event.get('relay_on') or event.get('fan_on') else '关闭'}",
            f"- 报警灯：{'开启' if event.get('alarm_on') else '关闭'}",
            f"- 模式：{event.get('mode') or '-'}",
            f"- 说明：{event.get('message') or '-'}",
        ]
        if event.get("threshold_milli_c") is not None:
            lines.append(f"- 触发阈值：{format_temp_milli(event.get('threshold_milli_c'))}")
        if event_type == "sensor_read_failed":
            code = event.get("helper_code")
            code_text = {
                -1000000: "复位阶段未检测到 DS18B20 presence",
                -1000001: "读暂存器前复位未检测到 DS18B20 presence",
                -1000002: "scratchpad CRC 校验失败",
            }.get(code, "helper 读温失败或返回非零")
            lines.extend(
                [
                    f"- 失败原因：{code_text}",
                    f"- helper_code：{code if code is not None else '-'}",
                    f"- attempts：{event.get('helper_attempts') or '-'}",
                    f"- scratchpad：{event.get('scratchpad') or '-'}",
                ]
            )
        lines.append("说明：此提醒只记录外拓硬件状态，不执行拉黑、断网或其他网络控制。")
        return "\n".join(lines)

    def format_hardware_event_group_message(self, events: list[dict[str, Any]]) -> str:
        ordered = sorted(
            [event for event in events if isinstance(event, dict)],
            key=lambda item: float(item.get("timestamp") or 0),
        )
        action_event = next((event for event in ordered if event.get("type") == "relay_auto_action"), None)
        threshold_events = [event for event in ordered if event.get("type") != "relay_auto_action"]
        primary = action_event or (threshold_events[-1] if threshold_events else (ordered[-1] if ordered else {}))
        timestamp = primary.get("timestamp")
        when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(timestamp)) if isinstance(timestamp, (int, float)) else "-"
        temp = primary.get("temp_milli_c")
        if not isinstance(temp, (int, float)):
            temp = next((event.get("temp_milli_c") for event in reversed(ordered) if isinstance(event.get("temp_milli_c"), (int, float))), None)
        temp_text = "%.2f °C" % (float(temp) / 1000.0) if isinstance(temp, (int, float)) else "-"

        fan_on = bool(primary.get("relay_on") or primary.get("fan_on"))
        alarm_on = bool(primary.get("alarm_on"))
        event_kind = self.hardware_group_kind(threshold_events)
        changed_targets = self.hardware_changed_targets(threshold_events, fan_on=fan_on, alarm_on=alarm_on)
        action_text = self.hardware_group_action_text(event_kind, changed_targets)
        detail_text = self.hardware_group_detail_text(event_kind, threshold_events)
        title = {
            "high": "智能网关 Edge 温度过高提醒",
            "recovered": "智能网关 Edge 温度恢复提醒",
        }.get(event_kind, "智能网关 Edge 外拓硬件自动控制提醒")
        type_text = {
            "high": "temperature_high",
            "recovered": "temperature_recovered",
        }.get(event_kind, str(primary.get("type") or "relay_auto_action"))

        lines = [
            title,
            f"时间：{when}",
            f"类型：{type_text}",
            f"温度：{temp_text}",
            f"模式：{primary.get('mode') or 'auto'}",
            "风扇：{}".format("开启" if fan_on else "关闭"),
            "预警灯：{}".format("开启" if alarm_on else "关闭"),
        ]
        if action_text:
            lines.append(f"说明：{action_text}")
        if detail_text:
            lines.append(f"说明：{detail_text}")
        lines.append("说明：此提醒只记录外拓硬件状态，不执行拉黑、断网或其他网络控制。")
        return "\n".join(lines)

    @staticmethod
    def hardware_group_kind(events: list[dict[str, Any]]) -> str:
        event_types = {str(event.get("type") or "") for event in events}
        if event_types & {"fan_temperature_high", "alarm_temperature_high", "temperature_high"}:
            return "high"
        if event_types & {"fan_temperature_recovered", "alarm_temperature_recovered", "temperature_recovered"}:
            return "recovered"
        return "action"

    @staticmethod
    def hardware_changed_targets(events: list[dict[str, Any]], fan_on: bool, alarm_on: bool) -> list[str]:
        event_types = {str(event.get("type") or "") for event in events}
        targets: list[str] = []
        if event_types & {"fan_temperature_high", "fan_temperature_recovered", "temperature_high", "temperature_recovered"}:
            targets.append("风扇")
        if event_types & {"alarm_temperature_high", "alarm_temperature_recovered", "temperature_high", "temperature_recovered"}:
            targets.append("预警灯")
        if not targets:
            if fan_on:
                targets.append("风扇")
            if alarm_on:
                targets.append("预警灯")
        return targets

    @staticmethod
    def hardware_group_action_text(kind: str, targets: list[str]) -> str:
        if not targets:
            return ""
        joined = "和".join(targets)
        if kind == "high":
            return f"已为您自动打开{joined}"
        if kind == "recovered":
            return f"已为您自动关闭{joined}"
        return f"已为您自动同步{joined}状态"

    @staticmethod
    def hardware_group_detail_text(kind: str, events: list[dict[str, Any]]) -> str:
        event_types = {str(event.get("type") or "") for event in events}
        has_fan = bool(event_types & {"fan_temperature_high", "fan_temperature_recovered", "temperature_high", "temperature_recovered"})
        has_alarm = bool(event_types & {"alarm_temperature_high", "alarm_temperature_recovered", "temperature_high", "temperature_recovered"})
        if kind == "high":
            if has_fan and has_alarm:
                return "DS18B20 temperature is above fan/alarm threshold"
            if has_fan:
                return "DS18B20 temperature is above fan threshold"
            if has_alarm:
                return "DS18B20 temperature is above alarm threshold"
        if kind == "recovered":
            if has_fan and has_alarm:
                return "DS18B20 temperature recovered below fan/alarm threshold"
            if has_fan:
                return "DS18B20 temperature recovered below fan threshold"
            if has_alarm:
                return "DS18B20 temperature recovered below alarm threshold"
        return ""

    @staticmethod
    def hardware_trigger_texts(events: list[dict[str, Any]]) -> list[str]:
        texts: list[str] = []
        for event in events:
            label = AdapterState.hardware_group_detail_text(AdapterState.hardware_group_kind([event]), [event])
            threshold = event.get("threshold_milli_c")
            if isinstance(threshold, (int, float)):
                label = "{} {}".format(label, format_temp_milli(threshold))
            if label:
                texts.append(label)
        return texts

    @staticmethod
    def hardware_output_action_text(
        target: str,
        threshold_events: list[dict[str, Any]],
        action_event: dict[str, Any] | None,
    ) -> str:
        high_type = "fan_temperature_high" if target == "fan" else "alarm_temperature_high"
        recovered_type = "fan_temperature_recovered" if target == "fan" else "alarm_temperature_recovered"
        if any(event.get("type") == high_type for event in threshold_events):
            return "自动打开"
        if any(event.get("type") == recovered_type for event in threshold_events):
            return "自动关闭"
        if action_event:
            return "自动同步"
        return "状态更新"

    def notification_config(self) -> dict[str, Any]:
        notifications = self.config.get("notifications", {})
        return notifications if isinstance(notifications, dict) else {}

    def load_notifier_seen_ids(self) -> set[str]:
        path = Path(str(self.notification_config().get("state_path") or "/tmp/smart-gateway-edge-im-notifier.json"))
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return set()
        ids = data.get("sent_event_ids") if isinstance(data, dict) else []
        return {str(item) for item in ids} if isinstance(ids, list) else set()

    def save_notifier_seen_ids(self) -> None:
        path = Path(str(self.notification_config().get("state_path") or "/tmp/smart-gateway-edge-im-notifier.json"))
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "updated_at": time.time(),
            "sent_event_ids": sorted(self.notifier_seen_ids)[-500:],
        }
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
        tmp.replace(path)


def make_handler(state: AdapterState) -> type[BaseHTTPRequestHandler]:
    class OneBotHandler(BaseHTTPRequestHandler):
        server_version = "SmartGatewayEdgeImAdapter/0.1"

        def do_GET(self) -> None:
            if self.path in {"/", "/health"}:
                self.write_json(
                    {
                        "ok": True,
                        "onebot_webhook_path": state.webhook_path,
                        "qqbot_webhook_path": state.qqbot_webhook_path,
                    }
                )
                return
            self.write_json({"ok": False, "error": "not found"}, status=404)

        def do_POST(self) -> None:
            path = self.path.split("?", 1)[0]
            try:
                event = self.read_json()
                if path == state.webhook_path:
                    reply = state.handle_onebot_event(event)
                    if reply:
                        state.send_reply(event, reply)
                    self.write_json({"ok": True, "reply": reply})
                    return
                if path == state.qqbot_webhook_path:
                    response, reply = state.handle_qqbot_payload(event)
                    if reply:
                        state.send_qqbot_reply(event, reply)
                    self.write_json(response)
                    return
                self.write_json({"ok": False, "error": "not found"}, status=404)
            except Exception as exc:
                self.write_json({"ok": False, "error": str(exc)}, status=500)

        def read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0:
                return {}
            raw = self.rfile.read(length).decode("utf-8")
            decoded = json.loads(raw)
            if not isinstance(decoded, dict):
                raise ValueError("OneBot event body must be a JSON object")
            return decoded

        def write_json(self, payload: dict[str, Any], status: int = 200) -> None:
            encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def log_message(self, fmt: str, *args: Any) -> None:
            print(f"{self.address_string()} - {fmt % args}", flush=True)

    return OneBotHandler


def extract_onebot_text(event: dict[str, Any]) -> str:
    raw = event.get("raw_message")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    message = event.get("message")
    if isinstance(message, str):
        return message.strip()
    if isinstance(message, list):
        parts: list[str] = []
        for segment in message:
            if not isinstance(segment, dict):
                continue
            if segment.get("type") == "text":
                data = segment.get("data")
                if isinstance(data, dict) and isinstance(data.get("text"), str):
                    parts.append(data["text"])
        return "".join(parts).strip()
    return ""


def event_context(event: dict[str, Any]) -> dict[str, Any]:
    message_type = str(event.get("message_type") or ("group" if event.get("group_id") else "private"))
    user_id = str(event.get("user_id") or "")
    group_id = str(event.get("group_id") or "")
    conversation_id = f"group:{group_id}" if message_type == "group" and group_id else f"private:{user_id}"
    return {
        "message_type": message_type,
        "user_id": user_id,
        "group_id": group_id,
        "conversation_id": conversation_id,
        "message_id": event.get("message_id"),
    }


def extract_qqbot_text(payload: dict[str, Any]) -> str:
    data = payload.get("d") if isinstance(payload.get("d"), dict) else {}
    content = data.get("content")
    if isinstance(content, str) and content.strip():
        return strip_bot_mentions(content)
    return ""


def qqbot_context(payload: dict[str, Any]) -> dict[str, Any]:
    data = payload.get("d") if isinstance(payload.get("d"), dict) else {}
    event_type = str(payload.get("t") or "")
    author = data.get("author") if isinstance(data.get("author"), dict) else {}
    openid = str(data.get("openid") or author.get("user_openid") or author.get("openid") or "")
    member_openid = str(author.get("member_openid") or "")
    group_openid = str(data.get("group_openid") or "")
    guild_id = str(data.get("guild_id") or "")
    channel_id = str(data.get("channel_id") or "")
    if group_openid:
        conversation_id = f"qqbot-group:{group_openid}"
        message_type = "group"
        user_id = member_openid or openid
    elif channel_id:
        conversation_id = f"qqbot-channel:{channel_id}"
        message_type = "channel"
        user_id = str(author.get("id") or "")
    else:
        conversation_id = f"qqbot-c2c:{openid}"
        message_type = "c2c"
        user_id = openid
    return {
        "platform": "qqbot-official",
        "event_type": event_type,
        "message_type": message_type,
        "conversation_id": conversation_id,
        "user_id": user_id,
        "group_id": group_openid,
        "group_openid": group_openid,
        "openid": openid,
        "member_openid": member_openid,
        "guild_id": guild_id,
        "channel_id": channel_id,
        "message_id": data.get("id"),
    }


def strip_bot_mentions(text: str) -> str:
    return re.sub(r"<@!?[0-9A-Za-z_-]+>", "", text).strip()


def qqbot_validation_signature(secret: str, event_ts: str, plain_token: str) -> str:
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    except ImportError as exc:
        raise RuntimeError("cryptography is required for QQBot callback validation") from exc

    seed = secret
    while len(seed.encode("utf-8")) < 32:
        seed += seed
    seed_bytes = seed.encode("utf-8")[:32]
    private_key = Ed25519PrivateKey.from_private_bytes(seed_bytes)
    return private_key.sign((event_ts + plain_token).encode("utf-8")).hex()


def trim_qq_message(text: str, max_len: int = 1900) -> str:
    text = sanitize_brand_text(text)
    if len(text) <= max_len:
        return text
    return text[: max_len - 20] + "\n...内容已截断"


def sanitize_brand_text(text: str) -> str:
    clean = str(text)
    for old, new in BRAND_REPLACEMENTS:
        clean = clean.replace(old, new)
    return clean


def sanitize_message_body(value: Any) -> Any:
    if isinstance(value, str):
        return sanitize_brand_text(value)
    if isinstance(value, list):
        return [sanitize_message_body(item) for item in value]
    if isinstance(value, dict):
        return {key: sanitize_message_body(item) for key, item in value.items()}
    return value


def format_temp_milli(value: Any) -> str:
    if isinstance(value, (int, float)):
        return f"{float(value) / 1000.0:.2f} °C"
    return "-"


def format_seconds(value: Any) -> str:
    if not isinstance(value, (int, float)):
        return "-"
    total = max(0, int(value))
    hours, rem = divmod(total, 3600)
    minutes, seconds = divmod(rem, 60)
    if hours:
        return f"{hours} 小时 {minutes} 分"
    if minutes:
        return f"{minutes} 分 {seconds} 秒"
    return f"{seconds} 秒"
