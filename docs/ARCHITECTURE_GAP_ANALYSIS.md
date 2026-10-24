# Architecture gap analysis: DiskPulse → Agent Resource Manager (ARM)

This document compares the system found in [AUDIT_REPORT.md](AUDIT_REPORT.md) with the target ARM architecture. The guiding metric is **throughput**: successfully completed tasks per hour. The number of open agent sessions is not the goal.

## 1. Component-by-component comparison

| Target component | What exists today | Gap | Decision |
|---|---|---|---|
| **A. Resource Monitor** | Free space on the internal Data volume, with trend and forecast (F1). Memory level from the kernel pressure level, free %, swap and `vm_stat` (F7). Process lists via `ps`/`lsof`. Swift side: pressure DispatchSource and sysctls (F13). | No CPU load, no per-process CPU, no thermal state, no swap-in/out rate, no compressor size, no external volumes. Swap "tight" fires only at swap ≥ RAM/2 (misses the 85 %-full case measured here). Every read spawns subprocesses (`top -l 1` costs 0.5 s sys). | **EXTEND**: a new cheap ctypes snapshot (sysctl, `host_statistics64`, libnotify thermal, statvfs per volume) in `Engine/arm.py`. The engine's memory model stays as is for the cleanup decisions. |
| **B. Policy Engine** | `guard_verdict`: refuse heavy commands below `guard_gb`; refuse a third build below 20 GB. `decide()` for cleanup modes. | Binary allow/refuse only. No QUEUED. No classes, cost estimates, priorities, thermal or memory input. Refusal pushes the retry loop onto the LLM, which costs tokens and time. | **REFACTOR** guard into ARM's `decide()`, which returns GRANTED / QUEUED / REJECTED. The existing refusals stay as REJECTED rules with the same thresholds. |
| **C. Task Scheduler** | None. | Admission control, priorities, fairness, aging, concurrency limits, reservations, cancellation and timeouts are all missing. | **NEW** (small). A daemon-less file queue under a short `flock`; details in §3. |
| **D. Process Controller** | Engine-side: strict orphan reaping (SIGTERM after a token check). App-side: "end process" with confirmation. | No managed execution, no lease, no record of who runs what. | **NEW**: `arm run` wrapper with leases held by `flock`. KEEP the orphan reaping as is (narrow, identity-checked). |
| **E. Storage Manager** | The whole cleanup engine (F2–F6, F12): allow-list, two keys, openat deletion, live checks, plans, decisions. | Cannot see ARM tasks (G1, G3). One unsafe git path (R1). Guard advice runs a plan-less deep clean (R3). External volumes are not monitored. | **KEEP** the engine. **EXTEND** it to honour ARM leases and registered sessions as "busy". **FIX** R1 and R3. Volumes are monitored by ARM's snapshot. |
| **F. Telemetry & Metrics** | `diskcare.jsonl` (cleanup runs), `removed.jsonl`, `status.json`, `memory.json`. | No task metrics, wait times, throughput, failure rate or scheduler overhead. No way to compare runs with and without ARM. | **NEW**: `arm-tasks.jsonl` (size-capped) plus `arm metrics`, and a `arm bench` harness for A/B/C comparisons. |
| **Hooks** | Claude: SessionStart/SessionEnd (clean), PreToolUse Bash (guard). Codex: none. | No waiting, no PostToolUse release or metrics, no Codex. | **EXTEND**: `arm hook` (PreToolUse waits for a slot or refuses; PostToolUse/Failure records the result). Codex uses the same handler; the Codex hook format and exit-2 semantics match the Claude format for these events. |
| **CLI wrappers** | None. | — | **NEW**: `arm run --class C -- cmd`. |
| **MCP** | None. | — | **NEW**: `arm mcp`, a stdio server started on demand. Read-mostly tools: status, policy check, metrics, own-queue cancel. |
| **Swift app** | Shows disk and memory. | No ARM status. | **KEEP** for now. Later: read the optional `arm` fields (out of scope; a frontend/core change needs the user's go-ahead per CLAUDE.md). |

### Decisions for existing components

| Component | Decision | Reason |
|---|---|---|
| Cleanup engine (`diskcare.py` sweeps, deletion core, plans, decisions) | **KEEP** | It is hardened, heavily tested (≈900 checks) and works. A rewrite would only add risk. |
| Deletion "busy" detection (`Live.busy`, `session_warm_in`) | **EXTEND** | Add ARM leases and registered sessions as an extra "active" source. This can only make the engine keep more. |
| `git_repack` / `git prune --expire=now` | **REFACTOR** (fix) | Repo-corruption race (R1). |
| `guard` (PreToolUse) | **REFACTOR** → ARM gate | Same REJECTED thresholds, plus QUEUED instead of refusing the third build. `diskcare.py guard` stays available unchanged for existing settings. |
| Guard refusal text | **REFACTOR** | Stop advising `clean --emergency` (R3). |
| `heavy_command` parser | **REFACTOR** (move) | Moves into `Engine/cmdclass.py` so ARM can classify commands without compiling the 440 KB engine on every Bash call. `diskcare.py` re-exports the names, so behaviour and tests stay the same. |
| Memory subsystem (F7) | **KEEP** | It drives cleanup decisions and the app. ARM reads raw signals itself and does not change F7's levels (changing the "swap tight" rule would change cleanup behaviour; it is recorded as a follow-up). |
| Orphan reaping (F8) | **KEEP** | Narrow and identity-checked. It is not a load-control strategy, and ARM does not use killing for optimisation. |
| LaunchAgent watch tick | **KEEP** | 5-minute cadence, low priority. ARM adds no resident process. |
| SessionStart/End hook | **KEEP** | Out of the scheduling path. Latency issue R5 is recorded. |
| `disk-sentinel` (outside the repo) | **REMOVE candidate** (the user decides) | It is a second poller duplicating watch and status. Not touched. |
| Unrotated logs | **REFACTOR** (later) | Low urgency (≈60 KB/day). |

## 2. Missing pieces, and what macOS allows

| Need | Possible on this Mac? | How |
|---|---|---|
| Pressure, swap, compressor, CPU ticks, thermal state | Yes, without root | `sysctlbyname`, `host_statistics(64)`, `notify_get_state("com.apple.system.thermalpressurelevel")`. Measured 0.3 ms. |
| Per-process CPU / RSS | Yes | `ps -Ao pid,ppid,pcpu,rss,…`, only when the policy needs it (heavy classes) |
| Disk I/O rate | Partially | Per-process I/O needs `proc_pid_rusage`, and only for own-uid processes. Not needed for v1; the disk growth trend is already in F1. **Not implemented**, documented. |
| Child tracking of managed tasks | Partially | `ppid` chains from `ps`. A process that double-forks to launchd escapes the chain. macOS has no Linux-style cgroups. |
| Pausing work to free RAM | **No (not safely)** | SIGSTOP keeps RAM resident and can break builds, so it is not used. The queue only delays *new* work. |
| Controlling work started by Xcode GUI, or arbitrary shells | **Observe only** | Visible in `ps`, counted as occupancy, never throttled or killed. |
| Rewriting agent commands through hooks | Technically yes, but **rejected** | Claude and Codex accept `updatedInput` only with `permissionDecision: allow` (auto-approve) or `ask`. Either changes the user's permission flow, and the rewritten `arm run …` command would not match existing allow rules. The hook therefore only **waits or refuses**; it never rewrites. |
| External SSD free space for swap | **No** | macOS swap lives on the internal VM volume. ARM reports external volumes and uses them for task disk checks only. |
| Thermal throttling control | **Observe only** | ARM lowers admission when the thermal pressure level reaches *heavy* or above. |

## 3. Why there is no daemon in v1

The brief suggests a daemon behind a Unix domain socket. After the audit, a daemon is **not** the best first step here:

- Every load decision can be made at the moment work asks to start. Between requests there is nothing to decide, so a resident process would be pure overhead, and it would add failure modes: crash handling, socket permissions, reboot recovery, version skew with the bundled engine.
- Leases held by `flock` are released by the kernel when the holder dies. Stale-lease cleanup, crash recovery and reboot recovery come for free. The engine already uses the same pattern for its own lock.
- Queue fairness only needs a consistent view at decision time: a short global `flock` around "read queue + decide + write lease".
- Hooks need a fast answer and a hard timeout. A daemon that is down would have to fail open anyway.

**Contract compatibility.** The logical methods from the brief map onto CLI commands with versioned JSON (`"v": 1`). A socket daemon can be added later behind the same functions without changing callers.

| Method | v1 surface |
|---|---|
| `system.snapshot` | `arm snapshot --json` / MCP `arm_status` |
| `sessions.register`, `sessions.heartbeat` | `arm session register|heartbeat` (TTL files) |
| `tasks.submit` + `tasks.wait` + `tasks.complete` | `arm run` (one call), or `arm hook` pre/post |
| `tasks.status` | `arm status --json` / MCP `arm_status` |
| `tasks.cancel` | `arm cancel ID` / MCP `arm_cancel` |
| `policy.get` | `arm policy [--class C] --json` / MCP `arm_policy` |
| `metrics.query` | `arm metrics --hours N --json` / MCP `arm_metrics` |

## 4. Managed vs observed

| Kind | Examples | ARM does |
|---|---|---|
| **Managed** | `arm run --class build -- xcodebuild …`; commands an agent runs through Bash when the PreToolUse hook is on | Queues, grants, records the lease (pid, cwd, class), protects its paths from cleanup, records metrics, allows cancellation of *its own* tasks |
| **Gated** (hook without wrapper) | Heavy Bash commands from Claude/Codex | Waits for capacity before the command starts. A short reservation covers the start-up gap; afterwards the process is counted as observed. PostToolUse records completion |
| **Observed only** | Xcode GUI builds, builds in a terminal, children that escaped, simulators | Counted as occupancy from `ps` (build drivers and booted simulators). Never throttled, stopped or killed |

## 5. Priorities

1. **P0, safety of the existing system:** R1 (git prune race), R3 (guard advice). Leases honoured by cleanup (G1/G3).
2. **P1, foundation:** snapshot, config, task log, `arm status`/`snapshot`.
3. **P2, scheduling core:** policy, queue, leases, `arm run`, cancel, timeouts, bypass.
4. **P3, integration:** hook (Claude + Codex), MCP, session registry, `arm integrate` printing exact config.
5. **P4, macOS workloads:** classes for xcodebuild/swift/simctl, observed simulators, volume-aware disk checks.
6. **P5, adaptive concurrency** with hysteresis and cooldown.
7. **Measured verification:** `arm bench` comparing A (no limits), B (fixed limits) and C (adaptive).
