from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


DEFAULT_CONFIG_PATHS = (
    Path("/etc/edge-agent/config.json"),
    Path(__file__).resolve().parents[1] / "config" / "edge-agent.example.json",
)


@dataclass(frozen=True)
class MqttConfig:
    host: str = "127.0.0.1"
    port: int = 1883
    client_id: str = "2k0300-edge-agent"
    username: str | None = None
    password: str | None = None
    keepalive: int = 60
    command_topic: str = "2k0300/edge/commands"
    response_topic: str = "2k0300/edge/responses"
    telemetry_topic: str = "2k0300/edge/telemetry"


@dataclass(frozen=True)
class RuntimeConfig:
    dry_run: bool = True
    command_timeout_sec: float = 5.0
    telemetry_interval_sec: float = 30.0
    log_path: str = "/tmp/edge-agent/commands.jsonl"
    blacklist_state_path: str = "/tmp/edge-agent/blacklist.json"
    telemetry_state_path: str = "/tmp/edge-agent/telemetry.json"


@dataclass(frozen=True)
class DeviceMonitorConfig:
    enabled: bool = False
    grace_sec: float = 90.0
    poll_interval_sec: float = 30.0
    watch_all: bool = True
    watched_macs: list[str] = field(default_factory=list)
    notify_targets: list[str] = field(default_factory=list)
    state_path: str = "/tmp/edge-agent/device-monitor.json"
    events_path: str = "/tmp/edge-agent/device-events.jsonl"


@dataclass(frozen=True)
class HardwareMonitorConfig:
    enabled: bool = False
    poll_interval_sec: float = 5.0
    ds18b20_gpio: int = 88
    relay_gpio: int = 89
    led_gpio: int = 83
    alarm_gpio: int = 73
    fan_on_temp_milli_c: int = 35000
    fan_off_temp_milli_c: int = 35000
    alarm_on_temp_milli_c: int = 35000
    alarm_off_temp_milli_c: int = 35000
    control_enabled: bool = False
    mode: str = "auto"
    temp_reader: str = "auto"
    kernel_w1_glob: str = "/sys/bus/w1/devices/28-*"
    helper_path: str = "/usr/bin/edge-hardware-helper"
    state_path: str = "/tmp/edge-agent/hardware-status.json"
    events_path: str = "/tmp/edge-agent/hardware-events.jsonl"


@dataclass(frozen=True)
class DeviceConfig:
    device_id: str = "2k0300-99pai"
    team_name: str = "smart-gateway-team"
    lan_interface: str = "lan"
    wan_interface: str = "wan"
    wifi_device: str = "phy0-ap0"
    eth_device: str = "eth0"


@dataclass(frozen=True)
class AgentConfig:
    mqtt: MqttConfig = field(default_factory=MqttConfig)
    runtime: RuntimeConfig = field(default_factory=RuntimeConfig)
    device: DeviceConfig = field(default_factory=DeviceConfig)
    device_monitor: DeviceMonitorConfig = field(default_factory=DeviceMonitorConfig)
    hardware_monitor: HardwareMonitorConfig = field(default_factory=HardwareMonitorConfig)
    source_path: str | None = None


def _merge_dataclass(cls: type[Any], values: dict[str, Any] | None) -> Any:
    if not values:
        return cls()
    allowed = {field_name for field_name in cls.__dataclass_fields__}
    clean = {key: value for key, value in values.items() if key in allowed}
    return cls(**clean)


def load_config(path: str | Path | None = None) -> AgentConfig:
    candidates = [Path(path)] if path else list(DEFAULT_CONFIG_PATHS)
    config_path = next((item for item in candidates if item.exists()), None)
    if config_path is None:
        return AgentConfig()

    with config_path.open("r", encoding="utf-8") as handle:
        raw = json.load(handle)

    return AgentConfig(
        mqtt=_merge_dataclass(MqttConfig, raw.get("mqtt")),
        runtime=_merge_dataclass(RuntimeConfig, raw.get("runtime")),
        device=_merge_dataclass(DeviceConfig, raw.get("device")),
        device_monitor=_merge_dataclass(DeviceMonitorConfig, raw.get("device_monitor")),
        hardware_monitor=_merge_dataclass(HardwareMonitorConfig, raw.get("hardware_monitor")),
        source_path=str(config_path),
    )
