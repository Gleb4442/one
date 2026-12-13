# Changelog

All notable changes to One (called DiskPulse before 1.3). The newest version is at the top.

Each `## [x.y.z]` section is shipped inside the signed update manifest and shown in the app's
“What’s new” window, so write it for users: short lines, what changed for them, no internal jargon.
`scripts/release.py` refuses to build a version that has no section here. Russian notes live in
[CHANGELOG.ru.md](CHANGELOG.ru.md) (optional; English is the fallback).

Sections: **Added**, **Changed**, **Fixed**, **Safety** (anything about what can or cannot be deleted).

## [Unreleased]

### Changed
- DiskPulse is now called **One**: new app name, bundle identifier `com.sverkaus.one` and repository. Language and Dock settings carry over, and `install.sh` moves automatic cleanup to the new name.

### Fixed
- Build queue: when many agents queue builds at once, a build no longer fails with "ARM could not verify disk admission" or starts outside the queue. A busy queue now just means waiting your turn.
- Build queue: builds started through `env -u NAME`, `caffeinate -t`, `timeout`, `arch -arch` or `xcrun --sdk` now count as builds. Before, they took a general slot and ran alongside the one allowed build.
- Build queue: a script that only mentions a build tool inside a heredoc (`python3 - <<EOF … "xcodebuild" … EOF`) is no longer held back as a build. A heredoc fed to a shell (`bash <<EOF`) is still checked.
- Build queue: a task waiting for a busy simulator (or any other full slot) no longer keeps disk space reserved. Before, one such task at the front could leave every build waiting for hours while nothing ran.

