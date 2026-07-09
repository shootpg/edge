from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from .__main__ import load_config
from .mqtt_client import publish_command
from .parser import validate_command

PROTOCOL_VERSION = "2024-11-05"


TOOLS: list[dict[str, Any]] = [
    {
        "name": "smart_gateway_status",
        "description": "Query a full 智能网关 Edge report. Preserve all sections in the answer: WAN, WiFi clients, traffic, blacklist, IoT summary, latest sensors, alerts, device online/offline monitor with online durations, and recent command logs.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "include_commands": {
                    "type": "boolean",
                    "description": "Include OpenWrt command probes such as ifstatus, iwinfo, and ethtool.",
                    "default": True,
                }
            },
        },
    },
    {
        "name": "smart_gateway_app_status",
        "description": "Query 智能网关 Edge application-layer status only: blacklist, IoT summary, latest sensors, alert records, device online/offline monitor with online durations, and recent operation logs.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {
                    "type": "integer",
                    "description": "Maximum rows for sensors, alerts, and logs.",
                    "default": 8,
                    "minimum": 1,
                    "maximum": 50,
                }
            },
        },
    },
    {
        "name": "smart_gateway_cpu_status",
        "description": "Query current 智能网关 Edge board CPU usage, load average, memory, uptime, and top CPU processes.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "sample_sec": {
                    "type": "number",
                    "description": "CPU sampling window in seconds.",
                    "default": 0.5,
                    "minimum": 0.1,
                    "maximum": 5.0,
                },
                "process_limit": {
                    "type": "integer",
                    "description": "Number of top CPU processes to include.",
                    "default": 5,
                    "minimum": 0,
                    "maximum": 20,
                },
            },
        },
    },
    {
        "name": "smart_gateway_list_clients",
        "description": "List current WiFi/LAN clients known by the 2K0300 gateway.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "smart_gateway_device_offline_events",
        "description": "List recent 智能网关 Edge device online/offline alert events.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {
                    "type": "integer",
                    "description": "Maximum offline alert events to return.",
                    "default": 8,
                    "minimum": 1,
                    "maximum": 100,
                }
            },
        },
    },
    {
        "name": "smart_gateway_device_monitor_status",
        "description": "Show current 智能网关 Edge device monitor status, including online devices, online_since, online duration, offline devices, and recent online/offline events.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {
                    "type": "integer",
                    "description": "Maximum recent online/offline events to include.",
                    "default": 8,
                    "minimum": 1,
                    "maximum": 100,
                }
            },
        },
    },
    {
        "name": "smart_gateway_hardware_status",
        "description": "Show 智能网关 Edge external hardware status: DS18B20 temperature, fan/relay/alarm state, mode, thresholds, helper/process state, and recent hardware events.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {
                    "type": "integer",
                    "description": "Maximum recent hardware events to include.",
                    "default": 8,
                    "minimum": 1,
                    "maximum": 100,
                }
            },
        },
    },
    {
        "name": "smart_gateway_hardware_events",
        "description": "List recent 智能网关 Edge external hardware events such as high temperature, recovery, DS18B20 read failure, and relay/fan actions.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {
                    "type": "integer",
                    "description": "Maximum hardware events to return.",
                    "default": 8,
                    "minimum": 1,
                    "maximum": 100,
                }
            },
        },
    },
    {
        "name": "smart_gateway_set_hardware_output",
        "description": "Optionally set the 智能网关 Edge fan or alarm-light relay output. The board refuses this unless hardware control is explicitly enabled and dry_run is false.",
        "inputSchema": {
            "type": "object",
            "required": ["on"],
            "properties": {
                "target": {
                    "type": "string",
                    "enum": ["fan", "alarm"],
                    "default": "fan",
                    "description": "Output target: fan uses J2-5/relay_gpio, alarm uses J2-7/alarm_gpio.",
                },
                "on": {
                    "type": "boolean",
                    "description": "true turns the selected output on, false turns it off.",
                }
            },
        },
    },
    {
        "name": "smart_gateway_set_hardware_monitor",
        "description": "Configure 智能网关 Edge external hardware monitoring. Can enable/disable read-only monitoring, switch auto/manual mode, or toggle the separate hardware-control permission.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "enabled": {
                    "type": "boolean",
                    "description": "Enable or disable DS18B20 hardware monitoring.",
                },
                "mode": {
                    "type": "string",
                    "enum": ["auto", "manual"],
                    "description": "Fan and alarm relay mode.",
                },
                "control_enabled": {
                    "type": "boolean",
                    "description": "Allow real GPIO output control. Board still also requires runtime.dry_run=false.",
                },
                "temp_reader": {
                    "type": "string",
                    "enum": ["auto", "kernel", "helper"],
                    "description": "Temperature reader. auto prefers kernel 1-Wire sysfs and falls back to the helper.",
                },
                "fan_on_temp_milli_c": {
                    "type": "integer",
                    "minimum": -55000,
                    "maximum": 125000,
                    "description": "Fan threshold in milli-Celsius. Above this value turns the fan relay on.",
                },
                "fan_off_temp_milli_c": {
                    "type": "integer",
                    "minimum": -55000,
                    "maximum": 125000,
                    "description": "Fan off threshold in milli-Celsius. Set equal to fan_on_temp_milli_c for single-threshold mode.",
                },
                "alarm_on_temp_milli_c": {
                    "type": "integer",
                    "minimum": -55000,
                    "maximum": 125000,
                    "description": "Alarm-light threshold in milli-Celsius. Above this value turns J2-7 on.",
                },
                "alarm_off_temp_milli_c": {
                    "type": "integer",
                    "minimum": -55000,
                    "maximum": 125000,
                    "description": "Alarm-light off threshold in milli-Celsius. Set equal to alarm_on_temp_milli_c for single-threshold mode.",
                },
            },
        },
    },
    {
        "name": "smart_gateway_network_audit",
        "description": "Run a read-only network audit on the 2K0300 gateway.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "smart_gateway_block_ip",
        "description": "Block a LAN client IP through the edge-agent whitelist dispatcher. Honors board dry_run mode.",
        "inputSchema": {
            "type": "object",
            "required": ["ip"],
            "properties": {
                "ip": {
                    "type": "string",
                    "description": "LAN client IPv4 address, e.g. 192.0.2.123.",
                }
            },
        },
    },
    {
        "name": "smart_gateway_unblock_ip",
        "description": "Unblock a LAN client IP through the edge-agent whitelist dispatcher.",
        "inputSchema": {
            "type": "object",
            "required": ["ip"],
            "properties": {
                "ip": {
                    "type": "string",
                    "description": "LAN client IPv4 address, e.g. 192.0.2.123.",
                }
            },
        },
    },
    {
        "name": "smart_gateway_disconnect_wifi",
        "description": "Disconnect/deauth a WiFi client by LAN IP. This kicks the device off WiFi temporarily, unlike block_ip which only blocks Internet forwarding.",
        "inputSchema": {
            "type": "object",
            "required": ["ip"],
            "properties": {
                "ip": {
                    "type": "string",
                    "description": "LAN client IPv4 address, e.g. 192.0.2.123.",
                },
                "ban_time": {
                    "type": "integer",
                    "description": "Temporary hostapd ban time, matching LuCI network.js disconnectClient().",
                    "default": 60000,
                    "minimum": 1,
                    "maximum": 86400000,
                },
            },
        },
    },
]

