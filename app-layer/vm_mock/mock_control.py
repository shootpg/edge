#!/usr/bin/env python3
from __future__ import annotations

import argparse
import ipaddress
import json
import re
import sys
import time
import uuid
from typing import Any


COMMAND_CHOICES = ["status", "block_ip", "unblock_ip", "list_clients", "network_audit"]


def parse_natural_text(text: str) -> tuple[str, dict[str, Any], dict[str, Any]]:
    normalized = re.sub(r"\s+", " ", text.strip())
    lower_text = normalized.lower()
    ip_match = re.search(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", normalized)
    ip_addr = ""
    if ip_match:
        try:
            ip_addr = str(ipaddress.ip_address(ip_match.group(0)))
        except ValueError as exc:
            raise ValueError(f"指令里的 IP 地址不合法: {ip_match.group(0)}") from exc

    if any(word in normalized for word in ["拉黑", "封禁", "阻断", "禁止", "断网", "屏蔽"]) or "block" in lower_text:
        if not ip_addr:
            raise ValueError("拉黑指令需要包含目标 IPv4 地址")
        return "block_ip", {"ip": ip_addr}, {"intent": "block_ip", "matched_ip": ip_addr}

    if any(word in normalized for word in ["解除", "恢复", "放行", "解封", "取消拉黑"]) or "unblock" in lower_text:
        if not ip_addr:
            raise ValueError("解除指令需要包含目标 IPv4 地址")
        return "unblock_ip", {"ip": ip_addr}, {"intent": "unblock_ip", "matched_ip": ip_addr}

    if any(word in normalized for word in ["在线设备", "接入设备", "客户端", "用户列表", "设备列表"]) or "client" in lower_text:
        return "list_clients", {}, {"intent": "list_clients"}

    if any(word in normalized for word in ["审计", "诊断", "巡检", "网络检查", "链路检查"]) or "audit" in lower_text:
        return "network_audit", {}, {"intent": "network_audit"}

    if any(word in normalized for word in ["状态", "网关", "温度", "流量", "遥测"]) or "status" in lower_text:
        return "status", {}, {"intent": "status"}

    raise ValueError("无法识别自然语言指令，请包含状态、在线设备、网络审计、拉黑 IP 或解除 IP 等关键词")


def build_command(args: argparse.Namespace) -> dict[str, Any]:
    parse_meta: dict[str, Any] | None = None
    if args.text:
        command, command_args, parse_meta = parse_natural_text(args.text)
    else:
        command = args.command
        command_args = {}
        if args.ip:
            command_args["ip"] = str(ipaddress.ip_address(args.ip))
        if args.no_command_probe:
            command_args["include_commands"] = False

    payload = {
        "request_id": args.request_id or str(uuid.uuid4()),
        "source": "vm-mock-openclaw",
        "command": command,
        "args": command_args,
        "created_at": time.time(),
    }
    if args.text:
        payload["natural_text"] = args.text
        payload["parser"] = {
            "name": "vm-mock-rule-parser",
            "ok": True,
            "meta": parse_meta or {},
        }
    return payload


def publish_mqtt(args: argparse.Namespace, payload: dict[str, Any]) -> int:
    try:
        import paho.mqtt.client as mqtt
    except ImportError:
        print(
            "paho-mqtt is required for MQTT publish mode. "
            "Install it or rerun with --print-only.",
            file=sys.stderr,
        )
        return 3

    responses: list[dict[str, Any]] = []

    def on_message(client: Any, userdata: Any, message: Any) -> None:
        try:
            decoded = json.loads(message.payload.decode("utf-8"))
        except Exception as exc:
            decoded = {"ok": False, "error": str(exc), "raw": message.payload.decode("utf-8", "replace")}
        if decoded.get("request_id") == payload.get("request_id"):
            responses.append(decoded)
            client.disconnect()

    client_id = args.client_id or "vm-mock-control-" + str(uuid.uuid4())
    client = mqtt.Client(
        callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
        client_id=client_id,
    )
    if args.username:
        client.username_pw_set(args.username, args.password)
    client.on_message = on_message
    client.connect(args.broker, args.port, 60)

    if args.wait_response:
        client.subscribe(args.response_topic)
        client.loop(timeout=0.2)

    client.publish(args.command_topic, json.dumps(payload, ensure_ascii=False), qos=0, retain=False)
    if not args.quiet:
        print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))

    if not args.wait_response:
        client.disconnect()
        return 0

    deadline = time.monotonic() + args.timeout
    while time.monotonic() < deadline and not responses:
        client.loop(timeout=0.2)

    if not responses:
        if not args.quiet:
            print("timed out waiting for response", file=sys.stderr)
        client.disconnect()
        return 2

    if not args.quiet:
        print(json.dumps(responses[0], ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if responses[0].get("ok") else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Mock OpenClaw command publisher")
    parser.add_argument("command", nargs="?", choices=COMMAND_CHOICES)
    parser.add_argument("--text", help="natural-language command text, e.g. '拉黑 192.0.2.123'")
    parser.add_argument("--ip", help="target IP for block_ip/unblock_ip")
    parser.add_argument("--request-id", help="override generated request_id")
    parser.add_argument("--no-command-probe", action="store_true", help="status: skip ifstatus/iwinfo probes")
    parser.add_argument("--broker", default="127.0.0.1", help="MQTT broker host")
    parser.add_argument("--port", type=int, default=1883, help="MQTT broker port")
    parser.add_argument("--client-id", help="MQTT client id; defaults to one unique id per run")
    parser.add_argument("--username")
    parser.add_argument("--password")
    parser.add_argument("--command-topic", default="2k0300/edge/commands")
    parser.add_argument("--response-topic", default="2k0300/edge/responses")
    parser.add_argument("--wait-response", action="store_true", help="wait for one response message")
    parser.add_argument("--timeout", type=float, default=8.0)
    parser.add_argument("--print-only", action="store_true", help="only print the JSON command")
    parser.add_argument("--quiet", action="store_true", help="suppress MQTT request/response output")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command and not args.text:
        parser.error("command or --text is required")
    if args.command and args.text:
        parser.error("use either command or --text, not both")

    if args.command in {"block_ip", "unblock_ip"} and not args.ip:
        parser.error("--ip is required for block_ip/unblock_ip")

    try:
        payload = build_command(args)
    except ValueError as exc:
        parser.error(str(exc))

    if args.print_only:
        print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
        return 0

    return publish_mqtt(args, payload)


if __name__ == "__main__":
    raise SystemExit(main())
