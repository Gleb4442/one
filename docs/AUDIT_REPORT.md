# DiskPulse audit (before the Agent Resource Manager work)

Scope: the whole repository at commit `7081ab5` on branch `arm`. That commit is `origin/main` plus the uncommitted speed work that was in the main checkout, and its `Engine/diskcare.py` is byte-identical to the engine installed in `/Applications/DiskPulse.app`. It was a read-only audit: no engine command that deletes, stops or reconfigures anything was run on the real machine.

Labels used below:

- **[M]** measured on the real machine
- **[C]** confirmed by reading the code (function names and line numbers refer to `Engine/diskcare.py` at `7081ab5`)
- **[U]** not verified

## 1. What DiskPulse is today

DiskPulse is a local-only macOS menu-bar app with a Python engine that keeps the internal SSD from filling up under heavy AI-agent development: Claude Code and Codex sessions, git worktrees, Xcode and SwiftPM builds, simulators. It has three layers (see [ARCHITECTURE.md](ARCHITECTURE.md)):

| Layer | Files | Language | Role |
|---|---|---|---|
| Frontend | `Sources/DiskPulse/{PulseTheme,ContentView,DiskCareCard,ConfirmSheet,SettingsView,…}.swift` | SwiftUI | Panel, cards and confirmation sheets |
| Core | `DiskPulseApp.swift`, `DiskMonitor.swift`, `DiskScanner.swift`, `DiskCare.swift`, `Updates/`, `Install/` | Swift | State, polling, engine bridge, updater, login item |
| Engine | `Engine/diskcare.py` (8300 lines), `Engine/schedule.sh` | Python 3.9 (`/usr/bin/python3`, stdlib only) | Decides and deletes; memory check; Bash guard; session hooks |

Supporting files: `install.sh`, `uninstall.sh`, `build_app.sh`, `scripts/release.py`, `scripts/privacy_check.py`, and `.githooks` (pre-commit privacy check).

### 1.1 Entry points and how they start

| Entry point | Started by | How often | Notes |
|---|---|---|---|
| `diskcare.py watch` | LaunchAgent `local.diskpulse.diskcare` (`schedule.sh`) | Every 300 s plus `RunAtLoad`. `Nice 10`, `LowPriorityIO`, `ProcessType Background` [C][M] | Runs even when the app is closed. No timeout; a tick ran up to 354 s [M] |
| `diskcare.py hook` | Claude Code `SessionStart`/`SessionEnd` → `~/.claude/hooks/disk-guard.sh` | Per session event; skipped if the last clean was under 10 min ago (`HOOK_MIN_GAP`) | Always exits 0. Budget 30 s, but `Live()` lsof retries before the budget can take up to 180 s [C] |
| `diskcare.py guard` | Claude Code `PreToolUse` (matcher `Bash`) | **Every Bash tool call** | Exit 2 refuses heavy commands below `guard_gb`, or a third parallel build below 20 GB. Takes 0.11–0.14 s and 47 MB RSS [M] |
| `status`, `plan`, `clean --plan-id`, `memory --act`, `decide`, `configure`, `terminate` | Swift app (`DiskCareBridge`) | `memory --act` at most once a minute on a pressure alarm; `status` when the panel opens; the rest are user actions [C] | `clean` from the app needs a confirmed plan ID (≤120 s, single use) |
| `discover`, `history`, `audit`, `decisions` | CLI, agents | On demand | Read-mostly |
| DiskPulse.app | SMAppService login item (optional) | Resident | Timers: 2 s button, 3 s quick stats, about 15 s memory sysctl, 15 s status file (2 s while busy) [C]. 0.0 % CPU and 52 MB RSS when idle [M] |

**Outside the repo but interacting with it [M]:** `~/.local/share/disk-sentinel/sentinel.py` is a 228-line read-only watcher started by a Claude session. It polls every 60 s and logs to `~/Library/Logs/disk-sentinel.log`. It calls the installed engine and deletes nothing, but it is a second poller.

### 1.2 State, configuration and logs [C][M]

