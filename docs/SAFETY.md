# How DiskPulse decides what is safe to delete

A cleanup tool is only useful if you never have to wonder what it took. DiskPulse is built around one rule: **when in doubt, keep it.** Destructive checks fail *closed*: if a required check cannot get an answer, the object stays. Read-only size estimates can be incomplete and are labelled accordingly.

## Who deletes

Only the engine (`Engine/diskcare.py`) deletes. Swift never removes cache contents. File deletion goes through `remove()`; simulator/package-manager maintenance uses native tools with separate validation and checked command results. Generic app caches, Telegram media and Docker volumes are view-only. Only reviewed disposable subdirectories have direct cache actions.

## The layers

1. **Allow-list.** A path must match a known cache pattern (Xcode DerivedData, `tmp` of agent jobs, npm cache, …). Anything else is refused.
2. **Protected list.** Your documents, desktop, photos, mail, keychains, AI-agent history and memory (`~/.claude/projects`, `file-history`, settings), other agents' folders, SwiftPM stores, plus anything you add in `config.json → protect`. A path inside a protected one, or one that *contains* a protected one, is refused.
3. **Second key.** An independent check: never `/`, your home folder or other top-level folders, never anything outside your home or temp folders (see below), never a `.git` folder or a folder that contains one.
4. **Is anyone using it?** Fresh `lsof`/`ps` snapshots: if a running process has a file open inside, or mentions the path on its command line, it is skipped. If `lsof` does not answer, everything depending on it is skipped.
5. **Last look.** Right before deleting, the checks run again on a fresh snapshot (plans take minutes to build), and anything written in the last 15 minutes is skipped.
6. **Agent sessions.** A Claude Code background job counts as finished only when its process is gone from Claude's own registry, not just when its state file says "done" (a session waiting for your reply says "done" too). Its `tmp` waits 2 more hours. If the registry cannot be read, every job counts as alive.
   - **Sessions you can resume** (`resume_guard`). The conversation itself (`~/.claude/projects`, `~/.codex`, `~/.hermes`) is never deleted, but a resumed session also relies on files around it. A job is *warm* while its state changed, or its transcript (by session id) or any agent session in its folder was touched, within the last 7 days; an unreadable or incomplete session index counts as warm. For a warm job only rebuildable build caches in its `tmp` go automatically; the rest (screenshots, outputs, scripts) becomes an **ask** item (`jobs_tmp_ask`), re-checked at deletion. A worktree where an agent session ran in the last day keeps its build caches for a full day even when low space would shorten that to 6 or 2 hours (not in an emergency: build caches rebuild), and a worktree with a warm session is never offered for removal. `config.json → heuristics → resume_guard: off|shadow|on`.
   - **Inactive agent sessions** (`diskcare.py sessions`). Only with your explicit consent in the «Неактивные сессии» window or `session --approve`. `~/.codex` stays closed except Codex worktrees (removed only by `git worktree remove`, never `--force`) and thread artifacts (`~/.codex/visualizations`); `sessions`, `archived_sessions`, `thread_history`, logs, auth, config, plugins, packages and hooks are never touched. Everything is checked again right before deletion; anything changed means no deletion. Data is backed up first (14 days) and `diskcare.py restore --session ID` brings it back; a failed backup means no deletion.
7. **Unsaved work.** A folder with uncommitted changes or unpushed commits is never deleted.
8. **Self-test.** Before every real cleanup the engine checks its own rules against known-protected paths. If any check fails, nothing is deleted and you get a notification.
9. **Gentle.** Cleanup runs at low CPU and disk priority so it never slows your work down.

## Temporary folders outside home

Two more roots are allowed besides your home and temp folder: `/private/tmp` and the code-signing clone folder next to your temp folder (`…/X`). Inside `/private/tmp`, AI-agent session scratch (`claude*`), `tmux-*` sockets, `com.apple.*`, hidden entries and `SourcePackages` (also in a nested build root `/private/tmp/<x>/<y>`) are protected; below `/private/tmp/<x>/<y>` only rebuildable build parts are allowed; inside `…/X` only individual `code_sign_clone.*` copies can be removed, never an app's folder. The roots themselves are never deletable.

## Levels

