# DiskPulse

**A tiny menu-bar app for macOS that shows what is eating your disk and memory, and keeps your disk from filling up — safely, and entirely on your Mac.**

[Русская версия →](README.ru.md)

DiskPulse is built for developer Macs where Xcode, simulators, npm and AI coding agents (like Claude Code) quietly fill the disk until builds start failing. It watches free space, explains where it went, and cleans only what is provably safe to rebuild.

- 🔒 **Local.** No accounts, no analytics; your data never leaves the Mac. The only network request is an opt-in daily update check against GitHub. Read [PRIVACY.md](docs/PRIVACY.md).
- ⬆️ **Signed updates.** «Update and relaunch» in one click, with release notes; every update is verified by signature before it is installed. Read [UPDATES.md](docs/UPDATES.md).
- 🧹 **Safe automatic cleanup** every 5 minutes (off until you turn it on). Only an allow-list of caches; never your files. Read [SAFETY.md](docs/SAFETY.md).
- 🧠 **Swap and memory:** app memory and swap usage, plus real browser tab titles. Per-tab RAM is shown as unknown until it can be measured reliably.
- ⌨️ Open with **Control + Option + D**, the menu-bar item, or Spotlight.

> Interface languages: English, Russian, Spanish, French, German, Chinese, Hindi, Arabic. Fixes to translations are welcome — see [CONTRIBUTING.md](CONTRIBUTING.md).

## Install (2 minutes)

You need **macOS 15 or newer**. Every way installs the same app, signed with a Developer ID and notarized by Apple.

