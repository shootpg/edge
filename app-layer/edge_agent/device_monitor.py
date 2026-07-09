from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from typing import Any

from .config import AgentConfig, DeviceMonitorConfig
from .safe_exec import SafeRunner
from .state_store import append_jsonl_rotating, read_json_file, read_jsonl_tail, write_json_atomic


def normalize_mac(value: Any) -> str:
    text = str(value or "").strip().lower()
    parts = text.split(":")
    if len(parts) == 6 and all(len(part) == 2 for part in parts):
        return ":".join(parts)
    return ""


def monitor_enabled(config: DeviceMonitorConfig) -> bool:
    return bool(config.enabled)


def monitor_paths(config: DeviceMonitorConfig) -> tuple[str, str]:
    return config.state_path, config.events_path


def read_monitor_status(config: DeviceMonitorConfig, limit: int = 20) -> dict[str, Any]:
    state = read_json_file(config.state_path) or {}
    events = read_jsonl_tail(config.events_path, limit=limit)
    state.setdefault("enabled", bool(config.enabled))
    state.setdefault("state_path", config.state_path)
    state.setdefault("events_path", config.events_path)
    state["recent_events"] = events
    return state


def read_device_events(config: DeviceMonitorConfig, limit: int = 20) -> list[dict[str, Any]]:
    return read_jsonl_tail(config.events_path, limit=limit)


