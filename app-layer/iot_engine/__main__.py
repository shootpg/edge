from __future__ import annotations

import argparse
import json
from pathlib import Path

from .engine import IotEngineConfig, MqttIotEngine, SensorProcessor, summarize_iot_db


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="2K0300 IoT MQTT data processor")
    parser.add_argument("--config", help="JSON config path")
    parser.add_argument("--db-path", default="/tmp/edge-agent/iot.sqlite3")
    parser.add_argument("--mqtt-host", default="127.0.0.1")
    parser.add_argument("--mqtt-port", type=int, default=1883)
    parser.add_argument("--sensor-topic", default="2k0300/iot/sensors/#")
    parser.add_argument("--alert-topic", default="2k0300/iot/alerts")
    parser.add_argument("--window-size", type=int, default=5)
    parser.add_argument("--max-delta", type=float, default=20.0)
    parser.add_argument("--high-threshold", type=float, default=80.0)
    subparsers = parser.add_subparsers(dest="mode", required=True)

    mqtt_parser = subparsers.add_parser("mqtt")
    mqtt_parser.set_defaults(func=run_mqtt)

    ingest_parser = subparsers.add_parser("ingest-json")
    ingest_parser.add_argument("payload", help="one sensor JSON payload")
    ingest_parser.add_argument("--topic", default="local/test")
    ingest_parser.set_defaults(func=run_ingest_json)

    summary_parser = subparsers.add_parser("summary")
    summary_parser.add_argument("--limit", type=int, default=20)
    summary_parser.set_defaults(func=run_summary)
    return parser


def make_config(args: argparse.Namespace) -> IotEngineConfig:
    data = {}
    if args.config:
        config_path = Path(args.config)
        if config_path.exists():
            data = json.loads(config_path.read_text(encoding="utf-8"))
    low_threshold = data.get("low_threshold")

    return IotEngineConfig(
        db_path=data.get("db_path", args.db_path),
        mqtt_host=data.get("mqtt_host", args.mqtt_host),
        mqtt_port=int(data.get("mqtt_port", args.mqtt_port)),
        mqtt_client_id=data.get("mqtt_client_id", "2k0300-iot-engine"),
        sensor_topic=data.get("sensor_topic", args.sensor_topic),
        alert_topic=data.get("alert_topic", args.alert_topic),
        window_size=int(data.get("window_size", args.window_size)),
        max_delta=float(data.get("max_delta", args.max_delta)),
        high_threshold=float(data.get("high_threshold", args.high_threshold)),
        low_threshold=float(low_threshold) if low_threshold is not None else None,
    )


def run_mqtt(args: argparse.Namespace) -> int:
    MqttIotEngine(make_config(args)).run_forever()
    return 0


def run_ingest_json(args: argparse.Namespace) -> int:
    processor = SensorProcessor(make_config(args))
    row = processor.ingest(json.loads(args.payload), topic=args.topic)
    print(json.dumps(row, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def run_summary(args: argparse.Namespace) -> int:
    config = make_config(args)
    print(json.dumps(summarize_iot_db(config.db_path, limit=args.limit), ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
