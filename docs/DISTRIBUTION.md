# Distribution: from the download button to the menu bar

Everything a person goes through after pressing «Download», and the code behind each step.

## Channels

All channels ship the **same** notarized `DiskPulse.app` built by `scripts/release.py build`.

| Channel | What the person does | Artifact |
|---|---|---|
| Website [sverkaus.com/diskpulse](https://sverkaus.com/diskpulse/) | «Download for Mac» | `releases/latest/download/DiskPulse.dmg` |
| Homebrew | `brew install --cask gleb4442/tap/diskpulse` | `DiskPulse-<v>.zip`, cask `dist/<v>/diskpulse.rb` |
| Terminal | `curl -fsSL …/releases/latest/download/get.sh \| bash` | `get.sh` (from `Packaging/get.sh`, team id filled in) + `DiskPulse.zip` |
| Source | `git clone … && ./install.sh` | built locally, ad-hoc signature |

## After the DMG download

1. **Open the disk image.** Gatekeeper checks the stapled notarization (no warning). Finder shows the installer
   window: a background with «Drag DiskPulse to Applications» (English + Russian), the app on the left, an arrow,
   the Applications shortcut on the right, and a hint that DiskPulse lives in the menu bar.
   - Background: drawn at release time by `scripts/make_dmg_background.swift` (1x + 2x → TIFF), so no image is committed.
   - Layout (window size, icon positions, hidden toolbar, volume icon): `Packaging/dmg_settings.py`, written by
     [dmgbuild](https://github.com/dmgbuild/dmgbuild) straight into `.DS_Store` — no AppleScript, no Finder automation prompt.
     `release.py` installs dmgbuild 1.6.5 into `.build/dmg-venv` on the release machine.
2. **First launch.** macOS asks once «downloaded from the Internet — Open?». That is Apple's normal prompt.
3. **Opened from the disk image or Downloads?** `AppLocation` detects `/Volumes/…`, `~/Downloads`, `~/Desktop`,
   `~/Documents` and App Translocation (the original path is recovered with `SecTranslocateCreateOriginalPathForURL`).
   The window «Move DiskPulse to Applications?» offers **Move and open** / **Not now**:
   - copies from the disk image (moves from Downloads) into `/Applications`, or `~/Applications` without admin rights;
   - an older DiskPulse there is asked to quit and goes to the Trash, never deleted outright;
   - the copy's download flag is cleared only after it passes the same Developer ID check as updates;
   - a helper reopens the installed copy after this process exits and ejects the disk image.
   «Not now» is remembered for that path. Automatic cleanup cannot be switched on from a temporary location,
   because its background agent would point at a path that disappears.
4. **Welcome** (once, `welcome.completedVersion`; Settings → «Show the welcome again»):
   1. what DiskPulse is: menu bar + ⌃⌥D, only rebuildable caches, everything local;
   2. switches: automatic cleanup, low-space notifications, update checks, open at login (`SMAppService.mainApp`).
      If Apple's Command Line Tools are missing, a card explains it and «Install» opens Apple's installer
      (`xcode-select --install`); cleanup stays off until they exist. The check never runs `/usr/bin/python3`
      itself, because without the tools that stub opens Apple's dialog on its own.
   3. where to find it: menu-bar icon (notch tip), ⌃⌥D, settings. «Open DiskPulse» opens the panel under the icon.
   Every switch shown is applied as an explicit choice, including leaving one off.
5. **Notifications** permission is requested by macOS the first time DiskPulse needs it.

Code: `Sources/DiskPulse/Install/AppInstallation.swift` (core), `Install/WelcomeViews.swift` (views),
`AppDelegate.startFirstRunFlow()`. Tests: `Tests/DiskPulseTests/InstallTests.swift`.

## Website

`sverkaus-website/diskpulse/` is a self-contained static module (relative URLs, system fonts, no trackers, RU/EN).
While its `release-config` says `"released": false`, download buttons read «Release coming soon»; while
`"repoPublic": false`, GitHub links are hidden. See that folder's README for the switch after the first release.

## Manual check before a release

On a clean macOS user (or VM): download the DMG with Safari → open → drag → eject → open from Launchpad →
confirm the Gatekeeper prompt → welcome → icon in the menu bar. Repeat once by opening the app straight from
the disk image: the move window must appear, the copy in Applications must open by itself, the image must eject.
