# Cleanup improvements: decisions and verification

| Recommendation | Decision | Reason / implementation |
|---|---|---|
| One deletion policy | Implemented | Swift no longer deletes caches. Reviewed cache subdirectories use the engine, shared lock, protection and activity checks. |
| Unknown checks must retain files | Implemented | Incomplete/denied/timed-out freshness scans return unknown; malformed protection configuration and failed locks block cleanup. Partial lsof output is not treated as complete. |
| Recheck object identity and links | Implemented | Plans record device/inode/type. Deletion opens parent components without following links, checks identity again, stays on the same device, and rejects nested git repositories. |
| Emergency must not expand authority | Revised | Real incident: free space fell from 18 GiB to 0.3 GiB in 40 minutes; safe-only emergency had nothing to remove while 1 GiB of idle rebuildable caches stayed. Emergency (below 3 GiB, or minutes before it) now includes deep — rebuildable caches only, with every safety layer unchanged. `emergency_deep: false` restores the old behaviour. |
| Back-off must not hide a fast fill | Implemented | Back-off doubles only after an empty *automatic* pass (session-start hooks no longer extend it), is capped at 30 min while the disk is predicted to hit 3 GiB within an hour, and an emergency pass starts once that is under 15 minutes. |
| A failed check is not "nothing to clean" | Implemented | lsof is retried (30/60/90 s) and the reason is logged. A pass that could not verify processes is not counted as useless, does not grow back-off and is retried after 2 minutes. |
| Cleaning cannot outrun live builds | Implemented | `diskcare.py guard` — a Claude Code `PreToolUse` hook for Bash costing one statfs: below `guard_gb` (5 GiB) it refuses builds, dependency installs and simulator boots with an explanation, instead of letting them fail with ENOSPC. |
| Explicit deep cleanup | Implemented | Disabled by default; separate opt-in setting enables automatic deep cleanup below 20 GiB. The preview shows rebuild cost. |
| Exact per-tab memory | Removed unreliable estimates | Process values were assigned to unrelated tabs. Unknown memory is displayed honestly. No new browser debugging permission or network connection. |
| Correct directory size | Implemented with limits | Allocated and logical bytes are measured separately; hardlinks deduplicated within a traversal, overlapping roots excluded. Partial measurements are labelled as lower bounds. APFS shared blocks are still estimates. |
| Accurate reclaimable / result totals | Implemented | Candidates come from a recent engine preview; swap and protected stores are excluded. Results distinguish completed-item estimates from the observed change in free space. |
| Preview and revalidation | Implemented | Two-minute, single-use approval ID; configuration and request must match; new candidates and replacement objects are skipped. CLI manual cleanup and previously enabled background cleanup keep their explicit category authority. |
| Kill processes separately | Implemented | No signals during cleanup. Explicit termination requires owner, kernel start time in microseconds, parent and full command identity; old/recycled PIDs are refused. |
| Error visibility | Implemented | Native failures and file errors are counted. Incomplete removal is reported as possibly partial, rather than success. |
| Better recommendations | Implemented | Safe candidates first, then rebuild-heavy candidates; estimates and rebuild costs shown alongside reasons for skipped objects. Unknown caches remain view-only. |
| Lower scanning overhead | Implemented | Background disk polling stays cheap; resource scans run only while panel is visible, at 30/60-second intervals; directory measurements cached for five minutes and invalidated after cleanup. Time/node limits and a shared process snapshot bound work. |
| Large caches never cleaned | Fixed | The freshness check gave up after 20 000 entries / 3 s and reported "unknown", so big DerivedData, npm, Chrome and pnpm/uv stores were kept forever (seen in the log: «uv cache prune: could not fully verify recent writes»). Budget is now 300 000 entries / 12 s (3 000 000 / 60 s for package-manager stores). Exceeding it still means *unknown, keep*. |
| Missing ≠ unreadable | Fixed | A workspace counted as "gone" whenever `os.path.exists` said no — also on a TCC denial for a launchd agent or an unmounted external volume. `path_state()` returns missing only on a real ENOENT with a readable parent; everything else is unknown and keeps the build folder. |
| Approval drift | Fixed | Previews were approved by (sweep, description); counters and ages in the text changed within the two-minute window and items were silently skipped. Items now carry a stable `key` (path, udid, command). Old plans without keys still match by description. |
| One busy file aborted a whole group | Fixed | PIFCache, ModuleCache, CoreDevice deltas, NSIRD and unavailable simulators now go through `remove_group`: each object is checked and removed on its own, skipped/failed ones are reported, and only removed bytes are credited. |
| `status` raced a running cleanup | Fixed | It took no lock, erased the "cleaning" marker and could roll `state.json` back. While another process holds the lock it now returns that process's status file and writes nothing. |
| Notifications lost | Fixed | The queue is edited under one `flock` by engine and app; the engine queues only while `app-heartbeat` is fresh (the app writes it only when it can actually deliver), otherwise it uses `osascript`. |
| Guard false positives | Fixed | `grep xcodebuild`, `echo 'swift build'` or a commit message mentioning `npm install` were refused below 5 GiB. The command line is now parsed (quotes, `;`, `&&`, `|`, `$( )`, `bash -c`, `env`/`sudo`/`time` prefixes) and only the command position counts. |
| Emergency order | Fixed | Emergency ran every safe item before any deep one, although the point is "biggest first". Estimates (≈) go last. |
| Blind SPM relinking | Disabled | Equivalence of versions and dirty states is not established; replacing checkouts with a shared store can change future builds. |
| Continuous filesystem watching | Deferred | A whole-home FSEvents watcher adds complexity and privacy/performance costs; bounded caching already removes the repeated full traversal. |
| Automatic trash/quarantine for everything | Deferred | Moving files to Trash does not free disk space and can exhaust a nearly full disk. This release limits deletion to reviewed rebuildable data and uses explicit previews. |
| Fully accurate APFS reclaimability | Deferred | Logical/allocated size cannot guarantee exclusive blocks. Use observed free-space changes; snapshots, clones and concurrent writers can change the result. |

