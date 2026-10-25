# Implementation report: Agent Resource Manager (ARM)

Branch `arm`. The baseline is `7081ab5`, identical to the engine installed before this work. Read with [AUDIT_REPORT.md](AUDIT_REPORT.md), [ARCHITECTURE_GAP_ANALYSIS.md](ARCHITECTURE_GAP_ANALYSIS.md) and [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md).

Every number below was measured on the development Mac: M4, 10 cores, 16 GB RAM. During the measurements it had 6–11 GB of free disk and 6.9–7.2 GB of 8 GB swap in use. Anything not measured is labelled.

## 1. What changed

| Area | Change | Files |
|---|---|---|
| Safety fix R1 | `git repack --cruft`/`git prune` keep unreachable objects younger than 15 min (`GIT_PRUNE_GRACE`). `git_busy` is checked again right before prune; if git started meanwhile, prune is deferred to the pending repack | `Engine/diskcare.py` |
| Safety fix R3 | The guard refusal no longer tells agents to run `clean --emergency`; it points to `status` and the DiskPulse button | `Engine/diskcare.py` |
| Command parser | `heavy_command` and helpers moved to `Engine/cmdclass.py` and re-exported by the engine, so behaviour and tests are unchanged. New `command_class()` maps a command to `build` / `test` / `install` / `sim` | `Engine/cmdclass.py`, `Engine/diskcare.py` |
| ARM | Resource monitor, policy engine, file queue, flock leases, `arm run`, hooks, sessions, MCP server, metrics, adaptive limits, benchmark harness, `integrate` | `Engine/arm.py` (new) |
| Cleanup honours ARM | `Live.busy()` and the new `arm_busy()` treat the folders of live ARM tasks, recent hook grants (until PostToolUse, at most 2 h) and registered sessions as busy, including the parents of those folders. Roots that are too broad (`~`, `~/Developer`) are ignored. DerivedData of a project under such a folder is kept too (`derived_idle`, `derived_ask`) | `Engine/diskcare.py` |
| Packaging | `build_app.sh` bundles `cmdclass.py` and `arm.py`. Module imports resolve through `realpath`, so the engine still works through the `disk-cleanup` skill symlink | `build_app.sh` |
| Tests | `Engine/tests/test_arm.py`: 117 checks. R1 tests in `test_git_garbage.py`, the R3 test in `test_audit_fixes.py` | |
| Docs | Audit, gap analysis, plan, this report; README, ARCHITECTURE and CHANGELOG updated | `docs/`, `README.md`, `CHANGELOG.md` |

### Preserved

- All cleanup sweeps, plans, decisions, the memory check, orphan reaping, notifications, the LaunchAgent and the app contract (`status.json`) are unchanged.
- `diskcare.py guard` still exists and behaves as before; only its refusal text changed. Existing `settings.json` entries keep working.
- No new resident process. ARM costs nothing while nobody asks to start heavy work.

## 2. How ARM works

```
agent / human ──► arm.py run --class build -- xcodebuild …   (managed)
Claude / Codex ──► PreToolUse hook → arm.py hook             (gated)
                     └► PostToolUse(/Failure) → arm.py hook   (completion + metrics)
Xcode GUI, terminals ──► seen in ps only                      (observed)

decision = decide(config, class, snapshot, leases, observed)  → granted | queued | rejected
```

### Policy rules, applied in order (`decide()`)

1. **Bypass.** `ARM_BYPASS=1`, or the file `<state>/arm/BYPASS` exists → run at once.
2. **Disk.** Free space on the internal Data volume, or on the external volume holding the task folder, is below `guard_gb` → **rejected** (the old guard rule). A task folder that has disappeared, for example on an unplugged SSD, → rejected.
3. **Progress guarantee.** If nothing heavy runs anywhere, the task is granted, so ARM can never deadlock the machine.
4. **Pool limit.** The pool is full: managed leases + unclaimed hook reservations + observed processes, without double counting → queued.
5. **Memory.** For memory-heavy pools, when something heavy already runs: kernel pressure level ≥ warn, or available memory below the pool's estimate while swap is ≥ 75 % full → queued.
6. **Thermal.** Thermal pressure ≥ heavy → CPU pools are limited to 1.
7. **CPU.** `load1` > cores − `reserve_cores` and the pool is busy → queued.

