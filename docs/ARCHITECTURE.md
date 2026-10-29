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
│ Engine/arm.py        Agent Resource Manager: admission control, never deletes     │
│ Engine/cmdclass.py   command parser shared by guard and ARM                       │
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
| `diskcare.py sessions --scan --json` | Inventory of agent sessions (read-only; also written to `sessions.json` by the tick every `session_scan_hours`) |
| `diskcare.py session --id ID\|all --action cache\|whole\|keep\|pin --token FP --approve --json` | Act on one shown session (token = its `fingerprint`; for `all` — the `scan_id`): re-check, back up, delete. `{ok, freed?, reason?, backups?}` |
| `diskcare.py restore --session ID [--dry-run]` | Return what the session's backup holds |
| `schedule.sh install / uninstall` | Automatic cleanup on/off |
| `schedule.sh notify on / off` | Notifications on/off |

Every plan item carries a stable `key` (path, udid or command); the app echoes the plan ID and the engine approves by key. On `clean --plan-id` the engine re-collects only the sweeps present in the plan and only paths leading to its keys, then re-checks each item before deletion. Worktree Git answers for plans are cached in `probe-cache.json` (30 min, keyed by worktree stamps); deletion never reads that cache. `status` never writes while a cleanup holds the lock.

Notifications: when the app is running and able to deliver it touches `app-heartbeat` on every queue drain (about every 3 s); while that file is younger than 30 s the engine appends to `notify-queue.json` under the `notify-queue.lock` flock, otherwise it calls `osascript`.

Engine → app: `~/Library/Application Support/diskcare/status.json`, decoded by `DiskCareStatus` in `DiskCare.swift`. Adding a field is fine; renaming or removing one breaks the app, and `swift test` catches it.

Optional fields the app may show: `status.unaccounted` — read-only discovery of large folders outside the cleanup list (`items[]` with `path`, `bytes`, `kind` = `auto` / `ask` / `unknown`, `hint`); plan items with `tier: "ask"` (deletable only with the confirmed plan, listed first; `downloads_ask` and `iphone_backups_ask` appear only in user-initiated plans) and `ask_bytes` (also counted in `deep_bytes`); `files.removed` — the removal journal. Agents and the CLI also have `diskcare.py discover` and `diskcare.py history`. `status.memory` — RAM (written by `memory` and the 5-minute tick, absent in old files): `level` = `ok` / `tight` / `pressure` / `critical` (worse at once, better only after 3 minutes), `headline`, `pressure` (kernel 1/2/4), `free_percent`, `swap_used_bytes`, `disk_free_bytes`, `eta_minutes` / `eta_reason` (forecast to critical from the free-memory trend and from swap growth against free disk space), `jetsam` (recent `JetsamEvent` reports by name), `top[]` (`name`, `kind`, `bytes`, `count`, `can_close`, `how` = `quit` / `simctl` / `docker`, `hint`), `auto[]` (strict orphans ended, or that would be ended), `offers[]`, `asked[]`, `actions[]`, `advice[]`. Memory decisions (`sweep` = `mem_quit` / `mem_sim` / `mem_docker`) are no longer created: open apps, simulators and Docker are never stopped (`MEM_OFFER_STOPS = False`), so `offers[]` and `asked[]` stay empty and `top[].can_close` is false. The app still decodes and answers such questions so an old pending one does not break. Questions for the person live in `decisions.json` (`pending[]`: `id`, `title`, `explain`, `safe`, `path`, `bytes`, `expires`); the app answers with `diskcare.py decide --id ID --approve|--decline` (JSON `{ok, freed?, reason?}`) and shows them in `DecisionPanel.swift`.

## Agent sessions

`sessions.json` (`SessionsReport` / `AgentSession` in `DiskCare.swift`, window in `SessionsPanel.swift`) lists what each agent session left behind: a Claude job's `tmp`, a Claude worktree (`**/.claude/worktrees/<name>`), a Codex worktree (`~/.codex/worktrees/<name>/<repo>`), a Codex thread's artifacts (`~/.codex/visualizations/<y>/<m>/<d>/<thread>`) and `/private/tmp` entries tied to it by name (unowned ones are their own `tmp` session). Each session has `parts[]` (`cat` = `cache` / `data` / `worktree`, `copy` = what the backup keeps), `checks` (`procs`, `clean`, `pushed`: `ok` / `bad` / `unknown` / `na`), `blockers[]` (why it cannot go whole), `can_cache`, `can_whole`, `offered` and a `fingerprint`. A session is inactive after `session_idle_hours` (24) without activity — max of mtime/ctime/birthtime over the tree, times more than an hour in the future ignored — with no process holding or mentioning its paths and no transcript touched. A worktree goes whole only when `git status` is empty and HEAD is on a remote branch or merged into main, and then only through `git worktree remove` without `--force`. Before any deletion the session is inspected again (fingerprint must match), backed up to `<state dir>/backups/<date>/<session>/` (manifest; `git bundle` of unpushed commits, `git diff`, untracked and ignored non-cache files ≤ `backup_untracked_mb`; text artifacts ≤ `backup_artifacts_mb`; media and rebuildable caches listed without a copy), and a failed backup cancels the deletion. Backups are kept `backup_days` (14). Codex titles come from `~/.codex/state_*.sqlite`, opened read-only.

