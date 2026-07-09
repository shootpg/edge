from __future__ import annotations

import ipaddress
import json
import re
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from typing import Any

COMMAND_CHOICES = {
    "status",
    "cpu_status",
    "app_status",
    "block_ip",
    "unblock_ip",
    "disconnect_wifi",
    "list_clients",
    "list_device_events",
    "device_monitor_status",
    "hardware_status",
    "list_hardware_events",
    "set_hardware_monitor",
    "set_hardware_output",
    "network_audit",
}


@dataclass(frozen=True)
class ParseResult:
    command: str
    args: dict[str, Any]
    parser: dict[str, Any]


def parse_rules(text: str) -> ParseResult:
    normalized = re.sub(r"\s+", " ", text.strip())
    lower_text = normalized.lower()
    ip_match = re.search(r"(?<!\d)(?:\d{1,3}\.){3}\d{1,3}(?!\d)", normalized)
    ip_addr = ""
    if ip_match:
        try:
            ip_addr = str(ipaddress.ip_address(ip_match.group(0)))
        except ValueError as exc:
            raise ValueError(f"invalid IPv4 address in text: {ip_match.group(0)}") from exc

    if (
        any(word in normalized for word in ["断开wifi", "断开 WiFi", "断开无线", "踢下线", "踢掉", "踢出", "deauth"])
        or ("断开" in normalized and "wifi" in lower_text)
        or "disconnect" in lower_text
    ):
        if not ip_addr:
            raise ValueError("disconnect_wifi requires an IPv4 address")
        return _result(
            "disconnect_wifi",
            {"ip": ip_addr, "ban_time": 60000},
            {"intent": "disconnect_wifi", "matched_ip": ip_addr},
        )

    if any(word in normalized for word in ["拉黑", "封禁", "阻断", "禁止", "断网", "屏蔽"]) or "block" in lower_text:
        if not ip_addr:
            raise ValueError("block_ip requires an IPv4 address")
        return _result("block_ip", {"ip": ip_addr}, {"intent": "block_ip", "matched_ip": ip_addr})

    if any(word in normalized for word in ["解除", "恢复", "放行", "解封", "取消拉黑"]) or "unblock" in lower_text:
        if not ip_addr:
            raise ValueError("unblock_ip requires an IPv4 address")
        return _result("unblock_ip", {"ip": ip_addr}, {"intent": "unblock_ip", "matched_ip": ip_addr})

    if any(word in normalized for word in ["在线设备", "接入设备", "客户端", "用户列表", "设备列表"]) or "client" in lower_text:
        return _result("list_clients", {}, {"intent": "list_clients"})

    if (
        any(word in normalized for word in ["cpu", "CPU", "处理器", "负载", "系统负载", "使用率"])
        and any(word in normalized for word in ["查", "查看", "当前", "多少", "状态", "高不高", "占用", "使用率", "负载"])
    ):
        return _result("cpu_status", {"sample_sec": 0.5, "process_limit": 5}, {"intent": "cpu_status"})

    if any(word in normalized for word in ["最近温度告警", "温度告警", "硬件事件", "外设事件", "外拓硬件事件"]):
        return _result("list_hardware_events", {"limit": 8}, {"intent": "list_hardware_events"})

    hardware_words = ["外设", "外拓硬件", "硬件监测", "温度监测", "风机", "风扇", "继电器", "报警灯"]
    is_hardware_text = any(word in normalized for word in hardware_words)
    threshold_match = re.search(r"(?:报警灯阈值|风扇阈值|风机阈值|报警阈值|温度阈值|阈值).*?(-?\d+(?:\.\d+)?)\s*(?:度|℃|°c|c)?", normalized, re.IGNORECASE)
    if (is_hardware_text or "阈值" in normalized) and threshold_match:
        threshold_milli_c = int(round(float(threshold_match.group(1)) * 1000))
        if any(word in normalized for word in ["报警灯", "报警阈值"]):
            threshold_args = {
                "alarm_on_temp_milli_c": threshold_milli_c,
                "alarm_off_temp_milli_c": threshold_milli_c,
            }
            threshold_target = "alarm"
        elif any(word in normalized for word in ["风扇", "风机"]):
            threshold_args = {
                "fan_on_temp_milli_c": threshold_milli_c,
                "fan_off_temp_milli_c": threshold_milli_c,
            }
            threshold_target = "fan"
        else:
            threshold_args = {
                "fan_on_temp_milli_c": threshold_milli_c,
                "fan_off_temp_milli_c": threshold_milli_c,
                "alarm_on_temp_milli_c": threshold_milli_c,
                "alarm_off_temp_milli_c": threshold_milli_c,
            }
            threshold_target = "all"
        return _result(
            "set_hardware_monitor",
            threshold_args,
            {"intent": "set_hardware_threshold", "target": threshold_target, "threshold_milli_c": threshold_milli_c},
        )
    if is_hardware_text and any(word in normalized for word in ["打开报警灯", "开启报警灯", "报警灯打开", "打开报警继电器", "开启报警继电器"]):
        return _result("set_hardware_output", {"target": "alarm", "on": True}, {"intent": "set_hardware_alarm_on"})
    if is_hardware_text and any(word in normalized for word in ["关闭报警灯", "关掉报警灯", "报警灯关闭", "报警灯关", "关闭报警继电器"]):
        return _result("set_hardware_output", {"target": "alarm", "on": False}, {"intent": "set_hardware_alarm_off"})
    if is_hardware_text and any(word in normalized for word in ["打开风机", "开启风机", "打开风扇", "开启风扇", "打开继电器", "开启继电器", "风机打开", "风扇打开", "继电器打开"]):
        return _result("set_hardware_output", {"target": "fan", "on": True}, {"intent": "set_hardware_fan_on"})
    if is_hardware_text and any(word in normalized for word in ["关闭风机", "关掉风机", "关闭风扇", "关掉风扇", "关闭继电器", "关掉继电器", "风机关", "风扇关", "继电器关"]):
        return _result("set_hardware_output", {"target": "fan", "on": False}, {"intent": "set_hardware_fan_off"})
    if is_hardware_text and any(word in normalized for word in ["启用监测", "开启监测", "打开监测", "启用外设", "开启外设", "启用外拓硬件"]):
        return _result("set_hardware_monitor", {"enabled": True}, {"intent": "set_hardware_monitor_enable"})
    if is_hardware_text and any(word in normalized for word in ["关闭监测", "禁用监测", "停止监测", "关闭外设", "禁用外设", "关闭外拓硬件"]):
        return _result("set_hardware_monitor", {"enabled": False}, {"intent": "set_hardware_monitor_disable"})
    if is_hardware_text and any(word in normalized for word in ["自动模式", "切自动", "auto"]):
        return _result("set_hardware_monitor", {"mode": "auto"}, {"intent": "set_hardware_monitor_auto"})
    if is_hardware_text and any(word in normalized for word in ["手动模式", "切手动", "manual"]):
        return _result("set_hardware_monitor", {"mode": "manual"}, {"intent": "set_hardware_monitor_manual"})
    if is_hardware_text and any(word in normalized for word in ["允许硬件控制", "启用硬件控制", "开启硬件控制", "允许真实控制"]):
        return _result("set_hardware_monitor", {"control_enabled": True}, {"intent": "set_hardware_control_enable"})
    if is_hardware_text and any(word in normalized for word in ["关闭硬件控制", "禁用硬件控制", "关闭真实控制"]):
        return _result("set_hardware_monitor", {"control_enabled": False}, {"intent": "set_hardware_control_disable"})

    if any(word in normalized for word in ["查看外设状态", "外设状态", "外拓硬件", "当前温度", "风机状态", "继电器状态", "报警灯状态"]):
        return _result("hardware_status", {"limit": 8}, {"intent": "hardware_status"})

    if any(word in normalized for word in ["在线时长", "上线时间", "设备监测", "监测状态", "上下线状态"]):
        return _result("device_monitor_status", {"limit": 8}, {"intent": "device_monitor_status"})

    if any(word in normalized for word in ["上线提醒", "上下线提醒", "离线提醒", "下线提醒", "异常下线", "上线记录", "离线记录", "下线记录"]):
        return _result("list_device_events", {"limit": 8}, {"intent": "list_device_events"})

    if any(word in normalized for word in ["审计", "诊断", "巡检", "网络检查", "链路检查"]) or "audit" in lower_text:
        return _result("network_audit", {}, {"intent": "network_audit"})

    if any(word in normalized for word in ["黑名单", "iot", "IoT", "传感器", "告警", "操作日志", "应用层"]):
        return _result("app_status", {"limit": 8}, {"intent": "app_status"})

    if any(word in normalized for word in ["状态", "网关", "温度", "流量", "遥测"]) or "status" in lower_text:
        return _result("status", {}, {"intent": "status"})

    raise ValueError("unrecognized instruction; expected status, app status, clients, device offline events, audit, block IP, unblock IP, or disconnect WiFi")