**Pools and their default limits**, scaled to the Mac:

| Pool | Default limit | Classes |
|---|---|---|
| `compile` | about one per 8 GB and per 4 cores; 2 on this Mac | `build`, `test` |
| `install` | 2 | `install` |
| `sim` | about one per 8 GB; 2 on this Mac | `sim` (booted simulators are counted through `launchd_sim`) |
| `default` | cores − 2 | unknown work |

**Queue order.** Priority plus waiting time divided by `aging_s` (starvation prevention), then FIFO. Only the head of a pool's queue can be granted.

**Waiter heartbeat.** A waiter refreshes its ticket's mtime while it waits. A stopped (Ctrl-Z) or hung waiter is skipped after 30 s, and a dead waiter's ticket is removed.

### Lease lifecycle

- **Managed task.** A JSON file plus a flock held by the `arm run` process. The kernel drops the flock if the process dies, even through SIGKILL or a reboot; the next reader then removes the files.
- **Hook reservation.** It counts as occupancy for 45 s, or until a matching process appears in `ps`. PostToolUse removes it and writes the task record.

### Failure handling: fail open

- If ARM itself fails (scheduler lock busy for more than 10 s, a broken `arm.json`, `ps` unavailable, any exception), the command runs and the error goes to `arm/errors.log`.
- If the wait runs out, the command runs anyway by default (`on_timeout: "run"`). `"fail"` makes it exit 75 instead.
- The hook always exits 0 except for the disk refusal, so it never breaks an agent session.

### Adaptive limits (Phase 5)

The limits are evaluated when a task of the pool finishes, at most every `eval_s` (120 s by default):

- **Down by 1 at once** on memory pressure, thermal pressure, or swap growth above 1 GB in 10 min, with a 5-min cooldown between decreases. After any decrease, increases are frozen for 30 min.
- **Up by 1** only after two calm evaluations in which tasks waited, with a 15-min cooldown.
- **Revert.** An increase that did not raise throughput (below 90 % of the throughput before it) is undone and frozen for 1 h.

## 3. Interfaces (contract v1, `"v": 1`)

| Logical method | Interface |
|---|---|
| `system.snapshot` | `arm.py snapshot --json` |
| `tasks.submit` / `tasks.wait` / `tasks.complete` | `arm.py run [--class C] [--priority N] [--nice N] [--max-wait S] [--path P] -- CMD` |
| `tasks.status` | `arm.py status [--json]`, MCP `arm_status` |
| `tasks.cancel` | `arm.py cancel ID` (a queued task, or SIGTERM to a running managed one); MCP `arm_cancel` (queued only) |
| `policy.get` | `arm.py policy --class C [--cwd D]`, MCP `arm_policy` |
| `metrics.query` | `arm.py metrics [--hours H] [--json]`, MCP `arm_metrics` |
| `sessions.register` / `heartbeat` | `arm.py session register --agent NAME --cwd D [--pid P] [--ttl S]`, `session heartbeat ID`, `session end ID` |
| Hooks | `arm.py hook` (PreToolUse, PostToolUse, PostToolUseFailure; JSON on stdin) |
| MCP | `arm.py mcp` (stdio, JSON-RPC 2.0, protocol version echoed) |

There is no Unix-socket daemon in v1 (see gap analysis §3). The functions above are the internal interface, so a socket transport can be added later without changing callers.

## 4. Tests run (real)

| Suite | Result |
|---|---|
| `test_safety`, `test_watch`, `test_regressions`, `test_audit_fixes`, `test_discovery`, `test_memory`, `test_smart`, `test_resume`, `test_hidden`, `test_git_garbage`, `test_speed` | ALL OK (no regressions) |
| `test_arm.py` (117 checks) | ALL OK |
| `scripts/privacy_check.py`, `scripts/test_privacy_check.py` | passed |
| `swift build && swift test` | build OK, 50/50 tests passed |

### 4.1 What `test_arm.py` covers