TOOL_TO_COMMAND = {
    "smart_gateway_status": "status",
    "smart_gateway_app_status": "app_status",
    "smart_gateway_cpu_status": "cpu_status",
    "smart_gateway_list_clients": "list_clients",
    "smart_gateway_device_offline_events": "list_device_events",
    "smart_gateway_device_monitor_status": "device_monitor_status",
    "smart_gateway_hardware_status": "hardware_status",
    "smart_gateway_hardware_events": "list_hardware_events",
    "smart_gateway_set_hardware_output": "set_hardware_output",
    "smart_gateway_set_hardware_monitor": "set_hardware_monitor",
    "smart_gateway_network_audit": "network_audit",
    "smart_gateway_block_ip": "block_ip",
    "smart_gateway_unblock_ip": "unblock_ip",
    "smart_gateway_disconnect_wifi": "disconnect_wifi",
}


def _response_data(response: dict[str, Any]) -> dict[str, Any]:
    data = response.get("data")
    return data if isinstance(data, dict) else {}


def _client_rows(response: dict[str, Any]) -> list[dict[str, Any]]:
    data = _response_data(response)
    clients = data.get("clients")
    return clients if isinstance(clients, list) else []


def _fmt_rate(value: Any) -> str:
    if isinstance(value, (int, float)) and value > 0:
        return f"{value:.1f} Mbps"
    return "-"


def _fmt_bytes(value: Any) -> str:
    try:
        number = float(value or 0)
    except (TypeError, ValueError):
        number = 0
    for unit in ("B", "KB", "MB", "GB"):
        if number < 1024 or unit == "GB":
            return f"{number:.0f}{unit}" if unit == "B" else f"{number:.1f}{unit}"
        number /= 1024
    return f"{number:.1f}GB"


def _fmt_pct(value: Any) -> str:
    if isinstance(value, (int, float)):
        return f"{float(value):.1f}%"
    return "-"


def _fmt_duration(seconds: Any) -> str:
    try:
        total = int(float(seconds or 0))
    except (TypeError, ValueError):
        total = 0
    hours, rem = divmod(total, 3600)
    minutes, _ = divmod(rem, 60)
    if hours:
        return f"约 {hours}.{int(minutes / 6)} 小时"
    if minutes:
        return f"约 {minutes} 分钟"
    return f"{total} 秒"


def _load_probe_json(data: dict[str, Any], name: str) -> dict[str, Any]:
    raw = ((data.get("openwrt") or {}).get(name) or {}).get("stdout")
    if not isinstance(raw, str) or not raw.strip():
        return {}
    try:
        decoded = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return decoded if isinstance(decoded, dict) else {}


def _stdout(data: dict[str, Any], name: str) -> str:
    value = ((data.get("openwrt") or {}).get(name) or {}).get("stdout")
    return value if isinstance(value, str) else ""


def _first_ipv4(iface: dict[str, Any]) -> str:
    addrs = iface.get("ipv4-address")
    if isinstance(addrs, list) and addrs:
        first = addrs[0] if isinstance(addrs[0], dict) else {}
        if first.get("address"):
            return f"{first.get('address')}/{first.get('mask', '-')}"
    return "-"


