#!/bin/bash
# Builds DiskPulse.app.
#
#   ./build_app.sh                       local build (what install.sh uses): signed with your
#                                        "Apple Development" certificate if the keychain has one,
#                                        otherwise ad-hoc
#   DISKPULSE_LOCAL_IDENTITY="<id>"      local build with this identity; "-" forces ad-hoc
#
# Why a certificate: macOS remembers folder permissions (Desktop, Documents) by the app's
# signature. An ad-hoc signature changes with every build, so each reinstall asked again.
# A local build is never a release: in-place updates need a Developer ID signature.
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
swift build -c release ${ARCH_FLAGS[@]+"${ARCH_FLAGS[@]}"} -Xlinker -dead_strip --scratch-path "$BUILD_DIR"
BIN_DIR="$(swift build -c release ${ARCH_FLAGS[@]+"${ARCH_FLAGS[@]}"} -Xlinker -dead_strip --scratch-path "$BUILD_DIR" --show-bin-path)"

APP_NAME="DiskPulse.app"
APP_DIR="${DISKPULSE_PACKAGE_DIR:-$DIR/build}/$APP_NAME"
CONTENTS_DIR="$APP_DIR/Contents"
MACOS_DIR="$CONTENTS_DIR/MacOS"
RESOURCES_DIR="$CONTENTS_DIR/Resources"

echo "📦 Packaging $APP_NAME..."
rm -rf "$APP_DIR"
mkdir -p "$MACOS_DIR" "$RESOURCES_DIR/engine"

cp "$BIN_DIR/DiskPulse" "$MACOS_DIR/DiskPulse"
strip -x "$MACOS_DIR/DiskPulse"
if [ -f "$DIR/AppIcon.icns" ]; then cp "$DIR/AppIcon.icns" "$RESOURCES_DIR/AppIcon.icns"; fi

# Cleanup engine (Python 3, standard library only) travels inside the app.
# cmdclass.py: command parser shared by the guard and ARM; arm.py: Agent Resource Manager;
# activity.py: the live snapshot behind `arm.py active` (imported by arm.py from its own folder).
cp "$DIR/Engine/diskcare.py" "$DIR/Engine/cmdclass.py" "$DIR/Engine/arm.py" "$DIR/Engine/activity.py" \
   "$DIR/Engine/pressure.py" "$DIR/Engine/schedule.sh" \
   "$RESOURCES_DIR/engine/"
chmod +x "$RESOURCES_DIR/engine/diskcare.py" "$RESOURCES_DIR/engine/arm.py" "$RESOURCES_DIR/engine/schedule.sh"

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
    LOCAL_ID="${DISKPULSE_LOCAL_IDENTITY:-}"
    if [ -z "$LOCAL_ID" ]; then
        LOCAL_ID="$(security find-identity -v -p codesigning 2>/dev/null \
            | awk '/"Apple Development: /{print $2; exit}')"
    fi
    if [ -n "$LOCAL_ID" ] && [ "$LOCAL_ID" != "-" ] \
        && codesign --force -s "$LOCAL_ID" --entitlements "$DIR/Packaging/DiskPulse.entitlements" "$APP_DIR" 2>/dev/null; then
        echo "🔏 Signed with your development certificate: macOS keeps folder permissions across rebuilds"
        echo "   (source build: it can see updates, but installs them via ./install.sh)."
    else
        echo "🔏 Ad-hoc code signing (source build: it can see updates, but installs them via ./install.sh)..."
        echo "   macOS may ask for folder access again after each rebuild."
        codesign --force -s - --entitlements "$DIR/Packaging/DiskPulse.entitlements" "$APP_DIR"
    fi
fi
if [ -z "$PUBLIC_KEY" ]; then
    echo "ℹ️  No update public key yet (Packaging/update-public-key.txt): update checks are off in this build."
fi

echo "✅ Successfully built $APP_DIR"
echo "To run now: open \"$APP_DIR\""