- **Config:** defaults, a broken file, invalid limits, `guard_gb` taken from the engine config.
- **Snapshot:** it is read-only and costs 0.03 ms.
- **Policy rules:** every rule, including the progress guarantee and an unplugged volume.
- **Occupancy:** reservations claimed by observed processes; `ps` deduplication of managed trees and nested matches.
- **Queue order:** priority, FIFO, aging.
- **Wrapper:** exit codes and output passthrough; a missing command → 127.
- **Concurrency:** 6 parallel tasks with limit 2 peaked at 2.
- **Crash recovery:** a SIGKILLed wrapper's lease is removed.
- **Cancellation:** a running task exits 143; a queued one exits 75 without running.
- **Timeouts:** both `on_timeout` modes, plus bypass by environment variable and by file.
- **Stale and dead tickets.**
- **Disk:** rejection below `guard_gb`.
- **Hooks:**
  - a light command passes fast and writes nothing;
  - a heavy one gets a reservation, which PostToolUse turns into a task record;
  - PostToolUseFailure and a Codex payload shape are handled;
  - a full pool → the hook waits, then lets the command run;
  - below `guard_gb` → exit 2 without cleanup advice;
  - garbage on stdin → exit 0.
- **Sessions:** register, heartbeat, end, dead pid.
- **Engine integration:** a cache inside an active folder is busy, its parent is busy, an unrelated path is not, the DerivedData workspace check works, old fakes still work.
- **Adaptive controller** with a fake clock: needs two calm evaluations, eval interval, up-cooldown, decrease on memory and thermal pressure, down-cooldown, min bound, freeze, swap growth, revert, disabled mode, max bound.
- **Metrics math.**
- **MCP handshake and tools.**
- **`integrate`:** print, apply (idempotent, keeps other hooks and settings, writes a backup), revert, Codex print.
- **Packaging:** `build_app.sh` lists the modules; the engine and ARM run through a symlink.

**Mutation checks.** Removing the pool-limit rule fails 5 checks (peak concurrency became 6). Removing ARM from `Live.busy` fails the engine-integration checks. Setting the R1 grace back to `now` fails the R1 checks.

### 4.2 Live integration checks

| Integration | Result |
|---|---|
| **Claude Code 2.1.310**, real `claude -p` with a temporary `--settings` file (hooks pointing at this branch) and a sandbox state dir | PreToolUse granted `swift build --version` (class `build`). PostToolUse recorded it (`run_s` 0.347 from `duration_ms`) and removed the reservation. **With the compile pool held by a 25 s `arm run` build (limit 1), the agent's Bash call waited 19.4 s in the queue and then ran.** |
| **Codex** (CLI 0.164 bundled with the ChatGPT app, real `codex exec`, hooks passed with `-c hooks.…` and `--dangerously-bypass-hook-trust`) | **PreToolUse granted `swift build --version`; PostToolUse recorded it** (`agent: codex`, class `build`, `run_s` 2.3 s). **With the compile pool held by a managed build (limit 1), Codex's Bash call waited 57 s in the queue and then ran.** The real payload has `tool_name: "Bash"`, a string `tool_input.command`, `tool_use_id` and `turn_id`, as the parser expects. Notes: (1) a repo-local `.codex/hooks.json` in an untrusted project was not loaded at all, while user-level config hooks were; (2) Codex does not pass the parent environment to hooks (`DISKCARE_STATE_DIR` was empty), so a custom state dir must be set in the hook command itself (`env DISKCARE_STATE_DIR=… arm.py hook`). The standalone `~/.local/bin/codex` 0.135 cannot run this account's models |
| **Xcode builds** | `xcodebuild … build/test`, `swift build/test` and `cargo` are classified and counted. Live `xcodebuild` processes are counted as observed. No real Xcode build was run: the disk was nearly full |
| **iOS Simulator** | A booted simulator was detected live (`sim` pool, observed 1). **The live run found a policy flaw:** an idle booted simulator counted as "heavy work running". Under memory pressure (level warn, frequent on this Mac) that disabled the progress guarantee, so a managed build waited 187 s for a simulator that would never finish. Fixed: pools marked `long_lived` (simulators) no longer make other work wait for them to end; a running build plus memory pressure still queues. Covered by two new checks |
| **External volume** | Snapshot lists mounted `/Volumes/*` volumes. A build whose folder is on a nearly full mounted volume is rejected while the internal disk is fine. An unplugged path → rejected (tested) |

