# Contributing

Thanks for helping! DiskPulse deletes files on people's Macs, so the bar for engine changes is high and the bar for visual changes is low.

## Setup

```bash
git clone https://github.com/Gleb4442/diskpulse.git && cd diskpulse
git config core.hooksPath .githooks     # privacy check before every commit and push
swift build && swift test
python3 Engine/tests/test_safety.py && python3 Engine/tests/test_watch.py && python3 Engine/tests/test_regressions.py && python3 Engine/tests/test_discovery.py
```

Run the app from your checkout without installing:

```bash
swift build -c release
DISKPULSE_ENGINE=$PWD/Engine .build/release/DiskPulse
```

## What goes where

Read [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). In short:

- **Visual changes** (theme, layout, wording, translations) — frontend files only. Welcome anytime.
- **Engine changes** (anything that decides what to delete) — come with a test in `Engine/tests/` that proves the new thing is deleted *and* that the nearest thing that must survive is refused. Explain in the PR why the target always rebuilds itself.
- **Updater** (`Sources/DiskPulse/Updates/`) — core code; changes come with tests in `Tests/DiskPulseTests/UpdateTests.swift`. Read [docs/UPDATES.md](docs/UPDATES.md).
- **Never**: new network calls (the updater's `UpdateTransport.swift` is the only one), telemetry, deleting outside `remove()`, weakening a protection or a signature check to make something work.

## Privacy

Don't commit screenshots of your own Mac, real paths, names or tokens. The pre-commit hook (`scripts/privacy_check.py`) blocks most of it. Put words that must never appear (your name, private project names) into `.privacy-denylist` in the repo root; that file is git-ignored.

## Translations

Strings live in `Sources/DiskPulse/PulseCatalog.swift`: the Russian text is the key, every key has all seven other languages (a test enforces it). Better wording is a great first contribution.

## Releases

Maintainers only: `VERSION` + `CHANGELOG.md`, then `python3 scripts/release.py build` and `publish`. See [docs/UPDATES.md](docs/UPDATES.md#releasing-maintainer).
