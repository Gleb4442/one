<!-- WHEN_TO_READ: working on the live "active tasks" view, pausing/prioritising tasks from the panel, or the agent-facing task controls (arm.py active / task, MCP arm_tasks…). -->
# Active tasks: live view, pause and priority

Status: specification, 2026-11-16. Owner of the decision: the founder.

## Goal

The panel shows, in real time and without growing, which running tasks are taking the most disk right now: builds, tests, renders, installs, simulators and agent sessions. Each row says in a few words what the task is and whose it is, and shows that it is alive. A person can pause a task, resume it, or let one task go first while others wait; an agent can ask DiskPulse for the same, and the agent whose task was paused is told why and when it continues.

## Principles

1. The panel stays compact. At most three rows are visible; the rest fold into "ещё N". With nothing heavy running, the section is absent.
2. Nothing is ever killed or deleted by this feature. Pause is SIGSTOP of the task's process tree, resume is SIGCONT, both through the existing safety checks (same pid, same start time, same command, this user only) of `diskcare.py throttle_manual`.
3. An agent session process itself is never paused. Only its heavy child work (build, test, render, install) can be.
4. Every pause records who did it (human, queue, or which agent session) and why, and is undone with one click or one command.
5. The engine computes; the app only shows. The app polls one cheap command; no logic about processes lives in Swift.

## Phase 1. The snapshot: `arm.py active --json`

