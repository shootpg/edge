from __future__ import annotations

import argparse
import json
import logging
import sys

from .agent import EdgeAgent
from .config import load_config
from .status_api import build_status_summary


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="2K0300 lightweight edge agent")
    parser.add_argument("--config", help="JSON config path")
    parser.add_argument("--log-level", default="INFO", help="Python logging level")
    subparsers = parser.add_subparsers(dest="mode", required=True)

    mqtt_parser = subparsers.add_parser("mqtt", help="connect to MQTT broker and run forever")
    mqtt_parser.set_defaults(func=run_mqtt)

    once_parser = subparsers.add_parser("once", help="execute one JSON command from stdin or --json")
    once_parser.add_argument("--json", help="command JSON object")
    once_parser.set_defaults(func=run_once)

    telemetry_parser = subparsers.add_parser("telemetry", help="print one telemetry snapshot")
    telemetry_parser.set_defaults(func=run_telemetry)

    state_parser = subparsers.add_parser("state", help="print LuCI/API friendly local state summary")
    state_parser.add_argument("--tail", type=int, default=20, help="number of recent command log rows")
    state_parser.set_defaults(func=run_state)
    return parser


def run_mqtt(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    EdgeAgent(config).run_mqtt()
    return 0


def run_once(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    raw = args.json if args.json else sys.stdin.read()
    payload = json.loads(raw)
    response = EdgeAgent(config).handle_command(payload)
    print(json.dumps(response, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if response.get("ok") else 2


def run_telemetry(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    payload = EdgeAgent(config).telemetry_snapshot()
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def run_state(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    payload = build_status_summary(config, command_tail=args.tail)
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, str(args.log_level).upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(message)s",
    )
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
