# Notes for coding agents

DiskPulse is a public, local-only macOS menu-bar app. Read `docs/ARCHITECTURE.md` first.

## Zones

- **Frontend** (free to restyle): `Sources/DiskPulse/{PulseTheme,ContentView,DiskCareCard,ConfirmSheet,SettingsView}.swift`, `AppIcon.icns`.
- **Core** (behavior, change with tests): `DiskPulseApp.swift`, `DiskMonitor.swift`, `DiskScanner.swift`, `Models.swift`, `DiskCare.swift`.
- **Engine** (deletes files, highest bar): `Engine/`. Every change needs a test in `Engine/tests/`.

A visual task touches only frontend files. If it seems to need a core or engine change, stop and ask.

## Hard rules

1. Views never delete files, start processes or call the engine directly; they call `DiskMonitor` / `DiskCareBridge`.
2. No network APIs anywhere (`URLSession`, `AsyncImage(url:)`, `urllib`, …). The privacy check blocks them.
3. No personal data in code, strings, docs or images: no real home paths, names, private project names, screenshots of a real Mac. Use `/Users/me` or `~` in examples.
4. Destructive actions keep their confirmation sheet.
5. Before finishing: `swift build && swift test`, `python3 Engine/tests/test_safety.py`, `python3 Engine/tests/test_watch.py`, `python3 Engine/tests/test_regressions.py`, `python3 Engine/tests/test_audit_fixes.py`, `python3 Engine/tests/test_discovery.py`, `python3 Engine/tests/test_memory.py`, `python3 scripts/privacy_check.py`.
6. Commit with `git config core.hooksPath .githooks` active; never bypass the hooks with `--no-verify`.
