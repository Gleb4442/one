# DiskPulse

**A tiny menu-bar app for macOS that shows what is eating your disk and memory, and keeps your disk from filling up — safely, and entirely on your Mac.**

[Русская версия →](README.ru.md)

DiskPulse is built for developer Macs where Xcode, simulators, npm and AI coding agents (like Claude Code) quietly fill the disk until builds start failing. It watches free space, explains where it went, and cleans only what is provably safe to rebuild.

- 🔒 **100 % local.** No network, no accounts, no analytics. Read [PRIVACY.md](docs/PRIVACY.md).
- 🧹 **Safe automatic cleanup** every 5 minutes (off until you turn it on). Only an allow-list of caches; never your files. Read [SAFETY.md](docs/SAFETY.md).
- 🧠 **Swap and memory:** app memory and swap usage, plus real browser tab titles. Per-tab RAM is shown as unknown until it can be measured reliably.
- ⌨️ Open with **Control + Option + D**, the menu-bar item, or Spotlight.

> The interface is currently in Russian. English localization is very welcome — see [CONTRIBUTING.md](CONTRIBUTING.md).

## Install (3 minutes)

You need **macOS 15 or newer** and Apple's free **Command Line Tools** (they bring Swift and Python).

```bash
xcode-select --install          # skip if you already have Xcode or the tools
git clone https://github.com/Gleb4442/diskpulse.git
cd diskpulse
./install.sh
```

`install.sh` builds the app from source on your Mac and puts it into `/Applications`. Building it yourself means there is no unsigned download to trust and no Gatekeeper warning.

**Turn on automatic cleanup:** open the panel → the «Автоуборка» card → switch it on. It runs in the background every 5 minutes, even when the panel is closed, and cleans only when space is running low (plus a light routine pass every 6 hours).

**Start at login (optional):** System Settings → General → Login Items → `+` → DiskPulse.

**Update:** `git pull && ./install.sh`
**Uninstall:** `./uninstall.sh` (asks before deleting settings and logs).

## What gets cleaned

Only things that rebuild themselves, and only when nobody is using them:

| Always ("safe") | With deep opt-in, «Глубже…» or in an emergency below 3 GB ("deep") |
|---|---|
| Xcode build data of deleted projects/worktrees, old `ModuleCache`, `PIFCache` | Xcode build data of projects not opened for 7 days, or of agent worktrees idle for a day |
| `tmp` of finished Claude Code background jobs (2 h after the session ends) | Simulators created for finished agent jobs |
| npm / npx / VS Code / headless-Chrome caches, `brew cleanup`, `pnpm store prune`, `uv cache prune` | `.build` / `node_modules` in agent worktrees idle for a day |
| Leftover Docker Desktop updates, iPhone install deltas, empty temp folders | |

**Never touched:** your documents, desktop, photos, mail, keychains, git repositories and anything with uncommitted or unpushed work, open AI-agent sessions and their memory/history, other agents' folders (`~/.codex`, `~/.gemini`, `~/.cursor`), SwiftPM stores, and anything a running process has open.

## Memory (RAM)

Swap lives on the disk, so a full disk makes macOS run out of memory sooner ("Your system has run out of application memory") and start quitting apps. DiskPulse watches both: system memory-pressure events plus a light `sysctl` check every 15 s while the app runs, and the 5-minute background tick when it does not (`diskcare.py memory --json` shows the same report, `--act` acts).

- **By itself, only under pressure** (or when the forecast says under 15 minutes): it ends strict orphans — MCP and language servers whose parent process is gone and that have no client left, and build tools of finished agent jobs. Polite `SIGTERM` after re-checking the process identity; never `SIGKILL`, `purge` or `sudo`.
- **Only with your consent**, in the decision panel: quit a heavy app the way ⌘Q does (it still asks about unsaved documents), shut down an idle simulator (data stays), stop Docker Desktop when no containers run.
- **Never:** system processes, other users' processes, running AI-agent sessions and their children, apps with windows, terminals.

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

## Stop builds before the disk hits zero (Claude Code)

Cleaning cannot outrun three parallel Xcode builds. `guard` is a `PreToolUse` hook that costs one `statfs`: below `guard_gb` it refuses `xcodebuild`, `swift build/test`, `npm/pnpm/yarn install`, `docker build`, simulator boots and similar, and tells the agent why. Everything else still runs. In `~/.claude/settings.json`:

```json
"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command",
  "command": "python3 /Applications/DiskPulse.app/Contents/Resources/engine/diskcare.py guard"}]}]
```

## For the curious

- The app (Swift/SwiftUI) shows things and asks; the engine (`Engine/diskcare.py`, Python standard library only) decides and deletes. See [ARCHITECTURE.md](docs/ARCHITECTURE.md).
- The engine also works from the terminal: `python3 Engine/diskcare.py audit` (what takes space), `plan` (what would be cleaned — dry run), `clean`, `status`.
- Tests: `swift test` and `python3 Engine/tests/test_safety.py && python3 Engine/tests/test_watch.py && python3 Engine/tests/test_regressions.py`.

## License

MIT — see [LICENSE](LICENSE).