def _default_gateway(iface: dict[str, Any]) -> str:
    for route in iface.get("route") or []:
        if isinstance(route, dict) and (route.get("target") == "0.0.0.0" or route.get("mask") == 0):
            return str(route.get("nexthop") or "-")
    return "-"


def _dns_servers(iface: dict[str, Any]) -> str:
    servers = iface.get("dns-server")
    if isinstance(servers, list) and servers:
        return ", ".join(str(item) for item in servers)
    return "-"


def _eth_summary(data: dict[str, Any]) -> str:
    text = _stdout(data, "ethtool_eth")
    speed = duplex = link = "-"
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line.startswith("Speed:"):
            speed = line.split(":", 1)[1].strip()
        elif line.startswith("Duplex:"):
            duplex = line.split(":", 1)[1].strip()
        elif line.startswith("Link detected:"):
            link = line.split(":", 1)[1].strip()
    speed = speed.replace("Mb/s", "Mbps")
    duplex = "全双工" if duplex.lower() == "full" else ("半双工" if duplex.lower() == "half" else duplex)
    link = "正常" if link.lower() == "yes" else link
    return f"{speed} {duplex} / 链路 {link}"


def _interface_stats(data: dict[str, Any], name: str) -> tuple[str, str]:
    interfaces = ((data.get("net_dev") or {}).get("interfaces") or {})
    stats = interfaces.get(name) if isinstance(interfaces, dict) else {}
    if not isinstance(stats, dict):
        stats = {}
    return _fmt_bytes(stats.get("rx_bytes")), _fmt_bytes(stats.get("tx_bytes"))


def _lan_warning(data: dict[str, Any]) -> str:
    lan = _load_probe_json(data, "ifstatus_lan")
    errors = lan.get("errors") if isinstance(lan.get("errors"), list) else []
    codes = [
        str(item.get("code"))
        for item in errors
        if isinstance(item, dict) and item.get("code")
    ]
    if lan and not lan.get("up") and codes:
        return (
            f"- LAN 接口状态显示 `up: false` + `{', '.join(codes)}`，"
            "但如果 br-lan/WiFi 仍有流量，通常只是 netifd 管理层状态残留，不一定影响转发。"
        )
    return "- 当前没有发现需要特别关注的 LAN 逻辑状态。"


def format_client_table(response: dict[str, Any]) -> str:
    clients = _client_rows(response)
    if not clients:
        return "当前没有读取到在线或租约客户端。"

    lines = [
        "| IP | MAC | 主机名 | 信号 | RX | TX | 控制状态 |",
        "|---|---|---|---:|---:|---:|---|",
    ]
    for client in clients:
        lines.append(
            "| `{ip}` | `{mac}` | {host} | {signal} | {rx} | {tx} | {state} |".format(
                ip=client.get("ip") or "-",
                mac=client.get("mac") or "-",
                host=client.get("hostname") or "-",
                signal=("%s dBm" % client.get("signal")) if client.get("signal") is not None else "-",
                rx=_fmt_rate(client.get("rx_rate_mbps")),
                tx=_fmt_rate(client.get("tx_rate_mbps")),
                state=client.get("control_state") or ("禁止上网" if client.get("blocked") else "正常"),
            )
        )
    return "\n".join(["当前接入设备：", "", *lines])


def format_blacklist(app_response: dict[str, Any]) -> str:
    blacklist = (_response_data(app_response).get("blacklist") or {})
    if not isinstance(blacklist, dict) or not blacklist:
        return "当前黑名单为空。"

    lines = [
        "| IP | 状态 | 生效 | 更新时间 |",
        "|---|---|---|---:|",
    ]
    for ip, item in sorted(blacklist.items()):
        item = item if isinstance(item, dict) else {}
        updated_at = item.get("updated_at")
        when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(updated_at)) if isinstance(updated_at, (int, float)) else "-"
        lines.append(
            "| `{}` | {} | {} | {} |".format(
                ip,
                "已禁止上网" if item.get("blocked") else "正常",
                "是" if item.get("effective") else "否",
                when,
            )
        )
    return "\n".join(lines)


def format_iot_summary(app_response: dict[str, Any]) -> str:
    iot = (_response_data(app_response).get("iot") or {})
    counts = iot.get("counts") if isinstance(iot.get("counts"), dict) else {}
    lines = [
        f"- 读数总数：{counts.get('readings', 0)}",
        f"- 传感器数量：{counts.get('sensors', 0)}",
        f"- 告警总数：{counts.get('alerts', 0)}",
    ]
    if iot.get("error"):
        lines.append(f"- 状态：读取失败 `{iot.get('error')}`")
    elif iot.get("db_exists") is False:
        lines.append("- 状态：暂无 IoT 数据库")
    return "\n".join(lines)


def format_sensor_table(app_response: dict[str, Any]) -> str:
    sensors = ((_response_data(app_response).get("iot") or {}).get("sensors") or [])
    if not sensors:
        return "暂无最新传感器数据。"
    lines = [
        "| 传感器 | 当前值 | 滑动平均 | 状态 | 时间 |",
        "|---|---:|---:|---|---:|",
    ]
    for item in sensors[:8]:
        unit = item.get("unit") or ""
        ts = item.get("timestamp")
        when = time.strftime("%H:%M:%S", time.localtime(ts)) if isinstance(ts, (int, float)) else "-"
        lines.append(
            "| `{}` | {:.2f} {} | {:.2f} | {} | {} |".format(
                item.get("sensor_id") or "-",
                float(item.get("cleaned_value") or 0),
                unit,
                float(item.get("avg_value") or 0),
                item.get("alert") or ("噪声" if item.get("noise_flag") else "正常"),
                when,
            )
        )
    return "\n".join(lines)


