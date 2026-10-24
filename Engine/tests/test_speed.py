# -*- coding: utf-8 -*-
"""Plan speed: no iCloud downloads, no git for worktrees with nothing to clean.

Only temp fixtures; destructive APIs are bombs."""
import ast
import os
import subprocess as sp
import sys
import tempfile
import time
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _engine import load, Checks, ENGINE

dc = load()
check = Checks()
MB, DAY, HOUR = dc.MB, dc.DAY, dc.HOUR


def boom(*a, **k):
    raise AssertionError("destructive API touched")


# ------------------------------------------------------------ iCloud: no downloads
probe = r"""
import importlib.util, os, subprocess, sys, ctypes
spec = importlib.util.spec_from_file_location("dc", sys.argv[1])
dc = importlib.util.module_from_spec(spec); spec.loader.exec_module(dc)
ok = dc.no_cloud_downloads()
child = subprocess.run([sys.executable, "-c",
    "import ctypes; print(ctypes.CDLL('/usr/lib/libSystem.dylib').getiopolicy_np(3, 0))"],
    capture_output=True, text=True).stdout.strip()
print(ok, child)
"""
env = dict(os.environ, DISKCARE_STATE_DIR=tempfile.mkdtemp())
out = sp.run([sys.executable, "-c", probe, ENGINE], capture_output=True, text=True, env=env).stdout.split()
check("no_cloud_downloads: policy set", out[:1] == ["True"])
check("no_cloud_downloads: inherited by child git/du (OFF = 1)", out[1:2] == ["1"])

tree = ast.parse(open(ENGINE, encoding="utf-8").read())
main_block = next(n for n in tree.body if isinstance(n, ast.If) and "__main__" in ast.dump(n.test))
calls = [ast.dump(n.func) for n in ast.walk(main_block) if isinstance(n, ast.Call)]
first = lambda name: next((i for i, c in enumerate(calls) if f"id='{name}'" in c), None)
check("__main__ sets the policy before main()",
      first("no_cloud_downloads") is not None and first("main") is not None
      and first("no_cloud_downloads") < first("main"))

# ------------------------------------------------- worktree_caches: git only when needed
box = tempfile.mkdtemp(prefix="dp-speed-")
repo = os.path.join(box, "repo")
with_nm = os.path.join(repo, ".claude", "worktrees", "web")
without = os.path.join(repo, ".claude", "worktrees", "docs")
linked = os.path.join(repo, ".claude", "worktrees", "linked")
os.makedirs(os.path.join(with_nm, "app", "node_modules", "left-pad"))
os.makedirs(without)
os.makedirs(os.path.join(repo, "node_modules"))
os.makedirs(linked)
os.symlink(os.path.join(repo, "node_modules"), os.path.join(linked, "node_modules"))
old = time.time() - 2 * DAY


class Live:
    def busy(self, p): return False
    def cmd_mentions(self, p): return False


class Ctx:
    now = time.time()
    deep = True
    parallel = False
    cache_idle = 6 * HOUR
    live = Live()
    skipped = []


probed = []
with patch.object(dc, "repo_roots", lambda: [repo]), \
        patch.object(dc, "worktrees", lambda r: [with_nm, without, linked]), \
        patch.object(dc, "worktree_need", lambda ctx, wt: 6 * HOUR), \
        patch.object(dc, "worktree_last_activity", lambda wt: old), \
        patch.object(dc, "_git_status_all", lambda wt, timeout=30: probed.append(wt) or ""), \
        patch.object(dc, "du", return_value=100 * MB), \
        patch.object(dc, "remove", side_effect=boom), patch.object(dc, "remove_worktree", side_effect=boom):
    dc.reset_probes()
    got = [i.key for i in dc.sweep_worktree_caches(Ctx())]
check("worktree with node_modules: still offered", got == [os.path.join(with_nm, "app", "node_modules")])
check("git only for the worktree that has something to clean", probed == [with_nm])

# ----------------------------------------------- collect: sweeps in parallel on the button
import threading


class OkLive(Live):
    ps_ok = lsof_ok = True


class CollectCtx:
    live = OkLive()
    emergency = False
    deep = ask = True
    mode = "app"
    deadline = None

    def __init__(self, parallel, expired=False):
        self.parallel, self.expired = parallel, expired
        self.skipped, self.failed = [], []

    def out_of_time(self):
        return self.expired


threads = set()


