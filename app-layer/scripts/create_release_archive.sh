#!/bin/sh
set -eu

ROOT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)"
APP_DIR="$ROOT_DIR/app-layer"
OPENWRT_DIR="$ROOT_DIR/openwrt"
RELEASE_DIR="${RELEASE_DIR:-$ROOT_DIR/releases}"
STAMP="${STAMP:-$(date +%Y%m%d-%H%M)}"
NAME="${NAME:-2k0300-v160-router-nat-app-layer-$STAMP}"
OUT="$RELEASE_DIR/$NAME.tar.gz"
MANIFEST="$RELEASE_DIR/$NAME.manifest.txt"

mkdir -p "$RELEASE_DIR"

find "$APP_DIR" "$OPENWRT_DIR/package/smart-gateway-edge" \
	-type f \
	! -path '*/__pycache__/*' \
	! -name '*.pyc' \
	! -name '*.pyo' \
	! -name '*.sqlite3' \
	! -name '*.jsonl' \
	! -name 'openclaw-adapter.local.json' \
	| sed "s#^$ROOT_DIR/##" \
	| sort > "$MANIFEST"

tar -C "$ROOT_DIR" \
	--exclude='__pycache__' \
	--exclude='*.pyc' \
	--exclude='*.pyo' \
	--exclude='*.sqlite3' \
	--exclude='*.jsonl' \
	--exclude='openclaw-adapter.local.json' \
	-czf "$OUT" \
	app-layer \
	openwrt/package/smart-gateway-edge

sha256sum "$OUT" > "$OUT.sha256"

echo "Release archive: $OUT"
echo "Manifest:        $MANIFEST"
echo "SHA256:          $OUT.sha256"
