# How DiskPulse decides what is safe to delete

A cleanup tool is only useful if you never have to wonder what it took. DiskPulse is built around one rule: **when in doubt, keep it.** Every check below fails *closed*: if a check cannot get an answer, the file stays.

## Who deletes

Only the engine (`Engine/diskcare.py`) deletes, and only through one function, `remove()`. The app itself can only empty real cache folders (`~/Library/Caches/<app>`, an app's sandbox cache, `~/.npm`); everything else goes through the engine.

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
- **deep** — caches that cost time to rebuild (a full Xcode build, a simulator). Only when free space drops below 20 GB, or when you press «Глубже…».
- Your data and other programs' data is never deleted. `diskcare.py audit` only *shows* it so you can decide.

## Check it yourself

```bash
python3 Engine/diskcare.py plan --deep    # what would be removed, nothing is deleted
python3 Engine/tests/test_safety.py       # the safety rules, in a sandbox
```
