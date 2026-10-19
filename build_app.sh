#!/bin/bash
# Builds DiskPulse.app.
#
#   ./build_app.sh                       local build, ad-hoc signature (what install.sh uses)
#
# Release builds (scripts/release.py sets these):
#   DISKPULSE_UNIVERSAL=1                arm64 + x86_64
#   DISKPULSE_SIGN_IDENTITY="<identity>" Developer ID signature, hardened runtime, secure timestamp
#   DISKPULSE_UPDATE_PUBLIC_KEY=<b64>    overrides Packaging/update-public-key.txt (tests only)
#   DISKPULSE_VERSION / DISKPULSE_BUILD  override VERSION / the git commit count
#   DISKPULSE_BUILD_DIR, DISKPULSE_PACKAGE_DIR  scratch and output folders
set -euo pipefail

DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )"
cd "$DIR"

VERSION="${DISKPULSE_VERSION:-$(tr -d '[:space:]' < "$DIR/VERSION")}"
BUILD="${DISKPULSE_BUILD:-$(git -C "$DIR" rev-list --count HEAD 2>/dev/null || echo 0)}"
FEED="https://github.com/Gleb4442/diskpulse/releases/latest/download/update.json"
PUBLIC_KEY="${DISKPULSE_UPDATE_PUBLIC_KEY:-}"
if [ -z "$PUBLIC_KEY" ] && [ -f "$DIR/Packaging/update-public-key.txt" ]; then
    PUBLIC_KEY="$(tr -d '[:space:]' < "$DIR/Packaging/update-public-key.txt")"
fi
[[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.]+)?$ ]] || { echo "❌ Bad version: $VERSION" >&2; exit 1; }
[[ "$BUILD" =~ ^[0-9]+$ ]] || { echo "❌ Bad build number: $BUILD" >&2; exit 1; }
[[ "$PUBLIC_KEY" =~ ^[A-Za-z0-9+/=]*$ ]] || { echo "❌ Bad update public key" >&2; exit 1; }

ARCH_FLAGS=()
if [ "${DISKPULSE_UNIVERSAL:-0}" = "1" ]; then ARCH_FLAGS=(--arch arm64 --arch x86_64); fi

echo "🔨 Building DiskPulse $VERSION ($BUILD)${ARCH_FLAGS:+ universal}..."
BUILD_DIR="${DISKPULSE_BUILD_DIR:-$DIR/.build}"
swift build -c release ${ARCH_FLAGS[@]+"${ARCH_FLAGS[@]}"} --scratch-path "$BUILD_DIR"
BIN_DIR="$(swift build -c release ${ARCH_FLAGS[@]+"${ARCH_FLAGS[@]}"} --scratch-path "$BUILD_DIR" --show-bin-path)"

APP_NAME="DiskPulse.app"
APP_DIR="${DISKPULSE_PACKAGE_DIR:-$DIR/build}/$APP_NAME"
CONTENTS_DIR="$APP_DIR/Contents"
MACOS_DIR="$CONTENTS_DIR/MacOS"
RESOURCES_DIR="$CONTENTS_DIR/Resources"

echo "📦 Packaging $APP_NAME..."
rm -rf "$APP_DIR"
mkdir -p "$MACOS_DIR" "$RESOURCES_DIR/engine"

cp "$BIN_DIR/DiskPulse" "$MACOS_DIR/DiskPulse"
if [ -f "$DIR/AppIcon.icns" ]; then cp "$DIR/AppIcon.icns" "$RESOURCES_DIR/AppIcon.icns"; fi

# Cleanup engine (Python 3, standard library only) travels inside the app.
cp "$DIR/Engine/diskcare.py" "$DIR/Engine/schedule.sh" "$RESOURCES_DIR/engine/"
chmod +x "$RESOURCES_DIR/engine/diskcare.py" "$RESOURCES_DIR/engine/schedule.sh"

# DISKPULSE_BUNDLE_ID exists only for the isolated updater end-to-end test (docs/UPDATES.md).
BUNDLE_ID="${DISKPULSE_BUNDLE_ID:-com.sverkaus.diskpulse}"
[[ "$BUNDLE_ID" =~ ^com\.sverkaus\.diskpulse(\.e2e)?$ ]] || { echo "❌ Bad bundle id: $BUNDLE_ID" >&2; exit 1; }
sed -e "s|com.sverkaus.diskpulse|$BUNDLE_ID|" -e "s|__VERSION__|$VERSION|" -e "s|__BUILD__|$BUILD|" -e "s|__FEED__|$FEED|" \
    -e "s|__PUBLIC_KEY__|$PUBLIC_KEY|" "$DIR/Packaging/Info.plist" > "$CONTENTS_DIR/Info.plist"
plutil -lint -s "$CONTENTS_DIR/Info.plist"

xattr -cr "$APP_DIR"
if [ -n "${DISKPULSE_SIGN_IDENTITY:-}" ]; then
    echo "🔏 Signing with Developer ID (hardened runtime)..."
    codesign --force --timestamp --options runtime \
        --entitlements "$DIR/Packaging/DiskPulse.entitlements" \
        -s "$DISKPULSE_SIGN_IDENTITY" "$APP_DIR"
    codesign --verify --strict --verbose=1 "$APP_DIR"
else
    echo "🔏 Ad-hoc code signing (source build: it can see updates, but installs them via ./install.sh)..."
    codesign --force -s - --entitlements "$DIR/Packaging/DiskPulse.entitlements" "$APP_DIR"
fi
if [ -z "$PUBLIC_KEY" ]; then
    echo "ℹ️  No update public key yet (Packaging/update-public-key.txt): update checks are off in this build."
fi

echo "✅ Successfully built $APP_DIR"
echo "To run now: open \"$APP_DIR\""
