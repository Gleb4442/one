#!/bin/bash
set -e

DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )"
cd "$DIR"

echo "🔨 Building DiskPulse (Release)..."
BUILD_DIR="${DISKPULSE_BUILD_DIR:-$DIR/.build}"
swift build -c release --scratch-path "$BUILD_DIR"
BIN_DIR="$(swift build -c release --scratch-path "$BUILD_DIR" --show-bin-path)"

APP_NAME="DiskPulse.app"
APP_DIR="${DISKPULSE_PACKAGE_DIR:-$DIR/build}/$APP_NAME"
CONTENTS_DIR="$APP_DIR/Contents"
MACOS_DIR="$CONTENTS_DIR/MacOS"
RESOURCES_DIR="$CONTENTS_DIR/Resources"

echo "📦 Packaging $APP_NAME..."
rm -rf "$APP_DIR"
mkdir -p "$MACOS_DIR"
mkdir -p "$RESOURCES_DIR"

# Copy binary
cp "$BIN_DIR/DiskPulse" "$MACOS_DIR/DiskPulse"

# Copy Icon if exists
if [ -f "$DIR/AppIcon.icns" ]; then
    cp "$DIR/AppIcon.icns" "$RESOURCES_DIR/AppIcon.icns"
fi

# Cleanup engine (Python 3, standard library only) travels inside the app.
mkdir -p "$RESOURCES_DIR/engine"
cp "$DIR/Engine/diskcare.py" "$DIR/Engine/schedule.sh" "$RESOURCES_DIR/engine/"
chmod +x "$RESOURCES_DIR/engine/diskcare.py" "$RESOURCES_DIR/engine/schedule.sh"

# Write Info.plist
cat <<EOF > "$CONTENTS_DIR/Info.plist"
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleName</key>
    <string>DiskPulse</string>
    <key>CFBundleDisplayName</key>
    <string>DiskPulse</string>
    <key>CFBundleIdentifier</key>
    <string>com.local.diskpulse</string>
    <key>CFBundleVersion</key>
    <string>1.1.0</string>
    <key>CFBundleShortVersionString</key>
    <string>1.1.0</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleExecutable</key>
    <string>DiskPulse</string>
    <key>CFBundleIconFile</key>
    <string>AppIcon</string>
    <key>LSUIElement</key>
    <true/>
    <key>NSHighResolutionCapable</key>
    <true/>
    <key>NSAppleEventsUsageDescription</key>
    <string>DiskPulse reads browser tab titles and URLs to list open tabs. Per-tab memory is not measured. Nothing leaves your Mac.</string>
    <key>LSMinimumSystemVersion</key>
    <string>15.0</string>
</dict>
</plist>
EOF

echo "🔏 Ad-hoc code signing..."
xattr -cr "$APP_DIR"
codesign --force --deep -s - "$APP_DIR"

echo "✅ Successfully built $APP_DIR"
echo "To run now: open \"$APP_DIR\""
