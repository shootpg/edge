from __future__ import annotations

from .commands import CommandDispatcher
from .config import AgentConfig, load_config
from .device_monitor import DeviceMonitor
from .hardware_monitor import HardwareMonitor
from .mqtt_transport import MqttTransport
from .state_store import write_json_atomic


class EdgeAgent:
    def __init__(self, config: AgentConfig) -> None:
        self.config = config
        self.dispatcher = CommandDispatcher(config)
        self.device_monitor = DeviceMonitor(config)
        self.hardware_monitor = HardwareMonitor(config)

    def handle_command(self, payload: dict) -> dict:
        response = self.dispatcher.dispatch(payload)
        if response.get("ok") and payload.get("command") == "set_hardware_monitor":
            data = response.setdefault("data", {})
            if isinstance(data, dict):
                try:
                    self.reload_hardware_monitor_config()
                except Exception as exc:
                    data["hot_reloaded"] = False
                    data["hot_reload_error"] = str(exc)
                else:
                    data["restart_required"] = False
                    data["hot_reloaded"] = True
        return response

    def reload_hardware_monitor_config(self) -> None:
        if not self.config.source_path:
            raise ValueError("config source path is unknown")
        config = load_config(self.config.source_path)
        self.config = config
        self.dispatcher = CommandDispatcher(config)
        self.hardware_monitor.apply_config(config)

    def telemetry_snapshot(self) -> dict:
        payload = self.dispatcher.telemetry.snapshot(include_commands=True)
        write_json_atomic(self.config.runtime.telemetry_state_path, payload)
        return payload

    def run_mqtt(self) -> None:
        self.device_monitor.start()
        self.hardware_monitor.start()
        transport = MqttTransport(
            config=self.config.mqtt,
            on_command=self.handle_command,
            telemetry_provider=self.telemetry_snapshot,
            telemetry_interval_sec=self.config.runtime.telemetry_interval_sec,
        )
        try:
            transport.run_forever()
        finally:
            self.hardware_monitor.stop()
            self.device_monitor.stop()