1. Lives in the new module `Engine/activity.py`; `arm.py active` only dispatches to it. Stdlib only, Python 3.9.
2. Cost: under 300 ms warm, cached in `<state>/arm/active.json` for 2 s so several callers share one scan. No `du` of large trees on the hot path: footprints are measured incrementally (cached per path, refreshed at most every 60 s, and by mtime of the top directory).
3. Output, version 1:
   - top level: `v` (1), `ts` (epoch seconds), `free_bytes`, `disk_write_bps` (whole-machine recent write rate, may be null), `tasks` (list), `hidden` (count of tasks beyond what the list returns, normally 0), `errors` (list of short strings, never fatal).
   - each task:
     - `id`: stable for the task's life. `lease:<arm lease id>` for ARM-managed work, `proc:<pid>-<start epoch>` for heavy work outside ARM, `session:<agent_id>:<session id>` for an agent session.
     - `kind`: one of `build`, `test`, `render`, `install`, `sim`, `session`, `download`, `other`.
     - `title`: what a person recognises, at most ~40 characters: `<project> · <worktree or folder>` for work in a repository, the session's own title for a session (from `diskcare.py sessions`).
     - `subtitle`: one short line saying what it is, in Russian: `Сборка Xcode`, `Тесты Swift`, `Рендер видео (Remotion)`, `Установка пакетов pnpm`, `Симулятор iPhone 17 Pro`, `Сессия Claude Code`. When known, the task name of the owning session follows after ` · `.
     - `agent` (`claude`, `codex`, `antigravity`, or null), `session_id` (or null), `session_title` (or null).
     - `pid`, `start` (process start epoch; with pid it is the identity the control commands verify), `cwd` (home shortened to `~`), `started` (epoch).
     - `state`: `running`, `paused` or `queued` (an ARM waiter).
     - `bytes`: what the task occupies now (its build products, render output, temp folder, simulator data); `bytes_known` false when not measured yet.
     - `write_bps`: the task tree's recent disk write rate from `proc_pid_rusage` (ri_diskio_byteswritten delta over the cache interval), or null.
     - `progress`: 0..1 when the task reports it (a render's frame counter), else null; null means the app shows an indeterminate animation.
     - `paused_by`: null, `human`, `queue`, or `agent:<session id>`; `pause_reason` (short text) and `resumes` (short text: "после «<title>»", "когда свободно 8 ГБ", "вручную").
     - `priority_for`: when this task was paused to let another go first, that task's id.
     - `actions`: subset of `pause`, `resume`, `prioritize` that are valid right now.
4. Order: by `bytes` descending, then `write_bps`. Sessions are listed only when they or their children hold at least 500 MB or write; idle sessions are left out.
5. Kinds are recognised from the process tree (ps), not from mentions in text: `Engine/cmdclass.py` decides build/test/install/sim for a command line; render is `ffmpeg`, `remotion render`, Remotion's headless Chrome, `blender -b`, and `AVAssetExportSession` helpers when visible; sessions come from `diskcare.py sessions` and the ARM session registry.

6. As implemented (2026-11-16), where the text above left room or had to bend:
   - Processes are read through libproc (pid list, ppid, stopped state, exact start time), and the full command line only for processes whose name can be a heavy tool or an agent; reading every command line costs more than the 300 ms budget. `ps` is the fallback. Classification is still by the process tree.
   - `start` is the process start in whole epoch seconds, the same number as in `proc:<pid>-<start>`. For a `lease:` task, `pid` and `start` are those of the lease's child (the process a pause stops), or of the `arm run` wrapper before the child exists. A parked queue ticket whose waiter is gone has `pid` and `start` null.
   - A process tree stopped by something other than DiskPulse is `state: paused`, `paused_by: null`, `pause_reason: "остановлена не DiskPulse"`, `actions: []`. A manual throttle pause (`diskcare.py throttle_manual`, `by: "human"`) is `paused_by: "human"`, `resumes: "вручную"`; the automatic one is `queue`, `resumes: "когда свободно N ГБ"`.
   - In `control.json`, an entry's `by` may be `human`, `queue`, `agent` (with `session`) or already `agent:<session id>`; an entry counts only while the task's root process is actually stopped.
   - A simulator booted more than 15 minutes ago that writes under 1 MB/s and belongs to no session is left out, like an idle session.
   - `bytes_known` is true with `bytes: 0` for a queued task (it holds nothing yet), false for a running task with no output folder found.
   - `progress` is always null for now: no task reports a frame counter yet.

## Phase 2. Control: `arm.py task …`

1. Commands, each with `--json`, `--by human|agent`, `--session <id>` (for agents, default from `CLAUDE_SESSION_ID` / `CODEX_THREAD_ID`) and `--reason <text>`:
   - `arm.py task pause <id>`
   - `arm.py task resume <id>`
   - `arm.py task prioritize <id>`: lets this task go first. Running tasks of the same pool that compete with it are paused with `priority_for = <id>`; if it is queued it moves to the head of its pool. When it ends (or after `priority_max_s`, default 2 h), everything paused for it resumes automatically, oldest first, through the normal queue.
   - `arm.py task prioritize --mine`: the same for the caller's own newest queued or running task (by session, else by cwd).
   - Output: `{"ok": true|false, "id", "action", "text": "<one Russian sentence for the person>", "affected": [ids]}`. A refusal is `ok: false` with the reason in `text`, never an exception.
2. A task paused by `pause` or `prioritize` keeps its disk reserve but releases its compile slot logically, so the prioritised task can be admitted. A resumed task takes its slot back before any new admission.
3. Control state is the single file `<state>/arm/control.json`, written under the ARM scheduler lock: `paused` (by id: by, session, reason, ts, resumes, priority_for, pids with start times) and `priority` (ids in effect). `activity.py` only reads it.
4. Every action is appended to `tasks.jsonl` (`event: "control"`) and shown in the panel's history as "Приостановлено агентом «<session title>»: <reason>".
5. Config `arm.json → control`: `agents` = `on` (default; an agent may pause and prioritise any task, rate-limited to 6 actions per 10 min per session), `own` (only its own tasks), `off`.

## Phase 3. Telling the agents

1. The agent whose task was paused, resumed or overtaken gets a message in `<state>/arm/inbox/<session id>.jsonl`.
2. The ARM hook delivers pending inbox messages on that session's next tool call as `systemMessage` (one line each, at most 3, then "ещё N в arm.py inbox"), and marks them read. A paused build's `arm run` wrapper also prints one stderr line when its child is stopped and when it continues, so the agent sees it in the tool result.
3. MCP tools on the existing `diskpulse-arm` server: `arm_tasks` (the Phase 1 snapshot, trimmed), `arm_pause`, `arm_resume`, `arm_prioritize` (arguments `id` or `mine: true`, and `reason`). Descriptions are written so that an agent asked "через DiskPulse останови такую-то сборку и дай ход моей" maps it to `arm_prioritize` with `mine: true`.
4. `arm.py integrate claude|codex` adds two lines to the agent instructions it already writes: how to list tasks and how to ask for priority; nothing else changes there.

## Phase 4. The panel

1. A section "Сейчас пишут на диск" in the main panel, above the cleanup card, hidden when `tasks` is empty.
2. A row: kind icon (SF Symbols: hammer for build, checkmark.seal for test, film for render, shippingbox for install, iphone for sim, sparkles for session), `title` on one line, `subtitle` on one line in secondary colour, on the right `bytes` and a small activity mark: `PulseActivityIndicator` while running (determinate ring when `progress` is set), a still pause glyph when paused. Reduce Motion: the mark does not spin.
3. Hover reveals one round icon button: pause or resume. The context menu has "Приостановить", "Продолжить", "Пропустить вперёд" (prioritize), each only when listed in `actions`. A paused row shows `pause_reason` and `resumes` in its subtitle.
4. Three rows visible, "ещё N" expands within the existing capped scroll. The panel height does not change when the list updates; rows animate in place.
5. Polling: `arm.py active --json` every 2 s while the panel is open, never while it is closed. Actions call `arm.py task <action> <id> --by human --json` and show the returned `text` as the existing toast.
6. Strings go through `L()` and `PulseCatalog` like the rest of the app.

## Phase 5. Work split

1. `activity`: `Engine/activity.py`, the `active` dispatch in `arm.py`, `Engine/tests/test_activity.py`.
2. `control`: `arm.py task`, `control.json`, inbox and hook delivery, MCP tools, `integrate` lines, `Engine/tests/test_task_control.py`. Reuses `diskcare.py throttle_manual` for signals.
3. `lock`: scheduler-lock contention in `arm.py` (`SchedLock`, `acquire`, the `run` fallback), `Engine/tests/test_sched_lock.py`.
4. `panel`: Swift models, bridge calls, the section view, `Tests/` decoding tests against `Tests/DiskPulseTests/Fixtures/active-v1.json`.
5. Integration (one person): merge in the order lock → control → activity → panel, run all engine tests and `swift test`, install through the install queue. The panel lands only after the founder approves its look.

## Implementation notes: control (phases 2–3)

Where the code differs from or adds to the text above:

1. `control.json` also holds `priority_meta` (per prioritised id: `ts`, `max_s`, `by`, `session`, `reason`, `pool`, `title`, `pid`/`start` when it was running, `owner_session`, `aliases`), and each paused entry also has `name`, `pool`, `title`, `owner_session` (the paused task's own session, used for the inbox), `aliases` and, while a resume is being sent, `resume_due`. `session` is the session of whoever paused it. The file is removed when nothing is paused or prioritised; absent means empty.
2. Auto-resumes are logged with `by: "auto"`. Agents' rate budget lives in `<state>/arm/control-rate.json`.
3. `--by` defaults to `agent` when `CLAUDE_SESSION_ID`, `CLAUDE_CODE_SESSION_ID` or `CODEX_THREAD_ID` is set, else `human`; inside an agent session `--by human` is counted as the agent. Without any session id an agent is `pid-<its claude/codex pid>`.
4. A task belongs to an agent when its lease or ticket carries that session, or when it runs under the same claude/codex process; `--mine` falls back to the caller's cwd. With `control.agents = own` an agent may prioritise only its own task, and only its own competitors are paused.
5. `pause` of a queued task is refused (it holds nothing to stop); `prioritize` moves it to the head. A pause DiskPulse made because the disk is running out (`paused_by: queue`) may be lifted by a person, never by an agent; the disk queue never lifts a `pause`/`prioritize` pause (`hold` in `throttle.json`).
6. `arm_tasks` asks `activity.snapshot()` (then `active_snapshot`, `collect`, `active`) with no arguments, then a `active.json` younger than 10 s, then builds the same task shape from ARM's own leases, queue and process roots (no sizes, `errors` says so).
7. `arm.py integrate` wrote no instruction text before; the two lines are returned as `instructions` in its `--print` and `--apply` output, for whatever writes the agent's instructions.