def format_alert_table(app_response: dict[str, Any]) -> str:
    alerts = ((_response_data(app_response).get("iot") or {}).get("alerts") or [])
    if not alerts:
        return "暂无告警记录。"
    lines = [
        "| 时间 | 传感器 | 告警 | 原始值 | 平均值 |",
        "|---:|---|---|---:|---:|",
    ]
    for item in alerts[:8]:
        ts = item.get("timestamp")
        when = time.strftime("%H:%M:%S", time.localtime(ts)) if isinstance(ts, (int, float)) else "-"
        lines.append(
            "| {} | `{}` | {} | {:.2f} {} | {:.2f} |".format(
                when,
                item.get("sensor_id") or "-",
                item.get("alert") or "-",
                float(item.get("raw_value") or 0),
                item.get("unit") or "",
                float(item.get("avg_value") or 0),
            )
        )
    return "\n".join(lines)


def format_command_log(app_response: dict[str, Any]) -> str:
    commands = _response_data(app_response).get("recent_commands") or []
    if not commands:
        return "暂无最近操作日志。"
    lines = [
        "| 时间 | 操作 | 对象 | 结果 | 模式 | 耗时 |",
        "|---:|---|---|---|---|---:|",
    ]
    for item in list(commands)[-8:][::-1]:
        req = item.get("request") if isinstance(item.get("request"), dict) else {}
        res = item.get("response") if isinstance(item.get("response"), dict) else {}
        args = req.get("args") if isinstance(req.get("args"), dict) else {}
        ts = item.get("logged_at")
        when = time.strftime("%H:%M:%S", time.localtime(ts)) if isinstance(ts, (int, float)) else "-"
        results = (((res.get("data") or {}) if isinstance(res.get("data"), dict) else {}).get("results") or [])
        mode = "真实执行" if any(isinstance(r, dict) and r.get("skipped") is False for r in results) else "模拟/查询"
        lines.append(
            "| {} | `{}` | `{}` | {} | {} | {:.1f} ms |".format(
                when,
                req.get("command") or res.get("command") or "-",
                args.get("ip") or "-",
                "成功" if res.get("ok") else "失败",
                mode,
                float(item.get("duration_ms") or 0),
            )
        )
    return "\n".join(lines)


def format_cpu_status(response: dict[str, Any]) -> str:
    data = _response_data(response)
    aggregate = data.get("aggregate") if isinstance(data.get("aggregate"), dict) else {}
    loadavg = data.get("loadavg") if isinstance(data.get("loadavg"), dict) else {}
    memory = data.get("memory") if isinstance(data.get("memory"), dict) else {}
    uptime = data.get("uptime") if isinstance(data.get("uptime"), dict) else {}
    processes = data.get("top_processes") if isinstance(data.get("top_processes"), list) else []
    lines = [
        "智能网关 Edge CPU 状态：",
        "",
        "- CPU 使用率：{}（采样 {:.2f}s，{} 核）".format(
            _fmt_pct(aggregate.get("usage_pct")),
            float(data.get("sample_sec") or 0),
            data.get("cpu_count") or "-",
        ),
        "- Load Average：{} / {} / {}".format(
            loadavg.get("load1", "-"),
            loadavg.get("load5", "-"),
            loadavg.get("load15", "-"),
        ),
        "- 运行线程：{}".format(loadavg.get("running_threads") or "-"),
        "- 内存：{} / {} 已用（{}）".format(
            _fmt_bytes(memory.get("used_bytes")),
            _fmt_bytes(memory.get("total_bytes")),
            _fmt_pct(memory.get("used_pct")),
        ),
        "- 可用内存：{}".format(_fmt_bytes(memory.get("available_bytes"))),
        "- 运行时间：{}".format(_fmt_duration(uptime.get("uptime_sec"))),
    ]
    if processes:
        lines.extend(["", "高 CPU 进程：", "", "| PID | CPU | RSS | 进程 |", "|---:|---:|---:|---|"])
        for item in processes[:8]:
            cmdline = str(item.get("cmdline") or item.get("name") or "-")
            if len(cmdline) > 80:
                cmdline = cmdline[:77] + "..."
            lines.append(
                "| {} | {} | {} | `{}` |".format(
                    item.get("pid", "-"),
                    _fmt_pct(item.get("cpu_pct")),
                    _fmt_bytes(item.get("rss_bytes")),
                    cmdline.replace("`", "'"),
                )
            )
    return "\n".join(lines)


