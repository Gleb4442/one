#!/bin/bash
# Removes One completely: the app, the background cleanup job and,
# if you agree, its settings and logs. Your own files are never touched.
set -e

LABEL="local.one.diskcare"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
STATE="$HOME/Library/Application Support/diskcare"
PRESSURE_LABEL="local.one.pressure"
PRESSURE_PLIST="$HOME/Library/LaunchAgents/$PRESSURE_LABEL.plist"

echo "Stopping One..."
killall One 2>/dev/null || true

if [ -f "$PLIST" ]; then
    launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
    rm -f "$PLIST"
    echo "Background cleanup removed."
fi

launchctl bootout "gui/$(id -u)/$PRESSURE_LABEL" 2>/dev/null || true
rm -f "$PRESSURE_PLIST"

# Leftovers of builds named DiskPulse.
for old in local.diskpulse.diskcare local.diskpulse.pressure; do
    launchctl bootout "gui/$(id -u)/$old" 2>/dev/null || true
    rm -f "$HOME/Library/LaunchAgents/$old.plist"
done
killall DiskPulse 2>/dev/null || true
rm -rf "/Applications/DiskPulse.app"

if [ -d "/Applications/One.app" ]; then
    rm -rf "/Applications/One.app"
    echo "App removed from /Applications."
fi

read -r -p "Also delete One settings, history and logs? [y/N] " answer
if [ "$answer" = "y" ] || [ "$answer" = "Y" ]; then
    rm -rf "$STATE"
    rm -f "$HOME/Library/Logs/diskcare.jsonl" "$HOME/Library/Logs/diskcare-scheduled.log" "$HOME/Library/Logs/diskcare-shadow.jsonl"
    defaults delete com.sverkaus.one 2>/dev/null || true
    defaults delete com.sverkaus.diskpulse 2>/dev/null || true  # builds named DiskPulse
    defaults delete com.local.diskpulse 2>/dev/null || true     # builds before 1.2
    rm -rf "$HOME/Library/Caches/com.sverkaus.diskpulse"
    rm -rf "$HOME/Library/Caches/com.sverkaus.one"
    echo "Settings and logs deleted."
fi

echo "One is uninstalled."