- State dir: `~/Library/Application Support/diskcare/` (overridable with `DISKCARE_STATE_DIR`). It holds:
  - `state.json` (18 KB): samples, cooldowns and history
  - `status.json` (12 KB): the app contract
  - `memory.json`, `decisions.json`, `pending-plan.json`, `probe-cache.json`, `codex-refs-cache.json`, `config.json`
  - lock files `lock`, `memory.lock`, `decisions.lock`, `notify-queue.lock`
- Config: `config.json` is optional and validated. If it is invalid, every clean is refused. Unknown keys are ignored.
- Logs in `~/Library/Logs/`:

  | File | Size | Growth |
  |---|---|---|
  | `diskcare.jsonl` | 182 KB | about 6 KB/day |
  | `diskcare-removed.jsonl` | 456 KB | about 50 KB/day |
  | `diskcare-scheduled.log` | 75 KB | about 6 KB/day |

  **None of them is rotated** [M][C]. Only `diskcare-shadow.jsonl` has a cap.

### 1.3 System dependencies [C]

- `/usr/bin/python3` (the Xcode/CLT Python 3.9).
- `ps`, `lsof`, `du`, `find`, `git`, `xcrun simctl`, `sysctl`, `vm_stat`, `top`, `memory_pressure`, `hdiutil`, `getconf`, `osascript`.
- Optional: `docker`, `brew`, `pnpm`, `uv`.
- `ctypes` calls: `setiopolicy_np`, `setpriority`, `proc_pidinfo`.

No sudo or root anywhere. The LaunchAgent is per user. The app has no privileged helper.

### 1.4 Permissions [C][M]

- The engine inherits the app's TCC rights when the app starts it. Run from launchd, it avoids TCC-protected folders on purpose.
- The installed app is ad-hoc signed with no entitlements [M], although `build_app.sh` always passes the Apple Events entitlement. Folder-access prompts can come back after a reinstall.
- `app-heartbeat` has not been written on this Mac in 23 h of uptime [M]. The app has no notification permission, so the engine falls back to `osascript` notifications.

## 2. Existing features

"Verdict" is the decision for the ARM work: KEEP, EXTEND, REFACTOR, REPLACE or REMOVE. Details are in [ARCHITECTURE_GAP_ANALYSIS.md](ARCHITECTURE_GAP_ANALYSIS.md).