def format_device_monitor(app_response: dict[str, Any]) -> str:
    monitor = _response_data(app_response).get("device_monitor") or {}
    if not isinstance(monitor, dict):
        monitor = {}
    lines = [
        f"- 状态：{'已启用' if monitor.get('enabled') else '未启用'} / {'运行中' if monitor.get('running') else '未运行'}",
        f"- 宽限时间：{monitor.get('grace_sec', '-')} 秒",
        f"- 轮询间隔：{monitor.get('poll_interval_sec', '-')} 秒",
        f"- 监测范围：{'全部接入设备' if monitor.get('watch_all', True) else '仅 watched_macs'}",
    ]
    targets = monitor.get("notify_targets")
    if isinstance(targets, list) and targets:
        lines.append("- 推送目标：" + ", ".join(str(item) for item in targets))
    devices_text = format_monitor_devices(monitor)
    events_text = format_device_events({"data": {"events": monitor.get("recent_events") or []}})
    return "\n".join(lines + ["", "#### 当前监测设备", devices_text, "", "#### 最近上下线事件", events_text])


def format_monitor_devices(monitor: dict[str, Any]) -> str:
    devices = monitor.get("devices")
    if not isinstance(devices, list) or not devices:
        return "暂无监测设备。"
    generated_at = monitor.get("generated_at")
    now = float(generated_at) if isinstance(generated_at, (int, float)) else time.time()
    lines = [
        "| 状态 | 主机名 | IP | MAC | 上线时间 | 时长 |",
        "|---|---|---|---|---:|---:|",
    ]
    for device in devices[:12]:
        if not isinstance(device, dict):
            continue
        online = bool(device.get("online"))
        online_since = device.get("online_since")
        offline_since = device.get("offline_since")
        if online:
            since_text = time.strftime("%H:%M:%S", time.localtime(online_since)) if isinstance(online_since, (int, float)) else "-"
            duration = device.get("online_duration_sec")
            if not isinstance(duration, (int, float)) and isinstance(online_since, (int, float)):
                duration = max(0.0, now - float(online_since))
            duration_text = _fmt_duration(duration)
        else:
            since_text = "-"
            duration = max(0.0, now - float(offline_since)) if isinstance(offline_since, (int, float)) else None
            duration_text = _fmt_duration(duration) if duration is not None else "-"
        lines.append(
            "| {} | {} | `{}` | `{}` | {} | {} |".format(
                "在线" if online else "离线",
                device.get("hostname") or "-",
                device.get("ip") or "-",
                device.get("mac") or "-",
                since_text,
                duration_text,
            )
        )
    return "\n".join(lines)


def format_device_events(response: dict[str, Any]) -> str:
    data = _response_data(response)
    events = data.get("events")
    if events is None:
        monitor = data.get("device_monitor") if isinstance(data.get("device_monitor"), dict) else {}
        events = monitor.get("recent_events") if isinstance(monitor, dict) else []
    if not isinstance(events, list) or not events:
        return "暂无设备上下线提醒。"
    lines = [
        "| 时间 | 类型 | 主机名 | IP | MAC | 时长 |",
        "|---:|---|---|---|---|---:|",
    ]
    for event in events[:8]:
        if not isinstance(event, dict):
            continue
        device = event.get("device") if isinstance(event.get("device"), dict) else {}
        ts = event.get("timestamp")
        when = time.strftime("%H:%M:%S", time.localtime(ts)) if isinstance(ts, (int, float)) else "-"
        event_type = str(event.get("type") or "")
        type_text = "新接入" if event.get("new_device") else ("上线" if event_type == "device_online" else "离线")
        duration = event.get("offline_duration_sec") if event_type == "device_online" else event.get("online_duration_sec")
        lines.append(
            "| {} | {} | {} | `{}` | `{}` | {} |".format(
                when,
                type_text,
                device.get("hostname") or "-",
                device.get("ip") or "-",
                device.get("mac") or "-",
                _fmt_duration(duration),
            )
        )
    return "\n".join(lines)


def _fmt_temp_milli(value: Any) -> str:
    if isinstance(value, (int, float)):
        return f"{float(value) / 1000.0:.2f} °C"
    return "-"


def format_hardware_status(response: dict[str, Any]) -> str:
    data = _response_data(response)
    monitor = data if data else {}
    if not isinstance(monitor, dict):
        monitor = {}
    lines = [
        "- 状态：{} / {}".format("已启用" if monitor.get("enabled") else "未启用", "运行中" if monitor.get("running") else "未运行"),
        f"- 温度：{_fmt_temp_milli(monitor.get('temp_milli_c'))}",
        "- 温度来源：{}".format(monitor.get("temp_source") or monitor.get("temp_reader") or "-"),
        "- 风扇：{}".format("开启" if monitor.get("relay_on") or monitor.get("fan_on") else "关闭"),
        "- 报警灯：{}".format("开启" if monitor.get("alarm_on") else "关闭"),
        f"- 模式：{monitor.get('mode') or '-'}",
        "- 风扇阈值：{}（高于打开，低于关闭）".format(_fmt_temp_milli(monitor.get("fan_on_temp_milli_c"))),
        "- 报警灯阈值：{}（高于打开，低于关闭）".format(_fmt_temp_milli(monitor.get("alarm_on_temp_milli_c"))),
        "- GPIO：DS18B20={} / 风扇(J2-5)={} / 报警灯(J2-7)={}".format(
            monitor.get("ds18b20_gpio", "-"),
            monitor.get("relay_gpio", "-"),
            monitor.get("alarm_gpio", "-"),
        ),
        "- 控制许可：{}".format("允许真实 GPIO 控制" if monitor.get("control_effective") else "未允许真实 GPIO 控制"),
        "- 读取方式：{} / {}".format(monitor.get("temp_reader") or "auto", monitor.get("kernel_w1_glob") or "-"),
        "- Helper：{}".format("存在" if monitor.get("helper_exists") else "缺失"),
    ]
    if monitor.get("last_error"):
        lines.append(f"- 最近错误：`{monitor.get('last_error')}`")
    events_text = format_hardware_events({"data": {"events": monitor.get("recent_events") or []}})
    return "\n".join(["外拓硬件状态：", "", *lines, "", "最近硬件事件：", "", events_text])


