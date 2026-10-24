# -*- coding: utf-8 -*-
"""Audit fixes: guard parsing, scan budgets, honest path state, stable plan keys,
partial group removal, status locking, notification delivery, performance caches.

Only disposable fixtures under $TMPDIR; nothing real is cleaned.
"""
import ast
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _engine import load, Checks, ENGINE

dc = load()
check = Checks()
GB = dc.GB
old = time.time() - 3600


def raises(kind, action):
    try:
        action()
    except kind:
        return True
    return False


# --- E1: guard looks at command positions, not at any mention ---------------
g = lambda cmd, free=2 * GB, cfg=None: dc.guard_verdict(cmd, free, cfg or {})
for cmd in ["cd app && xcodebuild -scheme A build", "swift build -c release", "swift test",
            "pnpm install --frozen-lockfile", "npm ci", "FOO=1 npm install", "sudo brew install x",
            "time swift build", "bash -c 'cd x && xcodebuild build'", "(cd a; cargo build)",
            "/usr/bin/xcodebuild build", "xcrun simctl boot X", "docker compose up -d",
            "npm --prefix web install", "./gradlew assembleDebug", "ls; pod install",
            "env CI=1 yarn add left-pad", "x | xcodebuild -project P"]:
    check(f"guard blocks: {cmd}", g(cmd))
for cmd in ["grep xcodebuild file.txt", "echo 'run swift build later'",
            "git commit -m 'fix npm install bug'", "cat docs/brew install.md", "man xcodebuild",
            "which xcodebuild", "rg 'swift build' Sources", "ls ~/Library/Developer/Xcode",
            "python3 diskcare.py clean --emergency", "npm run build", "echo xcodebuild > notes.txt",
            "git log --grep='cargo build'", "xcodebuild -version", "swift --version",
            "docker ps", "brew list", "xcrun simctl list"]:
    check(f"guard passes: {cmd}", g(cmd) is None)
# Порог проверяем без чужих сборок этой машины: running_builds() видит настоящие процессы.
check("guard still honours threshold", dc.guard_verdict("swift build", 8 * GB, {}, builds=lambda: 0) is None)
try:
    g("echo 'oops && swift build")
    g("swift build \\")
    ok = True
except Exception:
    ok = False
check("guard survives unbalanced quotes and trailing backslash", ok)

# --- E2: scan budgets -------------------------------------------------------
with tempfile.TemporaryDirectory(dir=dc.TMPDIR, prefix="diskpulse-audit-") as root:
    big = os.path.join(root, "big")
    os.mkdir(big)
    for d in range(110):
        sub = os.path.join(big, f"d{d}")
        os.mkdir(sub)
        for i in range(250):
            p = os.path.join(sub, f"f{i}")
            open(p, "w").close()
            os.utime(p, (old, old))
        os.utime(sub, (old, old))
    os.utime(big, (old, old))
    t0 = time.time()
    verdict = dc.recently_written(big)
    check("27 500 old entries are fully checked, not 'unknown'", verdict is False)
    check("default budget is not tiny", dc.RECENT_SCAN_LIMIT >= 200_000)
    check("limit still yields unknown", dc.recently_written(big, limit=100) is None)
    check("deadline still yields unknown", dc.recently_written(big, seconds=0) is None)

    # package-manager targets get a larger budget
    target = os.path.join(root, "pm-cache")
    os.mkdir(target)
    os.utime(target, (old, old))
    seen = {}
    real_rw = dc.recently_written

    def spy(path, window=dc.RECENT_WRITE, limit=None, seconds=None):
        seen["limit"], seen["seconds"] = limit, seconds
        return False

    class FakeLive:
        def busy(self, p): return False
        def cmd_mentions(self, n): return False
        def cmd_matches(self, p): return False

    dc.DRY_RUN = False
    try:
        with patch.object(dc, "recently_written", spy), patch.object(dc, "guard_live", return_value=FakeLive()), \
                patch.object(dc, "checked_run"), patch.object(dc, "assert_config"):
            dc._cmd_action(["/bin/echo"], targets=[target])()
    finally:
        dc.DRY_RUN = True
    check("package prune checks target with a bigger budget",
          (seen.get("limit") or 0) > dc.RECENT_SCAN_LIMIT and (seen.get("seconds") or 0) > dc.RECENT_SCAN_SECONDS)

# the freshness check respects the run's overall time budget
dc.MEASURE_DEADLINE = None
check("no deadline: full scan time", dc._scan_seconds(12) == 12)
dc.MEASURE_DEADLINE = time.time() + 3
check("near deadline: scan time is capped", dc._scan_seconds(12) <= 3)
dc.MEASURE_DEADLINE = time.time() - 100
check("past deadline: at least one second, never negative", dc._scan_seconds(12) == 1.0)
dc.MEASURE_DEADLINE = None

