# 智能网关 Edge / Smart Gateway Edge

智能网关 Edge 是一个面向久久派 2K0300 / LoongArch64 平台的智能边缘网关项目。项目完成了 OpenWrt 24.10 / Linux 6.12 的板级移植验证，并在应用层集成网关状态采集、WiFi 终端上下线监测、DS18B20 温度采集、风扇/报警灯继电器联动、LuCI 可视化页面、OpenClaw MCP 工具和 QQBot 主动提醒。

Smart Gateway Edge is an intelligent edge gateway for the 99Pi 2K0300 / LoongArch64 platform. It provides a validated OpenWrt 24.10 / Linux 6.12 baseline and an application layer with gateway telemetry, WiFi client monitoring, DS18B20 temperature sensing, fan/alarm relay control, LuCI UI, OpenClaw MCP tools, and QQBot notifications.

## 项目特点 / Highlights

- OpenWrt 24.10 / Linux 6.12 baseline for 99Pi 2K0300.
- Dual-band WiFi AP gateway baseline with LuCI management.
- Board-side `edge-agent` with whitelist command execution and JSON status APIs.
- Device online/offline event monitoring with safe notification-only behavior.
- DS18B20 temperature monitoring and independent fan/alarm relay thresholds.
- LuCI dashboard for gateway, client, hardware status, thresholds, and control mode.
- OpenClaw MCP tools for natural-language operations.
- QQBot / IM adapter for proactive alerts.
- Safety defaults: monitoring and control are disabled unless explicitly enabled; GPIO control also requires `control_enabled=true` and `runtime.dry_run=false`.

## 仓库结构 / Repository Layout

```text
app-layer/          Board and VM application layer
  edge_agent/       Board-side agent, status, command, device and hardware monitors
  luci/             LuCI status page, menu and ACL
  hardware/         DS18B20, GPIO relay helper and optional 1-Wire glue code
  openclaw_adapter/ OpenClaw MCP server, parser and web config UI
  im_adapter/       QQBot / OneBot notification and command bridge
  scripts/          Board deployment, VM service and demo scripts
  config/           Example and board configuration files
openwrt-package/    OpenWrt package Makefile for the application layer
openwrt-config/     OpenWrt build configuration snapshot
firmware/           Validated baseline firmware image and flashing notes
docs/               Project summary and contest report draft
```

## 快速运行 / Quick Start

### 1. 使用基线固件 / Use the Baseline Firmware

The validated firmware is under:

```text
firmware/2k0300-v160-app-baseline/
```

Important files:

- `v160.itb`: validated FIT boot image.
- `openwrt-2k0300-99pi-v160-app-baseline-rootfs.img.gz`: validated baseline rootfs image.
- `README_FLASH.md`: flashing workflow.
- `SHA256SUMS`: image checksums.

### 2. 部署板端应用层 / Deploy the Board Application Layer

From a Linux host that can reach the board:

```sh
cd app-layer
scripts/deploy_to_board.sh root@192.0.2.10
ssh root@192.0.2.10
/root/app-layer/scripts/install_board_service.sh
/etc/init.d/edge-agent restart
```

Adjust the board IP and MQTT host in `app-layer/config/board-edge-agent.json` when your network differs from the demo environment.

### 3. 启动虚拟机侧服务 / Start VM-Side Services

```sh
cd app-layer
python3 -m pip install --user paho-mqtt amqtt
scripts/run_vm_lan_broker.sh
```

OpenClaw MCP registration and QQBot setup helpers:

```sh
scripts/register_openclaw_mcp.sh
scripts/setup_openclaw_qqbot.sh
scripts/run_im_adapter.sh
```

Do not commit generated local credential files such as `*.local.json`.

### 4. LuCI / OpenClaw / QQBot

- LuCI page: `Status -> 智能网关 Edge`.
- OpenClaw MCP tools expose gateway status, CPU status, device events, hardware status, hardware events, and controlled hardware output.
- QQBot / IM adapter sends proactive notifications for abnormal offline events, temperature alerts, sensor failures, and automatic hardware actions.

## 硬件映射 / Hardware Mapping

Default mapping used by the demo:

| Function | GPIO / Pin |
| --- | --- |
| DS18B20 | GPIO88 |
| Fan relay | GPIO89 / J2-5 |
| Alarm relay | GPIO73 / J2-7 |
| Board LED fallback | GPIO83 |

The relay module used in the demo is high-level triggered. Confirm your wiring before enabling real control.

## 安全说明 / Safety Notes

- Keep `hardware_monitor.enabled=false` and `control_enabled=false` until the wiring is verified.
- Real GPIO output requires `runtime.dry_run=false`.
- Control commands are designed around whitelists and explicit confirmation.
- Alert logic records and notifies events only; it does not automatically blacklist, disconnect, or block network clients.
- Local secrets, tokens and generated `*.local.json` files are intentionally excluded.

## License

Unless otherwise stated, the application-layer code is released under the MIT License. The optional Linux kernel glue file `app-layer/hardware/kernel/edge-w1-gpio-platform.c` is GPL-2.0 as indicated by its SPDX header.
