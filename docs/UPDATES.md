# Updates

DiskPulse updates itself from GitHub Releases. It is the **only** network access in the app,
it is opt-in, and an update is installed only after two independent signature checks.

## What the user sees

| Where | What |
|---|---|
| First days after install (panel and main window) | A card: «Check for updates automatically? Once a day DiskPulse asks GitHub whether a new version exists. Nothing about you or your Mac is sent.» → **Turn on** / **Not now** (asks again in two weeks). |
| A new version exists | Card in the panel and the main window: «Version 1.3.0 is available», the first line of the release notes, **Update and relaunch**, **Details**, ✕ (= later). An automatic check also posts one macOS notification per version. |
| **Details** / app menu → **Check for Updates…** | Window «DiskPulse Update»: full release notes in the user’s language (English fallback), installed version, publication date, **Skip this version**, **Later**, **Update and relaunch**. |
| Installing | Progress in the card and the window: downloading %, «Verifying signature…», «Installing…». Downloading can be cancelled. The app quits and opens the new version by itself. |
| After the update | Card «Updated to 1.3.0» → **What’s new** / **Got it**. Settings → Updates keeps the history (`1.2.0 → 1.3.0 · date`). |
| Settings → Updates | Version and build, status line (last check, up to date, error), **Check automatically** switch, **Check now**, **All releases on GitHub**, update history. |
| Problems | Failed manual checks and installs show the reason and **Download manually** (release page). Background failures (offline) stay silent and retry on the next daily check. A running cleanup postpones installation. |

**Critical updates** (`--critical` at release time) are marked «Important safety update» and ignore «Skip this version».

**Source builds** (`./install.sh`, ad-hoc signature) still see new versions, but «Update» opens the release page:
they can only verify a Developer ID signature they do not have. Update them with `git pull && ./install.sh`.

## How it works

```
GitHub Release vX.Y.Z
├── update.json        signed manifest: version, build, minimum macOS, archive URL, size, SHA-256, notes {en, ru}
├── update.json.sig    Ed25519 signature of the exact bytes of update.json
├── DiskPulse-X.Y.Z.zip   the notarized app (what the updater and Homebrew download)
├── DiskPulse-X.Y.Z.dmg   the same app for people (landing page button)
├── DiskPulse.zip / DiskPulse.dmg   stable names for releases/latest/download/…
└── SHA256SUMS
```

The app asks `https://github.com/Gleb4442/diskpulse/releases/latest/download/update.json` (+ `.sig`).
`latest` never points at pre-releases, so a pre-release is a safe way to test a version with a few people.

Check (`UpdatePolicy.evaluate`, nothing in the manifest is trusted before step 1):
1. Ed25519 signature of `update.json` against the public key built into the app (`DPUpdatePublicKey` in Info.plist).
2. Schema version, archive URL on an allowed host over https, size ≤ 200 MB, well-formed SHA-256.
3. Newer than the running version (or same version with a higher build), macOS new enough.

Install (`UpdateController.install`): any failure leaves the installed app untouched.
1. Download into a private staging folder on the same volume as the app; the transfer is cut off if it grows beyond the signed size.
2. Size and SHA-256 must equal the signed manifest.
3. Unpack with `ditto`; the archive must contain exactly `DiskPulse.app`.
4. Its Info.plist must declare the bundle id, version and build that the manifest promised.
5. Code signature: Apple-anchored **Developer ID Application certificate of the same team** as the running app, strict validation, all architectures, nested code.
6. Atomic swap of the two bundles (`renamex_np(RENAME_SWAP)`), then a tiny `/bin/sh` helper waits for DiskPulse to quit, opens the new version and deletes the old copy.

The background cleanup agent keeps working: it points at the same app path.

Network rules (`UpdateTransport.swift`, the only file the privacy check lets use networking):
ephemeral session, no cookies, no cache, no credentials, `User-Agent: DiskPulse/<version>`, hosts
`github.com`, `objects.githubusercontent.com`, `release-assets.githubusercontent.com` only, and redirects to any other host are refused.

