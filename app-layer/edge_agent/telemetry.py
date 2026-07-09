from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from .config import DeviceConfig
from .safe_exec import SafeRunner


def _read_text(path: str) -> str | None:
    try:
        return Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        return None


def _read_proc_stat() -> dict[str, Any]:
    text = _read_text("/proc/stat")
    if not text:
        return {"available": False}
    first = text.splitlines()[0].split()
    if not first or first[0] != "cpu":
        return {"available": False}
    values = [int(item) for item in first[1:]]
    idle = values[3] + (values[4] if len(values) > 4 else 0)
    return {"available": True, "total_jiffies": sum(values), "idle_jiffies": idle}


def _read_net_dev() -> dict[str, Any]:
    text = _read_text("/proc/net/dev")
    if not text:
        return {"available": False, "interfaces": {}}
    interfaces: dict[str, Any] = {}
    for line in text.splitlines()[2:]:
        if ":" not in line:
            continue
        name, stats = line.split(":", 1)
        fields = stats.split()
        if len(fields) < 16:
            continue
        interfaces[name.strip()] = {
            "rx_bytes": int(fields[0]),
            "rx_packets": int(fields[1]),
            "tx_bytes": int(fields[8]),
            "tx_packets": int(fields[9]),
        }
    return {"available": True, "interfaces": interfaces}


def _read_thermal() -> list[dict[str, Any]]:
    zones = []
    for zone in sorted(Path("/sys/class/thermal").glob("thermal_zone*")):
        raw = _read_text(str(zone / "temp"))
        if raw is None:
            continue
        try:
            temp_c = int(raw) / 1000.0
        except ValueError:
            continue
        zones.append(
            {
                "name": zone.name,
                "type": _read_text(str(zone / "type")),
                "temp_c": round(temp_c, 1),
            }
        )
    return zones


def _json_command(runner: SafeRunner, argv: list[str]) -> Any:
    result = runner.capture(argv)
    return {
        "argv": argv,
        "returncode": result.returncode,
        "stdout": result.stdout.strip(),
        "stderr": result.stderr.strip(),
    }


class TelemetryCollector:
    def __init__(self, device: DeviceConfig, runner: SafeRunner) -> None:
        self.device = device
        self.runner = runner

    def snapshot(self, include_commands: bool = True) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "device_id": self.device.device_id,
            "team_name": self.device.team_name,
            "timestamp": time.time(),
            "cpu": _read_proc_stat(),
            "net_dev": _read_net_dev(),
            "thermal": _read_thermal(),
        }
        if include_commands:
            payload["openwrt"] = {
                "ifstatus_lan": _json_command(self.runner, ["ifstatus", self.device.lan_interface]),
                "ifstatus_wan": _json_command(self.runner, ["ifstatus", self.device.wan_interface]),
                "iwinfo_assoc": _json_command(self.runner, ["iwinfo", self.device.wifi_device, "assoclist"]),
                "ethtool_eth": _json_command(self.runner, ["ethtool", self.device.eth_device]),
            }
        return payload
