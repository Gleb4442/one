# Privacy

**Short version: DiskPulse never sends anything about you anywhere.** No accounts, no analytics, no crash reporter. Everything below stays on your Mac.

The one network request: **if you allow it**, once a day DiskPulse downloads two small public files from GitHub, `update.json` and its signature, to see whether a new version exists, and downloads the new version when you press «Update». The request carries no identifiers, cookies or data about your Mac (only `User-Agent: DiskPulse/<version>`, plus what any HTTPS connection reveals to GitHub: your IP address). You choose on first launch; change it any time in Settings → Updates → «Check automatically». «Check now» works with automatic checks off. Details: [UPDATES.md](UPDATES.md).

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
| App preferences (`com.sverkaus.diskpulse`; older builds: `com.local.diskpulse`) | Panel toggles, update settings and update history |
| `~/Library/Caches/com.sverkaus.diskpulse/`, temporary items next to the app | A downloaded update, only until it is installed |

`./uninstall.sh` removes all of it.

## Notifications

When space runs low, DiskPulse can show a standard macOS notification (via native `UserNotifications` when DiskPulse is running, or `osascript` as fallback). Turn it off with the «Уведомлять» switch or `"notify": false` in `config.json`.

## How we keep it this way

- Every commit and push runs `scripts/privacy_check.py`: it blocks home-folder paths, emails, tokens, keys, screenshots and a private word list that lives only on the maintainer's Mac.
- CI fails if network APIs appear in the code (`URLSession`, `AsyncImage`, `urllib`, …) anywhere except `Sources/DiskPulse/Updates/UpdateTransport.swift`, which can only reach GitHub.
- Site icons for browser tabs are drawn locally on purpose: fetching them from an icon service would reveal your open tabs.
