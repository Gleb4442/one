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
│ Engine/activity.py   live snapshot of heavy work (`arm.py active`), read-only     │
│ Engine/pressure.py   always-on watcher: evicts rebuildable builds under pressure  │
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

### Live sections that poll the engine

The panel's «Сейчас пишут на диск» (`ActiveTasksSection.swift`, models and `ActiveTasksPoller` in `ActiveTasks.swift`, spec [ACTIVE_TASKS.md](ACTIVE_TASKS.md)) is the pattern for a section that shows live engine state. The bridge owns the poller (`DiskCareBridge.setActiveTasksVisible`, driven by `DiskMonitor.dashboardVisible`): it runs `arm.py active --json` every 2 s only while the panel is open, never two at once, slows to 10 s after three failures, and keeps the last good snapshot on error. Decoding is lossy: unknown fields are ignored, a malformed task is dropped, not the snapshot. Row order is the engine's. Actions go through `DiskCareBridge.taskAction` → `arm.py task <action> <id> --by human --json`; the reply's `text` goes to the panel's notice line. `DISKPULSE_ACTIVE_FIXTURE=<json>` replaces the engine with a file in snapshot mode and debug builds (sample: `Tests/DiskPulseTests/Fixtures/active-v1.json`); actions are then not sent.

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

Every plan item carries a stable `key` (path, udid or command). The app sends the plan ID and the selected zero-based row indices in `--plan-selection`. The engine validates the indices against that stored plan and approves the selected rows by key. On `clean --plan-id` the engine re-collects only the sweeps present in the plan and only paths leading to its keys, then re-checks each item before deletion. The separate space checklist passes its scan ID alongside selected row IDs, so a newer scan cannot replace the approved choices. Worktree Git answers for plans are cached in `probe-cache.json` (30 min, keyed by worktree stamps); deletion never reads that cache. `status` never writes while a cleanup holds the lock.

Notifications: the engine appends actionable events to `notify-queue.json` under the `notify-queue.lock` flock. When the bundled app has no fresh heartbeat, the engine asks macOS to launch that bundle in the background. Only DiskPulse submits banners to Notification Center. The app checks system permission, preferences, event age, current free space and pending decisions before presenting an event. Space alerts are limited to one per low-space episode. Build readiness is a separate opt-in, also available once via `arm.py wait-space --notify`.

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

Which class a command belongs to (build, test, install, sim, or light) is decided by `Engine/cmdclass.py`, for both the hooks and `arm.py run`. It looks at the command position, not at any mention: leading assignments and wrappers are stripped together with their flags, including flags that take a value (`env -u NAME`, `-C`, `-P`, `-S` string; `nice -n`; `sudo -u`; `caffeinate -t/-w`; `arch -arch/-e`; `timeout`/`gtimeout` with their duration; `xcrun --sdk/--toolchain`, while `xcrun --find` is light). A heredoc body is data and is skipped, unless the command that receives it is a shell (`bash <<EOF`), in which case the body is checked as commands. The class comes from the heavy command's own arguments, so `bash -c "xcodebuild test"` is `test`. Tests: `Engine/tests/test_cmdclass.py`.

### Task control: pause, resume, let one go first

`arm.py task pause|resume|prioritize <id>` (and `prioritize --mine`; spec: [ACTIVE_TASKS.md](ACTIVE_TASKS.md)) acts on `lease:<id>` (an `arm run` child tree or a queued ticket) and `proc:<pid>-<start>` (a build, render or install root seen in `ps`); `session:` ids are refused. Signals go through `diskcare.throttle_manual` with `extra_roots` (`control_roots`: build roots, render, install, ARM lease children; never apps or claude/codex): same pid, start and command, this user, SIGSTOP/SIGCONT of the tree. Such a pause is marked `hold` in `throttle.json`, so the disk queue never resumes it, and control never lifts a disk-queue pause by itself (an agent may not, a person may). `arm/control.json` (written under `SchedLock`, removed when empty) lists `paused` and `priority` (+ `priority_meta`: since when, until `control.priority_max_s`). `occupancy()` skips paused leases and pids, so the slot is free while the disk reserve stays; a prioritised ticket gets `PRIORITY_BOOST` in `_effective_priority`. There is no daemon, so `control_tick()` resumes what waited for a priority task that ended or ran out of time, oldest first, from `finish()`, the paused wrappers' `ControlWatch` (which also prints `arm: … приостановлена/продолжена` and keeps `HangWatch` off a paused child), every PreToolUse hook (one `stat` when nothing is in effect), `status/active/queue/task/inbox` and `diskcare` watch. Agents: `arm.json → control.agents` = `on` (6 actions per 10 min per session, `control-rate.json`), `own`, `off`. Every action is a `tasks.jsonl` line with `event: "control"` (no `ended`, so metrics ignore it). The owner's agent is told through `arm/inbox/<session>.jsonl`; the hook delivers up to 3 unread lines as `systemMessage` (stderr on a deny) and marks them read; `arm.py inbox` lists them. MCP: `arm_tasks`, `arm_pause`, `arm_resume`, `arm_prioritize`. Tests: `Engine/tests/test_task_control.py`.

