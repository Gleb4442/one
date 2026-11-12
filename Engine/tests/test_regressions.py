"""Regression tests: only disposable fixtures; never run real sweeps or cleanup."""
import os
import sys
import tempfile
import time
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _engine import load, Checks

dc = load()
check = Checks()
old = time.time() - 3600

def raises(kind, action):
    try:
        action()
    except kind:
        return True
    return False

with tempfile.TemporaryDirectory(dir=dc.TMPDIR, prefix="diskpulse-regression-") as root:
    sub = os.path.join(root, "sub")
    os.mkdir(sub)
    fresh = os.path.join(sub, "fresh")
    with open(fresh, "w") as f: f.write("keep")
    os.utime(sub, (old, old)); os.utime(root, (old, old))
    check("full traversal detects fresh descendants", dc.recently_written(root) is True)
    check("limited traversal is unknown, never safe", dc.recently_written(root, limit=1) is None)
    with patch.object(dc.os, "scandir", side_effect=PermissionError("denied")):
        check("permission error is unknown", dc.recently_written(root) is None)
    with patch.object(dc, "recently_written", return_value=None), patch.object(dc, "guard_live") as live:
        live.return_value.busy.return_value = False
        live.return_value.cmd_mentions.return_value = False
        check("unknown last look refuses deletion", raises(dc.Skipped, lambda: dc.last_look(root)))

    target = os.path.join(root, "target")
    os.mkdir(target)
    with open(os.path.join(target, "old"), "w") as f: f.write("cache")
    for path in (target, os.path.join(target, "old")): os.utime(path, (old, old))
    dc.ALLOWED += [dc._glob_re(target), dc._glob_re(target + "/**")]
    dc.DRY_RUN = False
    original = dc.identity(os.lstat(target))
    dc.MEASURED_IDENTITIES[target] = original
    moved = target + "-previous"
    os.rename(target, moved); os.mkdir(target); os.utime(target, (old, old))
    with patch.object(dc, "last_look"):
        check("replaced planned inode is retained", raises(dc.Skipped, lambda: dc.remove(target)))
    os.rmdir(target); os.rename(moved, target)
    outsider = os.path.join(root, "outside")
    os.mkdir(outsider)
    sentinel = os.path.join(outsider, "sentinel")
    with open(sentinel, "w") as f: f.write("human data")
    def substitute(_):
        os.rename(target, moved)
        os.symlink(outsider, target)
    with patch.object(dc, "last_look", side_effect=substitute):
        check("symlink substitution is refused", raises(dc.Skipped, lambda: dc.remove(target)))
    check("external sentinel survives", os.path.exists(sentinel))
    os.unlink(target); os.rename(moved, target)
    with patch.object(dc, "last_look"):
        dc.remove(target)
    check("verified disposable directory is removed", not os.path.lexists(target))

    parent = os.path.join(root, "parent")
    os.mkdir(parent)
    victim = os.path.join(parent, "victim")
    os.mkdir(victim); os.utime(victim, (old, old))
    dc.ALLOWED.append(dc._glob_re(victim))
    def substitute_parent(_):
        os.rename(parent, parent + "-old")
        os.symlink(outsider, parent)
    with patch.object(dc, "last_look", side_effect=substitute_parent):
        check("parent symlink substitution is refused", raises((OSError, dc.Refused), lambda: dc.remove(victim)))
    check("parent substitution preserves external data", os.path.exists(sentinel))

with patch("builtins.open", side_effect=OSError("disk full")):
    lock = dc.Lock()
    check("lock open error fails closed", not lock.acquire() and bool(lock.error))
lock = dc.Lock(); other = dc.Lock()
check("first cleaner gets lock", lock.acquire())
check("second cleaner cannot get lock", not other.acquire())
if lock.fh: lock.fh.close()

with patch("fcntl.flock", side_effect=OSError(5, "I/O error")):
    lock = dc.Lock()
    check("unexpected lock error fails closed", not lock.acquire() and bool(lock.error))

with patch.object(dc, "free_bytes", return_value=dc.GB), patch.object(dc, "Live"), patch.object(dc, "load_jobs", return_value={}):
    check("low disk does not enable deep", not dc.Ctx("app").deep)
    # Emergency enables deep (rebuildable caches only) unless emergency_deep is off.
    check("emergency enables deep by default", dc.Ctx("watch", emergency=True).deep)
    with patch.dict(dc.CFG, {"emergency_deep": False}):
        check("emergency_deep=false keeps emergency safe-only", not dc.Ctx("watch", emergency=True).deep)
    check("explicit deep works", dc.Ctx("app", deep=True).deep)
    with patch.dict(dc.CFG, {"auto_deep": True}):
        check("opted-in auto deep works below threshold", dc.Ctx("watch").deep)

check("unknown app cache refused", dc.cache_rule(dc.H("Library/Caches/com.example.unknown")) is None)
check("whole Google directory refused", dc.cache_rule(dc.H("Library/Caches/Google")) is None)
check("Chrome disposable subdirectory supported", dc.cache_rule(dc.H("Library/Caches/Google/Chrome/Default/Cache")) is not None)
check("Playwright installations excluded", dc.cache_rule(dc.H("Library/Caches/ms-playwright")) is None)

class Context:
    skipped = []
    failed = []
    def out_of_time(self): return False
ctx = Context()
with patch.object(dc, "safety_selftest", return_value=[]), patch.object(dc, "background_priority"), patch.object(dc, "guard_live"):
    result = dc.apply_items(ctx, [dc.Item("test", "safe", "denied", 1024,
                                         lambda: (_ for _ in ()).throw(PermissionError("denied")))], quiet=True)
