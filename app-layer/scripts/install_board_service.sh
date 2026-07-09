#!/bin/sh
set -eu

APP_DIR="${APP_DIR:-/root/app-layer}"
CONFIG_DIR="${CONFIG_DIR:-/etc/edge-agent}"
CONFIG_PATH="${CONFIG_PATH:-$CONFIG_DIR/config.json}"
IOT_CONFIG_PATH="${IOT_CONFIG_PATH:-$CONFIG_DIR/iot-engine.json}"
IM_CONFIG_PATH="${IM_CONFIG_PATH:-$CONFIG_DIR/im-adapter.json}"
INIT_PATH="${INIT_PATH:-/etc/init.d/edge-agent}"
IOT_INIT_PATH="${IOT_INIT_PATH:-/etc/init.d/iot-engine}"
IM_INIT_PATH="${IM_INIT_PATH:-/etc/init.d/smart-gateway-im-adapter}"
OLD_IM_INIT_PATH="/etc/init.d/n""nnu-im-adapter"
STATUS_PATH="${STATUS_PATH:-/usr/libexec/edge-agent-status}"
FAST_STATUS_PATH="${FAST_STATUS_PATH:-/usr/libexec/edge-agent-fast-status}"
COMMAND_PATH="${COMMAND_PATH:-/usr/libexec/edge-agent-command}"
IOT_STATUS_PATH="${IOT_STATUS_PATH:-/usr/libexec/edge-agent-iot-status}"
HARDWARE_HELPER_PATH="${HARDWARE_HELPER_PATH:-/usr/bin/edge-hardware-helper}"
TEMP_SERIAL_MONITOR_PATH="${TEMP_SERIAL_MONITOR_PATH:-/usr/bin/edge-temp-serial-monitor}"
EDGE_W1_PLATFORM_MODULE="${EDGE_W1_PLATFORM_MODULE:-edge-w1-gpio-platform.ko}"
ENABLE_KERNEL_W1="${ENABLE_KERNEL_W1:-1}"
INSTALL_EDGE_KMODS="${INSTALL_EDGE_KMODS:-0}"
ENABLE_SERVICE="${ENABLE_SERVICE:-0}"
LUCI_VIEW_DIR="${LUCI_VIEW_DIR:-/www/luci-static/resources/view/status}"
LUCI_MENU_DIR="${LUCI_MENU_DIR:-/usr/share/luci/menu.d}"
LUCI_ACL_DIR="${LUCI_ACL_DIR:-/usr/share/rpcd/acl.d}"

if [ ! -f /etc/openwrt_release ]; then
	echo "This installer is intended to run on OpenWrt." >&2
	exit 1
fi

if [ ! -d "$APP_DIR/edge_agent" ]; then
	echo "edge-agent source not found under $APP_DIR" >&2
	exit 1
fi

mkdir -p "$CONFIG_DIR"
if [ ! -f "$CONFIG_PATH" ]; then
	cp "$APP_DIR/config/board-edge-agent.json" "$CONFIG_PATH"
else
	python3 - "$CONFIG_PATH" <<'PY'
import json
import sys
from pathlib import Path

path = Path(sys.argv[1])
data = json.loads(path.read_text())
runtime = data.setdefault("runtime", {})
runtime.setdefault("telemetry_state_path", "/tmp/edge-agent/telemetry.json")
monitor = data.setdefault("device_monitor", {})
monitor.setdefault("enabled", False)
monitor.setdefault("grace_sec", 90.0)
monitor.setdefault("poll_interval_sec", 30.0)
monitor.setdefault("watch_all", True)
monitor.setdefault("watched_macs", [])
monitor.setdefault("notify_targets", [])
monitor.setdefault("state_path", "/tmp/edge-agent/device-monitor.json")
monitor.setdefault("events_path", "/tmp/edge-agent/device-events.jsonl")
hardware = data.setdefault("hardware_monitor", {})
hardware.setdefault("enabled", False)
hardware.setdefault("poll_interval_sec", 5.0)
hardware.setdefault("ds18b20_gpio", 88)
hardware.setdefault("relay_gpio", 89)
hardware.setdefault("led_gpio", 83)
hardware.setdefault("alarm_gpio", 73)
hardware.setdefault("fan_on_temp_milli_c", 35000)
hardware.setdefault("fan_off_temp_milli_c", 35000)
hardware.setdefault("alarm_on_temp_milli_c", 35000)
hardware.setdefault("alarm_off_temp_milli_c", 35000)
hardware.setdefault("control_enabled", False)
hardware.setdefault("mode", "auto")
hardware.setdefault("temp_reader", "auto")
hardware.setdefault("kernel_w1_glob", "/sys/bus/w1/devices/28-*")
hardware.setdefault("helper_path", "/usr/bin/edge-hardware-helper")
hardware.setdefault("state_path", "/tmp/edge-agent/hardware-status.json")
hardware.setdefault("events_path", "/tmp/edge-agent/hardware-events.jsonl")
path.write_text(json.dumps(data, indent=2, sort_keys=True))
PY
fi
if [ ! -f "$IOT_CONFIG_PATH" ]; then
	cp "$APP_DIR/config/iot-engine.example.json" "$IOT_CONFIG_PATH"