### Live snapshot: `arm.py active`

`arm.py active [--json] [--fresh]` dispatches to `Engine/activity.py`, which answers "what heavy work is alive right now" for the panel (contract: [ACTIVE_TASKS.md](ACTIVE_TASKS.md), phase 1, JSON v1; the Swift side mirrors `Engine/tests/fixtures/active-v1.json`). It is read-only: no signals, no deletes, no scheduler lock, and it never imports `diskcare.py`.

- Processes come from libproc via ctypes (`proc_listpids`, `PROC_PIDTBSDINFO` for ppid, stopped state and exact start time); the full command line (`KERN_PROCARGS2`) is read only for processes whose name can be a heavy tool or an agent, because reading every command line costs more than `ps` itself. `ps -o pid,ppid,stat,lstart,command` is the fallback.
- Tasks: live ARM leases and queue tickets (`lease:<id>`; a lease's `pid`/`start` are its child's), heavy processes outside ARM classified by `cmdclass.py` plus renders (`ffmpeg`, `remotion render`, Remotion's headless Chrome and compositor folded into their `node` script, `blender -b`) and simulators (`launchd_sim`, `simctl`), each tree folded under its topmost heavy process (`proc:<pid>-<start>`); agent sessions (`session:<agent>:<id>`) only while they hold ≥ 500 MB or write ≥ 1 MB/s outside their listed tasks. A simulator booted more than 15 minutes ago that writes nothing and belongs to no session is left out.
- Owner: the nearest agent process up the tree (`claude`, `codex`), identified through `--resume`/`--session-id`, the job or scratchpad folder its shells name, or the worktree their cwd is in; else the lease's `session`, a hook reservation for the same folder, or the `sessions.json` worktree that contains the task's cwd. `sessions.json` is condensed into `arm/active-sessions.json` and re-read only when it changes; the ARM registry `arm/sessions/` is read without cleaning it.
- Measurements: `write_bps` is the `proc_pid_rusage` (`ri_diskio_byteswritten`) delta of the task's tree between two snapshots; `disk_write_bps` is the IOKit `IOBlockStorageDriver` "Bytes (Write)" delta. `bytes` is the size of the task's output (`-derivedDataPath`, the DerivedData folder of its workspace or `build/`, `--scratch-path`/`.build`, `node_modules`, render `out/`, simulator `data/`, a session's job `tmp` and scratchpad), measured with `os.scandir` at most 150 ms per call, carried over in `arm/active-sizes.json` and refreshed at most every 60 s (10 s when the top folder's mtime changed); `bytes_known` stays false until a full pass is done.
- Pause state: `arm/control.json` (written by `arm.py task`), `throttle.json` (`paused_by: "queue"`, or `human` for a manual pause) and the process state; a stopped tree that neither knows is `paused` with `paused_by: null` and no actions.
- The result is cached in `arm/active.json` for 2 s (with the counters the next call needs for rates); `--fresh` ignores it. Broken state files only add a line to `errors`. Tests: `Engine/tests/test_activity.py`.

### Disk queue: green and red light

`config.json → heuristics.arm_disk_queue` = `off` / `shadow` (default: writes what it would decide, delays nothing) / `on`. Settings are in `arm.json → disk_queue` (`floor_gb` 8, `backfill` shadow, `park_ttl_s` 900, `default_need_gb`).

Green only if free − reserves − what the first waiter ahead needs − own need stays at or above the floor; with nothing running, reserved or ahead, the lower `floor_idle_gb` (6) applies. Each waiter records in its ticket what holds it back (`wait_on`: `disk`, or `slot` when its own pool is full, it is not its pool's head, or memory or CPU say wait). A `slot` waiter holds no space for others and the evictor does not clear for it, since it could not start anyway; it is held for again once the disk is what it waits for. Reserves are the full estimated need of running leases plus half the default for builds seen only in `ps` (Xcode GUI, terminals: they cannot be held, only subtracted). Need comes from history per repository and command (`arm/need-history.json`, measured only when nothing else ran), with a margin, otherwise a default. Order is the existing priority plus aging, then FIFO; someone behind passes only if those ahead still fit.

New work waits in the hook or in `arm run`. The scheduler holds the full estimate of each running lease and grants each new lease under the same lock used to check the remaining space. With the queue `on`, measurement failures and scheduler timeouts cannot grant an unreserved start. The scheduler lock (`arm/sched.lock`) covers only reading the queue and leases, the decision and writing the lease or ticket. `ps`, its classification, the system snapshot and module imports are read before it, and the set of managed processes is re-checked under it. A waiter that cannot take the lock within `ACQUIRE_LOCK_WAIT` (2 s) stays queued and tries again in its wait loop. It never fails or starts without a lease because the lock is busy. Only an internal error other than a busy lock uses the old fallback: refuse for disk-enforced work, otherwise run without a lease. A red ticket stays parked for `park_ttl_s`. The agent can call `arm.py wait-space --ticket ID` and retry the same command after it receives `ready: true`. That result is advisory, independent of banners, and admission is checked again. A parked ticket expires if the agent leaves and does not retry. No command is replayed and no finished agent turn is reopened.

A managed command already waiting in `arm run` listens for changes to the queue, leases and completed proactive cleanup. It rechecks admission under the scheduler lock and starts in the same invocation after receiving a lease. Periodic checks cover changes outside ARM. The backfill report counts disk-blocked requests that would fit if they bypassed earlier requests, and separately counts those that could also leave enough room for the first request. The counters describe individual opportunities and do not combine them into a new schedule.

The daemon in `pressure.py` asks `clear_demand()` for the first ticket's need plus running reserves and the floor. It checks the same ticket and target before each proactive eviction, keeps caches of active or paused owners, and prefers a cache that covers the shortfall with minimal excess within the coldest eligible rank. It acts with `pressure_crisis` or `pressure_evict` on, or with `disk_queue.cleanup: "on"` while the ARM disk queue is on. The queue-only mode acts on finished or dead tasks' rebuildable outputs. `active_paths()` includes the folders and declared paths of waiting tickets.

Evidence: `~/Library/Logs/diskcare-queue.jsonl` (commands only in classified form), `arm.py audit`, `arm.py queue`, `arm.py why ID`, `arm.py report --hours N`.

The cleanup engine reads `arm.active_paths()` in `Live` (`Live.busy`, `arm_busy`): a path inside or above the folder of a live ARM task or registered session counts as busy. Adding ARM can only make the engine keep more.

## Pressure eviction

`Engine/pressure.py` is a small always-on process (`schedule.sh pressure install`, label `local.diskpulse.pressure`, `KeepAlive`, not Background QoS): one `statvfs` every 12 s, the fall rate over the last 3 minutes, and time to zero. With the disk queue enforced, a separate sampling loop checks the Data volume every 12 seconds, or every 2 seconds near the floor or during a fast drop. It pauses verified managed build trees at the floor plus a margin, with a larger margin during a burst. It journals process IDs and kernel start times before signalling and resumes the recorded tree once space recovers. This loop runs independently of eviction, process discovery for cleanup, and status publication. It restarts itself when `config.json` or the engine file changes, because protections are computed at import. The 5-minute `watch` tick stays for memory, discovery and routine cleanup.

The ARM hang watcher (`HangWatch` in `arm run`) treats a managed command whose process tree contains a stopped process (`ps` state `T`) as paused, not hung, whoever stopped it: this pressure loop, `arm.py task pause`, or Ctrl-Z. Time spent stopped is excluded from the command's elapsed run time. Before 2026-11-28 a build paused here for low disk was killed as hung after five minutes without CPU while others waited.

Mode: `config.json → heuristics.pressure_evict` = `off` / `shadow` (default) / `on`. In `shadow` it decides and writes `pressure_evict:*` lines to `diskcare-shadow.jsonl`; `diskcare.py pressure --shadow-report` sums them up. Nothing is renamed, deleted or paused, and `quarantine()` itself refuses unless the mode is `on`.

A pass under pressure: `registry()` names every rebuildable object (worktree and checkout `.build`, job-tmp builds and package stores, `/private/tmp` builds and package stores, DerivedData projects, Codex artifact builds, old Remotion bundles, Instruments traces). Every path also goes through `permitted()` and `second_key()`. Activity is the newest write to files (not directories, not `info.plist`, `CACHEDIR.TAG`, `Session.modulevalidation`), with future mtimes ignored. The ladder gives the silence needed: under 20 GB 6 h, under 12 GB 1 h, under 8 GB or under 15 minutes to zero 20 min, under 5 GB 10 min. The oldest goes first until 15 GB (20 GB for what has been silent 6+ h), plus what the current fall will take in 3 minutes.

Risk levels: (1) rebuildable outside live processes is automatic and journaled in `diskcare-removed.jsonl` (`sweep: pressure_*`). (2) Builds of `working` / `blocked` jobs without writes or processes need `evict_paused_job_builds` (off by default), then only under 5 GB, oldest first. (3) Everything else is not in the registry at all. A live build, a cwd, an argument or an open file always means busy; a lone `sourcekit-lsp` / `SourceKitService` does not, under 8 GB.

Removal is two steps: `quarantine()` renames into `<state dir>/trash/<id>/item` on the same volume, the holders and writes are checked again, and then `purge_quarantined()` deletes with a time budget. If anyone opened or wrote to it, it goes back. `recover()` handles a crash at any step. A decline records who said it and until when (`decide --by human|agent`; human 30 days, agent 2 hours, old entries without a source 1 day). In `on` mode the engine stops asking about `derived_ask` and `tmp_builds_ask`, and `jobs_cache_ask` when level 2 is on.

Status: `status.pressure` (from `pressure.json`) has `mode`, `engine_freed_bytes`, `returned_itself_bytes`, `writers[]`, `blockers[]` (only paths that still exist), `escalation`, `stale`. `last_clean` gained `freed_engine` and `returned_itself`; `freed_df` stays the raw `df` difference. When the reserve is under 10 GB and automation is out of options, one local notification names what is missing and one step, once per episode.

The build queue (`throttle_tick(eta_s=…)`) pauses the youngest build when under 10 minutes to zero and under 12 GB, as well as under `throttle_pause_gb`. It pauses even the last running build under 1 GB and under 5 minutes to zero, for at most 20 minutes. Every skipped pause has a `skip` reason. While the process is alive in `on` mode the `watch` tick leaves the queue to it.

### Crisis scenario

`config.json → heuristics.pressure_crisis` = `off` / `shadow` (default) / `on`, separate from `pressure_evict`. `classify()` picks a mode from free space, time to zero, running builds, live sessions and swap: crisis under 5 GB, up to 7 GB with many sessions and heavy swap, or under 10 minutes to zero below 8 GB; extreme under 2 GB, under 3 GB with 10+ sessions, or under 3 minutes to zero with 3+ builds below 12 GB.

`Scenario` runs one episode and journals each stage to `~/Library/Logs/diskcare-crisis.jsonl`: (0) pause without walking the disk: the youngest build in a crisis, all but the oldest in extreme; (1) one snapshot with an owner per candidate; (2) rank by importance: finished and dead, old idle sessions, editor-only holders, paused jobs, live owner, then large and cheap to rebuild first; (3) evict, re-measuring `df`, until the target; (4) if short: `simctl erase` idle simulators (only with `erase_idle_simulators`), caches of closed apps from the allow-list, dead clean pushed worktrees through `session_action` with its backup; (5) resume from 10 GB; (6) one notification with the result, and one step only when automation is exhausted.

Owner rules apply in every mode, including the ordinary pass: a live, warm, paused or unknown owner needs 30 minutes without writes, no visible owner 20, a finished job 10. An open file or a build process always means busy; only a pause is possible then. Paused jobs: in extreme only with `pressure_crisis: on`, in a crisis by `evict_paused_job_builds`. Level-3 protections are the same in every mode. `diskcare.py pressure --crisis-forecast --json` is read-only and prints what the scenario would take now.

### Asking about builds of live owners

`config.json → heuristics.ask_live_builds` = `off` / `shadow` / `on` (default). Asking never deletes: only `decide --id ID --approve` does, through the usual decision path (`run_clean`, same inode, `remove()`).

Under 8 GB free or during a crisis episode, the daemon (at most every 5 minutes) and the regular decision scan look for rebuildable builds the eviction skips because their owner is alive: worktree and checkout `.build`, a build or package subfolder of a job's `tmp` (never the whole `tmp`: logs and scripts stay), DerivedData projects, and shared `/tmp` build or package folders that a live job references in its `state.json` or transcript tail. A candidate has no writes for 60 minutes, no open files except an editor (`sourcekit-lsp`, `SourceKitService`), and no process naming its path. The owner is explicit and shown in the question (`sweep: live_build_ask`, extra field `owner`): the Claude job (id, title, state), any `claude` / `codex` process whose cwd is inside the folder (including `claude bg-spare`), and the git branch, noting unpushed commits live in `.git`, not in the build. Finished jobs without a process are not asked about; their builds leave by the ordinary rules. On approval the folder is checked again; a new write or holder refuses with the reason. `shadow` writes `ask_live_builds:*` lines to `diskcare-shadow.jsonl` only.

### Explaining a disk crisis and asking about pausing builds

`config.json → heuristics.crisis_explain` = `off` / `shadow` / `on` (default). It only informs and asks; `pressure_evict`, `pressure_crisis` and `arm_disk_queue` keep their defaults.

Under 4 GB free (or in a crisis episode) while space is falling faster than 20 MB/min, or under 1 GB at any rate, the daemon (every 20 s) or, without a live daemon, the `watch` tick writes one plain summary: free space, rate in GB/min, minutes to full, every build of this user (project from `-project` / `-workspace` / cwd, worktree, Claude job title, how long it runs, paused and by whom), swap on disk with the heaviest apps from the memory section, and what the engine already did (paused builds, recent cleanup, evicted builds, or nothing). It lives in `crisis-explain.json` and `status.crisis_explain` (`headline`, `lines[]`, `builds[]`, `swap_bytes`, `apps[]`, `did[]`) until free space is back at `throttle_resume_gb`. One notification on entry and one more below 1 GB. `diskcare.py crisis [--json]` prints it.

While it is active, `decisions.json` gets one question per build, ahead of the other questions: `build_pause` ("Поставить на паузу") for every running build including the last one, `build_resume` ("Продолжить") for builds the queue or the person paused. Builds stopped by someone else are not asked about. Approval runs `throttle_manual()` under the queue lock: the pid must still be a build root of this user with the same start time and the same command, then SIGSTOP (root first, then descendants) or SIGCONT. A person's pause is marked `manual` and resumes only at `throttle_resume_gb` (8 GB), not when other builds finish; a person's resume is spared from automatic pausing for 15 minutes. Declining hides that build's question for 30 minutes. Nothing is ever killed or deleted, and apps are only named as advice.

Every automatic pause of the build queue is announced (also when the crisis scenario mutes its other notifications): what was paused, why (free space, time to full, how many builds run in parallel) and when it resumes. The same text is in `status.throttle.paused[].text` and in `throttle.notice`.

The ARM red-light text says what really happens to space: the engine frees it only with `pressure_evict` or `pressure_crisis` on; otherwise it says that space comes from other builds finishing or the person answering.

## Where the engine lives at runtime

`build_app.sh` copies the engine modules (`diskcare.py`, `cmdclass.py`, `arm.py`, `activity.py`, `pressure.py`, `schedule.sh`) into `DiskPulse.app/Contents/Resources/engine/`, and the app and the LaunchAgent run it from there. For development, point the app at your checkout: `DISKPULSE_ENGINE=$PWD/Engine .build/release/DiskPulse`.

## Snapshot mode

`DISKPULSE_SNAPSHOT=/tmp/card.png .build/release/DiskPulse` renders the cards and sheets to PNG (light and dark) and quits. Add `DISKPULSE_ACTIVE_FIXTURE=Tests/DiskPulseTests/Fixtures/active-v1.json` for the «Сейчас пишут на диск» section (`-active`, `-active-hover`, `-active-expanded`, and inside `-panel`). Use it to check visuals without the menu bar. Don't commit those PNGs: they contain your real data.

The app never calls file-removal APIs for cache cleanup. Manual previews are stored locally, valid for two minutes and consumed once. `configure --auto-deep on|off` changes the explicit deep preference under the same lock. `terminate --pid PID --identity TOKEN` is separate from cleanup. `DISKCARE_STATE_DIR` isolates test/snapshot state for both Swift and Python.