check("deletion error never counts as freed", result == {} and ctx.completed_items == 0 and len(ctx.failed) == 1)
with patch.object(dc, "run", return_value=None):
    check("native command failures surface", raises(RuntimeError, lambda: dc.checked_run(["false"])))
with patch.object(dc, "process_token", return_value="replacement"), patch.object(dc.os, "kill") as kill:
    check("recycled PID refuses signal", raises(dc.Refused, lambda: dc.terminate_orphan(555, "original")))
    check("no signal sent to replacement", not kill.called)
with patch.object(dc, "process_token", return_value="original"), patch.object(dc.os, "kill") as kill:
    dc.terminate_orphan(555, "original")
    check("matching identity gets SIGTERM", kill.call_args.args == (555, 15))

broken = load({"protect": "not-a-list"})
check("malformed protection blocks cleanup", raises(broken.Refused, broken.assert_config))
with tempfile.TemporaryDirectory(dir=dc.TMPDIR) as root:
    cache = os.path.join(root, "cache")
    os.mkdir(cache)
    owned = os.path.join(cache, "old")
    with open(owned, "w") as f: f.write("keep")
    os.utime(owned, (old, old)); os.utime(cache, (old, old))
    dc.ALLOWED.append(dc._glob_re(cache))
    dc.APPROVED_IDENTITIES = {}
    with patch.object(dc, "last_look"):
        check("unapproved object retained", raises(dc.Skipped, lambda: dc.remove(cache)))
    dc.APPROVED_IDENTITIES = None
    dc.NSIRD_DIR = root
    empty = os.path.join(root, "NSIRD_old")
    os.mkdir(empty); os.utime(empty, (old, old))
    nonempty = os.path.join(root, "NSIRD_nonempty")
    os.mkdir(nonempty)
    with open(os.path.join(nonempty, "human-file"), "w") as f: f.write("keep")
    os.utime(nonempty, (old, old))
    check("NSIRD plan counts only empty directories", dc._nsird_scan(time.time()-900)[0] == 1)
    with patch.object(dc, "remove") as remover:
        dc._nsird_scan(time.time()-900, delete=True)
        check("NSIRD uses shared remover", remover.call_args.args == (empty,) and remover.call_args.kwargs == {"empty_only": True})
    check("NSIRD preserves nonempty data", os.path.isfile(os.path.join(nonempty, "human-file")))
check("missing file is unknown", dc.recently_written("/no-such-diskpulse-regression-path") is None)

request = {"deep": False, "only": [], "skip": [], "cache_paths": None}
plan_file = os.path.join(dc.STATE_DIR, "pending-plan.json")
import json
plan = {"id": "approved", "updated_epoch": time.time(), "config": dc.CFG, "request": request, "items": []}
def write_plan(value):
    check("preview stored atomically", dc._write_atomic(plan_file, json.dumps(value)))
write_plan(plan)
check("changed request refuses preview", raises(dc.Refused, lambda: dc.consume_plan("approved", dict(request, deep=True))))
check("wrong token refuses preview", raises(dc.Refused, lambda: dc.consume_plan("wrong", request)))
write_plan(dict(plan, updated_epoch=time.time() - 121))
check("expired preview refuses cleanup", raises(dc.Refused, lambda: dc.consume_plan("approved", request)))
write_plan(dict(plan, config={"protect": ["~/Documents"]}))
check("changed config refuses preview", raises(dc.Refused, lambda: dc.consume_plan("approved", request)))
write_plan(plan)
check("valid preview consumed", dc.consume_plan("approved", request)["id"] == "approved")
check("preview cannot be reused", raises(dc.Refused, lambda: dc.consume_plan("approved", request)))
entries = [
    {"sweep": "caches_ask", "key": "/one", "description": "one", "tier": "ask"},
    {"sweep": "caches_ask", "key": "/two", "description": "two", "tier": "ask"},
    {"sweep": "derived_orphans", "key": "/three", "description": "three", "tier": "safe"},
]
write_plan(dict(plan, items=entries))
for invalid in ("", "-1", "3", "0,missing", "0,"):
    check("invalid selection refuses cleanup: " + repr(invalid),
          raises(dc.Refused, lambda: dc.consume_plan("approved", request, invalid)))
approved = dc.consume_plan("approved", request, "1")
check("selection keeps only the explicitly selected entry", approved["items"] == [entries[1]])
ctx = dc.Ctx("app")
candidates = [dc.Item(e["sweep"], e["tier"], e["description"], 1, lambda: None, key=e["key"])
              for e in entries]
check("unselected siblings and sweeps are excluded before deletion",
      dc.filter_approved(ctx, candidates, approved) == [candidates[1]])
with patch.object(dc, "Live") as live, patch.object(dc, "load_jobs", return_value={}):
    live.return_value.ps_ok = True
    live.return_value.lsof_ok = False
    ctx = dc.Ctx("app")
    check("partial open-file snapshot produces no recommendations", dc.collect(ctx) == [] and len(ctx.failed) == 1)
# Native process identity must be obtainable for a harmless child orphan.
import subprocess
launcher = subprocess.run([sys.executable, "-c", "import subprocess; print(subprocess.Popen(['sleep','20'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).pid)"], capture_output=True, text=True, check=True)
pid = int(launcher.stdout.strip())
try:
    token = dc.process_token(pid)
    check("kernel process identity includes owned orphan", isinstance(token, str) and len(token) == 64)
finally:
    os.kill(pid, 15)  # only the disposable child created by this test