# --- E3: a path is only 'missing' when the system says so -------------------
with tempfile.TemporaryDirectory(dir=dc.TMPDIR, prefix="diskpulse-audit-") as root:
    present = os.path.join(root, "proj")
    os.mkdir(present)
    check("existing path is present", dc.path_state(present) == "present")
    check("absent path is missing", dc.path_state(os.path.join(root, "nope", "a.xcworkspace")) == "missing")
    with patch.object(dc.os, "stat", side_effect=PermissionError("TCC")):
        check("permission error is unknown", dc.path_state(present) == "unknown")
    with patch.object(dc.os, "stat", side_effect=OSError(5, "I/O error")):
        check("I/O error is unknown", dc.path_state(present) == "unknown")
check("unmounted external volume is unknown",
      dc.path_state("/Volumes/NoSuchDiskPulseVolume/app/App.xcworkspace") == "unknown")


class SweepLive:
    ps_ok = lsof_ok = True
    def busy(self, p): return False
    def cmd_mentions(self, n): return False
    def cmd_matches(self, p): return False


class SweepCtx:
    now = time.time()
    noplist_age = 6 * 3600
    live = SweepLive()


project = {"path": "/x/DerivedData/App-abc", "name": "App-abc", "ws": "/gone/App.xcworkspace",
           "accessed": time.time() - 30 * 86400, "has_plist": True}
with patch.object(dc, "derived_projects", lambda: iter([dict(project)])), patch.object(dc, "du", return_value=1):
    with patch.object(dc, "path_state", return_value="unknown"):
        check("orphan sweep keeps DerivedData when workspace state is unknown",
              list(dc.sweep_derived_orphans(SweepCtx())) == [])
        check("idle sweep keeps DerivedData when workspace state is unknown",
              list(dc.sweep_derived_idle(type("C", (SweepCtx,), {})())) == [])
    with patch.object(dc, "path_state", return_value="missing"):
        found = list(dc.sweep_derived_orphans(SweepCtx()))
        check("orphan sweep takes DerivedData of a really missing workspace", len(found) == 1)
    with patch.object(dc, "path_state", return_value="present"):
        check("orphan sweep keeps DerivedData of a present workspace",
              list(dc.sweep_derived_orphans(SweepCtx())) == [])

# --- E4: plan approval uses stable keys -------------------------------------
tree = ast.parse(open(ENGINE, encoding="utf-8").read())
unkeyed = [n.lineno for n in ast.walk(tree)
           if isinstance(n, ast.Call) and getattr(n.func, "id", None) == "Item"
           and not any(k.arg == "key" for k in n.keywords)]
check(f"every Item(...) carries a stable key (lines without: {unkeyed})", not unkeyed)

noop = lambda: None
live_items = [dc.Item("pif", "safe", "PIFCache: 12 файлов", 10, noop, key="/p/PIFCache"),
              dc.Item("nsird", "safe", "N пустых", 4, noop, approx=True, key="nsird"),
              dc.Item("derived_orphans", "safe", "DD X", 9, noop, key="/p/DD-X")]
summary = dc.plan_summary(type("C", (), {"deep": False, "skipped": [], "failed": []})(), live_items)
check("plan summary exposes keys", [i["key"] for i in summary["items"]] == ["/p/PIFCache", "nsird", "/p/DD-X"])

drifted = [dc.Item("pif", "safe", "PIFCache: 15 файлов", 10, noop, key="/p/PIFCache"),
           dc.Item("derived_orphans", "safe", "DD Y", 9, noop, key="/p/DD-Y")]


class Ctx2:
    skipped = []


fresh = dc.filter_approved(Ctx2(), drifted, summary)
check("approved item survives a drifting description", [i.key for i in fresh] == ["/p/PIFCache"])
check("replacement object is not approved", any("DD Y" in s for s in Ctx2.skipped))
legacy = {"items": [{"sweep": "derived_orphans", "description": "DD Y"}]}
check("plans without keys fall back to description",
      [i.desc for i in dc.filter_approved(Ctx2(), drifted, legacy)] == ["DD Y"])