### Added
- Pause, resume and «let this one go first» for running builds, tests, renders and package installs: `arm.py task …`, and for agents the MCP tools `arm_tasks`, `arm_pause`, `arm_resume`, `arm_prioritize`. Nothing is stopped for good: the task just waits, keeps its disk space, and whatever was paused to let another task through continues by itself when that task ends (at most after 2 hours).
- The agent whose task was paused or resumed is told why and when it continues, on its next command and in `arm.py inbox`; its `arm run` command prints one line when it stops and when it continues.
- `arm.py active --json`: a live list of the heavy work running right now (builds, tests, renders, installs, simulators, busy agent sessions) with whose it is, how much disk it holds and how fast it writes. It is cheap enough to poll every 2 seconds and is the source for the upcoming «Сейчас пишут на диск» section of the panel.
- «Writing to disk now» in the panel: up to three tasks taking the most disk right now (builds, tests, video renders, agent sessions), each with a short note on what it is, its size and a live mark. Hover to pause or resume one; right-click to let a task go first. More fold into «N more»; with nothing heavy running the section is absent. Refreshes every 2 seconds only while the panel is open.
- One-click cleanup per agent: in Sessions, pick Claude Code, Codex or Antigravity and press «Clear cache: <agent>» — caches of all its inactive sessions go at once, with no extra confirmation (only that agent is touched).
- Antigravity: temp files of idle conversations (browser DOM snapshots and frames in `.tempmediaStorage`, click screenshots in `.system_generated/click_feedback`) can be cleared. The conversation itself, its messages, logs and plans are never deleted.
- Sessions by agent: the Sessions section has a switcher — All, Claude Code, Codex, Antigravity and other agents — with a count for each. The summary and «Clean caches for all» apply only to the selected agent.
- Antigravity conversations (Google's agent IDE) appear in Sessions as view only: size, project, how long they have been idle. DiskPulse does not delete them.
- Build queue: when free space drops below 4 GB and two or more builds are running, DiskPulse pauses the newest build (the whole process tree) and resumes it, oldest first, once 8 GB are free or no other build is running. One build always keeps running; apps and builds you paused yourself are never touched. Off with `"throttle": false` in config.json; limits via `throttle_pause_gb` / `throttle_resume_gb`.

### Safety
- `~/.gemini` stays closed to deletion except exactly `antigravity/brain/<uuid>/.tempmediaStorage` and `.../.system_generated/click_feedback` (both keys enforce it); whole-conversation delete for Antigravity is refused by the engine.
- Sessions of agents DiskPulse only shows (Antigravity) cannot be cleaned, deleted or pinned: the engine refuses even a direct command.
- Compacting a repository after deleting Codex snapshots no longer removes git objects younger than 15 minutes, and checks again that no git command started before the final prune. A commit in a neighbouring worktree can no longer lose freshly written objects.
- Folders of running ARM tasks and of registered agent sessions (Hermes, Cursor and others, not only Claude and Codex) count as in use: nothing inside them is cleaned.
- The build guard no longer tells agents to run an emergency cleanup themselves.

### Added
- Agent Resource Manager (ARM): heavy builds, tests, installs and simulator boots from parallel agents now wait for a free slot instead of overloading the Mac or being refused. It watches memory pressure, swap, CPU load, heat and free space, adjusts how many builds run at once, and has no background process. Works as `arm.py run -- <command>`, as a Claude Code / Codex hook, and as an optional MCP server.
- Agents in Settings and in the panel: DiskPulse finds Claude Code and Codex, offers to connect them with one click (and to disconnect, restoring your previous hooks), and tells you when Codex still needs you to approve the hooks (`/hooks` in Codex).
- Hidden caches: DiskPulse now clears the caches of closed apps inside Application Support (Claude, Notion, Figma, VS Code, Slack, browsers and other Electron apps), leftovers of app auto-updates, logs and crash reports older than 30 days, downloaded iPhone firmware, old device symbols and old prisma engines.
- «Глубже…» also offers, only with your consent: old installers in Downloads, iPhone backups older than six months, and AI models (Hugging Face, LM Studio) you have not downloaded for a month.
- Git leftovers: temporary pack files that a crashed `git repack` or `git gc` left behind (often gigabytes) are removed once nothing has written them for 30 minutes (15 when space is low), nothing holds them open and no git command is running in that repository.
- Codex snapshots: when Codex's per-turn snapshots (`refs/codex/…`) keep 500 MB or more of large files that no branch contains, DiskPulse asks once. If you agree, it deletes those snapshots, compacts the repository and adds the folders to `.git/info/exclude` so Codex stops snapshotting them. Your working files stay.
- Simulator logs: old unified-log files inside iOS simulators (a long-running simulator can collect gigabytes) are removed once they are an hour old and nothing holds them open. The simulator keeps running.

### Changed
- DiskPulse no longer asks you to quit apps, shut down simulators or stop Docker when memory or space runs low. If an app is open, you are using it. Under memory pressure it frees disk space for swap instead.
- “Clean” is much faster: confirming a cleanup no longer scans the whole disk a second time, Git checks of work folders run once per pass, in parallel while you wait, and are remembered for half an hour. While space is low and DiskPulse is open, these checks are prepared in the background.

### Safety
- Hidden caches are taken only from closed apps and only the cache folders themselves: sign-ins, offline data (Service Worker, IndexedDB, Local Storage) and cookies stay. Downloads and iPhone backups are read only when you press «Глубже…», never in the background.
- Files of an AI-agent task you can still resume (worked on in the last 7 days) are no longer removed automatically: build caches still go, but screenshots, outputs and scripts are only removed after you confirm. Work folders where an agent session ran recently keep their build caches for a full day even when space is low.
- Hermes Agent data (`~/.hermes`) joins the protected list.
- Inside `.git` DiskPulse removes only temporary pack files (`objects/pack/tmp_*`, `.tmp-*-pack*`), never packs, objects or refs on its own. Codex snapshots go only with your consent; only those you were shown, and only if they still point to the same state. Compaction waits while git is running in that repository and runs `git fsck` afterwards.

### Fixed
- A folder permission prompt during “Clean” no longer closes the panel: it stays open while a plan is prepared or a cleanup runs.
- Source builds are signed with your Apple Development certificate when you have one, so macOS stops asking for folder access after every reinstall. They still update via `./install.sh`, not in place.
- The session index no longer resolves paths inside Desktop, Documents and other protected folders.

## [1.2.0] — first public release

### Added
- Built-in updates: DiskPulse can check GitHub once a day (you decide on first launch), shows what’s new and installs the update with one click.
- Every update is verified twice before installing: an Ed25519 signature on the release notes and download, then Apple’s Developer ID signature of the app itself.
- Update history in Settings, “Check for Updates…” in the app menu, “Skip this version” and “Later”.
- Interface in 8 languages: English, Russian, Spanish, French, German, Chinese, Hindi, Arabic.
- Memory and swap advice that never closes anything on its own.

### Changed
- The app now runs as `com.sverkaus.diskpulse`; language and Dock settings move over automatically.

### Safety
- Automatic cleanup stays off until you turn it on, and only removes caches that rebuild themselves.
