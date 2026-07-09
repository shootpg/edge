from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .mqtt_client import publish_command
from .parser import build_edge_command, extract_text_from_event, parse_text


DEFAULT_CONFIG: dict[str, Any] = {
    "parser": {
        "mode": "rules",
        "fallback_to_rules": True,
        "llm": {
            "endpoint": "",
            "api_key_env": "OPENCLAW_LLM_API_KEY",
            "model": "",
            "timeout_sec": 8.0,
        },
    },
    "mqtt": {
        "host": "192.0.2.20",
        "port": 1883,
        "client_id": "openclaw-adapter-vm",
        "keepalive": 60,
        "command_topic": "2k0300/edge/commands",
        "response_topic": "2k0300/edge/responses",
    },
}


def load_config(path: str | None) -> dict[str, Any]:
    config = json.loads(json.dumps(DEFAULT_CONFIG))
    if not path:
        return config
    loaded = json.loads(Path(path).read_text(encoding="utf-8"))
    _deep_update(config, loaded)
    return config


def _deep_update(target: dict[str, Any], source: dict[str, Any]) -> None:
    for key, value in source.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            _deep_update(target[key], value)
        else:
            target[key] = value


def _read_event(value: str) -> dict[str, Any]:
    if value == "-":
        value = sys.stdin.read()
    event = json.loads(value)
    if not isinstance(event, dict):
        raise ValueError("event JSON must be an object")
    return event


def _payload_from_args(args: argparse.Namespace, config: dict[str, Any]) -> dict[str, Any]:
    event = _read_event(args.event_json) if args.event_json else {}
    text = args.text or extract_text_from_event(event)
    result = parse_text(text, config.get("parser", {}))
    return build_edge_command(text=text, result=result, event=event, request_id=args.request_id)


def cmd_parse(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    payload = _payload_from_args(args, config)
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def cmd_send(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    payload = _payload_from_args(args, config)
    mqtt_config = dict(config.get("mqtt", {}))
    if args.broker:
        mqtt_config["host"] = args.broker
    if args.port:
        mqtt_config["port"] = args.port

    if not args.quiet:
        print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
    if args.print_only:
        return 0

    try:
        response = publish_command(payload, mqtt_config, wait_response=args.wait_response, timeout=args.timeout)
    except Exception as exc:
        if not args.quiet:
            print(str(exc), file=sys.stderr)
        return 2
    if response is not None and not args.quiet:
        print(json.dumps(response, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if response is None or response.get("ok") else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="VM-side OpenClaw adapter for 智能网关 Edge")
    parser.add_argument("--config", default="config/openclaw-adapter.example.json")
    subparsers = parser.add_subparsers(dest="command", required=True)

    parse_cmd = subparsers.add_parser("parse", help="convert OpenClaw text/event into edge JSON")
    _add_input_args(parse_cmd)
    parse_cmd.set_defaults(func=cmd_parse)

    send_cmd = subparsers.add_parser("send", help="parse and publish command to MQTT")
    _add_input_args(send_cmd)
    send_cmd.add_argument("--broker", help="override mqtt.host")
    send_cmd.add_argument("--port", type=int, help="override mqtt.port")
    send_cmd.add_argument("--wait-response", action="store_true")
    send_cmd.add_argument("--timeout", type=float, default=8.0)
    send_cmd.add_argument("--print-only", action="store_true")
    send_cmd.add_argument("--quiet", action="store_true")
    send_cmd.set_defaults(func=cmd_send)
    return parser


def _add_input_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--text", help="natural-language command text")
    parser.add_argument("--event-json", help="OpenClaw/IM event JSON, or '-' to read stdin")
    parser.add_argument("--request-id", help="override generated request_id")


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.text and not args.event_json:
        parser.error("--text or --event-json is required")
    try:
        return args.func(args)
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
