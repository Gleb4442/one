# Changelog

All notable changes to DiskPulse. The newest version is at the top.

Each `## [x.y.z]` section is shipped inside the signed update manifest and shown in the app's
“What’s new” window, so write it for users: short lines, what changed for them, no internal jargon.
`scripts/release.py` refuses to build a version that has no section here. Russian notes live in
[CHANGELOG.ru.md](CHANGELOG.ru.md) (optional; English is the fallback).

Sections: **Added**, **Changed**, **Fixed**, **Safety** (anything about what can or cannot be deleted).

## [Unreleased]

### Added
- Hidden caches: DiskPulse now clears the caches of closed apps inside Application Support (Claude, Notion, Figma, VS Code, Slack, browsers and other Electron apps), leftovers of app auto-updates, logs and crash reports older than 30 days, downloaded iPhone firmware, old device symbols and old prisma engines.
- «Глубже…» also offers, only with your consent: old installers in Downloads, iPhone backups older than six months, and AI models (Hugging Face, LM Studio) you have not downloaded for a month.

### Changed
- DiskPulse no longer asks you to quit apps, shut down simulators or stop Docker when memory or space runs low. If an app is open, you are using it. Under memory pressure it frees disk space for swap instead.
- “Clean” is much faster: confirming a cleanup no longer scans the whole disk a second time, Git checks of work folders run once per pass, in parallel while you wait, and are remembered for half an hour. While space is low and DiskPulse is open, these checks are prepared in the background.

### Safety
- Hidden caches are taken only from closed apps and only the cache folders themselves: sign-ins, offline data (Service Worker, IndexedDB, Local Storage) and cookies stay. Downloads and iPhone backups are read only when you press «Глубже…», never in the background.
- Files of an AI-agent task you can still resume (worked on in the last 7 days) are no longer removed automatically: build caches still go, but screenshots, outputs and scripts are only removed after you confirm. Work folders where an agent session ran recently keep their build caches for a full day even when space is low.
- Hermes Agent data (`~/.hermes`) joins the protected list.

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
