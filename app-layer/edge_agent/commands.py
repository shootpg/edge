from __future__ import annotations

import dataclasses
import ipaddress
import json
import os
import re
import shutil
import time
from pathlib import Path
from typing import Any, Callable

from .command_log import CommandLogger
from .config import AgentConfig
from .device_monitor import normalize_mac, read_device_events, read_monitor_status
from .hardware_monitor import (
    OVERRIDE_ALARM_PATH,
    OVERRIDE_FAN_PATH,
    OVERRIDE_MODE_PATH,
    HardwareMonitor,
    read_hardware_events,
    read_hardware_status,
)
from .safe_exec import SafeRunner
from .state_store import read_jsonl_tail, write_json_atomic
from .telemetry import TelemetryCollector


CommandHandler = Callable[[dict[str, Any]], dict[str, Any]]


def _read_cpu_sample() -> dict[str, Any]:
    lines = Path("/proc/stat").read_text(encoding="utf-8", errors="replace").splitlines()
    cpus: dict[str, dict[str, int]] = {}
    for line in lines:
        fields = line.split()
        if not fields or not fields[0].startswith("cpu"):
            continue
        try:
            values = [int(item) for item in fields[1:]]
        except ValueError:
            continue
        idle = values[3] + (values[4] if len(values) > 4 else 0)
        cpus[fields[0]] = {
            "total": sum(values),
            "idle": idle,
            "user": values[0] if len(values) > 0 else 0,
            "nice": values[1] if len(values) > 1 else 0,
            "system": values[2] if len(values) > 2 else 0,
            "iowait": values[4] if len(values) > 4 else 0,
            "irq": values[5] if len(values) > 5 else 0,
            "softirq": values[6] if len(values) > 6 else 0,
        }
    return cpus


def _cpu_usage(before: dict[str, int], after: dict[str, int]) -> dict[str, Any]:
    total_delta = int(after.get("total", 0)) - int(before.get("total", 0))
    idle_delta = int(after.get("idle", 0)) - int(before.get("idle", 0))
    if total_delta <= 0:
        return {"usage_pct": None, "total_delta": total_delta, "idle_delta": idle_delta}
    usage = max(0.0, min(100.0, (total_delta - idle_delta) * 100.0 / total_delta))
    return {
        "usage_pct": round(usage, 1),
        "idle_pct": round(max(0.0, min(100.0, idle_delta * 100.0 / total_delta)), 1),
        "total_delta": total_delta,
        "idle_delta": idle_delta,
    }


def _read_loadavg() -> dict[str, Any]:
    try:
        fields = Path("/proc/loadavg").read_text(encoding="utf-8", errors="replace").split()
    except OSError:
        return {}
    return {
        "load1": float(fields[0]) if len(fields) > 0 else None,
        "load5": float(fields[1]) if len(fields) > 1 else None,
        "load15": float(fields[2]) if len(fields) > 2 else None,
        "running_threads": fields[3] if len(fields) > 3 else "",
        "last_pid": int(fields[4]) if len(fields) > 4 and fields[4].isdigit() else None,
    }


def _read_meminfo() -> dict[str, Any]:
    values: dict[str, int] = {}
    try:
        lines = Path("/proc/meminfo").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {}
    for line in lines:
        if ":" not in line:
            continue
        key, rest = line.split(":", 1)
        parts = rest.split()
        if not parts:
            continue
        try:
            values[key] = int(parts[0]) * 1024
        except ValueError:
            continue
    total = values.get("MemTotal")
    available = values.get("MemAvailable")
    free = values.get("MemFree")
    used = total - available if isinstance(total, int) and isinstance(available, int) else None
    used_pct = round(used * 100.0 / total, 1) if isinstance(used, int) and isinstance(total, int) and total > 0 else None
    return {
        "total_bytes": total,
        "available_bytes": available,
        "free_bytes": free,
        "used_bytes": used,
        "used_pct": used_pct,
    }


def _read_uptime() -> dict[str, Any]:
    try:
        fields = Path("/proc/uptime").read_text(encoding="utf-8", errors="replace").split()
    except OSError:
        return {}
    try:
        uptime = float(fields[0])
    except (IndexError, ValueError):
        uptime = None
    return {"uptime_sec": round(uptime, 1) if isinstance(uptime, float) else None}