# --- E5: groups keep going and report honestly ------------------------------
with tempfile.TemporaryDirectory(dir=dc.TMPDIR, prefix="diskpulse-audit-") as root:
    paths = []
    for name in ("a", "b", "c"):
        p = os.path.join(root, name)
        open(p, "w").write("x")
        os.utime(p, (old, old))
        paths.append(p)
    os.utime(root, (old, old))
    dc.ALLOWED += [dc._glob_re(root + "/*")]
    dc.DRY_RUN = False

    def picky(path):
        if path.endswith("/b"):
            raise dc.Skipped("busy")

    try:
        with patch.object(dc, "last_look", side_effect=picky), patch.object(dc, "assert_config"):
            res = dc.remove_group([(paths[0], 100), (paths[1], 200), (paths[2], 300)])
    finally:
        dc.DRY_RUN = True
    check("group removes what it may", not os.path.exists(paths[0]) and not os.path.exists(paths[2]))
    check("group keeps what is busy", os.path.exists(paths[1]))
    check("group reports bytes of removed members only", res.removed_bytes == 400 and len(res.skipped) == 1)

    class Ctx3:
        skipped, failed = [], []
        def out_of_time(self): return False

    for label, group, expect_done, expect_bytes in [
            ("partial group counts only removed bytes", dc.GroupResult(400, ["b: busy"], []), 1, 400),
            ("fully skipped group is not a completed item", dc.GroupResult(0, ["a: busy"], []), 0, None)]:
        c = Ctx3(); c.skipped, c.failed = [], []
        with patch.object(dc, "safety_selftest", return_value=[]), patch.object(dc, "background_priority"), \
                patch.object(dc, "guard_live"), patch.object(dc, "assert_config"):
            dc.DRY_RUN = False
            try:
                out = dc.apply_items(c, [dc.Item("pif", "safe", "grp", 1000, lambda g=group: g, key="k")], quiet=True)
            finally:
                dc.DRY_RUN = True
        check(label, c.completed_items == expect_done and out.get("pif") == expect_bytes and bool(c.skipped))

    # NSIRD: one refused directory must not abort the rest
    dc.NSIRD_DIR = root
    for n in ("NSIRD_1", "NSIRD_2"):
        d = os.path.join(root, n)
        os.mkdir(d)
        os.utime(d, (old, old))
    removed, skips = [], []

    def flaky(path, empty_only=False):
        if path.endswith("NSIRD_1"):
            raise dc.Skipped("fresh write")
        removed.append(path)

    with patch.object(dc, "remove", flaky):
        dc.DRY_RUN = False
        try:
            done, _total, _complete = dc._nsird_scan(time.time() - 900, delete=True, skips=skips)
        finally:
            dc.DRY_RUN = True
    check("NSIRD continues past a skipped directory", len(removed) == 1 and removed[0].endswith("NSIRD_2") and len(skips) == 1)

# --- E6: unavailable simulators only in deep, and only then ask simctl ------
calls = []
sim_json = json.dumps({"devices": {"rt": [{"udid": "AAAA", "state": "Shutdown"}]}})


def fake_run(args, **kw):
    calls.append(args)
    return sim_json


with patch.object(dc, "run", fake_run), patch.object(dc, "du", return_value=5):
    shallow = type("C", (), {"deep": False, "live": SweepLive()})()
    check("no simctl call outside deep mode", list(dc.sweep_unavailable_sims(shallow)) == [] and not calls)
    deep = type("C", (), {"deep": True, "live": SweepLive()})()
    items = list(dc.sweep_unavailable_sims(deep))
    check("deep mode lists unavailable simulators as a deep item", len(items) == 1 and items[0].tier == "deep")

# --- E7: status never races a running cleanup --------------------------------
import fcntl
with tempfile.TemporaryDirectory(prefix="diskcare-status-") as state:
    env = dict(os.environ, DISKCARE_STATE_DIR=state)
    seeded = {"version": 1, "level": "ok", "headline": "seed", "free_bytes": 1, "total_bytes": 2,
              "rate_bytes_per_hour": None, "eta_hours_to_critical": None, "activity": {"builds": 0, "booted_sims": 0,
              "live_jobs": 0, "orphans": []}, "advice": [], "note": None,
              "running": {"trigger": "watch", "since": "t", "since_epoch": time.time()},
              "last_clean": None, "auto": {"installed": False, "notify": True}, "updated_epoch": time.time()}
    status_path = os.path.join(state, "status.json")
    state_path = os.path.join(state, "state.json")
    json.dump(seeded, open(status_path, "w"))
    holder = open(os.path.join(state, "lock"), "a+")
    fcntl.flock(holder, fcntl.LOCK_EX)
    before = open(status_path).read()
    out = subprocess.run([sys.executable, ENGINE, "status", "--json"], env=env, capture_output=True, text=True, timeout=60)
    reply = json.loads(out.stdout)
    check("status during cleanup keeps the 'running' marker", bool(reply.get("running")))
    check("status during cleanup does not rewrite shared files",
          open(status_path).read() == before and not os.path.exists(state_path))
    fcntl.flock(holder, fcntl.LOCK_UN)
    holder.close()
    out = subprocess.run([sys.executable, ENGINE, "status", "--json"], env=env, capture_output=True, text=True, timeout=60)
    reply = json.loads(out.stdout)
    check("status with no cleanup refreshes normally", reply.get("running") is None and os.path.exists(state_path))