### 4.3 Swift

`swift build` completed in 11 s, and `swift test` passed all 49 tests (status/memory decoding contract, cache guard, notifications, install, updater). The Swift sources are not changed by this branch.

## 5. Measurements

### 5.1 ARM's own cost

Median of 15 runs, wall time including Python start.

| Operation | Time | Notes |
|---|---|---|
| `snapshot()` in-process | 0.03 ms | starts no processes |
| `arm.py hook`, light command | **36 ms** | the old `diskcare.py guard` takes 92 ms; ARM's hook is 2.5× faster on every Bash call |
| `arm.py hook`, heavy command granted at once | 39 ms | |
| `arm run -- true` | 42 ms (true alone: 1.7 ms) | about 40 ms added per managed command |
| `arm.py status --json` | 38 ms | |
| Max RSS of an `arm run` wrapper | 19 MB | |
| Scheduler CPU while waiting | 50–65 ms CPU per queued task | at `poll_s` 0.25 s (benchmark setting; the default 1 s with backoff to 3 s is lower) |
| Idle cost | 0 | no daemon, no polling while nobody waits |

### 5.2 Throughput: A/B/C on synthetic, reproducible load

24 single-threaded CPU-bound tasks (SHA-256 over 120,000 × 64 KB blocks, 16 MB touched each, about 2.8 s of CPU per task), submitted at once, all at `nice 10`. Each mode ran in its own sandbox state dir.

| Run | Mode | Makespan | Tasks/h | p50 latency | First task done | p50 wait | Failures |
|---|---|---|---|---|---|---|---|
| 1 | A: no ARM | 8.97 s | 9,632 | 8.85 s | 8.77 s | – | 0 |
| 1 | B: fixed limit 5 | 15.78 s | 5,474 | 10.77 s | 3.26 s | 6.5 s | 0 |
| 1 | C: adaptive from 5 | 15.95 s | 5,417 | 9.62 s | 3.41 s | 6.5 s | 0 |
| 2 | A | 9.05 s | 9,551 | 8.94 s | 8.89 s | – | 0 |
| 2 | B: limit 5 | 15.90 s | 5,435 | 9.31 s | 2.94 s | 6.4 s | 0 |
| 2 | C: from 5 | 15.82 s | 5,463 | 10.94 s | 5.91 s | 6.4 s | 0 |
| 3 | A | 8.62 s | 10,019 | 8.54 s | 8.38 s | – | 0 |
| 3 | B: limit 8 (new default) | 11.19 s | 7,718 | 7.44 s | 3.70 s | 4.1 s | 0 |
| 3 | C: from 8 | 11.44 s | 7,551 | 7.40 s | 3.48 s | 4.1 s | 0 |

Memory pressure stayed at level 1, thermal at nominal and swap unchanged in every run.

**Conclusions, stated plainly:**

- **When the only contended resource is CPU, limiting concurrency does not increase throughput; it lowers it.** Limit 5 cost 43 %. Limit 8 (cores − 2) cost 23 %, mostly from leaving two cores idle plus the wrapper's start-up.
- What ARM does give in this regime is a much earlier first result (3 s instead of 9 s) and a lower median latency at limit 8. That matters to an agent waiting for one build.
- After the first measurement the `default` pool was changed from ncpu/2 to ncpu − 2. The `compile` pool stays at 2 on this Mac: one `xcodebuild` already uses all cores and several GB of RAM.
- The adaptive controller moved the limit once (5 → 6) within a 16 s run. Its cooldowns are meant for hours of work, not seconds, so C ≈ B here is expected.
- **The regime ARM is designed for (memory overcommit, swap thrash, disk exhaustion) was not benchmarked.** The machine already had 85–88 % of swap in use, kernel memory pressure at warn, and 6–11 GB of free disk. Pushing it into thrash would have risked the user's live sessions and could fill the disk with swap. The policy for that regime is covered by deterministic tests, and was seen live: a new build was queued under real memory pressure while a simulator ran. **No speed-up is claimed for it.**

### 5.3 How to compare with and without ARM on real work