## Code map

| File | Role |
|---|---|
| `Sources/DiskPulse/Updates/UpdateCore.swift` | Versions, manifest, host policy, signature/SHA-256, `UpdatePolicy` |
| `Sources/DiskPulse/Updates/UpdateTransport.swift` | The only networking code |
| `Sources/DiskPulse/Updates/UpdateInstaller.swift` | Unpack, Developer ID check, swap, relaunch |
| `Sources/DiskPulse/Updates/UpdateController.swift` | State, schedule, consent, history, notifications |
| `Sources/DiskPulse/Updates/UpdateViews.swift` | Card, Settings rows, update window |
| `Tests/DiskPulseTests/UpdateTests.swift` | Policy, tampering, controller, installer, trust |
| `scripts/release.py`, `scripts/update_signer.swift` | Maintainer pipeline and Ed25519 tool |
| `VERSION`, `CHANGELOG.md`, `CHANGELOG.ru.md` | Version and the notes users see |

Stored settings (`com.sverkaus.diskpulse` defaults): `updates.autoCheck` (absent = not asked yet),
`updates.lastChecked`, `updates.skippedVersion`, `updates.notifiedVersion`, `updates.history`,
`updates.lastLaunchedVersion`, `updates.pendingNotes`, `updates.updatedBannerVersion`, `updates.consentDeferredAt`.

## Releasing (maintainer)

One-time setup, done by you in Terminal (no secret ever goes into the repository or a chat):

```bash
# 1. Notarization credentials → Keychain (prompts for an app-specific password from appleid.apple.com)
xcrun notarytool store-credentials diskpulse-notary --apple-id "<YOUR_APPLE_ID>" --team-id "<TEAMID>"

# 2. Which certificate to sign with (no secret in this file)
mkdir -p ~/.config/diskpulse
echo '{"identity": "Developer ID Application: <Your Name> (<TEAMID>)", "notaryProfile": "diskpulse-notary"}' \
  > ~/.config/diskpulse/release.json

# 3. Update-signing key: private half → Keychain, public half → Packaging/update-public-key.txt (commit it)
python3 scripts/release.py keygen

# 4. Check everything
python3 scripts/release.py doctor
```

**Back up the signing key** (Keychain Access → `diskpulse-update-signing` → export it into your password manager).
If it is lost, installed copies will refuse every future update until people reinstall by hand.

Every release:

```bash
echo 1.3.0 > VERSION                  # semantic version
$EDITOR CHANGELOG.md CHANGELOG.ru.md  # add "## [1.3.0] — …" sections (what users will read)
git commit -am "Release 1.3.0"
python3 scripts/release.py build      # tests → universal build → Developer ID → notarize → zip/dmg → signed update.json
python3 scripts/release.py publish    # tag v1.3.0, push it, create the GitHub release (asks first)
```

`build` refuses to run with uncommitted changes, without release notes, without the signing key, or if the
Keychain key does not match the committed public key. Add `--critical` for an important safety fix.

## Verifying the updater end to end

`DISKPULSE_UPDATE_SELFTEST=1` with `DISKPULSE_UPDATE_FEED=http://127.0.0.1:<port>/update.json` runs the real
pipeline without UI: check → download → verify → swap → relaunch. The relaunched copy only writes a report
(`DISKPULSE_UPDATE_SELFTEST_REPORT`) and quits. Use `DISKPULSE_BUNDLE_ID=com.sverkaus.diskpulse.e2e` for both
builds so your real settings are not touched, a throw-away keychain for `keygen --keychain`, and
`release.py build --no-notarize --skip-tests --allow-dirty --base-url http://127.0.0.1:<port>/ --out <dir>`.
A feed override can only point at loopback or GitHub and still needs a manifest signed with the app's key.
