#!/bin/bash
# Removes DiskPulse completely: the app, the background cleanup job and,
# if you agree, its settings and logs. Your own files are never touched.
set -e

LABEL="local.diskpulse.diskcare"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
STATE="$HOME/Library/Application Support/diskcare"
PRESSURE_LABEL="local.diskpulse.pressure"
PRESSURE_PLIST="$HOME/Library/LaunchAgents/$PRESSURE_LABEL.plist"

echo "Stopping DiskPulse..."
killall DiskPulse 2>/dev/null || true

if [ -f "$PLIST" ]; then
    launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
    rm -f "$PLIST"
    echo "Background cleanup removed."
fi

launchctl bootout "gui/$(id -u)/$PRESSURE_LABEL" 2>/dev/null || true
rm -f "$PRESSURE_PLIST"

if [ -d "/Applications/DiskPulse.app" ]; then
    rm -rf "/Applications/DiskPulse.app"
    echo "App removed from /Applications."
fi

read -r -p "Also delete DiskPulse settings, history and logs? [y/N] " answer
if [ "$answer" = "y" ] || [ "$answer" = "Y" ]; then
    rm -rf "$STATE"
    rm -f "$HOME/Library/Logs/diskcare.jsonl" "$HOME/Library/Logs/diskcare-scheduled.log" "$HOME/Library/Logs/diskcare-shadow.jsonl"
    defaults delete com.sverkaus.diskpulse 2>/dev/null || true
    defaults delete com.local.diskpulse 2>/dev/null || true      # builds before 1.2
    rm -rf "$HOME/Library/Caches/com.sverkaus.diskpulse"
    echo "Settings and logs deleted."
fi

echo "DiskPulse is uninstalled."
