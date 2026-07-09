from __future__ import annotations

import json
import time
import uuid
from typing import Any


def publish_command(
    payload: dict[str, Any],
    mqtt_config: dict[str, Any],
    wait_response: bool = False,
    timeout: float = 8.0,
) -> dict[str, Any] | None:
    try:
        import paho.mqtt.client as mqtt
    except ImportError as exc:
        raise RuntimeError("paho-mqtt is required for MQTT publish mode") from exc

    responses: list[dict[str, Any]] = []
    response_topic = str(mqtt_config.get("response_topic", "2k0300/edge/responses"))
    command_topic = str(mqtt_config.get("command_topic", "2k0300/edge/commands"))

    def on_message(client: Any, userdata: Any, message: Any) -> None:
        try:
            decoded = json.loads(message.payload.decode("utf-8"))
        except Exception as exc:
            decoded = {"ok": False, "error": str(exc)}
        if decoded.get("request_id") == payload.get("request_id"):
            responses.append(decoded)
            client.disconnect()

    client_id = str(mqtt_config.get("client_id", "") or "openclaw-adapter-" + str(uuid.uuid4()))
    client = mqtt.Client(
        callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
        client_id=client_id,
    )
    username = mqtt_config.get("username")
    if username:
        client.username_pw_set(str(username), str(mqtt_config.get("password", "")))
    client.on_message = on_message
    client.connect(
        str(mqtt_config.get("host", "127.0.0.1")),
        int(mqtt_config.get("port", 1883)),
        int(mqtt_config.get("keepalive", 60)),
    )
    if wait_response:
        client.subscribe(response_topic)
        client.loop(timeout=0.2)
    client.publish(command_topic, json.dumps(payload, ensure_ascii=False), qos=0, retain=False)

    if not wait_response:
        client.disconnect()
        return None

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and not responses:
        client.loop(timeout=0.2)
    if not responses:
        client.disconnect()
        raise TimeoutError("timed out waiting for edge-agent response")
    return responses[0]