class DeviceMonitor:
    def __init__(self, config: AgentConfig) -> None:
        self.config = config
        self.monitor_config = config.device_monitor
        self.runner = SafeRunner(dry_run=False, timeout_sec=config.runtime.command_timeout_sec)
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None
        self.devices: dict[str, dict[str, Any]] = self.load_previous_devices()
        self.bootstrap_complete = False
        self.events_total = 0
        self.last_error = ""

    def load_previous_devices(self) -> dict[str, dict[str, Any]]:
        state = read_json_file(self.monitor_config.state_path) or {}
        rows = state.get("devices")
        if not isinstance(rows, list):
            return {}
        devices: dict[str, dict[str, Any]] = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            mac = normalize_mac(row.get("mac"))
            if not mac:
                continue
            item = dict(row)
            item["mac"] = mac
            item.setdefault("online", False)
            item.setdefault("first_seen", time.time())
            item.setdefault("last_seen", None)
            item.setdefault("online_since", None)
            item.setdefault("offline_since", None)
            item.setdefault("alert_emitted", False)
            item.setdefault("pending_alert", False)
            devices[mac] = item
        return devices

    def start(self) -> None:
        if not monitor_enabled(self.monitor_config):
            self.write_state(running=False)
            return
        if self.thread and self.thread.is_alive():
            return
        self.thread = threading.Thread(target=self.run, name="edge-device-monitor", daemon=True)
        self.thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self.stop_event.set()
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=timeout)

    def run(self) -> None:
        logging.info(
            "device-monitor enabled poll_interval=%ss grace=%ss",
            self.monitor_config.poll_interval_sec,
            self.monitor_config.grace_sec,
        )
        while not self.stop_event.is_set():
            try:
                self.poll_once()
            except Exception as exc:
                self.last_error = str(exc)
                logging.exception("device-monitor poll failed")
                self.write_state(running=True)
            interval = max(5.0, float(self.monitor_config.poll_interval_sec or 30.0))
            self.stop_event.wait(interval)

    def poll_once(self) -> dict[str, Any]:
        now = time.time()
        snapshot = self.collect_clients()
        watch_macs = {
            normalize_mac(mac)
            for mac in self.monitor_config.watched_macs
            if normalize_mac(mac)
        }
        observed = {
            mac: client
            for mac, client in snapshot.items()
            if self.monitor_config.watch_all or mac in watch_macs
        }
        online_macs = {mac for mac, client in observed.items() if client.get("online")}

        for mac, client in observed.items():
            was_known = mac in self.devices
            state = self.devices.setdefault(
                mac,
                {
                    "mac": mac,
                    "online": False,
                    "first_seen": now,
                    "last_seen": None,
                    "online_since": None,
                    "offline_since": None,
                    "alert_emitted": False,
                },
            )
            self.merge_client(state, client)
            if mac in online_macs:
                was_online = bool(state.get("online"))
                if not was_online:
                    previous_offline_since = state.get("offline_since")
                    previous_last_seen = state.get("last_seen")
                    state["online_since"] = now
                    if was_known and previous_offline_since:
                        event = self.build_online_event(state, now, float(previous_offline_since), new_device=False)
                        self.append_event(event)
                    elif self.bootstrap_complete and (not was_known or not previous_last_seen):
                        event = self.build_online_event(state, now, None, new_device=True)
                        self.append_event(event)
                elif not isinstance(state.get("online_since"), (int, float)):
                    state["online_since"] = now
                state["online"] = True
                state["last_seen"] = now
                state["offline_since"] = None
                state["alert_emitted"] = False
                state["pending_alert"] = False

        for mac, state in list(self.devices.items()):
            if not self.monitor_config.watch_all and mac not in watch_macs:
                continue
            if mac in online_macs:
                continue
            if state.get("online"):
                state["online"] = False
                state["offline_since"] = now
                state["pending_alert"] = True
            offline_since = state.get("offline_since")
            if (
                offline_since
                and not state.get("alert_emitted")
                and now - float(offline_since) >= max(0.0, float(self.monitor_config.grace_sec or 0.0))
            ):
                event = self.build_offline_event(state, now)
                self.append_event(event)
                state["alert_emitted"] = True
                state["pending_alert"] = False

        self.bootstrap_complete = True
        return self.write_state(running=True)

    def collect_clients(self) -> dict[str, dict[str, Any]]:
        clients: dict[str, dict[str, Any]] = {}
        self.add_dhcp_leases(clients)
        self.add_hostapd_clients(clients)
        self.add_iwinfo_assoc(clients)
        self.add_station_dump(clients)
        return clients

    def add_dhcp_leases(self, clients: dict[str, dict[str, Any]]) -> None:
        try:
            lines = Path("/tmp/dhcp.leases").read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return
        for line in lines:
            fields = line.split()
            if len(fields) < 4:
                continue
            mac = normalize_mac(fields[1])
            if not mac:
                continue
            item = clients.setdefault(mac, {"mac": mac, "online": False, "sources": []})
            item.update({"ip": fields[2], "hostname": fields[3], "lease_expires": fields[0]})
            item["sources"].append("dhcp")

    def add_hostapd_clients(self, clients: dict[str, dict[str, Any]]) -> None:
        result = self.runner.capture(
            ["ubus", "call", "hostapd." + self.config.device.wifi_device, "get_clients"]
        )
        try:
            rows = json.loads(result.stdout).get("clients", {})
        except (json.JSONDecodeError, AttributeError):
            rows = {}
        if not isinstance(rows, dict):
            return
        for mac_raw, station in rows.items():
            mac = normalize_mac(mac_raw)
            if not mac or not isinstance(station, dict):
                continue
            item = clients.setdefault(mac, {"mac": mac, "online": False, "sources": []})
            item["online"] = bool(station.get("assoc") or station.get("authorized"))
            item["signal"] = station.get("signal", item.get("signal"))
            item["sources"].append("hostapd")

    def add_iwinfo_assoc(self, clients: dict[str, dict[str, Any]]) -> None:
        payload = '{"device":"' + self.config.device.wifi_device + '"}'
        result = self.runner.capture(["ubus", "call", "iwinfo", "assoclist", payload])
        try:
            rows = json.loads(result.stdout).get("results", [])
        except (json.JSONDecodeError, AttributeError):
            rows = []
        if not isinstance(rows, list):
            return
        for station in rows:
            if not isinstance(station, dict):
                continue
            mac = normalize_mac(station.get("mac"))
            if not mac:
                continue
            item = clients.setdefault(mac, {"mac": mac, "online": False, "sources": []})
            item["online"] = True
            item["signal"] = station.get("signal", item.get("signal"))
            item["sources"].append("iwinfo")

    def add_station_dump(self, clients: dict[str, dict[str, Any]]) -> None:
        result = self.runner.capture(["iw", "dev", self.config.device.wifi_device, "station", "dump"])
        for raw_line in result.stdout.splitlines():
            line = raw_line.strip()
            if not line.startswith("Station ") or " (on " not in line:
                continue
            parts = line.split()
            if len(parts) < 2:
                continue
            mac = normalize_mac(parts[1])
            if not mac:
                continue
            item = clients.setdefault(mac, {"mac": mac, "online": False, "sources": []})
            item["online"] = True
            item["sources"].append("iw")

    def merge_client(self, state: dict[str, Any], client: dict[str, Any]) -> None:
        for key in ("ip", "hostname", "signal", "lease_expires"):
            if client.get(key) not in {None, ""}:
                state[key] = client.get(key)
        sources = set(state.get("sources") or [])
        sources.update(source for source in client.get("sources") or [] if source)
        state["sources"] = sorted(sources)

    def build_offline_event(self, state: dict[str, Any], now: float) -> dict[str, Any]:
        offline_since = float(state.get("offline_since") or now)
        last_seen = state.get("last_seen") or offline_since
        online_since = state.get("online_since")
        online_duration_sec = None
        if isinstance(online_since, (int, float)):
            online_duration_sec = max(0.0, offline_since - float(online_since))
        return {
            "event_id": "offline-%s-%d" % (str(state.get("mac", "")).replace(":", ""), int(now)),
            "type": "device_offline",
            "severity": "warning",
            "timestamp": now,
            "offline_since": offline_since,
            "last_seen": last_seen,
            "online_since": online_since,
            "online_duration_sec": online_duration_sec,
            "grace_sec": float(self.monitor_config.grace_sec or 0.0),
            "device": {
                "mac": state.get("mac"),
                "ip": state.get("ip", ""),
                "hostname": state.get("hostname", ""),
                "sources": state.get("sources") or [],
            },
            "message": "LAN/WiFi client went offline after grace window",
            "notified": False,
        }

    def build_online_event(
        self,
        state: dict[str, Any],
        now: float,
        previous_offline_since: float | None,
        new_device: bool = False,
    ) -> dict[str, Any]:
        offline_duration_sec = max(0.0, now - previous_offline_since) if previous_offline_since is not None else None
        return {
            "event_id": "online-%s-%d" % (str(state.get("mac", "")).replace(":", ""), int(now)),
            "type": "device_online",
            "severity": "info",
            "timestamp": now,
            "online_since": now,
            "previous_offline_since": previous_offline_since,
            "offline_duration_sec": offline_duration_sec,
            "new_device": bool(new_device),
            "device": {
                "mac": state.get("mac"),
                "ip": state.get("ip", ""),
                "hostname": state.get("hostname", ""),
                "sources": state.get("sources") or [],
            },
            "message": "LAN/WiFi client came online" if new_device else "LAN/WiFi client came back online",
            "notified": False,
        }

    def append_event(self, event: dict[str, Any]) -> None:
        append_jsonl_rotating(self.monitor_config.events_path, event)
        self.events_total += 1
        log = logging.warning if event.get("type") == "device_offline" else logging.info
        log(
            "device monitor event type=%s mac=%s ip=%s hostname=%s",
            event.get("type"),
            (event.get("device") or {}).get("mac"),
            (event.get("device") or {}).get("ip"),
            (event.get("device") or {}).get("hostname"),
        )

    def write_state(self, running: bool) -> dict[str, Any]:
        now = time.time()
        status = {
            "enabled": bool(self.monitor_config.enabled),
            "running": bool(running and self.monitor_config.enabled),
            "generated_at": now,
            "poll_interval_sec": float(self.monitor_config.poll_interval_sec or 30.0),
            "grace_sec": float(self.monitor_config.grace_sec or 0.0),
            "watch_all": bool(self.monitor_config.watch_all),
            "watched_macs": [normalize_mac(mac) for mac in self.monitor_config.watched_macs if normalize_mac(mac)],
            "notify_targets": list(self.monitor_config.notify_targets),
            "state_path": self.monitor_config.state_path,
            "events_path": self.monitor_config.events_path,
            "last_error": self.last_error,
            "events_total": self.events_total,
            "devices": sorted(
                [self.public_device_state(item) for item in self.devices.values()],
                key=lambda item: (not bool(item.get("online")), str(item.get("ip") or ""), str(item.get("mac") or "")),
            ),
            "recent_events": read_device_events(self.monitor_config, limit=10),
        }
        write_json_atomic(self.monitor_config.state_path, status)
        return status

    def public_device_state(self, item: dict[str, Any]) -> dict[str, Any]:
        return {
            "mac": item.get("mac", ""),
            "ip": item.get("ip", ""),
            "hostname": item.get("hostname", ""),
            "online": bool(item.get("online")),
            "first_seen": item.get("first_seen"),
            "last_seen": item.get("last_seen"),
            "online_since": item.get("online_since"),
            "online_duration_sec": (
                max(0.0, time.time() - float(item["online_since"]))
                if item.get("online") and isinstance(item.get("online_since"), (int, float))
                else None
            ),
            "offline_since": item.get("offline_since"),
            "pending_alert": bool(item.get("pending_alert")),
            "alert_emitted": bool(item.get("alert_emitted")),
            "sources": item.get("sources") or [],
            "signal": item.get("signal"),
        }
