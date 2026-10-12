#!/bin/bash
# Builds DiskPulse from source and installs it to /Applications.
# Everything happens on this Mac: no downloads besides what Swift itself needs,
# no accounts, no telemetry.
set -e

DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )"
DEST="/Applications/DiskPulse.app"

fail() { echo "❌ $1" >&2; exit 1; }

# --- Preflight ------------------------------------------------------------
major=$(sw_vers -productVersion | cut -d. -f1)
[ "$major" -ge 15 ] || fail "DiskPulse needs macOS 15 or newer (this Mac: $(sw_vers -productVersion))."
command -v swift >/dev/null 2>&1 || fail "Swift is missing. Install the Command Line Tools: xcode-select --install"
/usr/bin/python3 -c "import sys; sys.exit(sys.version_info < (3, 9))" 2>/dev/null \
  || fail "Python 3.9+ at /usr/bin/python3 is missing. Install the Command Line Tools: xcode-select --install"

# --- Build and install ----------------------------------------------------
killall DiskPulse 2>/dev/null || true
"$DIR/build_app.sh"

echo "🚀 Installing to $DEST..."
rm -rf "$DEST"
cp -R "$DIR/build/DiskPulse.app" "$DEST"

# If automatic cleanup was already on, point it at the freshly installed engine.
if [ -f "$HOME/Library/LaunchAgents/local.diskpulse.diskcare.plist" ]; then
    /bin/bash "$DEST/Contents/Resources/engine/schedule.sh" install >/dev/null
fi

echo "✨ Launching DiskPulse..."
open "$DEST"

echo "🎉 Done. DiskPulse is in your menu bar (or press Control + Option + D)."
echo "   Automatic cleanup is OFF until you turn it on in the panel."