# --- E8: notifications: heartbeat, locking, unique ids -----------------------
hb = os.path.join(dc.STATE_DIR, "app-heartbeat")
if os.path.exists(hb): os.unlink(hb)
check("no heartbeat: app is not running", dc.is_diskpulse_running() is False)
open(hb, "w").close()
check("fresh heartbeat: app is draining the queue", dc.is_diskpulse_running() is True)
os.utime(hb, (old, old))
check("stale heartbeat: fall back to osascript", dc.is_diskpulse_running() is False)
open(hb, "w").close()
queue = dc.NOTIFY_QUEUE
if os.path.exists(queue): os.unlink(queue)
threads = [threading.Thread(target=dc.notify, args=(f"t{i}", "x")) for i in range(8)]
[t.start() for t in threads]; [t.join() for t in threads]
q = dc._read_json(queue, [])
check("concurrent notifications are all queued", len(q) == 8)
check("notification ids are unique", len({n["id"] for n in q}) == 8)
os.unlink(hb)

# --- E9: emergency order = biggest first -------------------------------------
mix = [dc.Item("a", "safe", "small safe", 1 * GB, noop, key="a"),
       dc.Item("b", "deep", "big deep", 3 * GB, noop, key="b"),
       dc.Item("c", "safe", "approx", 50 * GB, noop, approx=True, key="c"),
       dc.Item("d", "safe", "mid safe", 2 * GB, noop, key="d")]
check("normal order: safe before deep", [i.key for i in dc.order_items(mix)] == ["d", "a", "c", "b"])
check("emergency order: biggest exact first, estimates last",
      [i.key for i in dc.order_items(mix, emergency=True)] == ["b", "d", "a", "c"])

# --- E10: watch reads state only after taking the lock -----------------------
order = []


class FakeLock:
    error = None
    def acquire(self):
        order.append("lock")
        return True


with patch.object(dc, "Lock", FakeLock), \
        patch.object(dc, "memory_tick", lambda **kw: None), \
        patch.object(dc, "load_state", lambda: order.append("state") or {}), \
        patch.object(dc, "free_bytes", lambda: 50 * GB), \
        patch.object(dc, "decide", lambda *a: (None, "test")), \
        patch.object(dc, "refresh_status", lambda *a, **k: None):
    dc.watch()
check("watch locks before it loads state", order[:2] == ["lock", "state"])

# --- O1-O3: performance caches ------------------------------------------------
cfgd = load({"protect": []})
real_load = cfgd.load_config
count = {"n": 0}


def counting():
    count["n"] += 1
    return real_load()


with patch.object(cfgd, "load_config", counting):
    for _ in range(200):
        cfgd.assert_config()
    check("assert_config does not reparse an unchanged config", count["n"] <= 1)
    with open(cfgd.CONFIG, "w", encoding="utf-8") as fh:
        json.dump({"notify": False, "extra-key-to-change-size": True}, fh)
    check("assert_config still notices a changed config", raises(cfgd.Refused, cfgd.assert_config))

with tempfile.TemporaryDirectory(dir=dc.TMPDIR, prefix="diskpulse-audit-") as root:
    probe = os.path.join(root, "x")
    open(probe, "w").close()
    dc.second_key(probe)
    n = {"c": 0}
    real_realpath = dc.os.path.realpath

    def counted(p, *a, **k):
        n["c"] += 1
        return real_realpath(p, *a, **k)

    with patch.object(dc.os.path, "realpath", counted):
        for _ in range(20):
            dc.second_key(probe)
    check("second_key resolves protected paths once, not per call", n["c"] <= 20 * 3)

compiled = {"n": 0}
real_compile = dc.re.compile


def counting_compile(*a, **k):
    compiled["n"] += 1
    return real_compile(*a, **k)


live = dc.Live.__new__(dc.Live)
live.ps_ok, live.procs = True, [(1, 0, 0, "/usr/bin/foo bar")]
with patch.object(dc.re, "compile", counting_compile):
    for _ in range(50):
        live.cmd_matches(r"never-seen-pattern-\d+")
check("Live.cmd_matches compiles each pattern once", compiled["n"] <= 1)

# --- O5: dead code is gone ---------------------------------------------------
check("dead SPM sweep removed", not hasattr(dc, "sweep_spm") and "spm_dedupe" not in dc.EMERGENCY_ORDER)

# --- R3: guard never tells an agent to run a plan-less deep clean -------------
refusal = dc.guard_verdict("xcodebuild build", 1 * dc.GB, {})
check("R3: guard refusal does not advise clean --emergency",
      refusal and "clean --emergency" not in refusal and "status" in refusal)

sys.exit(check.done())