| # | Feature | Data used | Frequency | Child processes | Side effects | Error handling | Verdict |
|---|---|---|---|---|---|---|---|
| F1 | **Free-space monitor and forecast** (`add_sample`, `fill_rate`, `assess`, `decide`) | `statvfs(/System/Volumes/Data)`; up to 120 samples over 6 h; 45-min regression | Every watch tick | none | `state.json` | Unknown free space means no action | KEEP |
| F2 | **Automatic safe clean** (`run_clean` → `collect` → `apply_items`) | About 40 sweeps (§2.1) | When low (<20 GB), forecast, emergency (<3 GB) or routine (every 6 h) | ps, full `lsof -u`, du, git, find, simctl, … | Deletes rebuildable data; journal | Unknown means keep; self-test before every real clean; budget 300/600 s | KEEP, plus EXTEND (lease awareness) |
| F3 | **Deep/ask tiers and plan approval** | `pending-plan.json`, item keys and inode identities | User action | as F2 | Deletes approved items only | Identity mismatch means skip | KEEP |
| F4 | **Decisions** (questions for the user) | `decisions.json`, 1-day expiry | `scan_decisions` every 30 min when tight | full lsof | none until answered | Re-checks at deletion | KEEP |
| F5 | **Discovery of unaccounted big folders** | `du` within a budget | Every 3 h when tight | du | `status.unaccounted` | Budgeted | KEEP |
| F6 | **Growth attribution** (hotspots) | `du` of configured hotspots | Every 15 min when the disk is melting | du (90 s budget) | status field | Budgeted | KEEP |
| F7 | **Memory check** (`memory_tick`) | `kern.memorystatus_vm_pressure_level`, `memorystatus_level`, swap, `vm_stat`, `top`, jetsam names | Every watch tick, plus the app at most once a minute under alarm | sysctl, vm_stat, ps (×2), top, lsof per orphan candidate | `memory.json`, status patch | Own lock; exceptions are swallowed | EXTEND (§5) |
| F8 | **Strict orphan reaping** (`reap_orphans`, `mem_reap`) | ps, `proc_pidinfo` token, lsof | After every clean; `mem_reap` only when memory is urgent | lsof, ps | **SIGTERM** to identity-checked orphans (PPID 1, old, deleted cwd, or MCP/LSP with dead stdio) | Token re-check before the signal | KEEP (narrow; one volume edge case, R9) |
| F9 | **Bash guard** (`guard`) | statfs, `ps` for builds | Every Bash tool call (Claude only) | `ps` when 5–20 GB is free | Blocks the command with exit 2 | Fails open on any exception | REFACTOR into the ARM admission gate (keep the same refusals) |
| F10 | **Session hook** (`hook`) | as F2 | Session start/end, rate-limited | as F2 | Cleans | Exit 0 always | KEEP, with a known latency issue (R7) |
| F11 | **Notifications** | heartbeat + queue, or `osascript` | On level changes, blocked plans, big frees | `osascript` | macOS notification | Gated by `notify` | KEEP |
| F12 | **Warm plan cache** (`maybe_warm_plan`) | worktree git probes | Every 20 min when not ok and the app is in use | git, du | `probe-cache.json` | Budgeted | KEEP |
| F13 | **Swift live view** (`DiskMonitor`) | volume resource values, swap, pressure sysctls, DispatchSource memory pressure | 3 s / 15 s / events | engine `memory --act` | UI | n/a | KEEP; natural place to show ARM status later |
| F14 | **Process end and browser-tab close** (app) | engine identity token; AppleScript | User action with confirmation | `osascript` | SIGTERM / tab close | Token re-check | KEEP |
| F15 | **Updater** | GitHub Releases, signed | Daily | none | Replaces the app | Signature, host and team checks | KEEP (out of ARM scope) |

### 2.1 Cleanup sweeps that matter for agent workloads [C]

| Sweep | Target | Main "in use" checks |
|---|---|---|
| `jobs_tmp`, `jobs_tmp_ask`, `jobs_cache_ask` | `~/.claude/jobs/<id>/tmp` | Claude roster liveness, terminal state, `resume_guard` (transcript warmth 7 d), lsof, 15-min writes |
| `derived_orphans`, `derived_idle`, `derived_ask` | Xcode DerivedData | Workspace missing, `info.plist LastAccessedDate`, lsof, fresh writes (`fresh_by_find`) |
| `module_cache`, `pif`, `nsird`, `coredevice_deltas` | Xcode/CoreDevice caches | Idle time, lsof |
| `worktree_caches`, `worktree_ask` | `.claude/worktrees/*/{.build,node_modules}`; `git worktree remove` (ask) | Worktree activity (index/HEAD/reflog mtimes, git status), session warmth, git_busy, lsof |
| `spm_builds_idle` | SwiftPM `.build/<part>` in any checkout | Running swift/xcodebuild with cwd in the checkout, idle time |
| `tmp_builds`, `tmp_builds_ask`, `tmp_ask` | `/private/tmp/*` build folders | Idle time 2–24 h, running builds |
| `sims`, `sims_ask`, `unavailable_sims` | CoreSimulator devices (delete, or erase with consent) | Only `Shutdown` devices, UDID not mentioned in ps, re-check before acting |
| `git_pack_garbage`, `codex_refs_ask`, `git_repack_pending` | Abandoned pack temp files; Codex snapshot refs plus repack/prune | git_busy |
| `tool_caches`, `app_support_caches`, `old_logs`, `updater_leftovers`, `firmware`, `docker`, `pkg_prune`, `sign_clones`, `downloads_ask`, `iphone_backups_ask`, `ai_models_ask` | Package-manager, app, log and installer caches | App open (lsof / SingletonLock), idle time |

## 3. Critical check: can DiskPulse delete data an active agent is using?

**Short answer:** for Claude Code and Codex the protection is layered and fails closed. For other agents, and for builds that pause, rebuildable caches can be deleted while work is still "in progress". Source code, `.git` contents and documents are never deleted. The one exception is the consent-only `git worktree remove`, which also removes git-ignored files (R2).