- `arm.py metrics --hours 24 --json` gives completed tasks per hour, wait and latency percentiles, failure rate, bypasses and scheduler CPU, per class.
- Every task record carries `snap0`/`snap1` (memory pressure, swap, load, thermal state and free disk at start and end).
- Run a day with `arm.py bypass on` (A), a day with `"adaptive": {"enabled": false}` (B), and a day with the defaults (C). Compare `ok_per_hour` and `failure_rate`. Cloud-model latency and API limits differ between days, so compare several days and the same kinds of task.

## 6. Known limitations

- **No real cgroups on macOS.** Children that daemonise out of a managed tree are only *observed*. ARM never stops, pauses (no SIGSTOP) or kills work to free resources; it only delays the start of new work.
- **Hooks see only what goes through the agent's Bash tool.** Commands inside scripts, Xcode GUI builds and work started by MCP servers are observed through `ps` (build drivers, `launchd_sim`), not gated.
- **Observed detection is name-based:** `xcodebuild`, `swift-build`/`swift-test`, `cargo build/test`, `gradle(w)`, `npm/pnpm/yarn/bun install`, `pod install`, `brew install`, `launchd_sim`. A Gradle daemon idling between builds is deliberately not counted.
- **Per-process disk I/O rate is not measured** (it would need `proc_pid_rusage` per process). The disk growth trend of the existing engine covers the "disk is melting" case.
- **Codex:** hooks need a one-time trust in Codex (or `--dangerously-bypass-hook-trust` for automation). Repo-local hooks in untrusted projects are not loaded. Hooks do not inherit the environment.
- **A hook that waited out `hook_max_wait_s`** lets the command run and is recorded with `admission: "timeout"` (counted as `bypassed` in metrics).
- **DerivedData protection is checked at plan time.** Deletion re-checks the DerivedData folder with lsof but does not look up its workspace again.
- **A hook reservation protects the task folder from cleanup** until PostToolUse, or for at most 2 h. A background Bash command that outlives that window is then protected only by the engine's usual live checks.
- **Not changed (recorded in the audit):** R2 (`git worktree remove` also deletes ignored files; consent-only path), R5 (hook latency of `diskcare.py hook`), log rotation of the engine's own logs, and the memory "swap tight" rule (swap ≥ RAM/2) used by cleanup decisions.

## 7. Operating ARM

The paths below are for the installed app; in a checkout use `Engine/arm.py`.

```bash
E=/Applications/DiskPulse.app/Contents/Resources/engine
/usr/bin/python3 $E/arm.py status                       # resources, pools, leases, queue
/usr/bin/python3 $E/arm.py run -- xcodebuild -scheme App build
/usr/bin/python3 $E/arm.py metrics --hours 24
/usr/bin/python3 $E/arm.py integrate claude --print     # exact settings change
/usr/bin/python3 $E/arm.py integrate claude --apply     # writes it, backup: settings.json.arm-backup
/usr/bin/python3 $E/arm.py integrate claude --revert    # restores the backup
/usr/bin/python3 $E/arm.py integrate codex              # prints ~/.codex/hooks.json content to add and trust
claude mcp add arm -- /usr/bin/python3 $E/arm.py mcp     # optional MCP server
/usr/bin/python3 $E/arm.py bypass on|off                # emergency: never wait
```

### Configuration

Optional file: `~/Library/Application Support/diskcare/arm.json`. Example:

```json
{"pools": {"compile": {"limit": 2, "max": 4}}, "hook_max_wait_s": 540,
 "on_timeout": "run", "adaptive": {"enabled": true}, "reserve_cores": 2}
```

### Turning it off

| How | Effect |
|---|---|
| `arm.py bypass on` | All waiting off at once |
| `{"enabled": false}` in `arm.json` | Only the disk refusal stays |
| `arm.py integrate claude --revert` | Back to the old `diskcare.py guard` hook |

ARM has no service to stop.

### Rollback of code

The baseline is commit `7081ab5`. The main checkout was never modified.

## 7a. Onboarding for every user of the Mac

DiskPulse explains and sets up the agent integration on its own, separately for each macOS user (their own `~/.claude`, `~/.codex`, DiskPulse settings and ARM state).

