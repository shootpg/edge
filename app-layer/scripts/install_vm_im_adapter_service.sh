#!/bin/sh
set -eu

ROOT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
CONFIG_PATH="${CONFIG_PATH:-$ROOT_DIR/config/im-adapter.local.json}"
SERVICE_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
SERVICE_PATH="$SERVICE_DIR/smart-gateway-im-adapter.service"
PYTHON_BIN="${PYTHON_BIN:-$(command -v python3)}"
LOG_PATH="${LOG_PATH:-/tmp/smart-gateway-edge-im-adapter.log}"

mkdir -p "$SERVICE_DIR"

cat >"$SERVICE_PATH" <<EOF
[Unit]
Description=Smart Gateway Edge IM adapter
After=network-online.target smart-gateway-mqtt-broker.service openclaw-gateway.service
Wants=smart-gateway-mqtt-broker.service openclaw-gateway.service

[Service]
Type=simple
WorkingDirectory=$ROOT_DIR
Environment=PYTHONPATH=$ROOT_DIR
Environment=PATH=$HOME/.local/openclaw-node/bin:$HOME/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
ExecStart=$PYTHON_BIN -m im_adapter --config $CONFIG_PATH
Restart=always
RestartSec=3
StandardOutput=append:$LOG_PATH
StandardError=append:$LOG_PATH

[Install]
WantedBy=default.target
EOF

systemctl --user daemon-reload
systemctl --user enable --now smart-gateway-im-adapter.service
loginctl enable-linger "$(id -un)" 2>/dev/null || true

systemctl --user --no-pager status smart-gateway-im-adapter.service | sed -n '1,18p'
echo "Installed $SERVICE_PATH"