def slow_sweep(name, tier="safe", sizes=(1,), fail=False):
    def f(ctx):
        threads.add(threading.get_ident())
        time.sleep(0.3)
        if fail:
            raise RuntimeError("broken sweep")
        for n, s in enumerate(sizes):
            yield dc.Item(name, tier, f"{name} {n}", s * MB, boom, key=f"{name}:{n}")
    return (name, tier, f, set())


fake = [slow_sweep("a", sizes=(5, 5)), slow_sweep("b", "ask", sizes=(2,)), slow_sweep("c", fail=True),
        slow_sweep("d", "deep", sizes=(5,)), slow_sweep("e", sizes=(7,))]
with patch.object(dc, "SWEEPS", fake), patch.object(dc, "save_probes"):
    seq_ctx = CollectCtx(parallel=False)
    t = time.time(); seq = dc.collect(seq_ctx, quiet=True); seq_t = time.time() - t
    seq_threads = set(threads); threads.clear()
    par_ctx = CollectCtx(parallel=True)
    t = time.time(); par = dc.collect(par_ctx, quiet=True); par_t = time.time() - t
    par_threads = set(threads); threads.clear()
    late_ctx = CollectCtx(parallel=True, expired=True)
    late = dc.collect(late_ctx, quiet=True)
check("parallel plan == sequential plan (same items, same order)",
      [i.key for i in par] == [i.key for i in seq] and len(seq) == 5)
check("parallel: sweeps overlap (5 x 0.3 s run in well under 1.5 s)", par_t < 0.9 and seq_t >= 1.4)
check("parallel: several threads; background/sequential: one", len(par_threads) > 1 and len(seq_threads) == 1)
check("parallel: a broken sweep is reported, the others still count",
      par_ctx.failed == ["c: не удалось построить план"] and seq_ctx.failed == par_ctx.failed)
check("budget over before start: nothing runs, plan marked incomplete",
      late == [] and "План неполный: исчерпан бюджет времени" in late_ctx.skipped)

# ----------------------------------------- app_support_caches: open app is not walked
apps = os.path.join(box, "AppSupport")
os.makedirs(os.path.join(apps, "Browser", "Default", "Cache"))


class OpenApp(Live):
    def busy(self, p): return p.endswith("/Browser")


class AppCtx:
    now = time.time()
    live = OpenApp()


with patch.object(dc, "APP_SUPPORT", apps), patch.object(dc, "_app_caches", side_effect=boom):
    check("open app: its folder is not walked", list(dc.sweep_app_support_caches(AppCtx())) == [])

# ----------------------------------------- old_logs: rule regexes only for old logs
logs = os.path.join(box, "Logs")
os.makedirs(os.path.join(logs, "App"))
with open(os.path.join(logs, "App", "fresh.log"), "w") as fh:
    fh.write("x")
with patch.object(dc, "LOGS_DIR", logs), patch.object(dc, "wanted", return_value=True), \
        patch.object(dc, "permitted", side_effect=boom), patch.object(dc, "second_key", side_effect=boom):
    check("old_logs: fresh logs skip the rule regexes", list(dc.sweep_old_logs(AppCtx())) == [])

# ----------------------------------------- fresh_by_find: C walk for Xcode build freshness
tree_dir = os.path.join(box, "dd", "Build", "Intermediates")
os.makedirs(tree_dir)
deep_file = os.path.join(tree_dir, "a.o")
with open(deep_file, "w") as fh:
    fh.write("x")
for p in (deep_file, tree_dir, os.path.dirname(tree_dir), os.path.join(box, "dd")):
    os.utime(p, (old, old))
check("fresh_by_find: all old -> False", dc.fresh_by_find(os.path.join(box, "dd"), 6 * HOUR) is False)
os.utime(deep_file, None)
check("fresh_by_find: one fresh file deep inside -> True", dc.fresh_by_find(os.path.join(box, "dd"), 6 * HOUR) is True)
edge = time.time() - 6 * HOUR - 30   # 30 s past the window: still fresh (rounding margin)
os.utime(deep_file, (edge, edge))
check("fresh_by_find: at the window edge counts as fresh", dc.fresh_by_find(os.path.join(box, "dd"), 6 * HOUR) is True)
check("fresh_by_find: missing path -> None (fallback to Python walk)",
      dc.fresh_by_find(os.path.join(box, "nope"), HOUR) is None)

sys.exit(check.done())
