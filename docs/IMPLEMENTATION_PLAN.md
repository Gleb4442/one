# Implementation plan: Agent Resource Manager

Branch `arm` (a git worktree). Baseline commit `7081ab5` is identical to the installed engine. Nothing is pushed, installed or wired into agent settings without the user's go-ahead.

## Phases

| Phase | Deliverable | Modules | Exit criteria |
|---|---|---|---|
| 0 | Safety fixes R1, R3 | `diskcare.py` (`git_repack`, guard text) | New tests pass; the full existing suites pass |
| 1 Foundation | `Engine/arm.py`: snapshot, config (`arm.json`), task log, `status`/`snapshot`/`policy` (read-only); `Engine/cmdclass.py` (parser moved, re-exported) | new files; small `diskcare.py` import change | `test_arm.py` foundation checks pass; existing guard tests pass unchanged; the snapshot writes nothing |
| 2 Scheduling | `decide()`, queue, leases, `arm run`, `cancel`, timeouts, bypass | `arm.py` | Synthetic tasks: grant/queue/release/cancel/timeout/crash recovery/concurrency tests |
| 3 Integration | `arm hook` (pre/post), `arm session`, `arm mcp`, `arm integrate claude|codex` (prints config; `--apply` writes with a backup) | `arm.py` | Hook JSON contract tests, an MCP handshake test, a real `claude -p` run against a temporary settings file if affordable |
| 4 macOS workloads | Classes for builds/tests/installs/simulators, observed simulators, volume-aware disk policy, cleanup honouring leases | `arm.py`, `diskcare.py` (`Live`, `session_warm_in`) | Engine test: a path under a live lease is busy; a dead lease is not |
| 5 Adaptive | Per-class limit controller (event-driven at task completion) | `arm.py` | Deterministic controller tests (fake clock): ramp up, back off, cooldown, no flapping |
| V | `arm bench` A/B/C on safe synthetic CPU work; overhead measurements | `arm.py` | Measured numbers in IMPLEMENTATION_REPORT.md |

## Interface contracts (v1)

All JSON carries `"v": 1`. New fields may be added; existing ones are not renamed.

- **Snapshot**: `{v, ts, cpu:{ncpu, load1, busy_pct}, mem:{total, pressure_level, free_pct, swap_used, swap_total, compressed}, thermal:{level, name}, volumes:[{path, free, total, internal}], observed:{builds, sims}}`
- **Decision**: `{decision: "granted"|"queued"|"rejected", reason, class, limit, running}`
- **Lease file** `arm/leases/<id>.json`: `{v, id, class, priority, pid, child_pid, cwd, label, source, session, started, expires?}`. Liveness comes from a `flock` on `<id>.lock`; a reservation (hook) has `expires` instead.
- **Ticket file** `arm/queue/<id>.json`: `{v, id, class, priority, pid, cwd, label, enqueued}`. Liveness: `kill(pid, 0)`.
- **Task log** `arm-tasks.jsonl`: `{v, id, class, source, label, enqueued, started, ended, wait_s, run_s, exit, outcome, snap0, snap1}`. Command arguments are **not** stored, only the first word plus the class, so secrets in arguments never reach the log.
- **Config** `arm.json` (optional; invalid → defaults plus a warning, never a blocked build): `enabled`, `classes{name:{limit, min, max, mem_gb, disk_gb, priority}}`, `reserve_cores`, `mem_reserve_gb`, `max_wait_s`, `hook_max_wait_s`, `adaptive`, `on_timeout` (`run` | `fail`).

## Policy rules (deterministic, no LLM)

1. `ARM_BYPASS=1` or the file `arm/BYPASS` exists → granted (emergency bypass).
2. The task's volume is unavailable → rejected. Free space on the task's volume < `guard_gb` and the class writes to disk → rejected (the same rule the guard has today).
3. Progress guarantee: if no managed or observed heavy work is running, grant (unless rule 2 rejects).
4. Class running count (leases + reservations + observed, deduplicated) ≥ effective limit → queued.
5. Memory: pressure level ≥ 2 (warn), or swap > 90 % with free memory < 15 % → queued for memory-heavy classes when anything heavy is running.
6. Thermal ≥ heavy → effective limit 1 for CPU-heavy classes.
7. CPU: `load1` > ncpu − `reserve_cores` and a CPU-heavy task is already running → queued.
8. Otherwise granted.

Scheduling order inside a class: effective priority = `priority + waited_s / aging_s`, then FIFO. Only the head of a class may be granted, which gives fairness and prevents starvation through aging.

## Risks and mitigations

| Risk | Mitigation |
|---|---|
| ARM blocks builds forever | `max_wait_s` (default 30 min for `run`, 10 min for hooks). On timeout the default is **run anyway** (`outcome: timeout_bypass`). Bypass env/file. Any internal exception → run. |
| Hook makes every Bash call slower | Light commands exit after the parser only (no snapshot). Measured target < 60 ms. |
| Lease leaks | `flock` liveness; reservations expire in 45 s; dead-pid tickets are ignored and removed. |
| The cleanup engine becomes less effective | Leases only make *more* things busy, and only while a task runs. |
| Breaking the existing guard | `diskcare.py guard` stays; parser moved with a re-export; the existing tests run unchanged. |
| Disk is nearly full during the work | Benchmarks use CPU-bound synthetic work with small memory and no disk writes; no builds. |

## Rollout order (after the user's go-ahead)

1. Merge branch → `./install.sh` (backs up the old app with `ditto` first, per project practice).
2. `arm integrate claude --apply` replaces `diskcare.py guard` with `arm.py hook pre` and adds PostToolUse. A backup of `settings.json` is written next to it.
3. Codex: `arm integrate codex --print`, review, add to `~/.codex/hooks.json`, trust the hook in Codex.
4. Optional MCP: `claude mcp add arm -- /usr/bin/python3 <engine>/arm.py mcp`.

## Rollback

- Code: `git checkout 7081ab5` (baseline) or drop the branch; the main checkout is untouched.
- Runtime: `touch "~/Library/Application Support/diskcare/arm/BYPASS"` disables all waiting at once. `arm integrate claude --revert` restores the settings backup.
- Installed app: restore the `ditto` backup.

## Definition of done

The success criteria in the brief, verified by tests and measurements listed in [IMPLEMENTATION_REPORT.md](IMPLEMENTATION_REPORT.md). Anything not achievable on this Mac is listed there as a limitation, not claimed.
