# 移植与运行说明（公开脱敏版）

本项目面向久久派 2K0300 / LoongArch64 平台，完成 OpenWrt 24.10 / Linux 6.12 基线系统移植验证，并在应用层提供智能网关 Edge 功能。

## 已验证能力

- OpenWrt 24.10 / Linux 6.12 可在 2K0300 开发板启动运行。
- eMMC 持久化启动和 rootfs/overlay 可用。
- 千兆以太网 WAN、双频（2.4GHz/5GHz）WiFi AP、DHCP/NAT 和 LuCI 管理可用。
- 板端 edge-agent 可随系统启动，提供状态采集、命令白名单、设备监测和外拓硬件联动。
- 虚拟机侧可运行 MQTT Broker、OpenClaw MCP Server 和 IM/QQBot adapter。
- 外拓硬件验证包括 DS18B20、风扇继电器和报警灯继电器。

## 公开仓库说明

为保护实验环境隐私，公开仓库中的说明文档使用 RFC 5737 文档地址作为示例：

- `192.0.2.10`：示例开发板地址。
- `192.0.2.20`：示例虚拟机 / MQTT / OpenClaw 服务端地址。
- `192.0.2.123`：示例客户端地址。

实际部署时请根据自己的网络环境修改 `app-layer/config/*.json` 和脚本中的环境变量。

## 安全边界

- 默认不上传真实 Token、AppSecret、OpenClaw local config、QQBot target、MAC、设备主机名或实验室路径。
- 默认不执行自动拉黑、断网等网络控制动作。
- GPIO 真实控制需要显式启用 `control_enabled=true` 且 `runtime.dry_run=false`。
