from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any, Callable

from .config import MqttConfig

MessageHandler = Callable[[dict[str, Any]], dict[str, Any]]
TelemetryProvider = Callable[[], dict[str, Any]]


class MissingMqttDependency(RuntimeError):
    pass


def _mqtt_reason_success(reason_code: Any) -> bool:
    is_failure = getattr(reason_code, "is_failure", None)
    if is_failure is not None:
        return not bool(is_failure)
    try:
        return int(reason_code) == 0
    except (TypeError, ValueError):
        return str(reason_code).lower() in {"success", "0"}


class MqttTransport:
    def __init__(
        self,
        config: MqttConfig,
        on_command: MessageHandler,
        telemetry_provider: TelemetryProvider,
        telemetry_interval_sec: float,
    ) -> None:
        self.config = config
        self.on_command = on_command
        self.telemetry_provider = telemetry_provider
        self.telemetry_interval_sec = telemetry_interval_sec
        self._stop = threading.Event()
        self._client = None

    def run_forever(self) -> None:
        try:
            import paho.mqtt.client as mqtt
        except ImportError as exc:
            raise MissingMqttDependency(
                "paho-mqtt is required for MQTT mode. Install python3-paho-mqtt on OpenWrt "
                "or run `python3 -m pip install paho-mqtt` on the VM."
            ) from exc

        client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id=self.config.client_id,
        )
        if self.config.username:
            client.username_pw_set(self.config.username, self.config.password)
        client.on_connect = self._on_connect
        client.on_disconnect = self._on_disconnect
        client.on_message = self._on_message
        self._client = client

        client.reconnect_delay_set(min_delay=1, max_delay=30)
        client.connect_async(self.config.host, self.config.port, self.config.keepalive)
        client.loop_start()
        telemetry_thread = threading.Thread(target=self._telemetry_loop, daemon=True)
        telemetry_thread.start()
        logging.info("edge-agent connecting to mqtt://%s:%s", self.config.host, self.config.port)

        try:
            while not self._stop.is_set():
                time.sleep(0.5)
        except KeyboardInterrupt:
            logging.info("edge-agent stopping")
        finally:
            self._stop.set()
            client.loop_stop()
            client.disconnect()

    def stop(self) -> None:
        self._stop.set()

    def publish_response(self, payload: dict[str, Any]) -> None:
        self._publish_json(self.config.response_topic, payload)

    def publish_telemetry(self, payload: dict[str, Any]) -> None:
        self._publish_json(self.config.telemetry_topic, payload)

    def _on_connect(
        self,
        client: Any,
        userdata: Any,
        flags: Any,
        reason_code: Any,
        properties: Any = None,
    ) -> None:
        if not _mqtt_reason_success(reason_code):
            logging.error("MQTT connect failed rc=%s", reason_code)
            return
        client.subscribe(self.config.command_topic)
        logging.info("subscribed command topic: %s", self.config.command_topic)

    def _on_disconnect(
        self,
        client: Any,
        userdata: Any,
        disconnect_flags: Any,
        reason_code: Any,
        properties: Any = None,
    ) -> None:
        if _mqtt_reason_success(reason_code):
            logging.info("edge-agent disconnected from mqtt broker")
            return
        logging.warning("edge-agent mqtt disconnected rc=%s; reconnecting in background", reason_code)

    def _on_message(self, client: Any, userdata: Any, message: Any) -> None:
        try:
            request = json.loads(message.payload.decode("utf-8"))
            if not isinstance(request, dict):
                raise ValueError("command payload must be a JSON object")
            response = self.on_command(request)
        except Exception as exc:
            response = {
                "ok": False,
                "error": str(exc),
                "topic": message.topic,
                "timestamp": time.time(),
            }
        self.publish_response(response)

    def _telemetry_loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.publish_telemetry(self.telemetry_provider())
            except Exception:
                logging.exception("failed to publish telemetry")
            self._stop.wait(self.telemetry_interval_sec)

    def _publish_json(self, topic: str, payload: dict[str, Any]) -> None:
        if self._client is None:
            return
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        self._client.publish(topic, encoded, qos=0, retain=False)
