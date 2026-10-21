# Architecture

DiskPulse has three layers. The split exists so that the look of the app can change freely without any risk to what gets deleted.

```
┌───────────────────────────── Frontend (look & feel) ─────────────────────────────┐
│ PulseTheme.swift · ContentView.swift · DiskCareCard.swift · ConfirmSheet.swift    │
│ SettingsView.swift · AppIcon.icns                                                 │
└──────────────────────────────────────┬────────────────────────────────────────────┘
                                       │ reads @Published state, calls actions
┌──────────────────────────────── Core (behavior) ──────────────────────────────────┐
│ DiskPulseApp.swift  menu-bar item, panel, hotkey                                  │
│ DiskMonitor.swift   state for the UI + actions (clean cache, end process, …)       │
│ DiskScanner.swift   disk/app/tab scanning; reviewed-cache discovery               │
│ Models.swift        data types                                                    │
│ DiskCare.swift      bridge to the engine + EngineConfig (paths, protected list)   │
│ Updates/            signed self-update from GitHub Releases (docs/UPDATES.md)     │
└──────────────────────────────────────┬────────────────────────────────────────────┘
                                       │ runs /usr/bin/python3, reads status.json
┌──────────────────────────────── Engine (Python) ──────────────────────────────────┐
│ Engine/diskcare.py   decides and deletes (allow-list, protection, live checks)    │
│ Engine/schedule.sh   installs/removes the 5-minute LaunchAgent                    │
└───────────────────────────────────────────────────────────────────────────────────┘
```

## Rules for changing the frontend

You can restyle, rearrange and reword anything in the frontend files. Keep these four rules and nothing else can break:

1. **No deleting from views.** Views never call `FileManager.removeItem`, `Process`, `kill` or the engine directly. They call `DiskMonitor` / `DiskCareBridge` actions, which carry the guards.
2. **No network.** No `AsyncImage(url:)`, `URLSession` or web links that load content. The only exception is the updater's `UpdateTransport.swift` (GitHub Releases, opt-in, signed; see [UPDATES.md](UPDATES.md)).
3. **No personal data.** No real paths, names, project names or screenshots of your own Mac in strings, previews or docs. The pre-commit privacy check blocks most of it.
4. **Keep confirmation for destructive actions** (`ConfirmSheet`) wherever something is deleted or a process ends.

`swift build && swift test` must pass. The tests check the engine contract and the cache guard, not the visuals.

## The contract between app and engine

| App → engine | Meaning |
|---|---|
| `diskcare.py status --json` | Fresh status (≈0.3 s) |
| `diskcare.py plan --trigger app --json` / `clean --trigger app --json --plan-id ID` | Clean now, returns status |
| `diskcare.py memory --act --json` | Memory check (≈0.5 s): strict orphans only under pressure, other steps as decisions; prints the `memory` section (`{"busy": true}` if another check runs). Without `--act` it only reports what it would do |
| `schedule.sh install / uninstall` | Automatic cleanup on/off |
| `schedule.sh notify on / off` | Notifications on/off |

Every plan item carries a stable `key` (path, udid or command); the app echoes the plan ID and the engine approves by key. On `clean --plan-id` the engine re-collects only the sweeps present in the plan and only paths leading to its keys, then re-checks each item before deletion. Worktree Git answers for plans are cached in `probe-cache.json` (30 min, keyed by worktree stamps); deletion never reads that cache. `status` never writes while a cleanup holds the lock.

Notifications: when the app is running and able to deliver it touches `app-heartbeat` on every queue drain (about every 3 s); while that file is younger than 30 s the engine appends to `notify-queue.json` under the `notify-queue.lock` flock, otherwise it calls `osascript`.

Engine → app: `~/Library/Application Support/diskcare/status.json`, decoded by `DiskCareStatus` in `DiskCare.swift`. Adding a field is fine; renaming or removing one breaks the app, and `swift test` catches it.

Optional fields the app may show: `status.unaccounted` — read-only discovery of large folders outside the cleanup list (`items[]` with `path`, `bytes`, `kind` = `auto` / `ask` / `unknown`, `hint`); plan items with `tier: "ask"` (deletable only with the confirmed plan, listed first; `downloads_ask` and `iphone_backups_ask` appear only in user-initiated plans) and `ask_bytes` (also counted in `deep_bytes`); `files.removed` — the removal journal. Agents and the CLI also have `diskcare.py discover` and `diskcare.py history`. `status.memory` — RAM (written by `memory` and the 5-minute tick, absent in old files): `level` = `ok` / `tight` / `pressure` / `critical` (worse at once, better only after 3 minutes), `headline`, `pressure` (kernel 1/2/4), `free_percent`, `swap_used_bytes`, `disk_free_bytes`, `eta_minutes` / `eta_reason` (forecast to critical from the free-memory trend and from swap growth against free disk space), `jetsam` (recent `JetsamEvent` reports by name), `top[]` (`name`, `kind`, `bytes`, `count`, `can_close`, `how` = `quit` / `simctl` / `docker`, `hint`), `auto[]` (strict orphans ended, or that would be ended), `offers[]`, `asked[]`, `actions[]`, `advice[]`. Memory decisions (`sweep` = `mem_quit` / `mem_sim` / `mem_docker`) are no longer created: open apps, simulators and Docker are never stopped (`MEM_OFFER_STOPS = False`), so `offers[]` and `asked[]` stay empty and `top[].can_close` is false. The app still decodes and answers such questions so an old pending one does not break. Questions for the person live in `decisions.json` (`pending[]`: `id`, `title`, `explain`, `safe`, `path`, `bytes`, `expires`); the app answers with `diskcare.py decide --id ID --approve|--decline` (JSON `{ok, freed?, reason?}`) and shows them in `DecisionPanel.swift`.

## Where the engine lives at runtime

`build_app.sh` copies `Engine/` into `DiskPulse.app/Contents/Resources/engine/`, and the app and the LaunchAgent run it from there. For development, point the app at your checkout: `DISKPULSE_ENGINE=$PWD/Engine .build/release/DiskPulse`.

## Snapshot mode

`DISKPULSE_SNAPSHOT=/tmp/card.png .build/release/DiskPulse` renders the cards and sheets to PNG (light and dark) and quits. Use it to check visuals without the menu bar. Don't commit those PNGs: they contain your real data.

The app never calls file-removal APIs for cache cleanup. Manual previews are stored locally, valid for two minutes and consumed once. `configure --auto-deep on|off` changes the explicit deep preference under the same lock. `terminate --pid PID --identity TOKEN` is separate from cleanup. `DISKCARE_STATE_DIR` isolates test/snapshot state for both Swift and Python.
