#!/bin/bash
# Builds One from source and installs it to /Applications.
# Everything happens on this Mac: no downloads besides what Swift itself needs,
# no accounts, no telemetry.
set -e

DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )"
DEST="/Applications/One.app"

fail() { echo "❌ $1" >&2; exit 1; }

# --- Preflight ------------------------------------------------------------
major=$(sw_vers -productVersion | cut -d. -f1)
[ "$major" -ge 15 ] || fail "One needs macOS 15 or newer (this Mac: $(sw_vers -productVersion))."
command -v swift >/dev/null 2>&1 || fail "Swift is missing. Install the Command Line Tools: xcode-select --install"
/usr/bin/python3 -c "import sys; sys.exit(sys.version_info < (3, 9))" 2>/dev/null \
  || fail "Python 3.9+ at /usr/bin/python3 is missing. Install the Command Line Tools: xcode-select --install"

# --- Build and install ----------------------------------------------------
killall One 2>/dev/null || true
"$DIR/build_app.sh"

echo "🚀 Installing to $DEST..."
rm -rf "$DEST"
cp -R "$DIR/build/One.app" "$DEST"

# Builds named DiskPulse: stop their background jobs and keep automatic cleanup on under the new name.
had_old_cleanup=0
for old in local.diskpulse.diskcare local.diskpulse.pressure; do
    if [ -f "$HOME/Library/LaunchAgents/$old.plist" ]; then
        [ "$old" = local.diskpulse.diskcare ] && had_old_cleanup=1
        launchctl bootout "gui/$(id -u)/$old" 2>/dev/null || true
        rm -f "$HOME/Library/LaunchAgents/$old.plist"
    fi
done
killall DiskPulse 2>/dev/null || true

# If automatic cleanup was already on, point it at the freshly installed engine.
if [ "$had_old_cleanup" = 1 ] || [ -f "$HOME/Library/LaunchAgents/local.one.diskcare.plist" ]; then
    /bin/bash "$DEST/Contents/Resources/engine/schedule.sh" install >/dev/null
fi

echo "✨ Launching One..."
open "$DEST"

echo "🎉 Done. One is in your menu bar (or press Control + Option + D)."
echo "   Automatic cleanup is OFF until you turn it on in the panel."