def format_hardware_events(response: dict[str, Any]) -> str:
    data = _response_data(response)
    events = data.get("events")
    if events is None:
        events = data.get("recent_events") if isinstance(data, dict) else []
    if not isinstance(events, list) or not events:
        return "暂无外拓硬件事件。"
    lines = [
        "| 时间 | 类型 | 温度 | 风扇 | 报警灯 | 说明 |",
        "|---:|---|---:|---|---|---|",
    ]
    for event in events[:8]:
        if not isinstance(event, dict):
            continue
        ts = event.get("timestamp")
        when = time.strftime("%H:%M:%S", time.localtime(ts)) if isinstance(ts, (int, float)) else "-"
        lines.append(
            "| {} | {} | {} | {} | {} | {} |".format(
                when,
                event.get("type") or "-",
                _fmt_temp_milli(event.get("temp_milli_c")),
                "开" if event.get("relay_on") else "关",
                "开" if event.get("alarm_on") else "关",
                event.get("message") or "-",
            )
        )
    return "\n".join(lines)


def format_app_status(app_response: dict[str, Any]) -> str:
    return "\n".join(
        [
            "智能网关 Edge 应用层状态如下，请保留所有小节：",
            "",
            "### 黑名单",
            format_blacklist(app_response),
            "",
            "### IoT 数据",
            format_iot_summary(app_response),
            "",
            "### 最新传感器",
            format_sensor_table(app_response),
            "",
            "### 告警记录",
            format_alert_table(app_response),
            "",
            "### 设备上下线提醒",
            format_device_monitor(app_response),
            "",
            "### 外拓硬件",
            format_hardware_status({"data": _response_data(app_response).get("hardware_monitor") or {}}),
            "",
            "### 最近操作日志",
            format_command_log(app_response),
        ]
    )


def format_gateway_status(
    response: dict[str, Any],
    clients_response: dict[str, Any],
    app_response: dict[str, Any] | None = None,
) -> str:
    app_response = app_response or {}
    data = _response_data(response)
    wan = _load_probe_json(data, "ifstatus_wan")
    clients = _client_rows(clients_response)
    thermal = data.get("thermal") if isinstance(data.get("thermal"), list) else []
    temp = "-"
    if thermal:
        temp_value = thermal[0].get("temp_c")
        temp = "%.1f °C" % temp_value if isinstance(temp_value, (int, float)) else "-"

    wan_rx, wan_tx = _interface_stats(data, "eth0")
    lan_rx, lan_tx = _interface_stats(data, "br-lan")
    wifi_rx, wifi_tx = _interface_stats(data, "phy0-ap0")
    status_line = "基本正常" if wan.get("up") else "需要关注"
    text = [
        "请保留以下所有小节，不要省略黑名单、IoT、告警和操作日志：",
        "",
        f"网关 2K0300 (99pai v1.60) 状态{status_line}，以下是概要：",
        "",
        "### WAN 外网",
        f"- IP：`{_first_ipv4(wan)}` · DHCP 获取",
        f"- 网关：`{_default_gateway(wan)}`",
        f"- DNS：`{_dns_servers(wan)}`",
        f"- 链路：**{_eth_summary(data)}**",
        f"- 已在线：{_fmt_duration(wan.get('uptime'))}",
        "",
        "### 温度",
        f"- CPU：**{temp}**",
        "",
        f"### WiFi 客户端 — 已连接 {len([c for c in clients if c.get('online')]) or len(clients)} 台",
        format_client_table(clients_response),
        "",
        "### 流量统计（累计）",
        f"- **WAN (eth0)**：收 {wan_rx} / 发 {wan_tx}",
        f"- **LAN (br-lan)**：收 {lan_rx} / 发 {lan_tx}",
        f"- **WiFi (phy0-ap0)**：收 {wifi_rx} / 发 {wifi_tx}",
        "",
        "### 注意点",
        _lan_warning(data),
        "",
        "### 黑名单",
        format_blacklist(app_response),
        "",
        "### IoT 数据",
        format_iot_summary(app_response),
        "",
        "### 最新传感器",
        format_sensor_table(app_response),
        "",
        "### 告警记录",
        format_alert_table(app_response),
        "",
        "### 设备上下线提醒",
        format_device_monitor(app_response),
        "",
        "### 外拓硬件",
        format_hardware_status({"data": _response_data(app_response).get("hardware_monitor") or {}}),
        "",
        "### 最近操作日志",
        format_command_log(app_response),
        "",
        "说明：`禁止上网/block_ip` 不会让设备离开 WiFi；`断开 WiFi/disconnect_wifi` 才会调用 hostapd 踢下线。",
    ]
    return "\n".join(text)