fi
if [ ! -f "$IM_CONFIG_PATH" ]; then
	if [ -f "$APP_DIR/config/im-adapter.local.json" ]; then
		cp "$APP_DIR/config/im-adapter.local.json" "$IM_CONFIG_PATH"
	else
		cp "$APP_DIR/config/im-adapter.example.json" "$IM_CONFIG_PATH"
	fi
fi

cp "$APP_DIR/openwrt/edge-agent.init" "$INIT_PATH"
chmod 0755 "$INIT_PATH"
cp "$APP_DIR/openwrt/iot-engine.init" "$IOT_INIT_PATH"
chmod 0755 "$IOT_INIT_PATH"
cp "$APP_DIR/openwrt/smart-gateway-im-adapter.init" "$IM_INIT_PATH"
chmod 0755 "$IM_INIT_PATH"
if [ "$IM_INIT_PATH" != "$OLD_IM_INIT_PATH" ] && [ -f "$OLD_IM_INIT_PATH" ]; then
	"$OLD_IM_INIT_PATH" stop >/dev/null 2>&1 || true
	"$OLD_IM_INIT_PATH" disable >/dev/null 2>&1 || true
	rm -f "$OLD_IM_INIT_PATH"
fi
cp "$APP_DIR/openwrt/edge-agent-status" "$STATUS_PATH"
chmod 0755 "$STATUS_PATH"
cp "$APP_DIR/openwrt/edge-agent-fast-status" "$FAST_STATUS_PATH"
chmod 0755 "$FAST_STATUS_PATH"
cp "$APP_DIR/openwrt/edge-agent-command" "$COMMAND_PATH"
chmod 0755 "$COMMAND_PATH"
cp "$APP_DIR/openwrt/edge-agent-iot-status" "$IOT_STATUS_PATH"
chmod 0755 "$IOT_STATUS_PATH"
if [ -f "$APP_DIR/hardware/edge-hardware-helper" ]; then
	cp "$APP_DIR/hardware/edge-hardware-helper" "$HARDWARE_HELPER_PATH"
	chmod 0755 "$HARDWARE_HELPER_PATH"
fi
if [ -f "$APP_DIR/hardware/edge-temp-serial-monitor" ]; then
	cp "$APP_DIR/hardware/edge-temp-serial-monitor" "$TEMP_SERIAL_MONITOR_PATH"
	chmod 0755 "$TEMP_SERIAL_MONITOR_PATH"