How "active" is detected [C]:

1. lsof open files and cwd. If lsof fails, everything counts as busy.
2. ps command lines that mention the path.
3. Claude daemon roster liveness. If the roster is unreadable, every job counts as alive.
4. Session index of Claude transcripts and Codex rollouts. An incomplete index counts as warm.
5. Worktree activity stamps and git status edit times.
6. 15-minute write windows checked at deletion time.
7. `git_busy`.
8. Running swift/xcodebuild processes with their cwd.
9. Simulator state.
10. App liveness for app caches.

Each target is re-checked immediately before deletion (`last_look`).

Gaps:

| ID | Gap | Likelihood | What is lost |
|---|---|---|---|
| G1 | Agents other than Claude/Codex (Hermes, Cursor, Gemini/Antigravity, a plain terminal) are not in the session index. Their worktree or `/private/tmp` builds are protected only while a process holds a cwd or file there | Medium | Rebuildable caches (node_modules, `.build` parts, tmp builds) |
| G2 | Worktree idle time ignores plain file edits when the idle threshold is ≥24 h | Low–medium | node_modules (rebuildable) |
| G3 | A build that pauses longer than its idle window (an agent waiting for the user) loses its cache. Windows shrink to 2–6 h when space is low | Medium when space is low | Rebuild time |
| G4 | DerivedData from CLI-only builds: whether `xcodebuild` updates `LastAccessedDate` is [U] | Unknown | Rebuildable |
| G5 | Reads are invisible: a process reading an old cache without an open file or cwd there is not seen | Low | A running tool may break mid-run |
| G6 | Partial deletion: a fresh entry found mid-walk aborts after some siblings were already removed | Low | A half-removed cache can fail oddly |
| G7 | Roster schema dependency: if the pid keys are renamed, every job looks dead (silently, after a Claude Code update) | Low | Job-tmp caches |
| G8 | 30 s reuse of the guard snapshot | Low | Rebuildable |
| G9 | Worktrees outside the known roots are not enumerated. This fails safe for worktree sweeps; their `.build` is still swept as a SwiftPM checkout | — | Rebuildable |

**The engine has no way to learn that a task is active from the task itself.** There is no lease, registration or marker an agent or build can hold. The ARM work closes this gap directly (see the plan, Phase 1–2).

## 4. Performance and own cost

### 4.1 Measured [M]

| Command | Wall | CPU (user+sys) | Max RSS |
|---|---|---|---|
| `status --json` | 0.14–0.15 s | 0.13 s | 47.5 MB |
| `memory --json` (no `--act`) | 0.69–0.74 s | 0.70 s (mostly `top -l 1`, [U]) | 49 MB |
| `guard` (every Bash call) | 0.11–0.14 s | 0.11 s | 47 MB |
| Cheap system snapshot via ctypes (sysctl, `host_statistics64`, libnotify thermal, statvfs) | 0.3 ms in-process; 30 ms process start | 0.01 s | 12 MB |

The last row is a prototype probe, not existing code. It shows that a full snapshot of pressure, swap, CPU ticks, thermal state and free space costs far less than the current `guard`. Most of guard's cost is compiling the 440 KB module on every call.

### 4.2 Watch ticks [M], from 12 days of logs

| Clean mode | n | median | p90 | max |
|---|---|---|---|---|
| watch | 305 | 9 s | 31 s | 354 s |
| watch:emergency | 69 | 18 s | 202 s | 327 s |
| forecast / routine | 15 | 6–8 s | — | 12 s |

- A no-op tick is about 0.85 s CPU, which is about 4 CPU-minutes per day. Cleans total about 14 min of wall time per day.
- In the last 7 days, 313 watch-triggered cleans ran: **210 freed exactly 0 bytes** and 257 freed under 512 MB. Back-off is skipped while space keeps falling. This is the strongest evidence that cleaning alone cannot keep up with live build growth.

### 4.3 Risks of accumulation [C]

