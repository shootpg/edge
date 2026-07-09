#!/bin/sh
set -eu

APP_ID="${APP_ID:-1905006552}"
OPENCLAW_BIN="${OPENCLAW_BIN:-openclaw}"

if ! command -v "$OPENCLAW_BIN" >/dev/null 2>&1; then
  export PATH="$HOME/.local/openclaw-node/bin:$HOME/.local/bin:$PATH"
fi

if [ -z "${APP_SECRET:-}" ]; then
  printf "QQBot AppID [%s]: " "$APP_ID" >&2
  read -r input_app_id
  if [ -n "$input_app_id" ]; then
    APP_ID="$input_app_id"
  fi
  printf "QQBot AppSecret: " >&2
  stty -echo
  read -r APP_SECRET
  stty echo
  printf "\n" >&2
fi

if [ -z "$APP_ID" ] || [ -z "$APP_SECRET" ]; then
  echo "APP_ID and APP_SECRET are required." >&2
  exit 2
fi

if "$OPENCLAW_BIN" plugins inspect openclaw-qqbot >/dev/null 2>&1; then
  echo "OpenClaw QQBot plugin already installed; skipping plugin install." >&2
else
  "$OPENCLAW_BIN" plugins install @tencent-connect/openclaw-qqbot@latest
fi
"$OPENCLAW_BIN" channels add --channel qqbot --token "${APP_ID}:${APP_SECRET}"
"$OPENCLAW_BIN" gateway restart
"$OPENCLAW_BIN" channels status --probe
