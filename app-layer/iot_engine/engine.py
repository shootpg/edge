from __future__ import annotations

import json
import logging
import sqlite3
import statistics
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any


def _mqtt_reason_success(reason_code: Any) -> bool:
    is_failure = getattr(reason_code, "is_failure", None)
    if is_failure is not None:
        return not bool(is_failure)
    try:
        return int(reason_code) == 0
    except (TypeError, ValueError):
        return str(reason_code).lower() in {"success", "0"}


@dataclass(frozen=True)
class IotEngineConfig:
    db_path: str = "/tmp/edge-agent/iot.sqlite3"
    mqtt_host: str = "127.0.0.1"
    mqtt_port: int = 1883
    mqtt_client_id: str = "2k0300-iot-engine"
    sensor_topic: str = "2k0300/iot/sensors/#"
    alert_topic: str = "2k0300/iot/alerts"
    window_size: int = 5
    max_delta: float = 20.0
    high_threshold: float = 80.0
    low_threshold: float | None = None


class SensorProcessor:
    def __init__(self, config: IotEngineConfig) -> None:
        self.config = config
        self.windows: dict[str, deque[float]] = defaultdict(lambda: deque(maxlen=config.window_size))
        self.db = self._open_db(config.db_path)

    def ingest(self, payload: dict[str, Any], topic: str = "") -> dict[str, Any]:
        sensor_id = str(payload.get("sensor_id") or payload.get("id") or topic or "unknown")
        raw_value = float(payload["value"])
        unit = str(payload.get("unit", ""))
        window = self.windows[sensor_id]

        if window and abs(raw_value - window[-1]) > self.config.max_delta:
            cleaned_value = window[-1]
            noise_flag = True
        else:
            cleaned_value = raw_value
            noise_flag = False

        window.append(cleaned_value)
        avg_value = statistics.fmean(window)
        alert = "noise_spike" if noise_flag else self._judge_alert(cleaned_value, avg_value)
        row = {
            "sensor_id": sensor_id,
            "topic": topic,
            "raw_value": raw_value,
            "cleaned_value": cleaned_value,
            "avg_value": avg_value,
            "unit": unit,
            "noise_flag": noise_flag,
            "alert": alert,
            "timestamp": time.time(),
        }
        self._insert_reading(row)
        return row

    def _judge_alert(self, cleaned_value: float, avg_value: float) -> str | None:
        if cleaned_value >= self.config.high_threshold or avg_value >= self.config.high_threshold:
            return "high_threshold"
        if self.config.low_threshold is not None and cleaned_value <= self.config.low_threshold:
            return "low_threshold"
        return None

    def _open_db(self, path: str) -> sqlite3.Connection:
        db_path = Path(path)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(db_path))
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sensor_readings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sensor_id TEXT NOT NULL,
                topic TEXT NOT NULL,
                raw_value REAL NOT NULL,
                cleaned_value REAL NOT NULL,
                avg_value REAL NOT NULL,
                unit TEXT NOT NULL,
                noise_flag INTEGER NOT NULL,
                alert TEXT,
                timestamp REAL NOT NULL
            )
            """
        )
        conn.commit()
        return conn

    def _insert_reading(self, row: dict[str, Any]) -> None:
        self.db.execute(
            """
            INSERT INTO sensor_readings
            (sensor_id, topic, raw_value, cleaned_value, avg_value, unit, noise_flag, alert, timestamp)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row["sensor_id"],
                row["topic"],
                row["raw_value"],
                row["cleaned_value"],
                row["avg_value"],
                row["unit"],
                int(row["noise_flag"]),
                row["alert"],
                row["timestamp"],
            ),
        )
        self.db.commit()