- The three logs are unrotated (≈60 KB/day in total; not urgent, but unbounded).
- `state.json` carries dead keys from an old memory model.
- `$TMPDIR` has about 33k entries; most are not the engine's.
- No memory leaks are possible in practice: every engine run is a short process.

### 4.4 What is not monitored at all [C]

- CPU load, per-process CPU and thermal state are never sampled. `grep thermal|loadavg|cpu` finds only comments.
- Swap is read, but the "tight" rule fires only at swap ≥ RAM/2. **On this Mac, 6.9 of 8 GB swap in use with pressure level 1 is reported as memory `ok`** [M].
- Concurrency of builds is limited only by refusal: a third build below 20 GB. There is no waiting or queue, and running builds are counted only for `xcodebuild` and `swift-build`. cargo and gradle are not counted, although IMPROVEMENTS.md says they are.

## 5. Safety audit

| ID | Severity | Finding | Evidence | Safer alternative |
|---|---|---|---|---|
| R1 | **High** | `git repack --cruft --cruft-expiration=now` followed by `git prune --expire=now`. `git_busy` is checked only before the repack (which can take up to 30 min). A concurrent commit or stash in a worktree can have its fresh, still-unreferenced objects pruned, which corrupts the repo. The deferred repack later runs automatically from background cleans, including the session hook. | `git_repack` L3862–3904, `sweep_git_repack_pending` L3989 | Give fresh objects a grace period (expire older than 15 min) and re-check `git_busy` right before prune. **Fixed in this branch** (see IMPLEMENTATION_REPORT) |
| R2 | Medium | `worktree_ask` → `git worktree remove` also deletes git-ignored files (`.env`, local databases), while the prompt says "0 edits, everything pushed" | L2939–2965, `worktree_landed` uses `--untracked-files=normal` | List large or sensitive ignored files in the question, or refuse when ignored non-cache files exist. Recorded; not changed in this branch (consent-only path) |
| R3 | Medium | The guard refusal text tells agents to run `diskcare.py clean --emergency`, a plan-less deep clean with short settle times that can hit other agents' caches | L8034 | Point agents to `status`/`plan` and the ARM queue. **Fixed in this branch** |
| R4 | Medium | Agents other than Claude/Codex are not seen as active (G1) | `session_index` L1541 | ARM leases and the session registry are honoured by the engine. **Added in this branch** |
| R5 | Medium | Hook can exceed its timeout: lsof retries (30+60+90 s) run before the 30 s budget starts; git repack, simctl and `lsof +D` items are unbounded | L1245, L8207 | Cheap sweeps only in `hook`, a hard deadline, no git repack. Recorded |
| R6 | Low–medium | Roster schema change makes all jobs look dead (G7) | L1405 | Treat "no recognisable pid key" as unknown (alive) |
| R7 | Low | Partial deletion of caches (G6) | L580 | Rename into a same-volume trash first, then delete |
| R8 | Low | Broad allow-list globs (`/private/tmp/*/*`, `~/Library/Caches/*`, leading `**`); safety rests on the sweep logic | L314–353 | Narrow to the known names and roots |
| R9 | Low | `cwd_deleted` treats ENOENT as "deleted", so an orphan whose cwd was on an unplugged external volume can get SIGTERM; a stale `/Volumes/X` folder can make DerivedData look orphaned | L5667, `path_state` | Apply the `/Volumes` check from `path_state` |
| R10 | Low | `free_bytes()` and `guard` always measure the internal Data volume. A build on an external SSD is refused when the internal disk is low, and external volumes are not monitored | L1200 | Measure the volume the task runs on. **Done in ARM's policy** |
| R11 | Info | Root: none. Running the engine as root would leave root-owned lock/state files that later user runs refuse to touch [U] | L5819 | — |
| R12 | Info | Two "read-only" commands write state: `status` writes state/status/report and may notify; `memory` without `--act` writes `memory.json` | L6396, L7659 | Document it. ARM's `snapshot` is strictly read-only |

**Confirmed safe [C]:**

