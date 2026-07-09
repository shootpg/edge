from __future__ import annotations

import json
import time
from pathlib import Path
import subprocess
from typing import Any

from .config import AgentConfig
from .device_monitor import read_monitor_status
from .hardware_monitor import read_hardware_status
from .state_store import read_json_file, read_jsonl_tail


def _edge_agent_running() -> bool:
    try:
        completed = subprocess.run(
            ["ubus", "call", "service", "list", '{"name":"edge-agent"}'],
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=3,
        )
        if completed.returncode == 0 and completed.stdout.strip():
            service_data = json.loads(completed.stdout)
            instances = service_data.get("edge-agent", {}).get("instances", {})
            if any(bool(instance.get("running") or instance.get("pid")) for instance in instances.values()):
                return True
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError, AttributeError):
        pass

    for cmdline_path in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            raw = cmdline_path.read_bytes()
        except OSError:
            continue
        parts = [part.decode("utf-8", "replace") for part in raw.split(b"\0") if part]
        if "mqtt" not in parts:
            continue
        if "-m" in parts and "edge_agent" in parts:
            return True
        if any(part.endswith("/edge_agent/__main__.py") for part in parts):
            return True
    return False


def _run_readonly(argv: list[str]) -> str:
    try:
        completed = subprocess.run(
            argv,
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=3,
        )
    except (OSError, subprocess.SubprocessError):
        return ""

    return completed.stdout if completed.returncode == 0 else ""


def _read_dhcp_leases() -> dict[str, dict[str, Any]]:
    leases: dict[str, dict[str, Any]] = {}
    try:
        lines = Path("/tmp/dhcp.leases").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return leases

    for line in lines:
        fields = line.split()
        if len(fields) < 4:
            continue
        mac = fields[1].lower()
        leases[mac] = {
            "expires": fields[0],
            "mac": fields[1],
            "ip": fields[2],
            "hostname": fields[3],
        }
    return leases


def _read_wifi_stations(wifi_device: str) -> list[dict[str, Any]]:
    text = _run_readonly(["iw", "dev", wifi_device, "station", "dump"])
    stations: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line.startswith("Station ") and " (on " in line:
            if current:
                stations.append(current)
            current = {"mac": line.split()[1].lower(), "source": "wifi"}
            continue
        if current is None or ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip().replace(" ", "_")
        current[key] = value.strip()

    if current:
        stations.append(current)

    return stations


def _read_ipv4_neighbors() -> dict[str, str]:
    text = _run_readonly(["ip", "neigh", "show", "dev", "br-lan"])
    neighbors: dict[str, str] = {}
    for line in text.splitlines():
        fields = line.split()
        if len(fields) < 4 or "lladdr" not in fields:
            continue
        try:
            mac = fields[fields.index("lladdr") + 1].lower()
        except IndexError:
            continue
        ip_addr = fields[0]
        if ":" in ip_addr:
            continue
        if mac and ip_addr:
            neighbors.setdefault(mac, ip_addr)
    return neighbors


def _collect_clients(config: AgentConfig) -> list[dict[str, Any]]:
    leases = _read_dhcp_leases()
    neighbors = _read_ipv4_neighbors()
    by_mac: dict[str, dict[str, Any]] = {mac: dict(item) for mac, item in leases.items()}

    for station in _read_wifi_stations(config.device.wifi_device):
        mac = str(station.get("mac", "")).lower()
        if not mac:
            continue
        item = by_mac.setdefault(mac, {"mac": mac})
        item.update(station)
        if not item.get("ip") and mac in neighbors:
            item["ip"] = neighbors[mac]
        item["online"] = True

    for item in by_mac.values():
        item.setdefault("online", False)
        item.setdefault("ip", "")
        item.setdefault("hostname", "")

    return sorted(by_mac.values(), key=lambda item: (not item.get("online"), item.get("ip") or "", item.get("mac") or ""))


def build_status_summary(config: AgentConfig, command_tail: int = 20) -> dict[str, Any]:
    telemetry = read_json_file(config.runtime.telemetry_state_path)
    blacklist = read_json_file(config.runtime.blacklist_state_path) or {}
    commands = read_jsonl_tail(config.runtime.log_path, limit=command_tail)
    generated_at = time.time()
    telemetry_ts = None
    if telemetry:
        telemetry_ts = telemetry.get("written_at") or telemetry.get("timestamp")
    telemetry_age = generated_at - telemetry_ts if telemetry_ts else None
    stale_after = max(config.runtime.telemetry_interval_sec * 3, 30.0)

    return {
        "generated_at": generated_at,
        "device_id": config.device.device_id,
        "team_name": config.device.team_name,
        "service": {
            "running": _edge_agent_running(),
            "telemetry_age_sec": telemetry_age,
            "telemetry_stale": telemetry_age is None or telemetry_age > stale_after,
            "telemetry_stale_after_sec": stale_after,
        },
        "runtime": {
            "dry_run": config.runtime.dry_run,
            "telemetry_interval_sec": config.runtime.telemetry_interval_sec,
            "log_path": config.runtime.log_path,
            "blacklist_state_path": config.runtime.blacklist_state_path,
            "telemetry_state_path": config.runtime.telemetry_state_path,
        },
        "telemetry": telemetry,
        "blacklist": blacklist,
        "device_monitor": read_monitor_status(config.device_monitor, limit=command_tail),
        "hardware_monitor": read_hardware_status(config.hardware_monitor, limit=command_tail),
        "clients": _collect_clients(config),
        "recent_commands": commands,
    }
