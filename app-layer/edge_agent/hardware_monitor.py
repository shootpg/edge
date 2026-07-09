from __future__ import annotations

import json
import logging
import subprocess
import threading
import time
from glob import glob
from pathlib import Path
from typing import Any

from .config import AgentConfig, HardwareMonitorConfig
from .state_store import append_jsonl_rotating, read_json_file, read_jsonl_tail, write_json_atomic

CUR_TEMP_PATH = "/tmp/cur_temp"
RELAY_STATE_PATH = "/tmp/relay_state"
TEMP_MONITOR_STATUS_PATH = "/tmp/temp_monitor_status"
OVERRIDE_FAN_PATH = "/tmp/override_fan"
OVERRIDE_ALARM_PATH = "/tmp/override_alarm"
OVERRIDE_MODE_PATH = "/tmp/override_hardware_mode"
OVERRIDE_TEMP_PATH = "/tmp/override_temp"


def read_hardware_status(config: HardwareMonitorConfig, limit: int = 20) -> dict[str, Any]:
    state = read_json_file(config.state_path) or {}
    state.setdefault("enabled", bool(config.enabled))
    state.setdefault("control_enabled", bool(config.control_enabled))
    state.setdefault("mode", config.mode)
    state.setdefault("state_path", config.state_path)
    state.setdefault("events_path", config.events_path)
    runtime_mode = _read_text_file(OVERRIDE_MODE_PATH).lower()
    if runtime_mode in {"auto", "manual"}:
        state["mode"] = runtime_mode
        state.setdefault("configured_mode", config.mode)
    if state.get("mode") == "manual":
        fan_override = _read_int_file(OVERRIDE_FAN_PATH)
        alarm_override = _read_int_file(OVERRIDE_ALARM_PATH)
        if fan_override in {0, 1}:
            state["relay_on"] = bool(fan_override)
            state["fan_on"] = bool(fan_override)
        if alarm_override in {0, 1}:
            state["alarm_on"] = bool(alarm_override)
    state["recent_events"] = read_jsonl_tail(config.events_path, limit=limit)
    return state


def read_hardware_events(config: HardwareMonitorConfig, limit: int = 20) -> list[dict[str, Any]]:
    return read_jsonl_tail(config.events_path, limit=limit)


def _write_text(path: str, text: str) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def _read_int_file(path: str) -> int | None:
    try:
        return int(Path(path).read_text(encoding="utf-8", errors="replace").strip())
    except (OSError, ValueError):
        return None