- Deletion is openat-based with `O_NOFOLLOW`, device, inode and owner checks per node. It refuses `.git` (except abandoned pack temp files), repo and worktree roots, PROTECTED paths (`~/.hermes`, `~/.codex`, `~/.cursor`, `~/.gemini`, Documents, Desktop and so on) and other volumes.
- A self-test runs before each real clean.
- The lock is `flock`, so it is never stale.
- Process termination is SIGTERM only, after a kernel start-time and command token check.
- `/Volumes/*` is never deleted from.
- No `shell=True`, no `rm -rf`, no `rmtree`.

**Behaviour after a reboot [C]:**

- The LaunchAgent restarts with `RunAtLoad`.
- Pending plans expire after 120 s and decisions after 1 day.
- `git-repack-pending.json` survives for 7 days and runs on its own (see R1).

**Ways DiskPulse can block development [C]:**

- The guard refuses heavy commands below 5 GB, and a third build below 20 GB. Hung or orphaned `xcodebuild` processes count towards that limit, and it refuses instead of waiting.
- The SessionStart hook can be slow (R5).
- The lock is held up to 600 s during a watch clean, which makes the app's plan request fail with "busy".

## 6. Docs vs code

1. README and IMPROVEMENTS say guard "costs one statfs". It actually compiles the full module and may run `ps`: 0.11–0.14 s [M].
2. IMPROVEMENTS says guard counts cargo/Gradle builds; `BUILD_RX` counts only `xcodebuild` and `swift-build`.
3. ARCHITECTURE gives `memory` ≈0.5 s and `status` ≈0.3 s; measured 0.7 s and 0.15 s. Neither doc says that both commands write state.
4. SAFETY says cleanup runs at low priority. That is true for launchd, but the hook's collect phase and app-triggered plans run at normal priority until deletion starts.
5. The hook comment says "30 s budget". It is not enforced for the lsof retries.
6. The `removed.jsonl` journal is described as permanent; its unbounded growth is not mentioned.
7. Swift side: the zones in CLAUDE.md miss several files; `Install/WelcomeViews.swift` (frontend) terminates other app instances; ARCHITECTURE credits "end process" to `DiskMonitor` instead of `DiskCareBridge`; the CLAUDE.md check list omits `test_speed.py` and `test_git_garbage.py` is missing from the skill notes.
8. The notification heartbeat "about every 3 s" is not written on this Mac (no notification permission) [M].

## 7. Tests that exist [C]

| Suite | Area | ≈ checks |
|---|---|---|
| `Engine/tests/test_safety.py` | Allow-list, second key, refusals, broken config | 27 |
| `test_watch.py` | Watch tick decisions, notifications, orphan reaping | 100 |
| `test_regressions.py` | Regressions | 134 |
| `test_audit_fixes.py` | Guard parsing, budgets, plan keys, status lock | 49 |
| `test_discovery.py` | Temp builds, discovery, journal | 178 |
| `test_memory.py` | Memory levels, forecast, orphans | 95 |
| `test_smart.py` | Pins, shadow log, attribution | 52 |
| `test_resume.py` | `resume_guard`, plan fast path | 80 |
| `test_hidden.py` | Hidden caches | 69 |
| `test_git_garbage.py` | Git pack garbage, Codex refs | 62 |
| `test_speed.py` | iCloud dataless files, probe skipping | 16 |
| `Tests/DiskPulseTests/*.swift` | Status/memory decoding, cache guard, notifications, install, updater | 49 |

**Untested:** `schedule.sh`, `install.sh`, `uninstall.sh`; the Swift process runner (timeouts, busy replies); poll cadence. **Nothing tests concurrency control.** There is none beyond the guard refusal.

## 8. Not verified

- Whether `xcodebuild` from the CLI updates DerivedData `LastAccessedDate` (G4).
- Behaviour when an external SSD is unplugged mid-clean. Reasoned from code (stat errors mean keep), not exercised.
- The exact cost of `discover`, `scan_decisions` and warm-plan inside a real watch tick. They run only inside `watch`, which was not run on the real machine.
- Codex hook behaviour in the installed `codex-cli 0.135.0`. Hooks are listed as a `stable` feature; the event and field shapes are taken from the official docs (developers.openai.com/codex/hooks, 2026-10). Codex requires each non-managed hook to be reviewed and trusted.
