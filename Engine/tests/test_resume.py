# -*- coding: utf-8 -*-
"""Resumable agent sessions (resume_guard) and the faster plan/clean path.

Only disposable fixtures under a temp folder. Destructive APIs are patched with
recorders or bombs; the few real removals happen inside the fixture only."""
import json
import os
import subprocess as sp
import sys
import tempfile
import time
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _engine import load, Checks

dc = load()
check = Checks()
MB, GB, H, DAY = dc.MB, dc.GB, dc.HOUR, dc.DAY
now = time.time()
dc.SHADOW_LOG = os.path.join(tempfile.mkdtemp(), "shadow.jsonl")


def boom(*a, **k):
    raise AssertionError("destructive API touched")


def raises(kind, action):
    try:
        action()
    except kind:
        return True
    return False


def touch(path, data="x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(data)


def age_tree(top, when):
    for cur, dirs, files in os.walk(top, topdown=False):
        for n in files + dirs:
            os.utime(os.path.join(cur, n), (when, when), follow_symlinks=False)
    os.utime(top, (when, when))


class QuietLive:
    lsof_ok = ps_ok = True
    def busy(self, _): return False
    def cmd_mentions(self, _): return False
    def cmd_matches(self, _): return False


box = os.path.realpath(tempfile.mkdtemp(dir=dc.TMPDIR, prefix="diskpulse-resume-"))

# ------------------------------------------------------------ ~/.hermes protected
check("~/.hermes is protected", dc.H(".hermes") in dc.PROTECTED)
check("nothing inside ~/.hermes is permitted", not dc.permitted(dc.H(".hermes/cache/x")))
check("resume_guard is a known heuristic, on by default", dc.heuristic_mode("resume_guard") == "on")
check("resume_guard: off is a valid config", not load({"heuristics": {"resume_guard": "off"}}).CFG.get("invalid"))
check("resume_guard: bad mode makes config invalid",
      load({"heuristics": {"resume_guard": "maybe"}}).CFG.get("invalid") is True)

# ------------------------------------------------------------ session index
claude = os.path.join(box, "claude-projects")
codex = os.path.join(box, "codex-sessions")
work = os.path.join(box, "work", "proj")
os.makedirs(work)
recent = os.path.join(claude, "-proj", "11111111-aaaa-bbbb-cccc-000000000001.jsonl")
touch(recent, json.dumps({"type": "user", "cwd": work}) + "\n" + "{broken\n"
      + json.dumps({"type": "assistant", "cwd": work, "timestamp": "x"}) + "\n")
stale = os.path.join(claude, "-old", "22222222-aaaa-bbbb-cccc-000000000002.jsonl")
touch(stale, json.dumps({"cwd": os.path.join(box, "old")}) + "\n")
os.utime(stale, (now - 10 * DAY,) * 2)
sub = os.path.join(claude, "-proj", "11111111-aaaa-bbbb-cccc-000000000001", "subagents", "agent-x.jsonl")
touch(sub, json.dumps({"cwd": os.path.join(box, "subagent-only")}) + "\n")
rollout = os.path.join(codex, "2026", "10", "20", "rollout-2026-10-20T10-00-00-33333333-aaaa-bbbb-cccc-000000000003.jsonl")
touch(rollout, json.dumps({"type": "session_meta", "payload": {"id": "x", "cwd": os.path.join(box, "codexwork")}}) + "\n")

idx = dc.session_index(now=now, claude_dir=claude, codex_dir=codex)
check("index: complete", idx["complete"] is True)
check("index: recent Claude session by id", "11111111-aaaa-bbbb-cccc-000000000001" in idx["ids"])
check("index: stale session (10 days) is not warm", "22222222-aaaa-bbbb-cccc-000000000002" not in idx["ids"])
check("index: cwd read from the transcript tail, broken lines skipped", os.path.realpath(work) in idx["cwds"])
check("index: subagent transcripts are not separate sessions",
      os.path.join(box, "subagent-only") not in idx["cwds"])
check("index: Codex rollout id and cwd from session_meta",
      "33333333-aaaa-bbbb-cccc-000000000003" in idx["ids"]
      and os.path.realpath(os.path.join(box, "codexwork")) in idx["cwds"])
with patch.object(dc, "SESSION_SCAN_FILES", 1):
    check("index: file budget exceeded -> incomplete",
          dc.session_index(now=now, claude_dir=claude, codex_dir=codex)["complete"] is False)
locked = os.path.join(codex, "2026", "09")
os.makedirs(locked)
os.chmod(locked, 0)
try:
    check("index: unreadable folder -> incomplete (unknown means keep)",
          dc.session_index(now=now, claude_dir=claude, codex_dir=codex)["complete"] is False)
finally:
    os.chmod(locked, 0o755)

# paths inside TCC folders (Desktop, Documents…) are never resolved: no permission prompt
fake_desk = os.path.join(box, "Desktop")
real_repo = os.path.join(box, "dev", "Repo")
os.makedirs(os.path.join(real_repo, ".claude", "worktrees", "x"))
os.makedirs(fake_desk)
os.symlink(real_repo, os.path.join(fake_desk, "Repo"))
desk_cwd = os.path.join(fake_desk, "Repo", ".claude", "worktrees", "x")
real_realpath = os.path.realpath


def no_tcc_realpath(p, *a, **k):
    if os.path.normpath(p).startswith(fake_desk + "/"):
        raise AssertionError("resolved a path inside a TCC folder: " + p)
    return real_realpath(p, *a, **k)


desk_t = os.path.join(claude, "-desk", "44444444-aaaa-bbbb-cccc-000000000004.jsonl")
touch(desk_t, json.dumps({"cwd": desk_cwd}) + "\n")
with patch.object(dc, "TCC_FOLDERS", [fake_desk]), patch.object(dc.os.path, "realpath", side_effect=no_tcc_realpath):
    tidx = dc.session_index(now=now, claude_dir=claude, codex_dir=codex)
    check("TCC: cwd inside Desktop kept as written, not resolved", desk_cwd in tidx["cwds"])
    wt_real = os.path.join(real_repo, ".claude", "worktrees", "x")
    check("TCC: a session in ~/Desktop/Repo/... still warms the real worktree (tail match)",
          dc.session_warm_in(tidx, wt_real) is not None)
    check("TCC: tail match does not leak to another worktree",
          not dc._tcc_tail_match(desk_cwd, os.path.join(real_repo, ".claude", "worktrees", "y")))
    check("TCC: a folder inside Desktop is compared without resolving",
          dc.session_warm_in(tidx, os.path.join(fake_desk, "Repo")) is not None)
os.unlink(desk_t)

check("warm_in: session inside the folder", dc.session_warm_in(idx, os.path.dirname(work)) is not None)
check("warm_in: unrelated folder", dc.session_warm_in(idx, os.path.join(box, "elsewhere")) is None)
check("warm_in: incomplete index counts as warm",
      dc.session_warm_in({"ids": {}, "cwds": {}, "complete": False}, box) is not None)

cold_idx = {"ids": {}, "cwds": {}, "complete": True}
jdir = os.path.join(box, "jobs", "abcd0001")
check("job_warm: finished 3 h ago -> warm", dc.job_warm({"idle": 3 * H, "dir": jdir}, cold_idx, now))
check("job_warm: idle 8 days, no session -> cold",
      not dc.job_warm({"idle": 8 * DAY, "dir": jdir, "sessions": {"s1"}}, cold_idx, now))
check("job_warm: idle 8 days but its transcript was touched -> warm",
      dc.job_warm({"idle": 8 * DAY, "dir": jdir, "sessions": {"s1"}},
                  {"ids": {"s1": now}, "cwds": {}, "complete": True}, now))
check("job_warm: incomplete index -> warm",
      dc.job_warm({"idle": 8 * DAY, "dir": jdir}, {"complete": False}, now))
calls = []
dc.job_warm({"idle": H, "dir": jdir}, lambda: calls.append(1), now)
check("job_warm: index is built lazily, not for a fresh job", calls == [])

# load_jobs keeps the session ids of a job
jobs_root = os.path.join(box, "jobs")
touch(os.path.join(jdir, "state.json"), json.dumps({"state": "done", "sessionId": "s-main",
                                                    "resumeSessionId": "s-resume", "cwd": work}))
with patch.object(dc, "JOBS", jobs_root), patch.object(dc, "live_job_ids", return_value=set()):
    j = dc.load_jobs()["abcd0001"]
check("load_jobs: session ids and cwd", j["sessions"] == {"s-main", "s-resume"} and j["cwd"] == work)

# ------------------------------------------------------------ jobs tmp split
jt = os.path.join(jobs_root, "feed0002")
tmp = os.path.join(jt, "tmp")
touch(os.path.join(jt, "state.json"), json.dumps({"state": "done"}))
touch(os.path.join(tmp, "DD", "info.plist")); touch(os.path.join(tmp, "DD", "Build", "a.o"), "x" * (2 * MB))
touch(os.path.join(tmp, "shots", "after.png"), "x" * (2 * MB))
age_tree(jt, now - 9 * DAY)


class JobCtx:
    def __init__(self, idle, sessions=cold_idx):
        self.now = now
        self.live = QuietLive()
        self.job_settle = 2 * H
        self.emergency = False
        self.sessions = sessions
        self.jobs = {"feed0002": {"dir": jt, "state": "done", "idle": idle, "terminal": True,
                                  "alive": False, "sessions": set(), "cwd": None}}


with patch.object(dc, "JOBS", jobs_root):
    warm = [i.desc for i in dc.sweep_jobs_tmp(JobCtx(3 * H))]
    check("warm job: build cache still goes automatically", any(d.startswith("кэш DD") for d in warm))
    check("warm job: screenshots/outputs are NOT removed automatically",
          not any(d.startswith("tmp задачи") for d in warm))
    cold = [i for i in dc.sweep_jobs_tmp(JobCtx(9 * DAY))]
    check("cold job (9 days, no session): the rest goes as before",
          any(i.desc.startswith("tmp задачи") and i.tier == "safe" for i in cold))
    with patch.dict(dc.CFG, {"heuristics": {"resume_guard": "off"}}):
        check("resume_guard off: old behaviour",
              any(d.startswith("tmp задачи") for d in (i.desc for i in dc.sweep_jobs_tmp(JobCtx(3 * H)))))
    with patch.dict(dc.CFG, {"heuristics": {"resume_guard": "shadow"}}):
        shadow = [i.desc for i in dc.sweep_jobs_tmp(JobCtx(3 * H))]
    with open(dc.SHADOW_LOG, encoding="utf-8") as fh:
        logged = [json.loads(l) for l in fh if l.strip()]
    check("resume_guard shadow: removes as before, logs what it would keep",
          any(d.startswith("tmp задачи") for d in shadow)
          and any(r["event"] == "resume_guard" and r.get("would") == "keep" for r in logged))

    with patch.object(dc, "ASK_MIN", 1):
        asks = list(dc.sweep_jobs_tmp_ask(JobCtx(3 * H)))
        check("warm job: the rest is offered, ask tier only",
              [(i.sweep, i.tier, i.target) for i in asks] == [("jobs_tmp_ask", "ask", tmp)])
        check("ask size excludes the build cache", 0 < asks[0].size < dc.du(tmp))
        check("cold job is not offered (jobs_tmp handles it)", not list(dc.sweep_jobs_tmp_ask(JobCtx(9 * DAY))))
        busy_ctx = JobCtx(3 * H)
        busy_ctx.live = type("L", (QuietLive,), {"cmd_mentions": lambda self, n: "feed0002" in n})()
        check("job mentioned by a live process is not offered", not list(dc.sweep_jobs_tmp_ask(busy_ctx)))
        settle = JobCtx(30 * 60)
        check("job finished 30 min ago is not offered yet", not list(dc.sweep_jobs_tmp_ask(settle)))
        with patch.dict(dc.CFG, {"heuristics": {"resume_guard": "off"}}):
            check("resume_guard off: no ask items", not list(dc.sweep_jobs_tmp_ask(JobCtx(3 * H))))
    check("jobs_tmp_ask is a decision sweep", "jobs_tmp_ask" in dc.ASK_SWEEPS
          and any(s[0] == "jobs_tmp_ask" and s[1] == "ask" for s in dc.SWEEPS))
    title, explain, safe = dc._decision_text(asks[0], 5 * H)
    check("decision text says the conversation stays but files go",
          title == "Удалить файлы задачи?" and "Разговор сохранится" in safe and "feed0002" in explain)

    # deletion-time: drop_job_tmp re-checks warmth with a fresh index
    jobs_now = {"feed0002": {"dir": jt, "state": "done", "idle": 3 * H, "terminal": True, "alive": False,
                             "sessions": set(), "cwd": None}}
    with patch.object(dc, "load_jobs", return_value=jobs_now), patch.object(dc, "remove", side_effect=boom):
        check("drop_job_tmp: tmp of a warm job is skipped at deletion time",
              raises(dc.Skipped, lambda: dc.drop_job_tmp(JobCtx(3 * H), "feed0002", tmp)))
    removed = []
    with patch.object(dc, "load_jobs", return_value=jobs_now), patch.object(dc, "remove", side_effect=removed.append):
        dc.drop_job_tmp(JobCtx(3 * H), "feed0002", os.path.join(tmp, "DD"))
    check("drop_job_tmp: a build cache of the same job still goes", removed == [os.path.join(tmp, "DD")])

    # drop_warm_job_tmp re-checks before removing
    dc.DRY_RUN = False
    try:
        with patch.object(dc, "guard_live", return_value=QuietLive()), patch.object(dc, "remove", side_effect=boom):
            again = {"feed0002": dict(jobs_now["feed0002"], terminal=False)}
            with patch.object(dc, "load_jobs", return_value=again):
                check("approved files: job resumed -> skipped",
                      raises(dc.Skipped, lambda: dc.drop_warm_job_tmp("feed0002", tmp)))
            busy = type("L", (QuietLive,), {"cmd_mentions": lambda self, n: "feed0002" in n})()
            with patch.object(dc, "load_jobs", return_value=jobs_now), patch.object(dc, "guard_live", return_value=busy):
                check("approved files: a live process mentions the job -> skipped",
                      raises(dc.Skipped, lambda: dc.drop_warm_job_tmp("feed0002", tmp)))
        removed = []
        with patch.object(dc, "guard_live", return_value=QuietLive()), \
                patch.object(dc, "load_jobs", return_value=jobs_now), \
                patch.object(dc, "remove", side_effect=removed.append):
            dc.drop_warm_job_tmp("feed0002", tmp)
        check("approved files: the whole tmp (same object) goes through remove()", removed == [tmp])
    finally:
        dc.DRY_RUN = True

# ------------------------------------------------------------ worktrees
class WtCtx:
    def __init__(self, cache_idle, sessions, emergency=False):
        self.now = now
        self.cache_idle = cache_idle
        self.sessions = sessions
        self.emergency = emergency
        self.live = QuietLive()
        self.parallel = False


wt_x = os.path.join(box, "repo", ".claude", "worktrees", "x")
os.makedirs(wt_x)
warm_wt = {"ids": {}, "cwds": {os.path.realpath(wt_x): now - 3 * H}, "complete": True}
check("worktree_need: low disk shortens to 6 h without a session",
      dc.worktree_need(WtCtx(6 * H, cold_idx), wt_x) == 6 * H)
check("worktree_need: a session 3 h ago keeps the full day",
      dc.worktree_need(WtCtx(6 * H, warm_wt), wt_x) == DAY)
check("worktree_need: emergency still allows rebuildable caches",
      dc.worktree_need(WtCtx(2 * H, warm_wt, emergency=True), wt_x) == 2 * H)
old_wt = {"ids": {}, "cwds": {os.path.realpath(wt_x): now - 2 * DAY}, "complete": True}
check("worktree_need: session 2 days ago -> normal low-disk threshold",
      dc.worktree_need(WtCtx(6 * H, old_wt), wt_x) == 6 * H)
with patch.dict(dc.CFG, {"heuristics": {"resume_guard": "off"}}):
    check("worktree_need: resume_guard off", dc.worktree_need(WtCtx(6 * H, warm_wt), wt_x) == 6 * H)

# remove_if_worktree_idle re-checks edits outside the plan cache
dc.DRY_RUN = False
try:
    with patch.object(dc, "guard_live", return_value=QuietLive()), \
            patch.object(dc, "worktree_last_activity", return_value=now - DAY), \
            patch.object(dc, "worktree_last_edit", return_value=time.time() - 60), \
            patch.object(dc, "remove", side_effect=boom):
        check("deletion re-checks fresh edits when threshold < 1 day",
              raises(dc.Skipped, lambda: dc.remove_if_worktree_idle(os.path.join(wt_x, ".build"), wt_x, 6 * H)))
    with patch.object(dc, "guard_live", return_value=QuietLive()), \
            patch.object(dc, "worktree_last_activity", return_value=now - DAY), \
            patch.object(dc, "worktree_last_edit", return_value=None), \
            patch.object(dc, "remove", side_effect=boom):
        check("deletion: git did not answer -> skipped",
              raises(dc.Skipped, lambda: dc.remove_if_worktree_idle(os.path.join(wt_x, ".build"), wt_x, 6 * H)))
    removed = []
    with patch.object(dc, "guard_live", return_value=QuietLive()), \
            patch.object(dc, "worktree_last_activity", return_value=now - 2 * DAY), \
            patch.object(dc, "worktree_last_edit", side_effect=boom), \
            patch.object(dc, "remove", side_effect=removed.append):
        dc.remove_if_worktree_idle(os.path.join(wt_x, ".build"), wt_x, DAY)
    check("deletion with a full-day threshold does not need git status", removed == [os.path.join(wt_x, ".build")])
finally:
    dc.DRY_RUN = True

# real git fixture: landed / dirty-untracked-dir / warm session; probe cache
g = lambda *a: sp.run(["git", "-c", "maintenance.auto=false", "-c", "gc.auto=0",
                             "-c", "user.name=t", "-c", "user.email=t@t", *a], check=True, capture_output=True)
remote = os.path.join(box, "remote.git")
repo = os.path.join(box, "r")
g("init", "-q", "--bare", remote)
g("init", "-q", repo)
touch(os.path.join(repo, "README"))
g("-C", repo, "add", "-A"); g("-C", repo, "commit", "-qm", "init")
g("-C", repo, "remote", "add", "origin", remote); g("-C", repo, "push", "-q", "origin", "HEAD:main")
wts = {}
for name in ("landed", "warm", "untracked"):
    wts[name] = os.path.realpath(os.path.join(repo, ".claude", "worktrees", name))
    g("-C", repo, "worktree", "add", "-q", "-b", name, wts[name])
touch(os.path.join(wts["untracked"], "newdir", "deep", "file.txt"))
for w in wts.values():
    age_tree(w, now - 2 * DAY)
    gd = dc.git_dir(w)
    for f in ("index", "HEAD", "logs/HEAD"):
        if os.path.exists(os.path.join(gd, f)):
            os.utime(os.path.join(gd, f), (now - 2 * DAY,) * 2)

check("landed: untracked nested folder counts as dirty (normal mode)", dc.worktree_landed(wts["untracked"]) is False)
check("landed: clean pushed worktree", dc.worktree_landed(wts["landed"]) is True)

sess = {"ids": {}, "cwds": {wts["warm"]: now - 2 * H}, "complete": True}


class AskCtx:
    def __init__(self, parallel=False):
        self.now = now
        self.live = QuietLive()
        self.ask = True
        self.sessions = sess
        self.parallel = parallel


git_calls = []
real_run = dc.run


def counting_run(args, *a, **k):
    if args[:1] == ["git"]:
        git_calls.append(args)
    return real_run(args, *a, **k)


dc.reset_probes()
with patch.object(dc, "repo_roots", return_value=[os.path.realpath(repo)]), \
        patch.object(dc, "WORKTREE_ASK_MIN", 1), patch.object(dc, "run", side_effect=counting_run):
    targets = {i.target for i in dc.sweep_worktree_ask(AskCtx())}
    check("worktree_ask: landed worktree offered", wts["landed"] in targets)
    check("worktree_ask: worktree with a warm agent session is not offered", wts["warm"] not in targets)
    check("worktree_ask: untracked work is not offered", wts["untracked"] not in targets)
    first = len(git_calls)
    dc.save_probes()
    check("probe cache written to the state dir", os.path.isfile(dc.PROBE_CACHE))
    dc.reset_probes()   # a new run: memory empty, disk cache stays
    targets2 = {i.target for i in dc.sweep_worktree_ask(AskCtx())}
    check("second plan: same answer from the probe cache", targets2 == targets)
    check("second plan: no git calls for unchanged worktrees", len(git_calls) == first)
    # a change of the worktree stamps invalidates the cached answer
    touch(os.path.join(wts["landed"], "fresh-work.txt"))
    os.utime(wts["landed"], (now - 2 * DAY + 5,) * 2)
    dc.reset_probes()
    targets3 = {i.target for i in dc.sweep_worktree_ask(AskCtx())}
    check("changed worktree is re-checked with git and no longer offered", wts["landed"] not in targets3)
    with patch.object(dc, "PROBE_TTL", -1):
        dc.reset_probes()
        before = len(git_calls)
        list(dc.sweep_worktree_ask(AskCtx()))
        check("expired cache entries are not used", len(git_calls) > before)
    # parallel prefetch asks git for every candidate
    dc.reset_probes()
    seen = []
    real_probe = dc.worktree_probe
    with patch.object(dc, "PROBE_TTL", -1), \
            patch.object(dc, "worktree_probe", side_effect=lambda w, **k: (seen.append(w), real_probe(w, **k))[1]):
        list(dc.sweep_worktree_ask(AskCtx(parallel=True)))
    check("parallel prefetch probes each candidate", {wts["landed"], wts["untracked"]} <= set(seen))

# remove_worktree does not trust the cache: it calls git itself
dc.DRY_RUN = False
try:
    key = dc.canonical(wts["untracked"])
    dc.APPROVED_IDENTITIES = {key: dc.identity(os.lstat(wts["untracked"]))}
    dc._RUN_PROBES[wts["untracked"]] = {"stamps": dc.worktree_stamps(wts["untracked"]), "landed": True}
    with patch.object(dc, "guard_live", return_value=QuietLive()), patch.object(dc, "checked_run", side_effect=boom):
        check("remove_worktree re-checks git even if the plan cache said landed",
              raises(dc.Skipped, lambda: dc.remove_worktree(os.path.realpath(repo), wts["untracked"])))
finally:
    dc.DRY_RUN = True
    dc.APPROVED_IDENTITIES = None

# ------------------------------------------------------------ clean with a plan id: no full re-scan
captured = {}


def fake_collect(ctx, only=None, skip=None, quiet=False):
    captured["only"] = set(only or ())
    captured["keys"] = None if dc.APPROVED_KEYS is None else set(dc.APPROVED_KEYS)
    captured["wanted"] = (dc.wanted(jt), dc.wanted(os.path.join(box, "other")))
    return []


plan = {"items": [{"sweep": "jobs_tmp", "key": tmp, "description": "d"},
                  {"sweep": "sims", "key": "UDID-1", "description": "s"}]}
with patch.object(dc, "collect", side_effect=fake_collect):
    dc.collect_approved(object(), plan)
check("approved clean: only sweeps that have items in the plan", captured["only"] == {"jobs_tmp", "sims"})
check("approved clean: keys narrow the walk", dc.canonical(tmp) in captured["keys"] and "UDID-1" in captured["keys"])
check("approved clean: wanted() keeps parents of keys, drops the rest", captured["wanted"] == (True, False))
check("approved clean: narrowing is reset afterwards", dc.APPROVED_KEYS is None and dc.wanted("/anything"))
with patch.object(dc, "collect", side_effect=fake_collect):
    dc.collect_approved(object(), {"items": [{"sweep": "jobs_tmp", "description": "old plan without key"}]})
check("approved clean: old plans without keys are not narrowed", captured["keys"] is None)
with patch.object(dc, "collect", side_effect=boom):
    check("approved clean: empty plan does not scan at all", dc.collect_approved(object(), {"items": []}) == [])
with patch.object(dc, "collect", side_effect=fake_collect):
    dc.collect_approved(object(), plan, only={"sims"})
check("approved clean: --only still limits", captured["only"] == {"sims"})

# collect: with a time budget, costly sweeps run last
order = []
fake_sweeps = [(n, "safe", (lambda name: (lambda ctx: order.append(name) or iter(())))(n), f)
               for n, f in (("wt", {"costly"}), ("cheap1", set()), ("cheap2", set()))]


class OrderCtx:
    live = QuietLive()
    emergency = False
    deep = ask = True
    mode = "app"
    skipped, failed = [], []
    def __init__(self, deadline): self.deadline = deadline
    def out_of_time(self): return False


with patch.object(dc, "SWEEPS", fake_sweeps):
    dc.collect(OrderCtx(time.time() + 40), quiet=True)
    check("with a budget: costly sweeps last", order == ["cheap1", "cheap2", "wt"])
    order.clear()
    dc.collect(OrderCtx(None), quiet=True)
    check("without a budget: original order", order == ["wt", "cheap1", "cheap2"])

# ------------------------------------------------------------ background warm-up
state = {}
with patch.object(dc, "Ctx", side_effect=boom), patch.object(dc, "background_priority"):
    check("warm-up: disk ok -> nothing", dc.maybe_warm_plan(state, "ok", now) is False)
    with patch.object(dc, "app_in_use", return_value=False):
        check("warm-up: app not in use -> nothing", dc.maybe_warm_plan(state, "low", now) is False)
got = {}
with patch.object(dc, "app_in_use", return_value=True), patch.object(dc, "background_priority"), \
        patch.object(dc, "Ctx", side_effect=lambda mode, **k: got.update(mode=mode, **k) or object()), \
        patch.object(dc, "collect", side_effect=lambda ctx, only=None, **k: got.update(only=only) or []), \
        patch.object(dc, "remove", side_effect=boom), patch.object(dc, "run_clean", side_effect=boom):
    check("warm-up: runs when space is low and the app is used", dc.maybe_warm_plan(state, "low", now) is True)
    check("warm-up: only worktree probes, background mode",
          got.get("only") == {"worktree_caches", "worktree_ask"} and got.get("mode") == "warm")
    check("warm-up: not again within WARM_EVERY", dc.maybe_warm_plan(state, "low", now + 60) is False)
mark = dc.APP_PLAN_MARK
touch(mark, "")
check("app_in_use: plan mark from the last day", dc.app_in_use(time.time()))
os.utime(mark, (now - 2 * DAY,) * 2)
with patch.object(dc, "is_diskpulse_running", return_value=False):
    check("app_in_use: old mark and no heartbeat", not dc.app_in_use(time.time()))

sys.exit(check.done())