| | |
|---|---|
| **Download** | [DiskPulse.dmg](https://github.com/Gleb4442/diskpulse/releases/latest/download/DiskPulse.dmg) → open it → drag DiskPulse onto Applications. Product page: [sverkaus.com/diskpulse](https://sverkaus.com/diskpulse/) |
| **Homebrew** | `brew install --cask gleb4442/tap/diskpulse` |
| **Terminal** | `curl -fsSL https://github.com/Gleb4442/diskpulse/releases/latest/download/get.sh \| bash` (checks checksum, signature and notarization; no sudo) |
| **From source** | `xcode-select --install`, then `git clone https://github.com/Gleb4442/diskpulse.git && cd diskpulse && ./install.sh` |

On first launch DiskPulse offers to move itself into Applications if you opened it from the disk image or Downloads, then a short welcome sets up automatic cleanup, notifications, update checks and «Open at login». Cleanup uses Apple's free **Command Line Tools** (Python); if they are missing, the welcome installs them with one click. Step by step: [docs/DISTRIBUTION.md](docs/DISTRIBUTION.md).

**Automatic cleanup** runs in the background every 5 minutes, even when the panel is closed, and cleans only when space is running low (plus a light routine pass every 6 hours).

**Update:** release builds update themselves (Settings → Updates, or the app menu → «Check for Updates…»). A copy built with `install.sh` shows new versions too; update it with `git pull && ./install.sh`. What changed: [CHANGELOG.md](CHANGELOG.md).
**Uninstall:** `./uninstall.sh` (asks before deleting settings and logs).

## What gets cleaned

Only things that rebuild themselves, and only when nobody is using them:

| Always ("safe") | With deep opt-in, «Глубже…» or in an emergency below 3 GB ("deep") |
|---|---|
| Xcode build data of deleted projects/worktrees, old `ModuleCache`, `PIFCache` | Xcode build data of projects not opened for 7 days, or of agent worktrees idle for a day |
| `tmp` of finished Claude Code background jobs (2 h after the session ends) | Simulators created for finished agent jobs |
| npm / npx / VS Code / headless-Chrome / pip / uv caches while the tool is not running, `brew cleanup`, `pnpm store prune`, `uv cache prune` | `node_modules` in agent worktrees idle for a day; rebuildable parts of SwiftPM `.build` in any checkout or worktree whose build has been quiet for a day (6 h below 20 GB, 2 h below 8 GB), part by part — a part an editor holds open stays |
| Leftover Docker Desktop updates, iPhone install deltas, empty temp folders | |
| Hidden caches of **closed** apps in `~/Library/Application Support` (Electron/Chromium: Claude, Notion, Figma, VS Code, Slack, browsers — `Cache`, `Code Cache`, `GPUCache`, shader caches; never Local Storage, IndexedDB, Service Worker or cookies) | |
| Auto-update leftovers (`*.ShipIt`, `*-updater`), logs and crash reports older than 30 days, iPhone/iPad firmware (`.ipsw`), old device symbols, old prisma engines | |

**Only with your consent** (listed first in «Глубже…», never from the background): installers and archives in Downloads older than 30 days, iPhone backups older than six months, Hugging Face / LM Studio models not downloaded for a month — plus large unknown temp folders and app caches.

**Open apps are left alone.** If an app is open, you are using it: DiskPulse never asks you to quit it. Its caches simply wait until it is closed.

**Never touched:** your documents, desktop, photos, mail, keychains, git repositories and anything with uncommitted or unpushed work, open AI-agent sessions and their memory/history, other agents' folders (`~/.codex`, `~/.gemini`, `~/.cursor`), SwiftPM stores, and anything a running process has open.

## Memory (RAM)

Swap lives on the disk, so a full disk makes macOS run out of memory sooner ("Your system has run out of application memory") and start quitting apps. DiskPulse watches both: system memory-pressure events plus a light `sysctl` check every 15 s while the app runs, and the 5-minute background tick when it does not (`diskcare.py memory --json` shows the same report, `--act` acts).

- **By itself, only under pressure** (or when the forecast says under 15 minutes): it ends strict orphans — MCP and language servers whose parent process is gone and that have no client left, and build tools of finished agent jobs. Polite `SIGTERM` after re-checking the process identity; never `SIGKILL`, `purge` or `sudo`.
- **Instead of quitting apps:** swap needs disk space, so under memory pressure DiskPulse frees disk space (an earlier ordinary cleanup) rather than asking you to close anything.
- **Never:** open apps, running simulators and Docker, system processes, other users' processes, running AI-agent sessions and their children, terminals.

## Your own rules (optional)

Create `~/Library/Application Support/diskcare/config.json` to add personal rules. Nothing in it ever leaves your Mac. Example: [docs/config.example.json](docs/config.example.json).

| Key | What it does |
|---|---|
| `protect` | Extra folders DiskPulse must never touch |
| `spm_store` | A shared SwiftPM checkout folder; duplicate copies in Xcode build data become links to it |
| `agent_sim_prefix` | Name prefix of simulators your agents create (e.g. `myapp-`) |
| `erase_idle_simulators` | Offer to erase large idle shared simulators — only with your consent, in the decision panel (default `false`) |
| `notify` | macOS notifications when space runs low (default `true`) |
| `auto_deep` | Also run "deep" automatically below 20 GB (default `false`) |
| `emergency_deep` | Run "deep" in an emergency — below 3 GB or minutes before it (default `true`) |
| `guard_gb` | Below this many GB the `guard` hook refuses builds and installs (default `5`, `0` turns it off) |
| `pin` | Paths (absolute or `~/…`) protected like `protect`, or Claude job ids that always count as alive. Also `diskcare.py configure --pin … / --unpin …` |
| `heuristics` | `{"memory_link": "on"\|"shadow"\|"off"}` — `shadow` only logs to `~/Library/Logs/diskcare-shadow.jsonl` what it would do |

## Stop builds before the disk hits zero (Claude Code)

Cleaning cannot outrun three parallel Xcode builds. `guard` is a `PreToolUse` hook (about 0.1 s per Bash call): below `guard_gb` it refuses `xcodebuild`, `swift build/test`, `npm/pnpm/yarn install`, `docker build`, simulator boots and similar, and tells the agent why. Everything else still runs. In `~/.claude/settings.json`:

```json
"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command",
  "command": "python3 /Applications/DiskPulse.app/Contents/Resources/engine/diskcare.py guard"}]}]
```

## Run more agents without overloading the Mac (ARM)

Full guide (in Russian): [docs/ARM.ru.md](docs/ARM.ru.md) — how it decides, queues, adapts, integrates with Claude Code and Codex, and how to configure, check and turn it off.

The Agent Resource Manager (`Engine/arm.py`) decides when heavy work may start, so that parallel agents finish more tasks instead of fighting over CPU, memory, swap and disk. There is no daemon: it costs nothing while idle.

- `arm.py run -- xcodebuild …`: waits for a free slot (builds and tests share one pool sized to your Mac), then runs the command with its own output and exit code.
- Hook mode for Claude Code and Codex: heavy Bash commands wait in the queue instead of being refused; light commands pass in about 30 ms. It keeps the guard's refusal below `guard_gb` and never rewrites a command or touches permissions. `arm.py integrate claude --print` shows the exact settings change.
- `arm.py status`, `arm.py metrics` and an optional MCP server (`arm.py mcp`) show resources, queue and completed tasks per hour.
- Cleanup never touches the folders of running ARM tasks or of registered agent sessions (`arm.py session register`).
- `arm.py bypass on` turns all waiting off at once.

Details: [IMPLEMENTATION_REPORT.md](docs/IMPLEMENTATION_REPORT.md).

## For the curious

- The app (Swift/SwiftUI) shows things and asks; the engine (`Engine/diskcare.py`, Python standard library only) decides and deletes. See [ARCHITECTURE.md](docs/ARCHITECTURE.md).
- The engine also works from the terminal: `python3 Engine/diskcare.py audit` (what takes space), `plan` (what would be cleaned — dry run), `clean`, `status`.
- Tests: `swift test` and `for t in safety watch regressions audit_fixes discovery memory smart resume hidden git_garbage speed arm throttle; do python3 Engine/tests/test_$t.py; done`.

## License

MIT — see [LICENSE](LICENSE).
