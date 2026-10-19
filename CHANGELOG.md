# Changelog

All notable changes to DiskPulse. The newest version is at the top.

Each `## [x.y.z]` section is shipped inside the signed update manifest and shown in the app's
“What’s new” window, so write it for users: short lines, what changed for them, no internal jargon.
`scripts/release.py` refuses to build a version that has no section here. Russian notes live in
[CHANGELOG.ru.md](CHANGELOG.ru.md) (optional; English is the fallback).

Sections: **Added**, **Changed**, **Fixed**, **Safety** (anything about what can or cannot be deleted).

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