Sessions are split by agent: every session has `agent_id` (`claude`, `codex`, `antigravity`, … ; `""` = unknown — an unowned `/private/tmp` entry gets one only from an agent word in its name), and `sessions.json` carries `agents[]` (`id`, `name`, `count`, `listed`, `bytes`, `freeable`). The panel's switcher (`SessionAgents` in `SessionsPanel.swift`) filters by it; `session --id all --agent X` cleans caches only for that agent's sessions (`--agent ''` = unowned), `sessions --agent X` filters the CLI list. Kinds in `VIEW_ONLY_KINDS` (today `antigravity`; its temp dirs `brain/<uuid>/.tempmediaStorage` and `.system_generated/click_feedback` are `cache` parts with `copy: "temp"` — the only paths open under `~/.gemini` (`gemini_closed`, `_GEMINI_OPEN`); a conversation with them gets `cache_only` and can be cache-cleaned, without them it is `view_only`; `~/.gemini/antigravity/conversations/<id>.db|pb` + `brain/<id>`, titles from `conversation_summaries.db` opened read-only) are inventoried with `view_only: true`, `listed` instead of `offered`, `freeable: 0`; `session` refuses `cache`/`whole`/`pin` for them (only `keep` hides one).

## Agent Resource Manager (ARM)

The full guide to how ARM works is [ARM.ru.md](ARM.ru.md).

`Engine/arm.py` decides when heavy work may start (see [ARCHITECTURE_GAP_ANALYSIS.md](ARCHITECTURE_GAP_ANALYSIS.md) and [IMPLEMENTATION_REPORT.md](IMPLEMENTATION_REPORT.md)). It has no daemon. State lives in `<state dir>/arm/`:

- `leases/<id>.json` + `<id>.lock`: a running managed task, alive while its `arm run` process holds the flock.
- `leases/h-<tool_use_id>.json`: a hook reservation with `expires`.
- `queue/<id>.json`: a waiter; its mtime is the heartbeat.
- `sessions/<id>.json`: registered agent sessions.
- `tasks.jsonl` (1 MB, one rotation), `adaptive.json`, `errors.log`, `BYPASS`.

The app reads `arm.py agents --json` (Settings → «Агенты», the panel's `AgentsBanner`) and connects or disconnects agents with `arm.py integrate claude|codex --apply|--disconnect --json` through `DiskCareBridge.setAgent`.

Optional config: `<state dir>/arm.json`. A broken file means defaults; it never blocks a build.

The cleanup engine reads `arm.active_paths()` in `Live` (`Live.busy`, `arm_busy`): a path inside or above the folder of a live ARM task or registered session counts as busy. Adding ARM can only make the engine keep more.

## Where the engine lives at runtime

`build_app.sh` copies the engine modules (`diskcare.py`, `cmdclass.py`, `arm.py`, `schedule.sh`) into `DiskPulse.app/Contents/Resources/engine/`, and the app and the LaunchAgent run it from there. For development, point the app at your checkout: `DISKPULSE_ENGINE=$PWD/Engine .build/release/DiskPulse`.

## Snapshot mode

`DISKPULSE_SNAPSHOT=/tmp/card.png .build/release/DiskPulse` renders the cards and sheets to PNG (light and dark) and quits. Use it to check visuals without the menu bar. Don't commit those PNGs: they contain your real data.

The app never calls file-removal APIs for cache cleanup. Manual previews are stored locally, valid for two minutes and consumed once. `configure --auto-deep on|off` changes the explicit deep preference under the same lock. `terminate --pid PID --identity TOKEN` is separate from cleanup. `DISKCARE_STATE_DIR` isolates test/snapshot state for both Swift and Python.