def summarize_iot_db(db_path: str, limit: int = 20) -> dict[str, Any]:
    path = Path(db_path)
    generated_at = time.time()
    if not path.exists():
        return {
            "generated_at": generated_at,
            "db_path": db_path,
            "db_exists": False,
            "sensors": [],
            "recent_readings": [],
            "alerts": [],
            "counts": {"readings": 0, "alerts": 0, "sensors": 0},
        }

    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    try:
        total_readings = conn.execute("SELECT COUNT(*) FROM sensor_readings").fetchone()[0]
        total_alerts = conn.execute("SELECT COUNT(*) FROM sensor_readings WHERE alert IS NOT NULL").fetchone()[0]
        total_sensors = conn.execute("SELECT COUNT(DISTINCT sensor_id) FROM sensor_readings").fetchone()[0]
        recent_rows = conn.execute(
            """
            SELECT sensor_id, topic, raw_value, cleaned_value, avg_value, unit, noise_flag, alert, timestamp
            FROM sensor_readings
            ORDER BY timestamp DESC, id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        alert_rows = conn.execute(
            """
            SELECT sensor_id, topic, raw_value, cleaned_value, avg_value, unit, noise_flag, alert, timestamp
            FROM sensor_readings
            WHERE alert IS NOT NULL
            ORDER BY timestamp DESC, id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        sensor_rows = conn.execute(
            """
            SELECT r.sensor_id, r.topic, r.raw_value, r.cleaned_value, r.avg_value, r.unit,
                   r.noise_flag, r.alert, r.timestamp
            FROM sensor_readings r
            JOIN (
                SELECT sensor_id, MAX(timestamp) AS max_timestamp
                FROM sensor_readings
                GROUP BY sensor_id
            ) latest
              ON latest.sensor_id = r.sensor_id AND latest.max_timestamp = r.timestamp
            ORDER BY r.sensor_id
            """
        ).fetchall()
    finally:
        conn.close()

    def row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        item["noise_flag"] = bool(item["noise_flag"])
        return item

    return {
        "generated_at": generated_at,
        "db_path": db_path,
        "db_exists": True,
        "sensors": [row_to_dict(row) for row in sensor_rows],
        "recent_readings": [row_to_dict(row) for row in recent_rows],
        "alerts": [row_to_dict(row) for row in alert_rows],
        "counts": {
            "readings": int(total_readings),
            "alerts": int(total_alerts),
            "sensors": int(total_sensors),
        },
    }


class MqttIotEngine:
    def __init__(self, config: IotEngineConfig) -> None:
        self.config = config
        self.processor = SensorProcessor(config)

    def run_forever(self) -> None:
        try:
            import paho.mqtt.client as mqtt
        except ImportError as exc:
            raise RuntimeError("paho-mqtt is required for MQTT IoT engine mode") from exc

        client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id=self.config.mqtt_client_id,
        )

        def on_connect(
            mqtt_client: Any,
            userdata: Any,
            flags: Any,
            reason_code: Any,
            properties: Any = None,
        ) -> None:
            if _mqtt_reason_success(reason_code):
                mqtt_client.subscribe(self.config.sensor_topic)
                logging.info("iot-engine subscribed sensor topic: %s", self.config.sensor_topic)
            else:
                logging.error("iot-engine mqtt connect failed rc=%s", reason_code)

        def on_disconnect(
            mqtt_client: Any,
            userdata: Any,
            disconnect_flags: Any,
            reason_code: Any,
            properties: Any = None,
        ) -> None:
            if _mqtt_reason_success(reason_code):
                logging.info("iot-engine disconnected from mqtt broker")
            else:
                logging.warning("iot-engine mqtt disconnected rc=%s; reconnecting in background", reason_code)

        def on_message(mqtt_client: Any, userdata: Any, message: Any) -> None:
            try:
                payload = json.loads(message.payload.decode("utf-8"))
                row = self.processor.ingest(payload, topic=message.topic)
                if row["alert"]:
                    mqtt_client.publish(self.config.alert_topic, json.dumps(row, ensure_ascii=False), qos=0)
            except Exception:
                logging.exception("failed to process IoT sensor payload from %s", message.topic)

        client.on_connect = on_connect
        client.on_disconnect = on_disconnect
        client.on_message = on_message
        client.reconnect_delay_set(min_delay=1, max_delay=30)
        client.connect_async(self.config.mqtt_host, self.config.mqtt_port, 60)
        logging.info("iot-engine connecting to mqtt://%s:%s", self.config.mqtt_host, self.config.mqtt_port)
        try:
            client.loop_forever(retry_first_connection=True)
        except KeyboardInterrupt:
            return
        finally:
            client.disconnect()