def _read_text_file(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def _read_relay_state() -> dict[str, Any]:
    try:
        raw = json.loads(Path(RELAY_STATE_PATH).read_text(encoding="utf-8", errors="replace"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


class HardwareMonitor:
    def __init__(self, config: AgentConfig) -> None:
        self.config = config
        self.monitor_config = config.hardware_monitor
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None
        self.last_temp_milli_c: int | None = _read_int_file(CUR_TEMP_PATH)
        self.last_temp_source = ""
        self.last_temp_detail: dict[str, Any] = {}
        self.last_error = ""
        self.events_total = 0
        self.overheat_active = False
        self.alarm_overheat_active = False
        self.sensor_failure_active = False
        self.relay_on = False
        self.alarm_on = False
        previous = read_json_file(self.monitor_config.state_path) or {}
        self.overheat_active = bool(previous.get("overheat_active", False))
        self.alarm_overheat_active = bool(previous.get("alarm_overheat_active", self.overheat_active))
        self.sensor_failure_active = bool(previous.get("sensor_failure_active", False))
        self.relay_on = bool(previous.get("relay_on", False))
        self.alarm_on = bool(previous.get("alarm_on", self.relay_on))

    def start(self) -> None:
        if not self.monitor_config.enabled:
            self.overheat_active = False
            self.alarm_overheat_active = False
            self.sensor_failure_active = False
            self.last_error = ""
            self.write_state(running=False)
            return
        if self.thread and self.thread.is_alive():
            return
        if self.stop_event.is_set():
            self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self.run, name="edge-hardware-monitor", daemon=True)
        self.thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self.stop_event.set()
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=timeout)

    def apply_config(self, config: AgentConfig) -> None:
        self.config = config
        self.monitor_config = config.hardware_monitor
        if not self.monitor_config.enabled:
            self.stop()
            self.overheat_active = False
            self.alarm_overheat_active = False
            self.sensor_failure_active = False
            self.last_error = ""
            self.write_state(running=False)
            return
        if self.thread and self.thread.is_alive():
            self.write_state(running=True)
            return
        self.start()

    def run(self) -> None:
        logging.info(
            "hardware-monitor enabled poll_interval=%ss mode=%s control_enabled=%s dry_run=%s",
            self.monitor_config.poll_interval_sec,
            self.monitor_config.mode,
            self.monitor_config.control_enabled,
            self.config.runtime.dry_run,
        )
        while not self.stop_event.is_set():
            try:
                self.poll_once()
            except Exception as exc:
                self.last_error = str(exc)
                logging.exception("hardware-monitor poll failed")
                self.write_state(running=True)
            interval = max(1.0, float(self.monitor_config.poll_interval_sec or 5.0))
            self.stop_event.wait(interval)

    def poll_once(self) -> dict[str, Any]:
        now = time.time()
        temp_result = self.read_temperature()
        temp = temp_result.get("temp_milli_c")
        if isinstance(temp, int):
            self.last_temp_milli_c = temp
            self.last_temp_source = str(temp_result.get("source") or "")
            self.last_temp_detail = {
                key: value
                for key, value in temp_result.items()
                if key in {"source", "path", "device", "warning", "attempts", "scratchpad"}
            }
            self.last_error = ""
            _write_text(CUR_TEMP_PATH, str(temp))
            if self.sensor_failure_active:
                self.append_event("sensor_recovered", "info", now, {"temp_milli_c": temp})
                self.sensor_failure_active = False
        else:
            error = str(temp_result.get("error") or "DS18B20 read failed")
            self.last_error = error
            if not self.sensor_failure_active:
                detail = {
                    "error": error,
                    "helper_code": temp_result.get("code"),
                    "helper_attempts": temp_result.get("attempts"),
                    "helper_returncode": temp_result.get("returncode"),
                    "scratchpad": temp_result.get("scratchpad"),
                    "source": temp_result.get("source", "helper"),
                }
                detail = {key: value for key, value in detail.items() if value is not None}
                self.append_event("sensor_read_failed", "warning", now, detail)
                self.sensor_failure_active = True

        desired_relay, desired_alarm, mode_source = self.desired_output_states()
        needs_output = (
            (desired_relay is not None and desired_relay != self.relay_on)
            or (desired_alarm is not None and desired_alarm != self.alarm_on)
        )
        if needs_output:
            if self.control_allowed():
                result = self.set_outputs(
                    fan_on=desired_relay,
                    alarm_on=desired_alarm,
                    reason="auto" if mode_source == "auto" else "manual",
                )
                if result.get("ok"):
                    if desired_relay is not None:
                        self.relay_on = desired_relay
                    if desired_alarm is not None:
                        self.alarm_on = desired_alarm
                    self.append_event(
                        "relay_auto_action" if mode_source == "auto" else "relay_manual_action",
                        "info",
                        now,
                        {"relay_on": self.relay_on, "alarm_on": self.alarm_on, "mode": mode_source, "result": result},
                    )
                else:
                    self.last_error = str(result.get("error") or "set output failed")

        self.update_threshold_events(now)
        _write_text(TEMP_MONITOR_STATUS_PATH, str(__import__("os").getpid()))
        self.write_relay_state(mode_source)
        return self.write_state(running=True)

    def read_temperature(self) -> dict[str, Any]:
        override = _read_int_file(OVERRIDE_TEMP_PATH)
        if override is not None:
            return {"ok": True, "temp_milli_c": override, "source": "override_temp"}
        reader = str(getattr(self.monitor_config, "temp_reader", "auto") or "auto").strip().lower()
        if reader not in {"auto", "kernel", "helper"}:
            reader = "auto"
        if reader in {"auto", "kernel"}:
            kernel_result = self.read_kernel_w1_temperature()
            if kernel_result.get("ok") is True:
                return kernel_result
            if reader == "kernel":
                return kernel_result
        helper = Path(self.monitor_config.helper_path)
        if not helper.exists():
            if self.last_temp_milli_c is not None:
                return {"ok": True, "temp_milli_c": self.last_temp_milli_c, "source": "compat_file", "warning": "helper_missing"}
            return {"ok": False, "error": f"helper missing: {helper}"}
        argv = [str(helper), "read-temp", "--ds-gpio", str(self.monitor_config.ds18b20_gpio)]
        try:
            completed = subprocess.run(
                argv,
                check=False,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=max(2.0, min(float(self.config.runtime.command_timeout_sec or 5.0), 15.0)),
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return {"ok": False, "error": str(exc), "argv": argv}
        try:
            payload = json.loads(completed.stdout.strip() or "{}")
        except json.JSONDecodeError:
            payload = {"ok": False, "error": completed.stdout.strip() or completed.stderr.strip()}
        if completed.returncode != 0 and payload.get("ok") is not True:
            payload.setdefault("error", completed.stderr.strip() or "helper read-temp failed")
        payload["argv"] = argv
        payload["returncode"] = completed.returncode
        payload.setdefault("source", "helper")
        return payload

    def read_kernel_w1_temperature(self) -> dict[str, Any]:
        pattern = str(getattr(self.monitor_config, "kernel_w1_glob", "/sys/bus/w1/devices/28-*") or "")
        if not pattern.startswith("/"):
            return {"ok": False, "error": "kernel_w1_glob must be an absolute glob", "source": "kernel_w1"}
        devices = [Path(item) for item in sorted(glob(pattern)) if Path(item).is_dir()]
        if not devices:
            return {"ok": False, "error": f"kernel 1-Wire DS18B20 device not found: {pattern}", "source": "kernel_w1"}
        errors: list[str] = []
        for device in devices:
            temp_path = device / "temperature"
            if temp_path.exists():
                try:
                    temp = int(temp_path.read_text(encoding="utf-8", errors="replace").strip())
                except (OSError, ValueError) as exc:
                    errors.append(f"{temp_path}: {exc}")
                else:
                    return {
                        "ok": True,
                        "temp_milli_c": temp,
                        "source": "kernel_w1",
                        "device": device.name,
                        "path": str(temp_path),
                    }
            slave_path = device / "w1_slave"
            if not slave_path.exists():
                errors.append(f"{device}: no temperature or w1_slave file")
                continue
            try:
                lines = slave_path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError as exc:
                errors.append(f"{slave_path}: {exc}")
                continue
            if len(lines) < 2 or not lines[0].strip().endswith("YES"):
                errors.append(f"{slave_path}: crc failed")
                continue
            marker = "t="
            pos = lines[1].rfind(marker)
            if pos < 0:
                errors.append(f"{slave_path}: missing temperature")
                continue
            try:
                temp = int(lines[1][pos + len(marker) :].strip())
            except ValueError as exc:
                errors.append(f"{slave_path}: {exc}")
                continue
            return {
                "ok": True,
                "temp_milli_c": temp,
                "source": "kernel_w1",
                "device": device.name,
                "path": str(slave_path),
            }
        return {
            "ok": False,
            "error": "; ".join(errors) if errors else f"kernel 1-Wire read failed: {pattern}",
            "source": "kernel_w1",
        }

    def desired_output_states(self) -> tuple[bool | None, bool | None, str]:
        fan_override = _read_int_file(OVERRIDE_FAN_PATH)
        alarm_override = _read_int_file(OVERRIDE_ALARM_PATH)
        runtime_mode = _read_text_file(OVERRIDE_MODE_PATH).lower()
        mode = runtime_mode if runtime_mode in {"auto", "manual"} else str(self.monitor_config.mode or "auto").lower()
        if mode == "manual":
            fan = bool(fan_override) if fan_override in {0, 1} else self.relay_on
            alarm = bool(alarm_override) if alarm_override in {0, 1} else self.alarm_on
            return fan, alarm, "manual"
        temp = self.last_temp_milli_c
        if not isinstance(temp, int):
            return None, None, "auto"
        fan = self.threshold_state(
            temp,
            int(self.monitor_config.fan_on_temp_milli_c),
            int(self.monitor_config.fan_off_temp_milli_c),
            self.relay_on,
        )
        alarm = self.threshold_state(
            temp,
            int(getattr(self.monitor_config, "alarm_on_temp_milli_c", self.monitor_config.fan_on_temp_milli_c)),
            int(getattr(self.monitor_config, "alarm_off_temp_milli_c", self.monitor_config.fan_off_temp_milli_c)),
            self.alarm_on,
        )
        return fan, alarm, "auto"

    @staticmethod
    def threshold_state(temp: int, on_threshold: int, off_threshold: int, current: bool) -> bool:
        if temp > on_threshold:
            return True
        if temp < off_threshold:
            return False
        return current

    def control_allowed(self) -> bool:
        return bool(self.monitor_config.control_enabled) and not bool(self.config.runtime.dry_run)

    def set_outputs(
        self,
        fan_on: bool | None = None,
        alarm_on: bool | None = None,
        reason: str = "manual",
    ) -> dict[str, Any]:
        if not self.control_allowed():
            return {
                "ok": False,
                "error": "hardware control requires hardware_monitor.control_enabled=true and runtime.dry_run=false",
                "dry_run": bool(self.config.runtime.dry_run),
                "control_enabled": bool(self.monitor_config.control_enabled),
            }
        helper = Path(self.monitor_config.helper_path)
        if not helper.exists():
            return {"ok": False, "error": f"helper missing: {helper}"}
        commands = []
        if fan_on is not None:
            commands.append(
                [str(helper), "set-relay", "--relay-gpio", str(self.monitor_config.relay_gpio), "--value", "1" if fan_on else "0"]
            )
        if alarm_on is not None:
            alarm_gpio = int(getattr(self.monitor_config, "alarm_gpio", self.monitor_config.led_gpio))
            commands.append([str(helper), "set-led", "--led-gpio", str(alarm_gpio), "--value", "1" if alarm_on else "0"])
        results = [self.run_helper(argv) for argv in commands]
        ok = all(item.get("ok") for item in results)
        return {
            "ok": ok,
            "relay_on": self.relay_on if fan_on is None else fan_on,
            "fan_on": self.relay_on if fan_on is None else fan_on,
            "alarm_on": self.alarm_on if alarm_on is None else alarm_on,
            "reason": reason,
            "results": results,
        }

    def run_helper(self, argv: list[str]) -> dict[str, Any]:
        try:
            completed = subprocess.run(
                argv,
                check=False,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=max(2.0, min(float(self.config.runtime.command_timeout_sec or 5.0), 15.0)),
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return {"ok": False, "error": str(exc), "argv": argv}
        try:
            payload = json.loads(completed.stdout.strip() or "{}")
        except json.JSONDecodeError:
            payload = {"ok": False, "error": completed.stdout.strip() or completed.stderr.strip()}
        payload["argv"] = argv
        payload["returncode"] = completed.returncode
        if completed.returncode != 0:
            payload["ok"] = False
        return payload

    def update_threshold_events(self, now: float) -> None:
        temp = self.last_temp_milli_c
        if not isinstance(temp, int):
            return
        fan_threshold = int(self.monitor_config.fan_on_temp_milli_c)
        alarm_threshold = int(getattr(self.monitor_config, "alarm_on_temp_milli_c", fan_threshold))
        if temp > fan_threshold and not self.overheat_active:
            self.append_event("fan_temperature_high", "warning", now, {"temp_milli_c": temp, "threshold_milli_c": fan_threshold})
            self.overheat_active = True
        elif temp < int(self.monitor_config.fan_off_temp_milli_c) and self.overheat_active:
            self.append_event("fan_temperature_recovered", "info", now, {"temp_milli_c": temp, "threshold_milli_c": fan_threshold})
            self.overheat_active = False
        if temp > alarm_threshold and not self.alarm_overheat_active:
            self.append_event("alarm_temperature_high", "warning", now, {"temp_milli_c": temp, "threshold_milli_c": alarm_threshold})
            self.alarm_overheat_active = True
        elif temp < int(getattr(self.monitor_config, "alarm_off_temp_milli_c", self.monitor_config.fan_off_temp_milli_c)) and self.alarm_overheat_active:
            self.append_event("alarm_temperature_recovered", "info", now, {"temp_milli_c": temp, "threshold_milli_c": alarm_threshold})
            self.alarm_overheat_active = False

    def write_relay_state(self, mode_source: str) -> None:
        payload = {
            "fan": "on" if self.relay_on else "off",
            "alarm": "on" if self.alarm_on else "off",
            "mode": {"fan": mode_source, "alarm": mode_source},
        }
        _write_text(RELAY_STATE_PATH, json.dumps(payload, ensure_ascii=False, sort_keys=True))

    def append_event(self, event_type: str, severity: str, timestamp: float, extra: dict[str, Any] | None = None) -> None:
        event = {
            "event_id": "hardware-%s-%d" % (event_type, int(timestamp * 1000)),
            "type": event_type,
            "severity": severity,
            "timestamp": timestamp,
            "temp_milli_c": self.last_temp_milli_c,
            "relay_on": self.relay_on,
            "fan_on": self.relay_on,
            "alarm_on": self.alarm_on,
            "mode": self.monitor_config.mode,
            "message": self.event_message(event_type),
            "notified": False,
        }
        event.update(extra or {})
        append_jsonl_rotating(self.monitor_config.events_path, event)
        self.events_total += 1
        logging.info("hardware monitor event type=%s temp=%s relay=%s", event_type, self.last_temp_milli_c, self.relay_on)

    @staticmethod
    def event_message(event_type: str) -> str:
        return {
            "temperature_high": "DS18B20 temperature is above alarm threshold",
            "temperature_recovered": "DS18B20 temperature recovered below alarm threshold",
            "fan_temperature_high": "DS18B20 temperature is above fan threshold",
            "fan_temperature_recovered": "DS18B20 temperature recovered below fan threshold",
            "alarm_temperature_high": "DS18B20 temperature is above alarm threshold",
            "alarm_temperature_recovered": "DS18B20 temperature recovered below alarm threshold",
            "sensor_read_failed": "DS18B20 temperature read failed",
            "sensor_recovered": "DS18B20 temperature read recovered",
            "relay_auto_action": "Relay/fan auto state changed",
            "relay_manual_action": "Relay/fan manual state changed",
        }.get(event_type, event_type)

    def write_state(self, running: bool) -> dict[str, Any]:
        temp = self.last_temp_milli_c
        relay_state = _read_relay_state()
        runtime_mode = _read_text_file(OVERRIDE_MODE_PATH).lower()
        effective_mode = runtime_mode if runtime_mode in {"auto", "manual"} else self.monitor_config.mode
        status = {
            "enabled": bool(self.monitor_config.enabled),
            "running": bool(running and self.monitor_config.enabled),
            "generated_at": time.time(),
            "poll_interval_sec": float(self.monitor_config.poll_interval_sec or 5.0),
            "ds18b20_gpio": int(self.monitor_config.ds18b20_gpio),
            "relay_gpio": int(self.monitor_config.relay_gpio),
            "led_gpio": int(self.monitor_config.led_gpio),
            "alarm_gpio": int(getattr(self.monitor_config, "alarm_gpio", self.monitor_config.led_gpio)),
            "fan_on_temp_milli_c": int(self.monitor_config.fan_on_temp_milli_c),
            "fan_off_temp_milli_c": int(self.monitor_config.fan_off_temp_milli_c),
            "alarm_on_temp_milli_c": int(getattr(self.monitor_config, "alarm_on_temp_milli_c", self.monitor_config.fan_on_temp_milli_c)),
            "alarm_off_temp_milli_c": int(getattr(self.monitor_config, "alarm_off_temp_milli_c", self.monitor_config.fan_off_temp_milli_c)),
            "control_enabled": bool(self.monitor_config.control_enabled),
            "control_effective": self.control_allowed(),
            "dry_run": bool(self.config.runtime.dry_run),
            "mode": effective_mode,
            "configured_mode": self.monitor_config.mode,
            "helper_path": self.monitor_config.helper_path,
            "helper_exists": Path(self.monitor_config.helper_path).exists(),
            "temp_reader": getattr(self.monitor_config, "temp_reader", "auto"),
            "kernel_w1_glob": getattr(self.monitor_config, "kernel_w1_glob", "/sys/bus/w1/devices/28-*"),
            "temp_source": self.last_temp_source,
            "temp_detail": self.last_temp_detail,
            "state_path": self.monitor_config.state_path,
            "events_path": self.monitor_config.events_path,
            "temp_milli_c": temp,
            "temp_c": round(temp / 1000.0, 3) if isinstance(temp, int) else None,
            "relay_on": self.relay_on,
            "fan_on": self.relay_on,
            "alarm_on": self.alarm_on,
            "relay_state": relay_state,
            "overheat_active": self.overheat_active,
            "fan_overheat_active": self.overheat_active,
            "alarm_overheat_active": self.alarm_overheat_active,
            "sensor_failure_active": self.sensor_failure_active,
            "last_error": self.last_error,
            "events_total": self.events_total,
            "compat_files": {
                "cur_temp": CUR_TEMP_PATH,
                "relay_state": RELAY_STATE_PATH,
                "temp_monitor_status": TEMP_MONITOR_STATUS_PATH,
                "override_fan": OVERRIDE_FAN_PATH,
                "override_alarm": OVERRIDE_ALARM_PATH,
                "override_mode": OVERRIDE_MODE_PATH,
                "override_temp": OVERRIDE_TEMP_PATH,
            },
            "recent_events": read_hardware_events(self.monitor_config, limit=10),
        }
        write_json_atomic(self.monitor_config.state_path, status)
        return status
