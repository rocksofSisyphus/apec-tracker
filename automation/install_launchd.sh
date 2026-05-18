#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
RUNTIME_DIR="$HOME/Library/Application Support/apec-tracker"
PLIST_SRC="$ROOT_DIR/automation/com.jiangwei.apec-tracker.plist"
PLIST_DST="$HOME/Library/LaunchAgents/com.jiangwei.apec-tracker.plist"

mkdir -p "$HOME/Library/LaunchAgents" "$RUNTIME_DIR/scripts" "$RUNTIME_DIR/config" "$RUNTIME_DIR/logs" "$RUNTIME_DIR/data" "$RUNTIME_DIR/reports"
cp "$ROOT_DIR/scripts/apec_tracker.py" "$RUNTIME_DIR/scripts/apec_tracker.py"
cp "$ROOT_DIR/config/apec_tracker.json" "$RUNTIME_DIR/config/apec_tracker.json"
cp "$PLIST_SRC" "$PLIST_DST"

launchctl unload "$PLIST_DST" >/dev/null 2>&1 || true
launchctl load "$PLIST_DST"

echo "Installed launchd job: $PLIST_DST"
echo "Runtime directory: $RUNTIME_DIR"
echo "Latest scheduled report: $RUNTIME_DIR/reports/latest.html"
echo "It runs daily at 08:30 and once immediately after loading."