def read_message() -> tuple[dict[str, Any], str] | None:
    headers: dict[str, str] = {}
    first_line = sys.stdin.buffer.readline()
    if first_line == b"":
        return None
    if first_line.strip().startswith(b"{"):
        return json.loads(first_line.decode("utf-8")), "ndjson"

    key, _, value = first_line.decode("ascii", "replace").partition(":")
    headers[key.lower()] = value.strip()
    while True:
        line = sys.stdin.buffer.readline()
        if line == b"":
            return None
        if line in {b"\r\n", b"\n"}:
            break
        key, _, value = line.decode("ascii", "replace").partition(":")
        headers[key.lower()] = value.strip()

    length = int(headers.get("content-length", "0"))
    if length <= 0:
        return None
    body = sys.stdin.buffer.read(length).decode("utf-8")
    return json.loads(body), "content-length"


def write_message(payload: dict[str, Any], framing: str) -> None:
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if framing == "ndjson":
        sys.stdout.buffer.write(encoded + b"\n")
    else:
        sys.stdout.buffer.write(b"Content-Length: " + str(len(encoded)).encode("ascii") + b"\r\n\r\n")
        sys.stdout.buffer.write(encoded)
    sys.stdout.buffer.flush()


class SmartGatewayEdgeMcpServer:
    def __init__(self, config_path: str, timeout: float) -> None:
        self.config_path = config_path
        self.timeout = timeout

    def run(self) -> int:
        while True:
            packet = read_message()
            if packet is None:
                return 0
            message, framing = packet
            if "id" not in message:
                self.handle_notification(message)
                continue
            response = self.handle_request(message)
            if response is not None:
                write_message(response, framing)

    def handle_notification(self, notification: dict[str, Any]) -> None:
        # OpenClaw sends notifications/initialized after initialize; no reply is expected.
        return None

    def handle_request(self, request: dict[str, Any]) -> dict[str, Any] | None:
        method = request.get("method")
        request_id = request.get("id")
        try:
            if method == "initialize":
                return self.result(
                    request_id,
                    {
                        "protocolVersion": PROTOCOL_VERSION,
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "smart-gateway-edge-mcp", "version": "2026.07.03"},
                    },
                )
            if method == "tools/list":
                return self.result(request_id, {"tools": TOOLS})
            if method == "tools/call":
                return self.result(request_id, self.call_tool(request.get("params", {})))
            if method == "resources/list":
                return self.result(request_id, {"resources": []})
            if method == "prompts/list":
                return self.result(request_id, {"prompts": []})
            if method == "ping":
                return self.result(request_id, {})
            return self.error(request_id, -32601, f"method not found: {method}")
        except Exception as exc:
            return self.error(request_id, -32000, str(exc))

    def call_tool(self, params: dict[str, Any]) -> dict[str, Any]:
        tool_name = str(params.get("name", ""))
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            raise ValueError("tool arguments must be an object")
        if tool_name not in TOOL_TO_COMMAND:
            raise ValueError(f"unknown 智能网关 Edge tool: {tool_name}")

        command = TOOL_TO_COMMAND[tool_name]
        command_args = self.edge_args(command, arguments)
        payload = self.build_payload(command, command_args, tool_name)
        config = load_config(self.config_path)
        response = publish_command(payload, config.get("mqtt", {}), wait_response=True, timeout=self.timeout)
        extra: dict[str, Any] = {}
        if command == "status":
            clients_payload = self.build_payload("list_clients", {}, "smart_gateway_list_clients")
            clients_response = publish_command(
                clients_payload,
                config.get("mqtt", {}),
                wait_response=True,
                timeout=self.timeout,
            )
            app_payload = self.build_payload("app_status", {"limit": 8}, "smart_gateway_app_status")
            app_response = publish_command(
                app_payload,
                config.get("mqtt", {}),
                wait_response=True,
                timeout=self.timeout,
            )
            extra["clients_response"] = clients_response
            extra["app_response"] = app_response
        text = self.format_tool_text(command, payload, response, extra)
        return {
            "content": [{"type": "text", "text": text}],
            "isError": not bool(response and response.get("ok")),
        }

    def edge_args(self, command: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if command == "status":
            return {"include_commands": bool(arguments.get("include_commands", True))}
        if command == "app_status":
            limit = max(1, min(int(arguments.get("limit", 8)), 50))
            return {"limit": limit}
        if command == "cpu_status":
            return {
                "sample_sec": max(0.1, min(float(arguments.get("sample_sec", 0.5)), 5.0)),
                "process_limit": max(0, min(int(arguments.get("process_limit", 5)), 20)),
            }
        if command in {"list_device_events", "device_monitor_status"}:
            limit = max(1, min(int(arguments.get("limit", 8)), 100))
            return {"limit": limit}
        if command in {"hardware_status", "list_hardware_events"}:
            limit = max(1, min(int(arguments.get("limit", 8)), 100))
            return {"limit": limit}
        if command == "set_hardware_output":
            _, safe_args = validate_command(
                command,
                {"target": arguments.get("target") or "fan", "on": bool(arguments.get("on"))},
            )
            return safe_args
        if command == "set_hardware_monitor":
            raw_args = {
                key: arguments[key]
                for key in (
                    "enabled",
                    "mode",
                    "control_enabled",
                    "temp_reader",
                    "fan_on_temp_milli_c",
                    "fan_off_temp_milli_c",
                    "alarm_on_temp_milli_c",
                    "alarm_off_temp_milli_c",
                )
                if key in arguments
            }
            _, safe_args = validate_command(command, raw_args)
            return safe_args
        if command in {"block_ip", "unblock_ip", "disconnect_wifi"}:
            raw_args = {"ip": arguments.get("ip")}
            if command == "disconnect_wifi":
                raw_args["ban_time"] = arguments.get("ban_time", 60)
            _, safe_args = validate_command(command, raw_args)
            return safe_args
        _, safe_args = validate_command(command, {})
        return safe_args

    def build_payload(self, command: str, args: dict[str, Any], tool_name: str) -> dict[str, Any]:
        return {
            "request_id": str(uuid.uuid4()),
            "source": "openclaw-native-mcp",
            "command": command,
            "args": args,
            "created_at": time.time(),
            "openclaw_tool": tool_name,
        }

    def format_tool_text(
        self,
        command: str,
        request: dict[str, Any],
        response: dict[str, Any] | None,
        extra: dict[str, Any] | None = None,
    ) -> str:
        if command == "status":
            return format_gateway_status(
                response or {},
                (extra or {}).get("clients_response") or {},
                (extra or {}).get("app_response") or {},
            )
        if command == "app_status":
            return format_app_status(response or {})
        if command == "cpu_status":
            return format_cpu_status(response or {})
        if command == "list_clients":
            return format_client_table(response or {})
        if command == "list_device_events":
            return "最近设备上下线提醒：\n\n" + format_device_events(response or {})
        if command == "device_monitor_status":
            return "设备监测状态：\n\n" + format_device_monitor({"data": {"device_monitor": _response_data(response or {})}})
        if command == "hardware_status":
            return format_hardware_status(response or {})
        if command == "list_hardware_events":
            return "最近外拓硬件事件：\n\n" + format_hardware_events(response or {})
        if command == "set_hardware_output":
            if not response or not response.get("ok"):
                return "外拓硬件输出被拒绝：{}".format((response or {}).get("error") or "unknown error")
            data = (response or {}).get("data") or {}
            target = data.get("target") or request.get("args", {}).get("target") or "fan"
            target_text = "报警灯" if target == "alarm" else "风扇"
            state = data.get("alarm_on") if target == "alarm" else data.get("fan_on", data.get("relay_on"))
            return "外拓硬件输出命令已提交：{} {}".format(target_text, "开启" if state else "关闭")
        if command == "set_hardware_monitor":
            if not response or not response.get("ok"):
                return "外拓硬件设置失败：{}".format((response or {}).get("error") or "unknown error")
            data = (response or {}).get("data") or {}
            config = data.get("config") if isinstance(data, dict) else {}
            config = config if isinstance(config, dict) else {}
            return (
                "外拓硬件设置已保存，edge-agent 会重启生效。\n\n"
                "- 监测：{}\n"
                "- 模式：{}\n"
                "- 温度读取：{}\n"
                "- 风扇阈值：{}\n"
                "- 报警灯阈值：{}\n"
                "- 真实控制许可：{}\n"
                "- 注意：真实输出还需要 runtime.dry_run=false"
            ).format(
                "启用" if config.get("enabled") else "关闭",
                config.get("mode") or "-",
                config.get("temp_reader") or "auto",
                _fmt_temp_milli(config.get("fan_on_temp_milli_c")),
                _fmt_temp_milli(config.get("alarm_on_temp_milli_c")),
                "允许" if config.get("control_enabled") else "关闭",
            )
        if command == "disconnect_wifi":
            data = (response or {}).get("data") or {}
            return (
                "已执行 WiFi 断开\n\n"
                f"- IP：`{data.get('ip') or request.get('args', {}).get('ip')}`\n"
                f"- MAC：`{data.get('mac') or '-'}`\n"
                f"- 无线接口：`{data.get('wifi_device') or '-'}`\n"
                f"- 临时禁止重连参数：{data.get('ban_time', 60000)}\n\n"
                "说明：这是 hostapd deauth/断开 WiFi；与 `block_ip` 的禁止上网不同。"
            )
        if command == "block_ip":
            ip = request.get("args", {}).get("ip")
            return f"已禁止 `{ip}` 通过网关上网；设备可能仍显示连接 WiFi。若要踢下 WiFi，请使用 `smart_gateway_disconnect_wifi`。"
        if command == "unblock_ip":
            ip = request.get("args", {}).get("ip")
            return f"已解除 `{ip}` 的上网阻断。"

        return json.dumps({"request": request, "response": response}, ensure_ascii=False, indent=2, sort_keys=True)

    @staticmethod
    def result(request_id: Any, result: dict[str, Any]) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    @staticmethod
    def error(request_id: Any, code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="智能网关 Edge MCP server for native OpenClaw")
    parser.add_argument("--config", default="config/openclaw-adapter.local.json")
    parser.add_argument("--timeout", type=float, default=10.0)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not Path(args.config).exists():
        raise SystemExit(f"config not found: {args.config}")
    return SmartGatewayEdgeMcpServer(config_path=args.config, timeout=args.timeout).run()


if __name__ == "__main__":
    raise SystemExit(main())