- **safe** — caches that rebuild instantly and that nobody is using. Runs on every automatic pass.
- **deep** — caches that cost time to rebuild (a full Xcode build, a simulator). Only when you press «Глубже…», explicitly enable automatic deep cleanup below 20 GiB, or in emergency (below 3 GiB, or minutes before it) — set `emergency_deep: false` to keep emergency safe-only.
- **ask** — large unknown folders in `/private/tmp` (idle a day, unused, no sockets, no git). Never automatic: they appear first in the «Глубже…» preview and go only after you confirm it, or via `clean --ask --ask-path <dir>` naming each folder.
- **ask, user-initiated only** (flag `tcc`) — installers and archives in the top level of `~/Downloads` older than 30 days, and iPhone/iPad backups (`MobileSync/Backup`) older than six months. macOS guards these folders, so they are read only when you press «Глубже…» or run `plan`/`clean`/`audit`, never by the background tick (no permission prompt from launchd). Hugging Face and LM Studio models not downloaded for 30 days are ask items too: their use cannot be judged from file dates.
- Your data and other programs' data is never deleted. `diskcare.py audit` and `diskcare.py discover` only *show* it so you can decide.

## Hidden caches

Things you cannot find or clear yourself in one step. All of them are **safe** (they rebuild themselves) and all skip anything that is open:

- **Chromium/Electron caches in `~/Library/Application Support`** (`app_support_caches`): only folders named `Cache`, `Code Cache`, `GPUCache`, `DawnCache`, `DawnGraphiteCache`, `DawnWebGPUCache`, `GrShaderCache`, `ShaderCache`, at most four levels deep, whose contents match Chromium's cache layout (`Cache_Data`, `js`/`wasm`, `index` + `data_0`) and whose neighbours look like a Chromium profile (`Preferences`, `Cookies`, `Local Storage`, …). Service Worker, CacheStorage, IndexedDB, Local Storage and cookies are never touched: they can hold offline data and sign-ins. The app must be **closed**: no open file in its folder, its folder not on any command line, and no `SingletonLock` pointing to a live process (an unreadable lock counts as open). The caches must be untouched for an hour. Right before deletion this is checked again on a fresh snapshot. Safari, `com.apple.*` and macOS-guarded folders are skipped.
- **Auto-update leftovers** (`updater_leftovers`): `~/Library/Caches/*.ShipIt` and `*-updater`, unchanged for 2 days, while no ShipIt process runs. The app downloads a pending update again if needed.
- **Old logs** (`old_logs`): files with log/crash-report extensions in `~/Library/Logs` older than 30 days. DiskPulse's own journals (`diskcare*`, `DiskPulse*`) are protected.
- **Simulator logs** (`sim_logs`): unified-log files (`*.tracev3`) inside `~/Library/Developer/CoreSimulator/Devices/<UDID>/data/var/db/diagnostics`, older than an hour and not open by any process (one `lsof +D` per device, re-run right before deletion). Booted simulators included: removing old log files does not stop the simulator or the app. Only devices with at least 50 MB of such files. The devices themselves, everything outside `diagnostics`, other files there (`.timesync`, `uuidtext`) and `/Library/Developer/CoreSimulator/Caches` are never touched.
- **Firmware and device symbols** (`firmware`): `.ipsw` files Finder downloaded more than 7 days ago; watchOS/tvOS/visionOS DeviceSupport except the two newest versions.
- **Old prisma engines** (inside `tool_caches`): every version but the newest, idle for 14 days.

## Asking you, automatically

When space runs low (under 30 GiB, or a candidate is over 5 GiB), the background pass collects **ask** candidates — unknown `/private/tmp` folders and app caches in `~/Library/Caches` (≥ 1 GiB, not updated for 3 days, not open, no sockets or git, never `com.apple.*` or package stores) — into `decisions.json`. DiskPulse drops a small panel from its menu-bar icon: what it is, size, path, why it is considered safe, **Keep** / **Delete**. The panel does not take focus. Without DiskPulse you get a notification.

**Delete** re-runs every check and removes only the same object (device and inode) you were shown; a replaced or expired item is refused and nothing is touched. **Keep** is remembered: you are asked again only if the folder grows by 1 GiB or after 30 days. Both answers are written to the journal.

## What was removed

Every completed item is written to `~/Library/Logs/diskcare-removed.jsonl` with time, trigger, reason, size, approval and paths. `diskcare.py history` prints it. Deleted bytes cannot be brought back — that is why everything automatic is rebuildable and everything else waits for you.