## Safety limits

No cleanup tool can make concurrent filesystem writes transactional with unrelated applications. This engine uses conservative activity/freshness checks, anchored file operations and identity checks, but does not claim an absolute guarantee against a malicious process running as the same user. Every partial or failed operation is surfaced; failed groups do not contribute to the completed estimate.

Native simulator and package-manager cleanup uses their own tools; it is not described as going through the file-removal function. The engine validates protection, activity and command results separately for these operations. Supported direct application caches are deliberately narrow. Unknown app caches, Telegram media and Docker volumes are not deleted through generic cache buttons.

## Checks

- `swift build`, `swift test`, release packaging and ad-hoc signature verification.
- `python3 Engine/tests/test_safety.py`
- `python3 Engine/tests/test_watch.py`
- `python3 Engine/tests/test_regressions.py`
- `python3 Engine/tests/test_audit_fixes.py`
- `python3 scripts/privacy_check.py`
- Read-only previews and rendered light/dark confirmation sheets using fictional fixture data.

Tests remove only their own disposable fixtures. No real user cleanup is used to validate this change.
| The allow-list is blind to new places | Implemented | Real incident: the engine answered "nothing to clean" 35 times in two hours while 14 GiB of junk sat outside the allow-list — 102 abandoned code-signing clones of a Chromium browser in `$DARWIN_USER_DIR/X/*.code_sign_clone` and old build output in `/private/tmp`. `discover()` is read-only: when space is low (every 3 h, 30 min in an emergency, plus the 6-hourly routine pass) it walks temp folders and caches for at most 20 s, skips known and protected places and other volumes (a simulator `DeviceFS` projection looks like 70+ GiB but holds nothing), and names large unknown folders in `status.json → unaccounted`, the headline and a notification. `audit` adds an "unexplained" line: Data volume usage minus everything found. |
| Two reviewed temp-folder sweeps | Implemented | `sign_clones` (safe): clones not open in any process and older than 1 h; the newest clone of a running app is always kept. `tmp_builds`: Xcode `-derivedDataPath` / SwiftPM `--scratch-path` roots in `/private/tmp` — only rebuildable parts (`Build`, `Index.noindex`, `ModuleCache.noindex`, …); `SourcePackages` (git checkouts), `info.plist`, sources and anything unknown stay. Idle 24 h — safe, 6 h — deep. Session scratch (`claude*`), `tmux-*`, `com.apple.*` and hidden entries are protected. |
| Ask before deleting the unknown | Implemented | Tier `ask`: large (≥ 500 MiB) own folders in `/private/tmp` idle for a day, not open, with no sockets/pipes and no git repository. Never collected by watch, hook or emergency. Shown first in the DiskPulse «Глубже…» preview and deleted only through its plan ID; from the CLI only `clean --ask --ask-path <dir>` — exactly the folders the person named. |
| Show what was removed, when and why | Implemented | `~/Library/Logs/diskcare-removed.jsonl`: one line per completed item — time, trigger, sweep, tier, reason, size, whether a person approved it, and the removed paths. `diskcare.py history [--days N]`; `audit` shows the last entries. Deleted bytes cannot be restored, which is why only rebuildable output is automatic and everything else needs approval. |
| Session hooks must not starve the watcher | Implemented | Hook cleanup runs at most every 10 minutes (always in an emergency). Watch back-off and emergency waits count only automatic passes, and only a pass that actually freed space resets the fill-rate window — empty hook passes used to hide the trend entirely. |
| Three parallel builds below 20 GiB | Implemented | `guard` refuses a new build (`xcodebuild`, `swift build/test`, `cargo build`, Gradle) while two are already running and less than 20 GiB is free; informational `xcodebuild -list/-showBuildSettings` pass. It reads `ps` only in that case. |
| Ask without a manual cleanup | Implemented | Background discovery queues ask-tier candidates (temp folders, unknown app caches) as decisions; DiskPulse shows a non-activating panel at the menu-bar icon with Keep / Delete. Approval deletes only the shown inode after a full recheck; Keep is remembered (re-ask after +1 GiB or 30 days). |