fi
KERNEL_MODULE_DIR="/lib/modules/$(uname -r)"
if [ "$INSTALL_EDGE_KMODS" = "1" ] && [ -d "$APP_DIR/hardware/kmods" ] && command -v apk >/dev/null 2>&1; then
	for pkg in "$APP_DIR"/hardware/kmods/*.apk; do
		[ -f "$pkg" ] || continue
		apk add --allow-untrusted "$pkg" || echo "Warning: failed to install $pkg" >&2
	done
fi
if [ "$INSTALL_EDGE_KMODS" = "1" ] && [ -d "$APP_DIR/hardware/kmods" ]; then
	mkdir -p "$KERNEL_MODULE_DIR"
	for module in "$APP_DIR"/hardware/kmods/*.ko; do
		[ -f "$module" ] || continue
		cp "$module" "$KERNEL_MODULE_DIR/$(basename "$module")"
		chmod 0644 "$KERNEL_MODULE_DIR/$(basename "$module")"
	done
fi
if [ "$INSTALL_EDGE_KMODS" = "1" ] && [ -f "$APP_DIR/hardware/kernel/$EDGE_W1_PLATFORM_MODULE" ]; then
	mkdir -p "$KERNEL_MODULE_DIR"
	cp "$APP_DIR/hardware/kernel/$EDGE_W1_PLATFORM_MODULE" "$KERNEL_MODULE_DIR/$EDGE_W1_PLATFORM_MODULE"
	chmod 0644 "$KERNEL_MODULE_DIR/$EDGE_W1_PLATFORM_MODULE"
fi
if [ "$INSTALL_EDGE_KMODS" = "1" ]; then
	command -v depmod >/dev/null 2>&1 && depmod -a || true
fi
if [ "$ENABLE_KERNEL_W1" = "1" ]; then
	modprobe wire 2>/dev/null || insmod "$KERNEL_MODULE_DIR/wire.ko" 2>/dev/null || true
	modprobe w1-gpio 2>/dev/null || insmod "$KERNEL_MODULE_DIR/w1-gpio.ko" 2>/dev/null || true
	modprobe w1_therm 2>/dev/null || insmod "$KERNEL_MODULE_DIR/w1_therm.ko" 2>/dev/null || true
	if [ -f "/lib/modules/$(uname -r)/$EDGE_W1_PLATFORM_MODULE" ] && ! grep -qw '^edge_w1_gpio_platform' /proc/modules 2>/dev/null; then
		insmod "/lib/modules/$(uname -r)/$EDGE_W1_PLATFORM_MODULE" 2>/dev/null || true
	fi
fi

if [ -d "$LUCI_VIEW_DIR" ] && [ -d "$LUCI_MENU_DIR" ] && [ -d "$LUCI_ACL_DIR" ]; then
	cp "$APP_DIR/luci/view/status/edge-agent.js" "$LUCI_VIEW_DIR/edge-agent.js"
	cp "$APP_DIR/luci/menu.d/luci-app-edge-agent.json" "$LUCI_MENU_DIR/luci-app-edge-agent.json"
	cp "$APP_DIR/luci/acl.d/luci-app-edge-agent.json" "$LUCI_ACL_DIR/luci-app-edge-agent.json"
	chmod 0644 "$LUCI_VIEW_DIR/edge-agent.js" "$LUCI_MENU_DIR/luci-app-edge-agent.json" "$LUCI_ACL_DIR/luci-app-edge-agent.json"
	rm -f /tmp/luci-indexcache /tmp/luci-modulecache/* 2>/dev/null || true
fi

if [ "$ENABLE_SERVICE" = "1" ]; then
	"$INIT_PATH" enable
	"$IOT_INIT_PATH" enable
	"$IM_INIT_PATH" enable
fi

echo "Installed $INIT_PATH"
echo "Installed $IOT_INIT_PATH"
echo "Installed $IM_INIT_PATH"
echo "Installed $STATUS_PATH"
echo "Installed $FAST_STATUS_PATH"
echo "Installed $COMMAND_PATH"
echo "Installed $IOT_STATUS_PATH"
if [ -x "$HARDWARE_HELPER_PATH" ]; then
	echo "Installed $HARDWARE_HELPER_PATH"
fi
if [ -x "$TEMP_SERIAL_MONITOR_PATH" ]; then
	echo "Installed $TEMP_SERIAL_MONITOR_PATH"
fi
echo "Config: $CONFIG_PATH"
echo "IoT Config: $IOT_CONFIG_PATH"
echo "IM Config: $IM_CONFIG_PATH"
echo "LuCI:   admin/status/edge-agent"
echo "Start:  $INIT_PATH start"
echo "Start:  $IOT_INIT_PATH start"
echo "Start:  $IM_INIT_PATH start"
echo "Stop:   $INIT_PATH stop"
echo "Status: $INIT_PATH status"
echo "State:  $STATUS_PATH 20"