# --- 2026-10-17: freshness of large rebuildable caches -----------------------
# .build with SwiftPM git checkouts, 40k+ entries and a slow scan made every
# check "unknown", so deep removed nothing while 24.6 GB were planned.

def age_tree(top, when):
    for cur, dirs, files in os.walk(top, topdown=False):
        for n in files + dirs:
            os.utime(os.path.join(cur, n), (when, when), follow_symlinks=False)
    os.utime(top, (when, when))


def touch(path, data="x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(data)


class QuietLive:
    lsof_ok = ps_ok = True
    def busy(self, _): return False
    def cmd_mentions(self, _): return False
    def cmd_matches(self, _): return False


day_ago = time.time() - 86400
with tempfile.TemporaryDirectory(dir=dc.TMPDIR, prefix="diskpulse-fresh-") as root:
    wt = os.path.join(root, "repo", ".claude", "worktrees", "landed")
    build = os.path.join(wt, ".build")
    for rel in ("checkouts/swift-x/.git/HEAD", "checkouts/swift-x/.git/objects/ab/cdef",
                "checkouts/swift-x/Sources/X.swift", "repositories/swift-x-1234/HEAD",
                "arm64-apple-macosx/debug/build.db", "arm64-apple-macosx/debug/description.json",
                "workspace-state.json"):
        touch(os.path.join(build, rel))
    age_tree(os.path.join(root, "repo"), day_ago)
    check("worktree .build is a disposable cache", dc.disposable_cache(build))
    check("worktree root is never a disposable cache", not dc.disposable_cache(wt))
    check(".build with SwiftPM checkouts/.git, all old → False", dc.recently_written(build) is False)
    deep_obj = os.path.join(build, "checkouts/swift-x/.git/objects/ab/cdef")
    os.utime(deep_obj, None)
    check("one fresh object deep inside .git → True", dc.recently_written(build) is True)
    os.utime(deep_obj, (day_ago, day_ago))

    plain = os.path.join(root, "notcache")
    touch(os.path.join(plain, "repo/.git/HEAD"))
    age_tree(plain, day_ago)
    check("git inside an ordinary folder stays unknown", dc.recently_written(plain) is None)

    # 60k old entries: more than the old 20k limit.
    big = os.path.join(build, "arm64-apple-macosx/debug/X.build")
    os.makedirs(big)
    for i in range(300):
        d = os.path.join(big, f"m{i}")
        os.mkdir(d)
        for j in range(200):
            open(os.path.join(d, f"o{j}.o"), "w").close()
    age_tree(os.path.join(root, "repo"), day_ago)
    t0 = time.monotonic()
    check(".build with 60k old entries → False", dc.recently_written(build) is False)
    print(f"     (scan of 60k entries took {time.monotonic() - t0:.1f} s)")
    fresh_deep = os.path.join(big, "m299", "o199.o")
    os.utime(fresh_deep, None)
    check("one fresh file at the end of 60k entries → True", dc.recently_written(build) is True)
    os.utime(fresh_deep, (day_ago, day_ago))
    check("budget exhausted, markers old → False (cache)", dc.recently_written(build, limit=500) is False)
    touch(os.path.join(build, "arm64-apple-macosx/debug/build.db"))
    check("budget exhausted, fresh build.db marker → True", dc.recently_written(build, limit=500) is True)
    age_tree(os.path.join(root, "repo"), day_ago)

    # Race: an entry vanishes between readdir and stat — not "unknown".
    real_scandir = os.scandir
    class Ghost:
        name, path = "ghost", "/nonexistent/ghost"
        def stat(self, follow_symlinks=False): raise FileNotFoundError("gone")
        def is_dir(self, follow_symlinks=False): return False
    class Wrapped:
        def __init__(self, p): self.it = real_scandir(p)
        def __enter__(self): return self
        def __exit__(self, *a): self.it.close()
        def __iter__(self):
            yield Ghost()
            yield from self.it
    with patch.object(dc.os, "scandir", side_effect=lambda p: Wrapped(p)):
        check("entry removed during scan is skipped, not unknown", dc.recently_written(build) is False)

    # Simulator device: big data/ tree, all old → False; without markers and
    # with an exhausted budget → unknown.
    devices = os.path.join(root, "Devices")
    dev = os.path.join(devices, "0000-AAAA")
    touch(os.path.join(dev, "device.plist"))
    for i in range(50):
        touch(os.path.join(dev, "data", "Containers", f"c{i}", "Library", "x.db"))
    nomark = os.path.join(devices, "0000-BBBB")
    for i in range(50):
        touch(os.path.join(nomark, "other", f"d{i}", "f"))
    age_tree(devices, day_ago)
    with patch.object(dc, "SIM_DEVICES", devices), patch.object(dc, "_CACHE_RX", None):
        check("simulator device is a disposable cache", dc.disposable_cache(dev))
        check("old simulator device → False", dc.recently_written(dev) is False)
        check("partial scan without markers stays unknown", dc.recently_written(nomark, limit=5) is None)
        touch(os.path.join(dev, "data", "Containers", "c49", "Library", "x.db"))
        check("fresh file deep in simulator data → True", dc.recently_written(dev) is True)
    dc._CACHE_RX = None

    # Removal: nested SwiftPM .git goes with the cache; an ordinary folder with
    # a nested repository is still retained.
    age_tree(os.path.join(root, "repo"), day_ago)
    dc.DRY_RUN = False
    dc.APPROVED_IDENTITIES = None
    dc.MEASURED_IDENTITIES.clear()
    with patch.object(dc, "guard_live", return_value=QuietLive()):
        check("permitted worktree .build", dc.permitted(build) and dc.second_key(build))
        dc.remove(build)
        check(".build with nested checkouts/.git removed by the engine", not os.path.lexists(build))
        other = os.path.join(root, "other-cache")
        touch(os.path.join(other, "pkg/.git/HEAD"))
        age_tree(other, day_ago)
        dc.ALLOWED.append(dc._glob_re(other))
        try:
            with patch.object(dc, "last_look"):   # isolate the removal walk itself
                dc.remove(other)
            kept = False
        except dc.Skipped:
            kept = True
        check("non-cache folder with nested repository retained", kept and os.path.exists(os.path.join(other, "pkg/.git/HEAD")))
    check("worktree itself survives", os.path.isdir(wt))

# --- adaptive idle threshold for worktree caches -------------------------------
import subprocess as sp
with tempfile.TemporaryDirectory(dir=dc.TMPDIR, prefix="diskpulse-idle-") as root:
    wt = os.path.join(root, "repo", ".claude", "worktrees", "w")
    os.makedirs(wt)
    sp.run(["git", "-C", wt, "init", "-q"], check=True)
    touch(os.path.join(wt, "Sources", "a.swift"))
    sp.run(["git", "-C", wt, "add", "-A"], check=True)
    # Keep background Git maintenance from changing the fixture while it ages.
    sp.run(["git", "-C", wt, "-c", "maintenance.auto=false", "-c", "gc.auto=0",
            "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x"], check=True)
    age_tree(wt, time.time() - 8 * 3600)

    class IdleCtx:
        now = time.time()
        cache_idle = 6 * 3600
        live = QuietLive()
    c = IdleCtx()
    check("clean worktree idle 8 h passes the 6 h threshold", (dc.worktree_idle_for(c, wt) or 0) >= 6 * 3600)
    c.cache_idle = dc.DAY
    check("same worktree does not pass the 1-day threshold", dc.worktree_idle_for(c, wt) is None)
    c.cache_idle = 6 * 3600
    with open(os.path.join(wt, "Sources", "a.swift"), "a") as f: f.write("edit")
    os.utime(os.path.join(wt, "Sources"), (time.time() - 8 * 3600,) * 2)
    os.utime(wt, (time.time() - 8 * 3600,) * 2)
    dc.reset_probes()   # each check is a new run: git answers are memoised per run
    check("fresh uncommitted edit keeps the worktree active", dc.worktree_idle_for(c, wt) is None)
    old_t = time.time() - 8 * 3600
    os.utime(os.path.join(wt, "Sources", "a.swift"), (old_t, old_t))
    dc.reset_probes()
    check("old uncommitted edit allows cache cleanup", dc.worktree_idle_for(c, wt) is not None)
    class Held(QuietLive):
        def busy(self, p): return p == wt
    c.live = Held()
    check("worktree held by a process is never idle", dc.worktree_idle_for(c, wt) is None)


# --- consent-only class: whole worktrees, shared simulators, data offers ------
import json as _json
with tempfile.TemporaryDirectory(dir=dc.TMPDIR, prefix="diskpulse-ask-") as root:
    remote = os.path.join(root, "remote.git")
    repo = os.path.join(root, "repo")
    g = lambda *a: sp.run(["git", "-c", "maintenance.auto=false", "-c", "gc.auto=0",
                             "-c", "user.name=t", "-c", "user.email=t@t", *a],
                          check=True, capture_output=True)
    g("init", "-q", "--bare", remote)
    g("init", "-q", repo)
    touch(os.path.join(repo, "README"))
    g("-C", repo, "add", "-A"); g("-C", repo, "commit", "-qm", "init")
    g("-C", repo, "remote", "add", "origin", remote); g("-C", repo, "push", "-q", "origin", "HEAD:main")
    landed = os.path.join(repo, ".claude", "worktrees", "landed")
    dirty = os.path.join(repo, ".claude", "worktrees", "dirty")
    g("-C", repo, "worktree", "add", "-q", "-b", "landed", landed)
    g("-C", repo, "worktree", "add", "-q", "-b", "dirty", dirty)
    touch(os.path.join(dirty, "new-work.txt"))
    for w in (landed, dirty):
        age_tree(w, day_ago - 3600)
        gd = dc.git_dir(w)
        for f in ("index", "HEAD", "logs/HEAD"):
            if os.path.exists(os.path.join(gd, f)):
                os.utime(os.path.join(gd, f), (day_ago - 3600,) * 2)

    class AskCtx:
        now = time.time()
        live = QuietLive()
        ask = True
    with patch.object(dc, "repo_roots", return_value=[os.path.realpath(repo)]), \
            patch.object(dc, "WORKTREE_ASK_MIN", 1):
        items = list(dc.sweep_worktree_ask(AskCtx()))
        targets = {i.target for i in items}
        check("landed idle worktree is offered (ask tier only)",
              targets == {os.path.realpath(landed)} and all(i.tier == "ask" for i in items))
        check("worktree with new uncommitted file is not offered", os.path.realpath(dirty) not in targets)
        title, explain, safe = dc._decision_text(items[0], 90000)
        check("decision text names the worktree and keeps the branch",
              title == "Удалить воркtree?" and "repo · landed" in explain and "Ветка" in safe)
        dc.DRY_RUN = False
        dc.APPROVED_IDENTITIES = None
        dc.ASK_PATHS = None
        with patch.object(dc, "guard_live", return_value=QuietLive()):
            check("without consent the worktree is never removed",
                  raises(dc.Skipped, items[0].action) and os.path.isdir(landed))
            dc.APPROVED_IDENTITIES = {dc.canonical(landed): (0, 0, 0)}
            check("consent for another inode is refused",
                  raises(dc.Skipped, items[0].action) and os.path.isdir(landed))
            dc.APPROVED_IDENTITIES = {dc.canonical(landed): dc.identity(os.lstat(landed))}
            items[0].action()
            dc.APPROVED_IDENTITIES = None
        check("approved landed worktree removed by git worktree remove", not os.path.exists(landed))
        branches = sp.run(["git", "-C", repo, "branch", "--list", "landed"], capture_output=True, text=True).stdout
        check("its branch stays in the repository", "landed" in branches)
        check("dirty worktree untouched", os.path.isfile(os.path.join(dirty, "new-work.txt")))
        check("main checkout is never removed as a worktree",
              raises((dc.Refused, dc.Skipped), lambda: dc.remove_worktree(repo, repo)))

    devices = os.path.join(root, "Devices")
    sims = {"shared": "AAAA-1111", "agentjob": "BBBB-2222", "booted": "CCCC-3333"}
    for udid in sims.values():
        touch(os.path.join(devices, udid, "device.plist"))
        touch(os.path.join(devices, udid, "data", "x.db"), "y" * 4096)
    age_tree(devices, day_ago)
    listing = _json.dumps({"devices": {"rt": [
        {"name": "Shared Phone", "udid": sims["shared"], "state": "Shutdown"},
        {"name": "x job-0123abcd", "udid": sims["agentjob"], "state": "Shutdown"},
        {"name": "Busy Phone", "udid": sims["booted"], "state": "Booted"}]}})

    class SimCtx:
        now = time.time()
        live = QuietLive()
        jobs = {}
        sim_job_settle = 3600
    with patch.object(dc, "SIM_DEVICES", devices), patch.object(dc, "run", return_value=listing), \
            patch.object(dc, "du", return_value=2 * dc.GB), patch.object(dc, "ERASE_IDLE_SIMS", True):
        asks = list(dc.sweep_sims_ask(SimCtx()))
        deep = list(dc.sweep_sims(SimCtx()))
        check("shared idle simulator is offered for erase, ask tier",
              [(i.sweep, i.tier, os.path.basename(i.target)) for i in asks] == [("sims_ask", "ask", sims["shared"])])
        check("shared simulator is never erased automatically (deep)",
              not any("Shared Phone" in i.desc for i in deep))
        check("decision text for simulator", dc._decision_text(asks[0], 7200)[0] == "Стереть симулятор?")
    with patch.object(dc, "SIM_DEVICES", devices), patch.object(dc, "run", return_value=listing), \
            patch.object(dc, "ERASE_IDLE_SIMS", False):
        check("offer is off without erase_idle_simulators", list(dc.sweep_sims_ask(SimCtx())) == [])

o = dc.offers_from_sizes({dc.ASK[0][0]: 5 * dc.GB, dc.ASK[1][0]: 100 * dc.MB})
check("data offers: only >= 1 GB, with how-to", len(o["items"]) == 1 and o["items"][0]["how"])
act0 = {"builds": 0, "booted_sims": 0, "live_jobs": 0, "claude_sessions": 0, "swap_used_bytes": 0, "orphans": []}
check("advice proposes consent-only data when space is low",
      any(t.startswith("С вашего согласия") for t in dc.advice("low", act0, None, offers=o)))
check("no data offers when space is fine", dc.advice("tight", act0, None, offers=o) == [])

# --- orphan reaper: the working directory check on a real (own) child --------
with tempfile.TemporaryDirectory(dir=dc.TMPDIR, prefix="diskpulse-cwd-") as root:
    work = os.path.join(root, "work")
    os.mkdir(work)
    child = sp.Popen(["sleep", "60"], cwd=work)
    try:
        time.sleep(0.5)
        check("existing working directory is not 'deleted'", dc.cwd_deleted(child.pid) is False)
        os.rmdir(work)
        check("removed working directory is detected", dc.cwd_deleted(child.pid) is True)
        os.mkdir(work)
        check("a new folder at the same path is still 'deleted' (inode differs)", dc.cwd_deleted(child.pid) is True)
    finally:
        child.terminate()
        child.wait()
check("unknown process → not deleted (never kill the unknown)", dc.cwd_deleted(999999) is False)


# --- pip download cache: safe only while pip is idle ---------------------------
with tempfile.TemporaryDirectory(dir=dc.TMPDIR, prefix="diskpulse-pip-") as root:
    pip = os.path.join(root, "pip")
    touch(os.path.join(pip, "http-v2", "a", "b", "body"), "z" * 4096)
    touch(os.path.join(pip, "wheels", "built.whl"))
    age_tree(pip, day_ago)

    class PipCtx:
        now = time.time()
        live = QuietLive()
        deep = False

    class PipRunning(QuietLive):
        def cmd_matches(self, pattern):
            import re
            return bool(re.search(pattern, "/usr/bin/python3 -m pip install x"))

    def pip_items(ctx):
        with patch.object(dc, "PIP_CACHE", pip), patch.object(dc, "run", return_value=""), \
                patch.object(dc, "DEVICE_SUPPORT", os.path.join(root, "none")), \
                patch.object(dc, "du", return_value=200 * dc.MB):
            return [i for i in dc.sweep_tool_caches(ctx) if "pip" in i.desc]
    items = pip_items(PipCtx())
    check("idle pip http cache is a safe item", [(i.tier, i.desc) for i in items] == [("safe", "кэш загрузок pip (http-v2)")])
    check("pip wheels (local builds) are never offered", not any("wheels" in i.desc for i in items))
    check("pip http cache is in ALLOWED, the pip folder itself is not",
          any(r.match(dc.H("Library/Caches/pip/http-v2")) for r in dc.ALLOWED)
          and not any(r.match(dc.H("Library/Caches/pip/wheels/x")) for r in dc.ALLOWED))
    PipCtx.live = PipRunning()
    check("running pip keeps its cache", pip_items(PipCtx()) == [])
    PipCtx.live = QuietLive()
    touch(os.path.join(pip, "http-v2", "fresh"))
    check("cache written within the hour is kept", pip_items(PipCtx()) == [])

# --- SwiftPM module cache (clang/ModuleCache next to $TMPDIR) ------------------
with tempfile.TemporaryDirectory(dir=dc.TMPDIR, prefix="diskpulse-clangmc-") as root:
    mc = os.path.join(root, "ModuleCache")
    touch(os.path.join(mc, "OLDHASH", "SwiftShims-X.pcm"), "p" * 4096)
    touch(os.path.join(mc, "Swift-OLD.swiftmodule"), "m" * 4096)
    touch(os.path.join(mc, "NEWHASH", "Foundation-Y.pcm"), "p" * 4096)
    touch(os.path.join(mc, "HELD", "UIKit-Z.pcm"), "p" * 4096)
    age_tree(mc, time.time() - 3 * 86400)
    touch(os.path.join(mc, "NEWHASH", "fresh.pcm"))
    held = os.path.join(mc, "HELD")

    class HeldLive(QuietLive):
        def busy(self, p): return p == held

    class McCtx:
        now = time.time()
        live = HeldLive()
    with patch.object(dc, "CLANG_MODULE_CACHE", mc), \
            patch.object(dc, "MODULE_CACHE", os.path.join(root, "no-xcode-cache")):
        items = list(dc.sweep_module_cache(McCtx()))
    check("one SwiftPM module-cache item", len(items) == 1 and "SwiftPM" in items[0].desc and items[0].tier == "safe")
    check("old hash dir and old top-level .swiftmodule are planned",
          items and "2 записей" in items[0].desc)
    dc.ALLOWED.append(dc._glob_re(mc + "/*"))
    dc.DRY_RUN = False
    saved_roots = list(dc.DELETE_ROOTS)
    dc.DELETE_ROOTS.append(os.path.realpath(mc)); dc.NEVER_ROOTS = None
    with patch.object(dc, "last_look"):
        items[0].action()
    check("old entries removed", not os.path.exists(os.path.join(mc, "OLDHASH"))
          and not os.path.exists(os.path.join(mc, "Swift-OLD.swiftmodule")))
    check("fresh hash dir kept", os.path.isfile(os.path.join(mc, "NEWHASH", "fresh.pcm")))
    check("entry held open by a process kept", os.path.isdir(held))
    check("cache root itself is never a deletion target",
          not dc.second_key(os.path.realpath(mc)) and os.path.isdir(mc))
    dc.DELETE_ROOTS[:] = saved_roots; dc.NEVER_ROOTS = None
check("real SwiftPM module cache sits under the per-user C folder",
      dc.CLANG_MODULE_CACHE is None or dc.CLANG_MODULE_CACHE.endswith("/C/clang/ModuleCache"))

# --- caches in tmp of paused jobs: consent only --------------------------------
with tempfile.TemporaryDirectory(dir=dc.TMPDIR, prefix="diskpulse-paused-") as root:
    def job(jid, terminal, state, cache_age):
        d = os.path.join(root, jid)
        touch(os.path.join(d, "tmp", "spm", "checkouts", "x", "a.swift"), "s" * 4096)
        touch(os.path.join(d, "tmp", "spm", "repositories", "x", "HEAD"))
        touch(os.path.join(d, "tmp", "shots", "after.png"))
        age_tree(os.path.join(d, "tmp"), time.time() - cache_age)
        return jid, {"dir": d, "state": state, "idle": 600, "terminal": terminal, "alive": True}
    jobs = dict([job("paused01", False, "blocked", 5 * 3600), job("fresh002", False, "blocked", 600),
                 job("done0003", True, "done", 5 * 3600)])

    class JobCtx:
        now = time.time()
        live = QuietLive()
    with patch.object(dc, "du", return_value=2 * dc.GB):
        JobCtx.jobs = jobs
        asks = list(dc.sweep_jobs_cache_ask(JobCtx()))
    check("paused job's idle build cache is offered, ask tier only",
          [(i.tier, i.meta["job"], os.path.basename(i.target)) for i in asks] == [("ask", "paused01", "spm")])
    check("cache written recently is not offered", not any(i.meta["job"] == "fresh002" for i in asks))
    check("finished jobs stay with the automatic jobs_tmp sweep", not any(i.meta["job"] == "done0003" for i in asks))
    check("screenshots and results in tmp are never offered", all(i.target.endswith("/spm") for i in asks))
    check("decision text explains rebuild", dc._decision_text(asks[0], 5 * 3600)[0] == "Удалить кэш сборки задачи?")
    with patch.object(dc, "du", return_value=2 * dc.GB):
        JobCtx.live = type("L", (QuietLive,), {"cmd_mentions": lambda self, n: "paused01" in n})()
        check("job mentioned by a live process is not offered", list(dc.sweep_jobs_cache_ask(JobCtx())) == [])
    check("jobs_cache_ask is a decision sweep", "jobs_cache_ask" in dc.ASK_SWEEPS)
    dc.DRY_RUN = False
    with patch.object(dc, "guard_live", return_value=QuietLive()), \
            patch.object(dc, "load_jobs", return_value=jobs), patch.object(dc, "last_look"):
        dc.ALLOWED.append(dc._glob_re(root + "/*/tmp/*"))
        saved = list(dc.DELETE_ROOTS); dc.DELETE_ROOTS.append(os.path.realpath(root)); dc.NEVER_ROOTS = None
        touch(os.path.join(jobs["paused01"]["dir"], "tmp", "spm", "checkouts", "x", "new.o"))
        check("resumed job writing again keeps its cache",
              raises(dc.Skipped, lambda: dc.drop_paused_job_cache("paused01", asks[0].target)))
        age_tree(asks[0].target, time.time() - 5 * 3600)
        dc.drop_paused_job_cache("paused01", asks[0].target)
        check("approved idle cache removed", not os.path.exists(asks[0].target))
        check("rest of the job's tmp untouched",
              os.path.isfile(os.path.join(jobs["paused01"]["dir"], "tmp", "shots", "after.png")))
        dc.DELETE_ROOTS[:] = saved; dc.NEVER_ROOTS = None

# --- own --ask-path invocation does not count as a live user of the path ------
me, parent = os.getpid(), os.getppid()
fake_ps = [(me, parent, 5, "python3 -I diskcare.py clean --ask --ask-path /x/jobs/J1/tmp/spm"),
           (parent, 4242, 5, "/bin/zsh -c python3 -I diskcare.py clean --ask-path /x/jobs/J1/tmp/spm"),
           (4242, 1, 900, "claude --resume /x/jobs/J1/notes"),
           (777, 1, 60, "swift-build --scratch-path /x/jobs/J2/tmp/spm")]
with patch.object(dc, "ps_procs", return_value=fake_ps), \
        patch.object(dc, "snapshot_open_files", return_value=("", True, None)):
    lv = dc.Live()
check("engine's own command line and its diskcare shell are not 'live users'",
      lv.own == {me, parent})
check("a real process mentioning the job still holds it", lv.cmd_mentions("/x/jobs/J2"))
check("an ancestor without diskcare in its command still counts", lv.cmd_mentions("/x/jobs/J1/notes"))

# --- 2026-10-23: Docker update images superseded by a newer attached one -------
# Four mounted update images (0.6–0.8 GB each) were all kept "while Docker runs";
# free space fell to 1.5 GB. Only fakes here: hdiutil, lsof and ps never run.
with tempfile.TemporaryDirectory(dir=dc.TMPDIR, prefix="diskpulse-docker-") as root:
    updates = os.path.join(root, "DockerDesktopUpdates")
    install = os.path.join(root, "com.docker.install")
    builds = {243774: (4, 3 * 86400), 244132: (5, 2 * 86400), 244353: (6, 10 * 3600), 244472: (7, 2 * 3600)}

    def info_block(build, disk, pid):
        return ("================================================\n"
                f"image-path      : {updates}/Docker ({build}).dmg\n"
                "image-type      : UDIF read-only compressed (lzma)\n"
                f"process ID      : {pid}\n"
                f"/dev/disk{disk}\tGUID_partition_scheme\t\n"
                f"/dev/disk{disk}s1\tC12A7328-F81F-11D2-BA4B-00A0C93EC93B\t\n"
                f"/dev/disk{disk}s2\t48465300-0000-11AA-AA11-00306543ECAC\t{install}/DockerDesktop-{build}\n")
    other = ("================================================\n"
             "image-path      : /System/Library/AssetsV2/x.asset/AssetData/Restore/runtime.dmg\n"
             "process ID      : <in-kernel>\n"
             "/dev/disk3\tGUID_partition_scheme\t\n"
             "/dev/disk3s1\t41504653-0000-11AA-AA11-00306543ECAC\t/Library/Developer/CoreSimulator/Volumes/iOS\n")
    state = {"builds": dict(builds)}
    detached = []

    def fake_run(args, timeout=60, env=None, any_code=False):
        if args[:2] == ["hdiutil", "info"]:
            return "framework       : 704\n" + other + "".join(
                info_block(b, d, 9000 + d) for b, (d, _up) in sorted(state["builds"].items()))
        if args[:2] == ["hdiutil", "detach"]:
            detached.append(args[2])
            return ""
        raise AssertionError(f"unexpected command in test: {args}")

    app = os.path.join(root, "Docker.app")
    touch(os.path.join(app, "Contents", "Info.plist"))
    with open(os.path.join(app, "Contents", "Info.plist"), "wb") as fh:
        dc.plistlib.dump({"CFBundleVersion": "227598"}, fh)

    class DockerLive(QuietLive):
        docker = True
        busy_paths = ()
        mentioned = ()
        def __init__(self):
            self.by_pid = {9000 + d: (9000 + d, 1, up, "diskimages-helper -uuid X")
                           for d, up in builds.values()}
        def busy(self, p): return any(p == b or p.startswith(b + "/") or b.startswith(p + "/") for b in self.busy_paths)
        def cmd_mentions(self, n): return any(n in m for m in self.mentioned)
        def cmd_matches(self, pattern): return self.docker and "Docker" in pattern
        def deleted_open(self): return [(9000 + d, "diskimages-helper", 600 * dc.MB, f"{updates}/Docker ({b}).dmg")
                                        for b, (d, _up) in builds.items()]

    class DockerCtx:
        now = time.time()
        live = DockerLive()

    def plan(live=None):
        DockerCtx.live = live or DockerLive()
        with patch.object(dc, "run", side_effect=fake_run), \
                patch.object(dc, "DOCKER_UPDATES", os.path.join(root, "no-updates")), \
                patch.object(dc, "DOCKER_INSTALL", os.path.join(root, "no-install")), \
                patch.object(dc, "DOCKER_APP", app):
            return {int(i.key.split("(")[1].split(")")[0]): i for i in dc.sweep_docker(DockerCtx())}

    def detach(item, live):
        detached.clear()
        with patch.object(dc, "run", side_effect=fake_run), patch.object(dc, "guard_live", return_value=live), \
                patch.object(dc, "DOCKER_APP", app):
            item.action()
        return list(detached)

    with patch.object(dc, "run", side_effect=fake_run):
        imgs = list(dc.attached_images())
    dimgs = [i for i in imgs if "DockerDesktopUpdates" in i["image"]]
    check("hdiutil info: mount point of each Docker image parsed",
          [i["mount"] for i in dimgs] == [f"{install}/DockerDesktop-{b}" for b in sorted(builds)]
          and [i["dev"] for i in dimgs] == ["/dev/disk4", "/dev/disk5", "/dev/disk6", "/dev/disk7"])
    check("build number from image name, else from mount point",
          dc.docker_build(dimgs[0]) == 243774
          and dc.docker_build({"image": "/x/Docker.dmg", "mount": "/y/DockerDesktop-244001"}) == 244001
          and dc.docker_build({"image": "/x/Docker.dmg", "mount": None}) is None)
    with patch.object(dc, "DOCKER_APP", app):
        check("installed Docker build read from its Info.plist", dc.installed_docker_build() == 227598)
    with patch.object(dc, "DOCKER_APP", os.path.join(root, "missing.app")):
        check("no Docker.app → installed build unknown", dc.installed_docker_build() is None)
    check("newest attached image is not superseded", dc.docker_superseded(dimgs[3], dimgs, 227598) is None)
    check("older attached image is superseded by the newest",
          dc.docker_superseded(dimgs[0], dimgs, 227598) == "вытеснен сборкой 244472")
    check("image not newer than the installed build is superseded",
          dc.docker_superseded(dimgs[3], dimgs, 244472) == "сборка 244472 уже установлена")
    check("single image, installed build unknown → kept",
          dc.docker_superseded(dimgs[3], dimgs[3:], None) is None)

    items = plan()
    check("superseded images offered (also the fresh idle one), the fresh newest is not",
          sorted(items) == [243774, 244132, 244353])
    check("Docker image items stay in the safe tier", all(i.tier == "safe" for i in items.values()))
    check("description says what superseded the image", "вытеснен сборкой 244472" in items[244353].desc)
    busy_live = DockerLive()
    busy_live.busy_paths = (f"{install}/DockerDesktop-244353/Docker.app/Contents/Info.plist",)
    check("fresh superseded image with open files is not offered", 244353 not in plan(busy_live))
    run_live = DockerLive()
    run_live.mentioned = (f"{install}/DockerDesktop-244353/Docker.app/Contents/MacOS/install --accept-license",)
    check("fresh superseded image running a process is not offered", 244353 not in plan(run_live))

    dc.DRY_RUN = False
    check("Docker running: superseded idle image is detached", detach(items[243774], DockerLive()) == ["/dev/disk4"])
    check("Docker running: fresh superseded idle image is detached", detach(items[244353], DockerLive()) == ["/dev/disk6"])
    for name, live in (("open files", busy_live), ("a process started from it", run_live)):
        check(f"Docker running: superseded image with {name} is kept",
              raises(dc.Skipped, lambda live=live: detach(items[244353], live)) and detached == [])
    blind = DockerLive()
    blind.busy = lambda p: True   # lsof не ответил — Live.busy говорит «занято»
    check("Docker running, no lsof snapshot: superseded image kept",
          raises(dc.Skipped, lambda: detach(items[243774], blind)) and detached == [])

    builds_saved = dict(builds)
    builds[244472] = (7, 3 * 86400)   # newest one became old: offered by the age rule
    items = plan()
    check("Docker running: the newest image is kept",
          raises(dc.Skipped, lambda: detach(items[244472], DockerLive())) and detached == [])
    quiet = DockerLive(); quiet.docker = False
    check("Docker stopped: the old newest image is detached as before", detach(items[244472], quiet) == ["/dev/disk7"])
    builds.clear(); builds.update(builds_saved)

    state["builds"] = {244472: builds[244472]}
    items = plan()
    check("lone fresh newest image above the installed build: not offered", items == {})
    with open(os.path.join(app, "Contents", "Info.plist"), "wb") as fh:
        dc.plistlib.dump({"CFBundleVersion": "244472"}, fh)
    items = plan()
    check("lone image already installed: offered", sorted(items) == [244472]
          and "уже установлена" in items[244472].desc)
    check("Docker running: already-installed image is detached", detach(items[244472], DockerLive()) == ["/dev/disk7"])
    state["builds"] = dict(builds)
    items_all = plan()
    state["builds"] = {243774: builds[243774]}   # the newer images went away after planning
    with open(os.path.join(app, "Contents", "Info.plist"), "wb") as fh:
        dc.plistlib.dump({"CFBundleVersion": "227598"}, fh)
    check("decision is remade at detach time: no longer superseded → kept",
          raises(dc.Skipped, lambda: detach(items_all[243774], DockerLive())) and detached == [])
    state["builds"] = dict(builds)

sys.exit(check.done())