def _read_process_cpu_snapshot() -> dict[int, dict[str, Any]]:
    snapshot: dict[int, dict[str, Any]] = {}
    for stat_path in Path("/proc").glob("[0-9]*/stat"):
        try:
            pid = int(stat_path.parent.name)
            raw = stat_path.read_text(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            continue
        rparen = raw.rfind(")")
        if rparen < 0:
            continue
        name = raw[raw.find("(") + 1 : rparen]
        fields = raw[rparen + 2 :].split()
        try:
            utime = int(fields[11])
            stime = int(fields[12])
            rss_pages = int(fields[21])
        except (IndexError, ValueError):
            continue
        cmdline = ""
        try:
            cmdline = " ".join(
                part.decode("utf-8", "replace")
                for part in (stat_path.parent / "cmdline").read_bytes().split(b"\0")
                if part
            )
        except OSError:
            pass
        snapshot[pid] = {
            "pid": pid,
            "name": name,
            "cmdline": cmdline or name,
            "cpu_jiffies": utime + stime,
            "rss_bytes": rss_pages * int(os.sysconf("SC_PAGE_SIZE")),
        }
    return snapshot


def _top_processes(
    before: dict[int, dict[str, Any]],
    after: dict[int, dict[str, Any]],
    total_delta: int,
    limit: int,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for pid, item in after.items():
        previous = before.get(pid)
        delta = int(item.get("cpu_jiffies", 0)) - int((previous or {}).get("cpu_jiffies", item.get("cpu_jiffies", 0)))
        if delta < 0:
            delta = 0
        pct = round(delta * 100.0 / total_delta, 1) if total_delta > 0 else 0.0
        if pct <= 0 and len(rows) >= limit:
            continue
        rows.append(
            {
                "pid": pid,
                "name": item.get("name") or "",
                "cmdline": item.get("cmdline") or "",
                "cpu_pct": pct,
                "rss_bytes": item.get("rss_bytes"),
            }
        )
    rows.sort(key=lambda item: (float(item.get("cpu_pct") or 0), int(item.get("rss_bytes") or 0)), reverse=True)
    return rows[:limit]


def _require_ip(args: dict[str, Any]) -> str:
    raw = args.get("ip")
    if not isinstance(raw, str):
        raise ValueError("args.ip is required")
    parsed = ipaddress.ip_address(raw)
    if parsed.is_multicast or parsed.is_unspecified:
        raise ValueError(f"refusing unsafe ip address: {raw}")
    return str(parsed)


def _require_mac(args: dict[str, Any]) -> str | None:
    raw = args.get("mac")
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError("args.mac must be a string")
    normalized = raw.strip().lower()
    if not re.fullmatch(r"[0-9a-f]{2}(:[0-9a-f]{2}){5}", normalized):
        raise ValueError(f"invalid mac address: {raw}")
    return normalized


def _rule_name(ip_addr: str) -> str:
    return "edge_agent_block_" + re.sub(r"[^A-Za-z0-9_]", "_", ip_addr)


def _immediate_rule_comment(ip_addr: str) -> str:
    return "edge_agent_immediate_block_" + re.sub(r"[^A-Za-z0-9_]", "_", ip_addr)


def _hostapd_rate_mbps(value: Any) -> float | None:
    if not isinstance(value, (int, float)) or value <= 0:
        return None
    return round(float(value) / 100000.0, 1)


def _iwinfo_rate_mbps(value: Any) -> float | None:
    if not isinstance(value, dict):
        return None
    rate = value.get("rate")
    if not isinstance(rate, (int, float)) or rate <= 0:
        return None
    return round(float(rate) / 1000.0, 1)


class CommandDispatcher:
    def __init__(self, config: AgentConfig) -> None:
        self.config = config
        self.runner = SafeRunner(
            dry_run=config.runtime.dry_run,
            timeout_sec=config.runtime.command_timeout_sec,
        )
        self.telemetry = TelemetryCollector(config.device, self.runner)
        self.logger = CommandLogger(config.runtime.log_path)
        self.handlers: dict[str, CommandHandler] = {
            "status": self.status,
            "cpu_status": self.cpu_status,
            "block_ip": self.block_ip,
            "unblock_ip": self.unblock_ip,
            "disconnect_wifi": self.disconnect_wifi,
            "list_clients": self.list_clients,
            "app_status": self.app_status,
            "network_audit": self.network_audit,
            "device_monitor_status": self.device_monitor_status,
            "set_device_monitor": self.set_device_monitor,
            "list_device_events": self.list_device_events,
            "hardware_status": self.hardware_status,
            "set_hardware_monitor": self.set_hardware_monitor,
            "set_hardware_output": self.set_hardware_output,
            "list_hardware_events": self.list_hardware_events,
        }

    def dispatch(self, message: dict[str, Any]) -> dict[str, Any]:
        started_at = time.time()
        request_id = message.get("request_id")
        command = message.get("command")
        args = message.get("args") or {}
        response: dict[str, Any] = {
            "request_id": request_id,
            "command": command,
            "device_id": self.config.device.device_id,
            "timestamp": started_at,
        }

        try:
            if not isinstance(command, str) or command not in self.handlers:
                raise ValueError(f"command is not allowed: {command!r}")
            if not isinstance(args, dict):
                raise ValueError("args must be an object")
            response.update({"ok": True, "data": self.handlers[command](args)})
        except Exception as exc:
            response.update({"ok": False, "error": str(exc)})

        self.logger.write(
            {
                "request": message,
                "response": response,
                "duration_ms": round((time.time() - started_at) * 1000, 2),
            }
        )
        return response

    def status(self, args: dict[str, Any]) -> dict[str, Any]:
        include_commands = bool(args.get("include_commands", True))
        payload = self.telemetry.snapshot(include_commands=include_commands)
        write_json_atomic(self.config.runtime.telemetry_state_path, payload)
        return payload

    def cpu_status(self, args: dict[str, Any]) -> dict[str, Any]:
        sample_sec = max(0.1, min(float(args.get("sample_sec", 0.5)), 5.0))
        process_limit = max(0, min(int(args.get("process_limit", 5)), 20))
        started_at = time.time()
        cpu_before = _read_cpu_sample()
        proc_before = _read_process_cpu_snapshot() if process_limit else {}
        time.sleep(sample_sec)
        cpu_after = _read_cpu_sample()
        proc_after = _read_process_cpu_snapshot() if process_limit else {}
        aggregate = _cpu_usage(cpu_before.get("cpu", {}), cpu_after.get("cpu", {}))
        per_cpu = {
            name: _cpu_usage(cpu_before[name], cpu_after[name])
            for name in sorted(cpu_after)
            if name != "cpu" and name in cpu_before
        }
        return {
            "sample_sec": round(time.time() - started_at, 3),
            "cpu_count": len(per_cpu),
            "aggregate": aggregate,
            "per_cpu": per_cpu,
            "loadavg": _read_loadavg(),
            "memory": _read_meminfo(),
            "uptime": _read_uptime(),
            "top_processes": _top_processes(
                proc_before,
                proc_after,
                int(aggregate.get("total_delta") or 0),
                process_limit,
            ),
        }

    def block_ip(self, args: dict[str, Any]) -> dict[str, Any]:
        ip_addr = _require_ip(args)
        rule_name = _rule_name(ip_addr)
        immediate_comment = _immediate_rule_comment(ip_addr)
        section = "firewall." + rule_name
        commands = [
            ["uci", "set", section + "=rule"],
            ["uci", "set", section + ".name=" + rule_name],
            ["uci", "set", section + ".src=lan"],
            ["uci", "set", section + ".dest=" + self.config.device.wan_interface],
            ["uci", "set", section + ".src_ip=" + ip_addr],
            ["uci", "set", section + ".proto=all"],
            ["uci", "set", section + ".target=DROP"],
            ["uci", "commit", "firewall"],
            ["/etc/init.d/firewall", "reload"],
        ]
        results = [self.runner.run(argv).__dict__ for argv in commands]
        results.extend(self._replace_immediate_drop(ip_addr, immediate_comment))
        self._record_blacklist(ip_addr, blocked=True)
        return {"ip": ip_addr, "rule_name": rule_name, "results": results}

    def unblock_ip(self, args: dict[str, Any]) -> dict[str, Any]:
        ip_addr = _require_ip(args)
        rule_name = _rule_name(ip_addr)
        immediate_comment = _immediate_rule_comment(ip_addr)
        section = "firewall." + rule_name
        commands = [
            ["uci", "-q", "delete", section],
            ["uci", "commit", "firewall"],
            ["/etc/init.d/firewall", "reload"],
        ]
        results = self._delete_immediate_drop(immediate_comment)
        results.extend(self.runner.run(argv).__dict__ for argv in commands)
        results.extend(self._delete_immediate_drop(immediate_comment))

        self._record_blacklist(ip_addr, blocked=False)
        return {
            "ip": ip_addr,
            "rule_name": rule_name,
            "results": results,
        }

    def list_clients(self, args: dict[str, Any]) -> dict[str, Any]:
        leases = []
        by_mac: dict[str, dict[str, Any]] = {}
        lease_path = Path("/tmp/dhcp.leases")
        if lease_path.exists():
            for line in lease_path.read_text(encoding="utf-8", errors="replace").splitlines():
                fields = line.split()
                if len(fields) >= 4:
                    lease = {
                        "expires": fields[0],
                        "mac": fields[1].lower(),
                        "ip": fields[2],
                        "hostname": fields[3],
                    }
                    leases.append(lease)
                    by_mac[lease["mac"]] = dict(lease)

        station_dump = self.runner.capture(["iw", "dev", self.config.device.wifi_device, "station", "dump"])
        hostapd_clients = self.runner.capture(
            ["ubus", "call", "hostapd." + self.config.device.wifi_device, "get_clients"]
        )
        iwinfo_assoc = self.runner.capture(
            ["ubus", "call", "iwinfo", "assoclist", '{"device":"' + self.config.device.wifi_device + '"}']
        )
        blacklist = self._read_blacklist()
        parsed_hostapd: dict[str, Any] = {}
        try:
            parsed_hostapd = json.loads(hostapd_clients.stdout).get("clients", {})
        except json.JSONDecodeError:
            parsed_hostapd = {}
        for mac, station in parsed_hostapd.items():
            mac_l = mac.lower()
            item = by_mac.setdefault(mac_l, {"mac": mac_l, "ip": "", "hostname": ""})
            item["online"] = bool(station.get("assoc") or station.get("authorized"))
            item["signal"] = station.get("signal")
            item["rx_rate_mbps"] = _hostapd_rate_mbps(station.get("rate", {}).get("rx"))
            item["tx_rate_mbps"] = _hostapd_rate_mbps(station.get("rate", {}).get("tx"))
            if item.get("ip") in blacklist:
                item["control_state"] = "禁止上网"
                item["blocked"] = True
                item["effective"] = bool(blacklist[item["ip"]].get("effective"))
            else:
                item["control_state"] = "正常"
                item["blocked"] = False
                item["effective"] = False

        try:
            iwinfo_rows = json.loads(iwinfo_assoc.stdout).get("results", [])
        except json.JSONDecodeError:
            iwinfo_rows = []
        for station in iwinfo_rows if isinstance(iwinfo_rows, list) else []:
            if not isinstance(station, dict):
                continue
            mac_l = str(station.get("mac", "")).lower()
            if not mac_l:
                continue
            item = by_mac.setdefault(mac_l, {"mac": mac_l, "ip": "", "hostname": ""})
            item["online"] = True
            item["signal"] = station.get("signal", item.get("signal"))
            item["rx_rate_mbps"] = item.get("rx_rate_mbps") or _iwinfo_rate_mbps(station.get("rx"))
            item["tx_rate_mbps"] = item.get("tx_rate_mbps") or _iwinfo_rate_mbps(station.get("tx"))

        clients = sorted(
            by_mac.values(),
            key=lambda item: (not bool(item.get("online")), str(item.get("ip") or ""), str(item.get("mac") or "")),
        )
        return {
            "clients": clients,
            "dhcp_leases": leases,
            "hostapd_clients": {
                "returncode": hostapd_clients.returncode,
                "stdout": hostapd_clients.stdout.strip(),
                "stderr": hostapd_clients.stderr.strip(),
            },
            "iwinfo_assoc": {
                "returncode": iwinfo_assoc.returncode,
                "stdout": iwinfo_assoc.stdout.strip(),
                "stderr": iwinfo_assoc.stderr.strip(),
            },
            "wifi_station_dump": {
                "returncode": station_dump.returncode,
                "stdout": station_dump.stdout.strip(),
                "stderr": station_dump.stderr.strip(),
            },
        }

    def disconnect_wifi(self, args: dict[str, Any]) -> dict[str, Any]:
        ip_addr = args.get("ip")
        if ip_addr is not None:
            ip_addr = _require_ip(args)
        mac = _require_mac(args)
        if mac is None and ip_addr:
            mac = self._mac_for_ip(ip_addr)
        if mac is None:
            raise ValueError("disconnect_wifi requires args.ip or args.mac")

        ban_time = int(args.get("ban_time", 60000))
        ban_time = max(1, min(ban_time, 86400000))
        payload = json.dumps(
            {"addr": mac, "deauth": True, "reason": 5, "ban_time": ban_time},
            separators=(",", ":"),
        )
        result = self.runner.run(
            ["ubus", "call", "hostapd." + self.config.device.wifi_device, "del_client", payload]
        )
        return {
            "ip": ip_addr,
            "mac": mac,
            "wifi_device": self.config.device.wifi_device,
            "ban_time": ban_time,
            "results": [result.__dict__],
        }

    def network_audit(self, args: dict[str, Any]) -> dict[str, Any]:
        checks = [
            ["ifstatus", self.config.device.lan_interface],
            ["ifstatus", self.config.device.wan_interface],
            ["ubus", "-S", "call", "network.device", "status", '{"name":"br-lan"}'],
            ["ip", "addr", "show"],
            ["ip", "route"],
            ["iwinfo", self.config.device.wifi_device, "assoclist"],
            ["ethtool", self.config.device.eth_device],
        ]
        return {
            "checks": [
                {
                    "argv": result.argv,
                    "returncode": result.returncode,
                    "stdout": result.stdout.strip(),
                    "stderr": result.stderr.strip(),
                }
                for result in (self.runner.capture(argv) for argv in checks)
            ]
        }

    def app_status(self, args: dict[str, Any]) -> dict[str, Any]:
        limit = int(args.get("limit", 8))
        limit = max(1, min(limit, 50))
        try:
            from iot_engine.engine import summarize_iot_db

            iot = summarize_iot_db("/tmp/edge-agent/iot.sqlite3", limit=limit)
        except Exception as exc:
            iot = {
                "db_exists": False,
                "sensors": [],
                "recent_readings": [],
                "alerts": [],
                "counts": {"readings": 0, "alerts": 0, "sensors": 0},
                "error": str(exc),
            }

        return {
            "blacklist": self._read_blacklist(),
            "iot": iot,
            "device_monitor": read_monitor_status(self.config.device_monitor, limit=limit),
            "hardware_monitor": read_hardware_status(self.config.hardware_monitor, limit=limit),
            "recent_commands": read_jsonl_tail(self.config.runtime.log_path, limit=limit),
        }

    def device_monitor_status(self, args: dict[str, Any]) -> dict[str, Any]:
        limit = int(args.get("limit", 20))
        return read_monitor_status(self.config.device_monitor, limit=max(1, min(limit, 100)))

    def list_device_events(self, args: dict[str, Any]) -> dict[str, Any]:
        limit = int(args.get("limit", 20))
        limit = max(1, min(limit, 200))
        return {
            "events": read_device_events(self.config.device_monitor, limit=limit),
            "events_path": self.config.device_monitor.events_path,
        }

    def set_device_monitor(self, args: dict[str, Any]) -> dict[str, Any]:
        if not self.config.source_path:
            raise ValueError("config source path is unknown; cannot update device monitor config")

        current = dataclasses.asdict(self.config.device_monitor)
        for key in ("enabled", "watch_all"):
            if key in args:
                current[key] = bool(args[key])
        for key in ("grace_sec", "poll_interval_sec"):
            if key in args:
                value = float(args[key])
                if key == "grace_sec":
                    value = max(0.0, min(value, 3600.0))
                else:
                    value = max(5.0, min(value, 3600.0))
                current[key] = value
        if "watched_macs" in args:
            watched = args.get("watched_macs") or []
            if not isinstance(watched, list):
                raise ValueError("watched_macs must be a list")
            current["watched_macs"] = [mac for mac in (normalize_mac(item) for item in watched) if mac]
        if "notify_targets" in args:
            targets = args.get("notify_targets") or []
            if not isinstance(targets, list):
                raise ValueError("notify_targets must be a list")
            current["notify_targets"] = [str(item).strip() for item in targets if str(item).strip()]

        path = Path(self.config.source_path)
        raw = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        raw["device_monitor"] = current
        backup = path.with_name(path.name + ".before-device-monitor-%d" % int(time.time()))
        if path.exists():
            shutil.copy2(path, backup)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(raw, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, path)
        return {
            "config": current,
            "backup": str(backup) if backup.exists() else "",
            "restart_required": True,
        }

    def hardware_status(self, args: dict[str, Any]) -> dict[str, Any]:
        limit = int(args.get("limit", 20))
        return read_hardware_status(self.config.hardware_monitor, limit=max(1, min(limit, 100)))

    def list_hardware_events(self, args: dict[str, Any]) -> dict[str, Any]:
        limit = int(args.get("limit", 20))
        limit = max(1, min(limit, 200))
        return {
            "events": read_hardware_events(self.config.hardware_monitor, limit=limit),
            "events_path": self.config.hardware_monitor.events_path,
        }

    def set_hardware_monitor(self, args: dict[str, Any]) -> dict[str, Any]:
        if not self.config.source_path:
            raise ValueError("config source path is unknown; cannot update hardware monitor config")

        current = dataclasses.asdict(self.config.hardware_monitor)
        for key in ("enabled", "control_enabled"):
            if key in args:
                current[key] = bool(args[key])
        if "mode" in args:
            mode = str(args["mode"]).strip().lower()
            if mode not in {"auto", "manual"}:
                raise ValueError("hardware monitor mode must be auto or manual")
            current["mode"] = mode
            Path(OVERRIDE_MODE_PATH).write_text(mode, encoding="utf-8")
            if mode == "auto":
                for override_path in (OVERRIDE_FAN_PATH, OVERRIDE_ALARM_PATH):
                    try:
                        Path(override_path).unlink()
                    except FileNotFoundError:
                        pass
        if "temp_reader" in args:
            reader = str(args["temp_reader"]).strip().lower()
            if reader not in {"auto", "kernel", "helper"}:
                raise ValueError("hardware temp_reader must be auto, kernel, or helper")
            current["temp_reader"] = reader
        for key in ("poll_interval_sec",):
            if key in args:
                current[key] = max(1.0, min(float(args[key]), 3600.0))
        for key in (
            "ds18b20_gpio",
            "relay_gpio",
            "led_gpio",
            "alarm_gpio",
        ):
            if key in args:
                current[key] = int(args[key])
        for key in (
            "fan_on_temp_milli_c",
            "fan_off_temp_milli_c",
            "alarm_on_temp_milli_c",
            "alarm_off_temp_milli_c",
        ):
            if key in args:
                value = int(args[key])
                if value < -55000 or value > 125000:
                    raise ValueError(f"{key} must be between -55000 and 125000 milli-C")
                current[key] = value
        if int(current["fan_off_temp_milli_c"]) > int(current["fan_on_temp_milli_c"]):
            raise ValueError("fan_off_temp_milli_c must be <= fan_on_temp_milli_c")
        if int(current["alarm_off_temp_milli_c"]) > int(current["alarm_on_temp_milli_c"]):
            raise ValueError("alarm_off_temp_milli_c must be <= alarm_on_temp_milli_c")
        for key in ("helper_path", "kernel_w1_glob", "state_path", "events_path"):
            if key in args:
                value = str(args[key]).strip()
                if not value.startswith("/"):
                    raise ValueError(f"{key} must be an absolute path")
                current[key] = value

        path = Path(self.config.source_path)
        raw = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        raw["hardware_monitor"] = current
        backup = path.with_name(path.name + ".before-hardware-monitor-%d" % int(time.time()))
        if path.exists():
            shutil.copy2(path, backup)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(raw, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, path)
        return {
            "config": current,
            "backup": str(backup) if backup.exists() else "",
            "restart_required": True,
        }

    def set_hardware_output(self, args: dict[str, Any]) -> dict[str, Any]:
        target = str(args.get("target") or "relay").strip().lower()
        if target not in {"relay", "fan", "alarm"}:
            raise ValueError("set_hardware_output only supports target=relay/fan/alarm in this hardware revision")
        if "on" in args:
            relay_on = bool(args["on"])
        elif "value" in args:
            value = str(args["value"]).strip().lower()
            if value not in {"0", "1", "off", "on", "false", "true"}:
                raise ValueError("value must be on/off or 1/0")
            relay_on = value in {"1", "on", "true"}
        else:
            raise ValueError("set_hardware_output requires args.on or args.value")
        if not self.config.hardware_monitor.control_enabled or self.config.runtime.dry_run:
            raise ValueError("hardware output requires hardware_monitor.control_enabled=true and runtime.dry_run=false")

        monitor = HardwareMonitor(self.config)
        if target == "alarm":
            result = monitor.set_outputs(alarm_on=relay_on, reason="manual-command")
        else:
            result = monitor.set_outputs(fan_on=relay_on, reason="manual-command")
        if not result.get("ok"):
            details = "; ".join(
                str(item.get("error") or item.get("stderr") or item.get("returncode"))
                for item in result.get("results", [])
                if isinstance(item, dict) and (item.get("error") or item.get("stderr") or item.get("returncode"))
            )
            raise ValueError("hardware output failed" + (f": {details}" if details else ""))

        override_path = OVERRIDE_ALARM_PATH if target == "alarm" else OVERRIDE_FAN_PATH
        Path(OVERRIDE_MODE_PATH).write_text("manual", encoding="utf-8")
        Path(override_path).write_text("1" if relay_on else "0", encoding="utf-8")
        status = read_hardware_status(self.config.hardware_monitor, limit=5)
        if target == "alarm":
            status["alarm_on"] = relay_on
        else:
            status["relay_on"] = relay_on
            status["fan_on"] = relay_on
        status["mode"] = "manual"
        status["configured_mode"] = self.config.hardware_monitor.mode
        return {
            "target": target,
            "relay_on": relay_on if target != "alarm" else status.get("relay_on"),
            "fan_on": relay_on if target != "alarm" else status.get("fan_on"),
            "alarm_on": relay_on if target == "alarm" else status.get("alarm_on"),
            "override_path": override_path,
            "result": result,
            "status": status,
        }

    def _record_blacklist(self, ip_addr: str, blocked: bool) -> None:
        path = Path(self.config.runtime.blacklist_state_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        state: dict[str, Any] = {}
        if path.exists():
            try:
                state = json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                state = {}
        if blocked:
            state[ip_addr] = {
                "blocked": True,
                "dry_run": self.config.runtime.dry_run,
                "effective": not self.config.runtime.dry_run,
                "updated_at": time.time(),
            }
        else:
            state.pop(ip_addr, None)
        path.write_text(json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")

    def _read_blacklist(self) -> dict[str, Any]:
        path = Path(self.config.runtime.blacklist_state_path)
        if not path.exists():
            return {}
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            return raw if isinstance(raw, dict) else {}
        except json.JSONDecodeError:
            return {}

    def _mac_for_ip(self, ip_addr: str) -> str | None:
        lease_path = Path("/tmp/dhcp.leases")
        if lease_path.exists():
            for line in lease_path.read_text(encoding="utf-8", errors="replace").splitlines():
                fields = line.split()
                if len(fields) >= 3 and fields[2] == ip_addr:
                    return fields[1].lower()

        neigh = self.runner.capture(["ip", "neigh", "show", ip_addr, "dev", "br-lan"])
        fields = neigh.stdout.split()
        if "lladdr" in fields:
            try:
                return fields[fields.index("lladdr") + 1].lower()
            except IndexError:
                return None
        return None

    def _replace_immediate_drop(self, ip_addr: str, comment: str) -> list[dict[str, Any]]:
        results = self._delete_immediate_drop(comment)
        results.append(
            self.runner.run(
                [
                    "nft",
                    "insert",
                    "rule",
                    "inet",
                    "fw4",
                    "forward",
                    "ip",
                    "saddr",
                    ip_addr,
                    "counter",
                    "drop",
                    "comment",
                    comment,
                ]
            ).__dict__
        )
        return results

    def _delete_immediate_drop(self, comment: str) -> list[dict[str, Any]]:
        if self.config.runtime.dry_run:
            return [
                self.runner.run(
                    ["nft", "delete", "rule", "inet", "fw4", "forward", "comment", comment]
                ).__dict__
            ]

        listing = self.runner.capture(["nft", "-a", "list", "chain", "inet", "fw4", "forward"])
        results: list[dict[str, Any]] = [listing.__dict__]
        for line in listing.stdout.splitlines():
            if comment not in line or " handle " not in line:
                continue
            handle = line.rsplit(" handle ", 1)[1].split()[0]
            if handle.isdigit():
                results.append(
                    self.runner.run(
                        ["nft", "delete", "rule", "inet", "fw4", "forward", "handle", handle]
                    ).__dict__
                )
        return results
