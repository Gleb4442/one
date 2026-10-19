# How DiskPulse decides what is safe to delete

A cleanup tool is only useful if you never have to wonder what it took. DiskPulse is built around one rule: **when in doubt, keep it.** Destructive checks fail *closed*: if a required check cannot get an answer, the object stays. Read-only size estimates can be incomplete and are labelled accordingly.

## Who deletes

Only the engine (`Engine/diskcare.py`) deletes. Swift never removes cache contents. File deletion goes through `remove()`; simulator/package-manager maintenance uses native tools with separate validation and checked command results. Generic app caches, Telegram media and Docker volumes are view-only. Only reviewed disposable subdirectories have direct cache actions.

## The layers

1. **Allow-list.** A path must match a known cache pattern (Xcode DerivedData, `tmp` of agent jobs, npm cache, …). Anything else is refused.
2. **Protected list.** Your documents, desktop, photos, mail, keychains, AI-agent history and memory (`~/.claude/projects`, `file-history`, settings), other agents' folders, SwiftPM stores, plus anything you add in `config.json → protect`. A path inside a protected one, or one that *contains* a protected one, is refused.
3. **Second key.** An independent check: never `/`, your home folder or other top-level folders, never anything outside your home or temp folder, never a `.git` folder or a folder that contains one.
4. **Is anyone using it?** Fresh `lsof`/`ps` snapshots: if a running process has a file open inside, or mentions the path on its command line, it is skipped. If `lsof` does not answer, everything depending on it is skipped.
5. **Last look.** Right before deleting, the checks run again on a fresh snapshot (plans take minutes to build), and anything written in the last 15 minutes is skipped.
6. **Agent sessions.** A Claude Code background job counts as finished only when its process is gone from Claude's own registry, not just when its state file says "done" (a session waiting for your reply says "done" too). Its `tmp` waits 2 more hours. If the registry cannot be read, every job counts as alive.
7. **Unsaved work.** A folder with uncommitted changes or unpushed commits is never deleted.
8. **Self-test.** Before every real cleanup the engine checks its own rules against known-protected paths. If any check fails, nothing is deleted and you get a notification.
9. **Gentle.** Cleanup runs at low CPU and disk priority so it never slows your work down.

## Two levels

- **safe** — caches that rebuild instantly and that nobody is using. Runs on every automatic pass.
- **deep** — caches that cost time to rebuild (a full Xcode build, a simulator). Only when you press «Глубже…», explicitly enable automatic deep cleanup below 20 GiB, or in emergency (below 3 GiB, or minutes before it) — set `emergency_deep: false` to keep emergency safe-only.
- Your data and other programs' data is never deleted. `diskcare.py audit` only *shows* it so you can decide.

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
- Cleanup never terminates processes automatically. A separate confirmed action checks the current user and a kernel start-time/command token before SIGTERM. A signal request does not guarantee the process has exited.
- Failures and skips are included in history. Removal may be partial; a failed group is excluded from the completed estimate. Free-space change is an observation and can include unrelated writers.
- Memory monitoring is read-only. The engine reads `kern.memorystatus_vm_pressure_level`, `vm.swapusage` and a `ps` snapshot, and only advises and notifies. It never deletes, never terminates and never enables deep cleanup. The only effect on cleanup: with memory pressure *critical* and the disk merely «tight» (20–30 GiB) the ordinary safe pass may run earlier, with the same layers as always. Sessions and builds are listed under «do not close» and never offered as candidates. If a reading is unavailable, there is no alarm.
- Never add an unknown cache to the deletion list based only on size or age. Document its contents, recovery cost and owning process; add regression tests before enabling it.

See [IMPROVEMENTS.md](IMPROVEMENTS.md) for decisions, limits and verification.
