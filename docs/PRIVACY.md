# Privacy

**Short version: DiskPulse never sends anything anywhere.** It has no network code, no accounts, no analytics, no crash reporter and no auto-updater. Everything below stays on your Mac.

## What it reads

| What | Why |
|---|---|
| Free/used disk space (`statfs`) | The main number in the panel |
| Folder sizes of known caches | To show what takes space |
| The process list (`ps`, `lsof`) | To never delete something a running program is using, and to show memory use |
| Titles of open tabs in Chrome, Safari and Brave (AppleScript), **only while the panel is open** | To show which tabs use memory. macOS asks your permission first; you can say no and everything else still works |
| `~/.claude/jobs/*/state.json` and `~/.claude/daemon/roster.json` (if you use Claude Code) | Only to know which agent sessions are still alive, so their files are never touched. Conversation transcripts and memory are **never read** |
| `git status` in agent worktrees | To never delete anything with uncommitted or unpushed work |

## What it writes

| Where | What |
|---|---|
| `~/Library/Application Support/diskcare/` | `status.json`, `report.md`, `state.json` (recent free-space samples, cleanup history), your optional `config.json` |
| `~/Library/Logs/diskcare.jsonl`, `diskcare-scheduled.log` | What was cleaned and when |
| `~/Library/LaunchAgents/local.diskpulse.diskcare.plist` | Only if you turn on automatic cleanup |
| App preferences (`com.local.diskpulse`) | Panel toggles |

`./uninstall.sh` removes all of it.

## Notifications

When space runs low, DiskPulse can show a standard macOS notification (via native `UserNotifications` when DiskPulse is running, or `osascript` as fallback). Turn it off with the «Уведомлять» switch or `"notify": false` in `config.json`.

## How we keep it this way

- Every commit and push runs `scripts/privacy_check.py`: it blocks home-folder paths, emails, tokens, keys, screenshots and a private word list that lives only on the maintainer's Mac.
- CI fails if network APIs appear in the code (`URLSession`, `AsyncImage`, `urllib`, …).
- Site icons for browser tabs are drawn locally on purpose: fetching them from an icon service would reveal your open tabs.