def parse_text(text: str, parser_config: dict[str, Any] | None = None) -> ParseResult:
    config = parser_config or {}
    mode = str(config.get("mode", "rules")).lower()
    if mode == "rules":
        return parse_rules(text)
    if mode != "llm":
        raise ValueError(f"unsupported parser mode: {mode}")

    try:
        return _parse_llm(text, config.get("llm", {}))
    except Exception as exc:
        if config.get("fallback_to_rules", True):
            result = parse_rules(text)
            parser = dict(result.parser)
            parser["fallback"] = {
                "from": "llm",
                "reason": str(exc),
            }
            return ParseResult(result.command, result.args, parser)
        raise


def build_edge_command(
    text: str,
    result: ParseResult,
    event: dict[str, Any] | None = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    source_event = event or {}
    payload: dict[str, Any] = {
        "request_id": request_id or str(uuid.uuid4()),
        "source": "openclaw-adapter",
        "command": result.command,
        "args": result.args,
        "natural_text": text,
        "parser": result.parser,
        "created_at": time.time(),
    }
    meta = {
        key: source_event.get(key)
        for key in ("platform", "conversation_id", "sender", "message_id")
        if source_event.get(key) is not None
    }
    if meta:
        payload["openclaw_event"] = meta
    return payload


def extract_text_from_event(event: dict[str, Any]) -> str:
    for key in ("text", "message", "content"):
        value = event.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    raise ValueError("OpenClaw event JSON must include text, message, or content")


def validate_command(command: str, args: dict[str, Any] | None = None) -> tuple[str, dict[str, Any]]:
    if command not in COMMAND_CHOICES:
        raise ValueError(f"command is not allowed: {command}")
    safe_args = dict(args or {})
    if command in {"block_ip", "unblock_ip", "disconnect_wifi"}:
        ip_value = safe_args.get("ip")
        if not isinstance(ip_value, str):
            raise ValueError(f"{command} requires args.ip")
        safe_args["ip"] = str(ipaddress.ip_address(ip_value))
        if command == "disconnect_wifi":
            safe_args["ban_time"] = max(1, min(int(safe_args.get("ban_time", 60000)), 86400000))
    elif command == "app_status":
        safe_args = {"limit": max(1, min(int(safe_args.get("limit", 8)), 50))}
    elif command == "cpu_status":
        safe_args = {
            "sample_sec": max(0.1, min(float(safe_args.get("sample_sec", 0.5)), 5.0)),
            "process_limit": max(0, min(int(safe_args.get("process_limit", 5)), 20)),
        }
    elif command in {"list_device_events", "list_hardware_events", "hardware_status"}:
        safe_args = {"limit": max(1, min(int(safe_args.get("limit", 8)), 100))}
    elif command == "device_monitor_status":
        safe_args = {"limit": max(1, min(int(safe_args.get("limit", 8)), 100))}
    elif command == "set_hardware_output":
        target = str(safe_args.get("target") or "relay").lower()
        if target not in {"relay", "fan", "alarm"}:
            raise ValueError("set_hardware_output supports target relay/fan/alarm")
        safe_args = {"target": target, "on": bool(safe_args.get("on"))}
    elif command == "set_hardware_monitor":
        cleaned: dict[str, Any] = {}
        if "enabled" in safe_args:
            cleaned["enabled"] = bool(safe_args["enabled"])
        if "control_enabled" in safe_args:
            cleaned["control_enabled"] = bool(safe_args["control_enabled"])
        if "mode" in safe_args:
            mode = str(safe_args["mode"]).lower()
            if mode not in {"auto", "manual"}:
                raise ValueError("set_hardware_monitor mode must be auto or manual")
            cleaned["mode"] = mode
        if "temp_reader" in safe_args:
            reader = str(safe_args["temp_reader"]).lower()
            if reader not in {"auto", "kernel", "helper"}:
                raise ValueError("set_hardware_monitor temp_reader must be auto, kernel, or helper")
            cleaned["temp_reader"] = reader
        for key in (
            "fan_on_temp_milli_c",
            "fan_off_temp_milli_c",
            "alarm_on_temp_milli_c",
            "alarm_off_temp_milli_c",
        ):
            if key in safe_args:
                value = int(safe_args[key])
                if value < -55000 or value > 125000:
                    raise ValueError(f"set_hardware_monitor {key} must be between -55000 and 125000")
                cleaned[key] = value
        if (
            "fan_on_temp_milli_c" in cleaned
            and "fan_off_temp_milli_c" in cleaned
            and int(cleaned["fan_off_temp_milli_c"]) > int(cleaned["fan_on_temp_milli_c"])
        ):
            raise ValueError("set_hardware_monitor fan_off_temp_milli_c must be <= fan_on_temp_milli_c")
        if (
            "alarm_on_temp_milli_c" in cleaned
            and "alarm_off_temp_milli_c" in cleaned
            and int(cleaned["alarm_off_temp_milli_c"]) > int(cleaned["alarm_on_temp_milli_c"])
        ):
            raise ValueError("set_hardware_monitor alarm_off_temp_milli_c must be <= alarm_on_temp_milli_c")
        if not cleaned:
            raise ValueError("set_hardware_monitor requires enabled, control_enabled, mode, temp_reader, or threshold")
        safe_args = cleaned
    else:
        safe_args = {key: value for key, value in safe_args.items() if key == "include_commands"}
    return command, safe_args


def _result(command: str, args: dict[str, Any], meta: dict[str, Any]) -> ParseResult:
    safe_command, safe_args = validate_command(command, args)
    return ParseResult(
        command=safe_command,
        args=safe_args,
        parser={
            "name": "openclaw-rule-parser",
            "ok": True,
            "meta": meta,
        },
    )


def _parse_llm(text: str, llm_config: dict[str, Any]) -> ParseResult:
    endpoint = str(llm_config.get("endpoint", "")).strip()
    if not endpoint:
        raise ValueError("llm.endpoint is empty")

    timeout = float(llm_config.get("timeout_sec", 8.0))
    model = str(llm_config.get("model", ""))
    request_body = {
        "model": model,
        "temperature": 0,
        "messages": [
            {
                "role": "system",
                "content": (
                    "Convert the user's Chinese gateway-management request into JSON only. "
                    "Allowed commands: status, cpu_status, app_status, hardware_status, list_hardware_events, set_hardware_monitor, set_hardware_output, list_clients, list_device_events, network_audit, block_ip, unblock_ip, disconnect_wifi. "
                    "Return exactly {\"command\":\"...\",\"args\":{...},\"confidence\":0.0-1.0}. "
                    "For block_ip/unblock_ip/disconnect_wifi args must include an IPv4 string named ip. "
                    "Never return shell commands."
                ),
            },
            {"role": "user", "content": text},
        ],
    }
    body = json.dumps(request_body).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    api_key = _read_env_key(llm_config)
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    request = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8")
    except urllib.error.URLError as exc:
        raise ValueError(f"LLM request failed: {exc}") from exc

    decoded = json.loads(raw)
    command_json = _extract_llm_json(decoded)
    command, args = validate_command(str(command_json.get("command", "")), command_json.get("args", {}))
    return ParseResult(
        command=command,
        args=args,
        parser={
            "name": "openclaw-llm-parser",
            "ok": True,
            "meta": {
                "model": model,
                "confidence": command_json.get("confidence"),
            },
        },
    )


def _read_env_key(llm_config: dict[str, Any]) -> str:
    env_name = str(llm_config.get("api_key_env", "")).strip()
    if not env_name:
        return ""
    import os

    return os.environ.get(env_name, "")


def _extract_llm_json(decoded: dict[str, Any]) -> dict[str, Any]:
    if isinstance(decoded.get("command"), str):
        return decoded

    choices = decoded.get("choices")
    if isinstance(choices, list) and choices:
        message = choices[0].get("message", {}) if isinstance(choices[0], dict) else {}
        content = message.get("content")
        if isinstance(content, str):
            parsed = json.loads(content)
            if isinstance(parsed, dict):
                return parsed

    output_text = decoded.get("output_text")
    if isinstance(output_text, str):
        parsed = json.loads(output_text)
        if isinstance(parsed, dict):
            return parsed

    raise ValueError("LLM response did not contain command JSON")
