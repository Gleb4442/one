# Notes for coding agents

DiskPulse is a public, local-only macOS menu-bar app. Read `docs/ARCHITECTURE.md` first.

## Running builds and tests with DiskPulse

On a Mac with DiskPulse installed, submit heavy commands such as `swift build`
and `swift test` through ARM from the worktree you want to verify:

```sh
/usr/bin/python3 /Applications/DiskPulse.app/Contents/Resources/engine/arm.py run -- swift test
```

Use a background shell call when available and keep its execution ID. ARM waits
for disk space and a slot, then launches the command. If a hook already parked
the same Swift command, submit it with `run --ticket ID --` using the original
arguments and working directory to keep its place.

- Identify steps that depend on the result and defer them. While the command
  waits or runs, do useful independent work you can pause, such as reviewing a
  diff or reading another module. Otherwise, wait by execution ID.
- Keep the inputs stable while the command is queued or running. Do work that
  would change those inputs in a separate worktree, or defer it.
- Before starting a dependent step, collect the output and exit code by
  execution ID. A queued status means ARM accepted the request for waiting.
- Submit once and reuse the execution ID. If the command fails or is refused,
  read the reason before retrying. If a queued run is no longer needed, cancel
  your background call or use `arm.py cancel` with its ARM queue ID.

## Zones

- **Frontend** (free to restyle): `Sources/DiskPulse/{PulseTheme,ContentView,DiskCareCard,ConfirmSheet,SettingsView}.swift`, `AppIcon.icns`.
- **Core** (behavior, change with tests): `DiskPulseApp.swift`, `DiskMonitor.swift`, `DiskScanner.swift`, `Models.swift`, `DiskCare.swift`, `Updates/Update{Core,Transport,Installer,Controller}.swift`. `Updates/UpdateViews.swift` is frontend. `Install/AppInstallation.swift` (move to Applications, login item, Command Line Tools check) is core; `Install/WelcomeViews.swift` is frontend.
- **Engine** (deletes files, highest bar): `Engine/`. Every change needs a test in `Engine/tests/`.

A visual task touches only frontend files. If it seems to need a core or engine change, stop and ask.

## Hard rules

1. Views never delete files, start processes or call the engine directly; they call `DiskMonitor` / `DiskCareBridge`.
2. No network APIs (`URLSession`, `AsyncImage(url:)`, `urllib`, …) except in `Sources/DiskPulse/Updates/UpdateTransport.swift` (GitHub only, see `docs/UPDATES.md`). The privacy check blocks them everywhere else.
3. No personal data in code, strings, docs or images: no real home paths, names, private project names, screenshots of a real Mac. Use `/Users/me` or `~` in examples.
4. Destructive actions keep their confirmation sheet.
5. Before finishing: `swift build && swift test`, `python3 Engine/tests/test_safety.py`, `python3 Engine/tests/test_watch.py`, `python3 Engine/tests/test_regressions.py`, `python3 Engine/tests/test_audit_fixes.py`, `python3 Engine/tests/test_discovery.py`, `python3 Engine/tests/test_memory.py`, `python3 Engine/tests/test_smart.py`, `python3 Engine/tests/test_resume.py`, `python3 Engine/tests/test_hidden.py`, `python3 Engine/tests/test_git_garbage.py`, `python3 Engine/tests/test_pressure.py`, `python3 Engine/tests/test_arm_queue.py`, `python3 scripts/privacy_check.py`, `python3 scripts/test_privacy_check.py`.
7. Updater (`Sources/DiskPulse/Updates/`) is core: never weaken a signature, host or Developer ID check, and change it only with tests in `Tests/DiskPulseTests/UpdateTests.swift`.
6. Commit with `git config core.hooksPath .githooks` active; never bypass the hooks with `--no-verify`.