- **Panel banner** (`AgentsBanner`, shown under the update banner). It makes one suggestion at a time, and «Не сейчас» / «Понятно» hides that suggestion for good (`agents.dismissed` in the user's defaults):
  - an installed agent that is not connected → «Подключить Claude Code / Codex к менеджеру ресурсов?» with a «Подключить» button;
  - hooks that point at an old DiskPulse location (the app was moved) → reconnect;
  - Codex connected but its hooks not yet approved → «Откройте Codex, введите /hooks и отметьте хуки DiskPulse как доверенные. Пока они не одобрены, Codex работает как раньше».
- **Settings → «Агенты»**: status and a Connect/Disconnect button per agent. The statuses are «Не установлен», «Не подключён», «Ждёт одобрения в Codex (/hooks)», «Подключён, ждёт первой команды», «Подключён и работает» and «Путь к DiskPulse изменился».
- **How DiskPulse knows Codex approved the hooks.** Every hook call touches `arm/seen-<agent>`. Codex runs non-managed hooks only after the user trusts them, so a touch newer than the connection time proves approval. Until the first Codex command after approval, the status stays «Ждёт одобрения».
- **Engine side.** `arm.py agents --json` and `arm.py integrate claude|codex --apply|--disconnect`:
  - `--disconnect` removes only ARM's hooks and puts back the old `diskcare.py guard` if it was there; later edits by the user are kept;
  - a broken settings file is never overwritten;
  - a Codex `hooks.json` that only ever held ARM's hooks is removed on disconnect.
- **Tests.** 11 new checks in `test_arm.py` (117 in total). The Swift test `agentsStatusDecodesAndAdviceIsOneAtATime` brings the Swift suite to 50 tests. All new interface strings have translations in all 7 languages; the existing catalog test enforces this. Verified visually in snapshot mode (panel, banner, settings; light and dark).

## 8. Deployment on the development Mac

Done on 2026-10-25, at the owner's request to finish the task.

1. **Backups:** the previous app (`ditto` copy) and `~/.claude/settings.json` were saved to `~/Developer/DiskPulse-backups/`. `settings.json.arm-backup` sits next to the settings file.
2. **Install:** `./install.sh` from branch `arm`. The installed bundle contains `diskcare.py`, `cmdclass.py`, `arm.py` and `schedule.sh`. The LaunchAgent, the app, `diskcare.py guard` and the `disk-cleanup` skill symlink were all checked afterwards.
3. **Claude Code:** `arm.py integrate claude --apply`. Only the `PreToolUse` Bash guard was replaced, and the PostToolUse/PostToolUseFailure hooks were added; the SessionStart/End hooks are unchanged. A real `claude -p` run on the live settings: the `swift build` call waited **11.2 s** (kernel memory pressure at warn plus another agent's build running), then ran and was recorded.
4. **Codex:** `~/.codex/hooks.json` was created; the file did not exist before. A real `codex exec` run recorded its `swift build` with a 3.1 s wait. **The Codex app asks once to review and trust these hooks; until then it does not run them.**
5. **Adaptive limits live:** the compile limit went from 2 to 1 after a task finished under memory pressure ("memory pressure", frozen for 30 min). While another session's `swift-test` ran, ARM made new compile work wait for it.

To undo: `arm.py integrate claude --revert`, delete `~/.codex/hooks.json`, and restore the app from `~/Developer/DiskPulse-backups/DiskPulse-before-arm.app`. `arm.py bypass on` stops all waiting at once.

## 9. Not implemented (and why)

| Item | Reason |
|---|---|
| Unix-socket daemon | Not needed for v1: every decision happens at request time, and flock leases make crash and reboot recovery automatic. The contract is versioned, so a socket can be added behind the same functions |
| Live queue/pool view in the Swift app | The app shows agent connection status and onboarding (§7a). A live view of pools, queue and metrics in the panel is not built yet; the data is in `arm.py status --json` and `arm.py metrics --json` |
| CLAUDE.md check list update | Writing to that file is guarded and needs the user's confirmation. Proposed change: add `python3 Engine/tests/test_speed.py` and `python3 Engine/tests/test_arm.py` to rule 5, and note that `arm.py` and `cmdclass.py` are engine files that `build_app.sh` must bundle |
