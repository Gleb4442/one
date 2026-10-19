#!/bin/bash
# DiskPulse one-line installer. Published with every release (release.py fills in the team id):
#
#   curl -fsSL https://github.com/Gleb4442/diskpulse/releases/latest/download/get.sh | bash
#
# Downloads the same notarized DiskPulse.zip as the website and Homebrew, checks its SHA-256, the
# Developer ID signature of our team and Apple's notarization, then puts it into Applications.
# No sudo, no background services, nothing else is installed.
set -euo pipefail

TEAM_ID="__TEAM_ID__"
BUNDLE_ID="com.sverkaus.diskpulse"
BASE="https://github.com/Gleb4442/diskpulse/releases/latest/download"

say()  { printf '%s\n' "$*"; }
fail() { printf '❌ %s\n' "$*" >&2; exit 1; }

[ "$(uname -s)" = "Darwin" ] || fail "DiskPulse is a macOS app."
major="$(sw_vers -productVersion | cut -d. -f1)"
[ "$major" -ge 15 ] || fail "DiskPulse needs macOS 15 or newer (this Mac: $(sw_vers -productVersion))."
[[ "$TEAM_ID" =~ ^[A-Z0-9]{10}$ ]] || fail "This copy of the installer was not prepared by a release."

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

say "⬇️  Downloading DiskPulse…"
curl -fL --proto '=https' --tlsv1.2 --progress-bar -o "$work/DiskPulse.zip" "$BASE/DiskPulse.zip"
curl -fsSL --proto '=https' --tlsv1.2 -o "$work/SHA256SUMS" "$BASE/SHA256SUMS"

say "🔍 Checking the download…"
expected="$(awk '$2 == "DiskPulse.zip" { print $1 }' "$work/SHA256SUMS")"
actual="$(shasum -a 256 "$work/DiskPulse.zip" | awk '{ print $1 }')"
[ -n "$expected" ] && [ "$expected" = "$actual" ] || fail "Checksum mismatch: the download is damaged or was changed."

ditto -x -k "$work/DiskPulse.zip" "$work/unpacked"
app="$work/unpacked/DiskPulse.app"
[ -d "$app" ] || fail "The archive does not contain DiskPulse.app."
requirement="anchor apple generic and identifier \"$BUNDLE_ID\" and certificate leaf[field.1.2.840.113635.100.6.1.13] and certificate leaf[subject.OU] = \"$TEAM_ID\""
codesign --verify --strict --deep -R="$requirement" "$app" 2>/dev/null \
    || fail "DiskPulse is not signed by its developer. Nothing was installed."
spctl --assess --type execute "$app" 2>/dev/null \
    || fail "Apple's notarization check failed. Nothing was installed."

dest="/Applications"
[ -w "$dest" ] || { dest="$HOME/Applications"; mkdir -p "$dest"; }

if pgrep -xq DiskPulse; then
    say "⏹  Closing the running DiskPulse…"
    osascript -e "tell application id \"$BUNDLE_ID\" to quit" >/dev/null 2>&1 || true
    sleep 1
fi
if [ -d "$dest/DiskPulse.app" ]; then
    mkdir -p "$HOME/.Trash"
    mv "$dest/DiskPulse.app" "$HOME/.Trash/DiskPulse $(date +%Y-%m-%d\ %H.%M.%S).app"
    say "♻️  The previous version is in the Trash."
fi

ditto "$app" "$dest/DiskPulse.app"
version="$(defaults read "$dest/DiskPulse.app/Contents/Info" CFBundleShortVersionString 2>/dev/null || echo '?')"
say "✅ DiskPulse $version is in $dest."
open "$dest/DiskPulse.app"
say "   Look for it in the menu bar, or press Control + Option + D."