## Check it yourself

```bash
python3 Engine/diskcare.py plan --deep    # what would be removed, nothing is deleted
python3 Engine/tests/test_safety.py       # the safety rules, in a sandbox
```

## Additional rules

- All cache buttons use the same engine and lock as background cleanup. Failure to open or acquire the lock forbids deletion.
- An existing malformed or unreadable configuration forbids cleanup. Missing configuration uses conservative defaults. Changed configuration invalidates the preview.
- Every application cleanup has a fresh, single-use preview. Confirmation expires after two minutes. The engine recomputes candidates and excludes new groups and changed identities.
- Freshness traversal that reaches its time/node limit (300 000 entries / 12 s; package-manager stores 3 000 000 / 60 s), encounters an unreadable entry or another filesystem returns unknown, not safe.
- A path counts as missing only when the system says so (ENOENT, readable parent). Permission errors, I/O errors and unmounted volumes are unknown: build folders of such projects stay.
- Objects in a group (many files in one item) are checked and removed one by one. A refused or busy member is reported and kept; it never cancels the others.
- Parent directories are opened component by component with `O_NOFOLLOW`. Deletion checks device/inode/type and never crosses a mount or follows symlinks. A final symlink is unlinked as a link.
- Cleanup terminates processes on its own only in narrow cases: build tools (`xcodebuild`, `swift-frontend`, `clang`, …) orphaned to launchd for over an hour whose working folder has been deleted, stale quarantined (translocated) app copies, and — under memory pressure only — strict orphans (see below). Each is checked against the current user and a kernel start-time/command token right before SIGTERM; never SIGKILL. Everything else is a separate confirmed action with the same check. A signal request does not guarantee the process has exited.
- Failures and skips are included in history. Removal may be partial; a failed group is excluded from the completed estimate. Free-space change is an observation and can include unrelated writers.
- Memory check (`diskcare.py memory`, the 5-minute tick, and DiskPulse on a kernel memory-pressure event) reads `sysctl`, `vm_stat`, `ps`, `top` and the names of JetsamEvent reports — no sudo, no network. It never deletes files and never enables deep cleanup. Only under pressure (or a forecast of under 15 minutes) it ends *strict orphans* on its own: helper processes with parent launchd, a known name and no client left (MCP/language servers, build tools), checked as above. It never quits an open app, shuts down a running simulator or stops Docker, and never asks you to: if an app is open, you are using it (the old consent questions are off, `MEM_OFFER_STOPS = False`). Swap lives on the disk, so the answer to memory pressure is free disk space. One effect on cleanup: with memory *critical* and the disk merely «tight» (20–30 GiB) the ordinary safe pass may run earlier, with the same layers as always. If a reading is unavailable, there is no alarm.
- Never add an unknown cache to the deletion list based only on size or age. Document its contents, recovery cost and owning process; add regression tests before enabling it.

- `config.json → heuristics` (`off` / `shadow` / `on`) sets how a heuristic acts. In `shadow` it changes nothing and only logs what it would have done to `~/Library/Logs/diskcare-shadow.jsonl` (size-capped, repeats throttled). Today there is one: `memory_link` (memory critical + disk «tight» → the ordinary safe pass may run earlier), `on` by default as described above. An unknown name or mode marks the config invalid, which forbids cleaning.
- Attribution (which directory grew) only runs `du` on agent/cache/work categories, with a time budget, no more often than every 15 minutes and only while space is low or falling. TCC-protected personal folders are not measured. A failed measurement is «unknown», never «shrank». It deletes nothing.
- Plans are faster without trusting cached answers: Git checks of worktrees are memoised per pass and stored for 30 minutes in `probe-cache.json` (invalidated when the worktree folder, its index, HEAD or reflog changes). Deletion never uses them: removing a worktree or its caches runs `git status` again. A confirmed plan re-collects only its own sweeps and the paths leading to its keys.
- `config.json → pin` (or `diskcare.py configure --pin <path|job-id>` / `--unpin`): a path is protected like `protect`; a job id is always treated as alive, so its tmp and simulators are never swept. A malformed `pin` marks the config invalid, which forbids cleaning.

See [IMPROVEMENTS.md](IMPROVEMENTS.md) for decisions, limits and verification.
