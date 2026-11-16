# -*- coding: utf-8 -*-
"""arm.py task: pause, resume, prioritize, control.json, the agent inbox and the MCP tools.

Sandbox: own state in $TMPDIR. Every process signalled here is a dummy this test started
(python sleep trees under a sandbox `arm run`, and /bin/sh trees whose argv[0] is a
sandbox path named ffmpeg). Fake ffmpeg is used on purpose: the real DiskPulse on this Mac
neither counts nor throttles it, so the test never makes a real build wait. Real
SIGSTOP/SIGCONT are checked with `ps -o stat`. Everything started here is killed at the end.
"""
import json
import os
import signal
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
ENGINE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ENGINE)
from _engine import Checks  # noqa: E402

STATE = os.path.realpath(tempfile.mkdtemp(prefix="arm-control-"))
os.environ["DISKCARE_STATE_DIR"] = STATE
os.environ["DISKCARE_NO_THROTTLE"] = "1"
os.environ.pop("ARM_BYPASS", None)
for k in ("CLAUDE_SESSION_ID", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID"):
    os.environ.pop(k, None)
import arm  # noqa: E402
import diskcare as dc  # noqa: E402

assert arm.ARM_DIR.startswith(STATE) and dc.STATE_DIR == STATE
check = Checks()
PY = sys.executable
ARM = os.path.join(ENGINE, "arm.py")
BIN = os.path.join(STATE, "bin")
os.makedirs(BIN)
FFMPEG = os.path.join(BIN, "ffmpeg")
# The fake render must look like ffmpeg to the kernel too (activity.py reads process names, not
# only argv): an ad-hoc signed copy of bash named ffmpeg. Without codesign, argv[0] alone.
REAL_FFMPEG = False
try:
    import shutil
    shutil.copy("/bin/bash", FFMPEG)
    REAL_FFMPEG = subprocess.run(["codesign", "-s", "-", "-f", FFMPEG], capture_output=True).returncode == 0 \
        and subprocess.run([FFMPEG, "-c", "exit 0"], capture_output=True).returncode == 0
except OSError:
    pass
SLEEP = "import time; time.sleep(%d)"
started = []


def write_cfg(extra=None):
    cfg = {"adaptive": {"enabled": False}, "reserve_cores": -100000, "poll_s": 0.2,
           "pools": {"default": {"limit": 4, "min": 1, "max": 8}}}
    cfg.update(extra or {})
    with open(arm.CONFIG_FILE, "w") as fh:
        json.dump(cfg, fh)


def ps_stat(pid):
    out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout
    return out.strip()


def stopped(pid):
    return "T" in ps_stat(pid)


def tree(pid):
    """pid and its descendants; nothing for a missing pid (tree_pids(0) would be the whole machine)."""
    if not isinstance(pid, int) or pid <= 1 or pid in (os.getpid(), os.getppid()):
        return []
    return arm.tree_pids(pid)


def remember(pids):
    """Remember dummies by pid and start time: kill_all signals only those exact processes."""
    for pid in pids:
        if isinstance(pid, int) and pid > 1 and pid not in (os.getpid(), os.getppid()):
            start = dc.proc_start(pid)
            if start:
                started.append((pid, start))


def wait_for(cond, timeout=60.0, step=0.2):
    end = time.time() + timeout
    while time.time() < end:
        try:
            if cond():
                return True
        except Exception:
            pass
        time.sleep(step)
    return False


def child_env(session=None):
    env = dict(os.environ)
    if session:
        env["CLAUDE_SESSION_ID"] = session
    return env


def start_lease(session=None, secs=120, stderr=None):
    """start_lease_once, retried: on an overloaded Mac the scheduler lock can time out and the
    wrapper then runs without a lease (ARM fails open), which is not what this test is about."""
    for _ in range(3):
        p, lease = start_lease_once(session, secs, stderr)
        if lease:
            return p, lease
        p.kill()
        p.wait()
    return p, None


def start_lease_once(session=None, secs=120, stderr=None):
    """A sandbox `arm run` whose child is a python tree (child + grandchild sleeping)."""
    before = {l["id"] for l in arm.leases()}
    code = ("import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', %r]); time.sleep(%d)"
            % (SLEEP % secs, secs))
    p = subprocess.Popen([PY, ARM, "run", "--class", "default", "--", PY, "-c", code], env=child_env(session),
                         stdout=subprocess.DEVNULL, stderr=stderr or subprocess.DEVNULL)
    started.append(p)
    box = []

    def granted():
        new = [l for l in arm.leases() if l["id"] not in before and l.get("child_pid")]
        if new and len(tree(new[0]["child_pid"])) >= 2:
            box.append(new[0])
            return True
        return False
    wait_for(granted, 90)
    lease = box[0] if box else None
    if lease:
        remember(tree(lease["child_pid"]))
    return p, lease


def fake_ffmpeg(secs=120):
    """A /bin/sh tree that ps shows as `<sandbox>/ffmpeg …`: a render root this user owns."""
    p = subprocess.Popen([FFMPEG, "-c", f"{PY} -c '{SLEEP % secs}' & {PY} -c '{SLEEP % secs}' & wait"],
                         executable=FFMPEG if REAL_FFMPEG else "/bin/sh",
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    started.append(p)
    wait_for(lambda: len(tree(p.pid)) >= 3, 30)
    remember(tree(p.pid))
    start = dc.proc_start(p.pid)
    return p, f"proc:{p.pid}-{int(float(start))}"


def act(action, tid=None, **kw):
    kw.setdefault("by", "human")
    return arm.task_action(action, tid, **kw)


def shape_ok(r):
    return set(r) == {"ok", "id", "action", "text", "affected"} and isinstance(r["text"], str) and r["text"]


def kill_all():
    for x in list(started):   # children and grandchildren started since: theirs too, not orphans
        if hasattr(x, "pid") and x.poll() is None:
            remember(tree(x.pid))
    targets = []
    for x in started:
        if hasattr(x, "pid"):
            targets.append((x.pid, None))
        else:
            targets.append(x)
    for pid, start in targets:
        if pid <= 1 or pid in (os.getpid(), os.getppid()):
            continue
        if start is not None and dc.proc_start(pid) != start:
            continue   # gone, or the pid now belongs to someone else
        for sig in (signal.SIGCONT, signal.SIGKILL):
            try:
                os.kill(pid, sig)
            except OSError:
                pass
    for x in started:
        if hasattr(x, "wait"):
            try:
                x.wait(timeout=10)
            except Exception:
                pass
    started.clear()


# This Mac runs real builds and renders of other agents: the test sees and touches only its own
# dummies (and the sandbox queue), so a prioritise here can never pause someone else's work.
_real_collect = arm._World._collect


def _own_collect(self):
    mine = {x.pid for x in started if hasattr(x, "pid")} | {x[0] for x in started if isinstance(x, tuple)}
    return [t for t in _real_collect(self) if t["state"] == "queued" or t["pid"] in mine
            or mine & set(self.ancestors(t["pid"]))]


arm._World._collect = _own_collect

try:
    write_cfg()
    arm._ensure_dirs()

    # --- 1. refusals that never signal anything ------------------------------------------------
    r = act("pause", "session:claude:abc")
    check("session id: refused, never pausable", shape_ok(r) and not r["ok"] and "Сесси" in r["text"])
    r = act("pause", "garbage")
    check("bad id: refused with a reason", not r["ok"] and r["text"])
    dead = subprocess.Popen([PY, "-c", "pass"])
    dead.wait()
    r = act("pause", f"proc:{dead.pid}-{int(time.time())}")
    check("gone pid: refused, nothing done", not r["ok"] and "заверш" in r["text"])
    parent = os.getppid()   # the shell that runs this test: alive, ours, not a task
    r = act("pause", f"proc:{parent}-12345")
    check("reused pid (start differs): refused", not r["ok"] and "занят" in r["text"])
    r = act("pause", f"proc:{parent}-{int(float(dc.proc_start(parent)))}")
    check("a process that is not a task is refused", not r["ok"] and "не сборка" in r["text"] and not stopped(parent))

    # --- 2. pause / resume of a process task (render), real SIGSTOP/SIGCONT ---------------------
    p1, f1 = fake_ffmpeg()
    pids1 = tree(p1.pid)
    r = act("pause", f1, reason="проверка")
    check("pause proc: ok, shape, affected", shape_ok(r) and r["ok"] and r["affected"] == [f1])
    check("pause proc: the whole tree is stopped (ps stat T)", all(stopped(x) for x in pids1))
    ctl = arm.control_load()
    e = ctl["paused"].get(f1) or {}
    check("control.json: by, session, reason, ts, resumes, priority_for, pids with starts",
          e.get("by") == "human" and "session" in e and e.get("reason") == "проверка" and e.get("ts")
          and e.get("resumes") and "priority_for" in e
          and {x["pid"] for x in e.get("pids", [])} == set(pids1) and all(x.get("start") for x in e["pids"]))
    th = {x["pid"]: x for x in dc.load_throttle()}
    check("throttle.json: the same pause, marked hold (the disk queue leaves it alone)",
          th.get(p1.pid, {}).get("hold") is True)
    r = act("pause", f1)
    check("already paused: refused", not r["ok"] and "пауз" in r["text"])
    # The disk queue with plenty of space would resume its own pauses: not this one.
    rep = dc.throttle_tick(act=True, free=500 * dc.GB)
    check("throttle_tick does not undo a human/agent pause", rep.get("action") != "resume" and stopped(p1.pid))
    r = act("resume", f1)
    check("resume proc: ok, tree runs again", r["ok"] and not any(stopped(x) for x in pids1))
    check("resume: control.json no longer lists it", f1 not in arm.control_load()["paused"])
    r = act("resume", f1)
    check("resume of a running task: refused", not r["ok"] and "идёт" in r["text"])
    # A disk-queue pause: an agent may not lift it, the person may.
    dc.throttle_manual("pause", p1.pid, dc.proc_start(p1.pid), "ffmpeg", by="engine", extra_roots=[])
    r = act("resume", f1, by="agent", session="sess-X")
    check("agent cannot lift a DiskPulse disk pause", not r["ok"] and stopped(p1.pid))
    r = act("resume", f1, by="human")
    check("the person can", r["ok"] and not stopped(p1.pid))
    logged = [x for x in arm.read_tasks() if x.get("event") == "control"]
    check("every action is in tasks.jsonl as event control",
          [x["action"] for x in logged] == ["pause", "resume", "resume"] and all("ended" not in x for x in logged))
    check("control events are not counted as tasks by metrics", arm.metrics(1)["all"]["tasks"] == 0)

    # --- 3. ARM lease: slot released while paused, taken back on resume -----------------------
    write_cfg({"pools": {"default": {"limit": 1, "min": 1, "max": 8}}})
    err_a = open(os.path.join(STATE, "a.err"), "w+")
    pa, la = start_lease(session="sess-A", stderr=err_a)
    check("lease task A runs (child tree)", la is not None)
    if la:
        ida = "lease:" + la["id"]
        check("lease records the session of the agent that ran it", la.get("session") == "sess-A")
        pb = subprocess.Popen([PY, ARM, "run", "--class", "default", "--", PY, "-c", SLEEP % 120],
                              env=child_env("sess-B"), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        started.append(pb)
        check("B waits in the queue while A holds the only slot", wait_for(lambda: len(arm.tickets()) == 1, 30)
              and len(arm.leases()) == 1)
        r = act("pause", ida, by="agent", session="sess-Z", reason="освободить слот")
        check("pause lease A: ok, child tree stopped", r["ok"] and all(stopped(x) for x in tree(la["child_pid"])))
        check("wrapper of A is not stopped (it reports and forwards)", not stopped(pa.pid))
        # Only A's own lease: B may already have been admitted into the freed slot.
        occ = arm.occupancy(arm.load_config(), "default", [l for l in arm.leases() if l["id"] == la["id"]],
                            {}, time.time())
        check("paused A no longer counts in the pool", occ["managed"] == 0)
        check("B is admitted into the released slot", wait_for(lambda: len(arm.leases()) == 2 and not arm.tickets(), 60))
        lb = next((l for l in arm.leases() if l["id"] != la["id"]), None)
        if lb:
            remember(tree(lb.get("child_pid") or 0))
        check("A's wrapper printed one stderr line: stopped",
              wait_for(lambda: "приостановлена" in open(err_a.name).read(), 15))
        inbox = arm.inbox_list("sess-A")
        check("A's agent got an inbox message (paused by another agent)",
              len(inbox) == 1 and "приостановлена" in inbox[0]["text"] and not inbox[0]["read"])
        r = act("resume", ida, by="human")
        check("resume A: ok, tree runs", r["ok"] and not any(stopped(x) for x in tree(la["child_pid"])))
        occ = arm.occupancy(arm.load_config(), "default", arm.leases(), {}, time.time())
        check("resumed A takes its slot back at once (2 of limit 1: no new admission)", occ["managed"] == 2)
        d = arm.decide(arm.load_config(), "default", arm.snapshot(), arm.leases(), {}, cwd=STATE)
        check("a new task is queued, not admitted, after the resume", d["decision"] == arm.QUEUED)
        check("A's wrapper printed one stderr line: continued",
              wait_for(lambda: "продолжена" in open(err_a.name).read(), 15))
        check("A's agent was told about the resume too", len(arm.inbox_list("sess-A")) == 2)

        # --- 4. the hook delivers the inbox (at most 3, then "ещё N"), fast ---------------------
        for i in range(3):
            arm.inbox_post("sess-A", "pause", ida, f"DiskPulse: тест {i}")
        hook_in = json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Bash", "session_id": "sess-A",
                              "tool_input": {"command": "ls -la"}})
        t0 = time.perf_counter()
        code, out, errs = arm.hook(hook_in)
        ms = (time.perf_counter() - t0) * 1000
        msg = json.loads(out).get("systemMessage", "") if out else ""
        check(f"hook: light command delivers 3 messages + 'ещё N' ({ms:.0f} ms in process)",
              code == 0 and msg.count("\n") == 3 and "ещё 2 в arm.py inbox" in msg and ms < 300)
        code, out, errs = arm.hook(hook_in)
        msg2 = json.loads(out).get("systemMessage", "") if out else ""
        check("hook: next call delivers the remaining 2, then nothing",
              msg2.count("DiskPulse") == 2 and arm.hook(hook_in)[1] == "")
        check("inbox: all marked read", all(m["read"] for m in arm.inbox_list("sess-A")))
        quiet = json.dumps({"hook_event_name": "PreToolUse", "session_id": "sess-none",
                            "tool_input": {"command": "ls -la"}})
        best = 1e9
        for _ in range(3):
            t0 = time.perf_counter()
            rr = subprocess.run([PY, ARM, "hook"], input=quiet, capture_output=True, text=True, env=child_env())
            best = min(best, (time.perf_counter() - t0) * 1000)
        base = 1e9
        for _ in range(3):
            t0 = time.perf_counter()
            subprocess.run([PY, "-c", "import sys"], capture_output=True)
            base = min(base, (time.perf_counter() - t0) * 1000)
        load = os.getloadavg()[0]
        busy = load > 2 * (os.cpu_count() or 4)   # an overloaded Mac makes any absolute bound meaningless
        check(f"hook process for a light command stays light ({best:.0f} ms; bare interpreter {base:.0f} ms"
              + (f"; load {load:.0f}, bound not applied)" if busy else ")"),
              rr.returncode == 0 and rr.stdout == "" and (best < 400 or busy))
        r = subprocess.run([PY, ARM, "inbox", "--session", "sess-A", "--json"], capture_output=True, text=True,
                           env=child_env())
        check("arm.py inbox --json lists messages", r.returncode == 0 and len(json.loads(r.stdout)["messages"]) == 5)

    # --- 5. prioritize: competitors paused, resumed when the priority task ends ---------------
    kill_all()
    write_cfg({"pools": {"default": {"limit": 6, "min": 1, "max": 8}}})
    pc, lc = start_lease(session="sess-C")
    pd, ld = start_lease(session="sess-D")
    pt, lt = start_lease(session="sess-T", secs=40)
    check("three lease tasks run", all((lc, ld, lt)))
    if lc and ld and lt:
        idt, idc, idd = ("lease:" + l["id"] for l in (lt, lc, ld))
        r = act("prioritize", idt, by="agent", session="sess-T", reason="срочный релиз")
        check("prioritize: ok, the two competitors are affected",
              shape_ok(r) and r["ok"] and set(r["affected"]) == {idc, idd})
        check("prioritize: competitors' trees stopped, the priority task runs",
              all(stopped(x) for x in tree(lc["child_pid"]) + tree(ld["child_pid"])) and not stopped(lt["child_pid"]))
        ctl = arm.control_load()
        check("control.json: priority list and priority_for on each paused entry",
              ctl["priority"] == [idt] and all(ctl["paused"][x]["priority_for"] == idt for x in (idc, idd)))
        check("their agents were told why and when",
              any("«" in m["text"] and "после" in m["text"] for m in arm.inbox_list("sess-C")))
        check("auto-resume when the priority task ends (its wrapper's finish)",
              wait_for(lambda: not stopped(lc["child_pid"]) and not stopped(ld["child_pid"]), 90))
        check("control.json is empty again", wait_for(lambda: not os.path.exists(arm.CONTROL_FILE), 10))
        auto = [x for x in arm.read_tasks() if x.get("event") == "control" and x.get("by") == "auto"]
        check("auto-resumes logged once each, oldest first", [x["id"] for x in auto] == [idc, idd])

        # --- 6. prioritize timeout (priority_max_s) and --mine -----------------------------------
        write_cfg({"pools": {"default": {"limit": 6, "min": 1, "max": 8}}, "control": {"priority_max_s": 3}})
        os.environ["CLAUDE_SESSION_ID"] = "sess-D"
        r = arm.task_action("prioritize", mine=True, reason="мою вперёд")
        os.environ.pop("CLAUDE_SESSION_ID")
        if not (r["ok"] and r["id"] == idd):
            print("  prioritize --mine returned", r)
        check("prioritize --mine picks the caller's own task (by session)", r["ok"] and r["id"] == idd
              and idc in r["affected"] and stopped(lc["child_pid"]))
        check("before priority_max_s nothing resumes", arm.control_tick() == [] and stopped(lc["child_pid"]))
        time.sleep(3.2)
        arm.control_tick()   # the paused wrapper's own watch may get there first: either is fine
        timed = [x for x in arm.read_tasks() if x.get("event") == "control" and x.get("by") == "auto"
                 and x.get("id") == idc and "вышло" in (x.get("reason") or "")]
        check("after priority_max_s the paused task resumes by itself (once)",
              not stopped(lc["child_pid"]) and len(timed) == 1 and not os.path.exists(arm.CONTROL_FILE))
        check("its agent is told the time ran out",
              any("вышло" in m["text"] for m in arm.inbox_list("sess-C")))

    # --- 7. queued task moves to the head; agents' policy (rate, own, off) ---------------------
    kill_all()
    write_cfg({"pools": {"default": {"limit": 1, "min": 1, "max": 8}}})
    pq0, lq0 = start_lease(session="sess-Q0")
    q1 = subprocess.Popen([PY, ARM, "run", "--class", "default", "--", PY, "-c", SLEEP % 60],
                          env=child_env("sess-Q1"), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    started.append(q1)
    wait_for(lambda: len(arm.tickets()) == 1, 30)
    time.sleep(1.0)
    q2 = subprocess.Popen([PY, ARM, "run", "--class", "default", "--", PY, "-c", SLEEP % 60],
                          env=child_env("sess-Q2"), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    started.append(q2)
    wait_for(lambda: len(arm.tickets()) == 2, 30)
    tq = sorted(arm.tickets(), key=lambda t: t["enqueued"])
    if len(tq) == 2 and lq0:
        head0 = arm.queue_head(arm.load_config(), "default", tq, time.time())
        r = act("prioritize", "lease:" + tq[1]["id"])
        head1 = arm.queue_head(arm.load_config(), "default", arm.tickets(), time.time())
        check("prioritize a queued task: it becomes the head of its pool",
              r["ok"] and head0["id"] == tq[0]["id"] and head1["id"] == tq[1]["id"])
        check("the running competitor was paused, the prioritised waiter is admitted",
              ("lease:" + lq0["id"]) in r["affected"]
              and wait_for(lambda: any(l["id"] == tq[1]["id"] for l in arm.leases()), 60))
        lp = next((l for l in arm.leases() if l["id"] == tq[1]["id"]), None)
        if lp and lp.get("child_pid"):
            remember(tree(lp["child_pid"]))
        check("the overtaken waiter's agent is told", any("вперёд" in m["text"] for m in arm.inbox_list("sess-Q1")))
    else:
        check("queue set up (two waiters, one running)", False)

    # rate limit: 6 agent actions per 10 min per session, the 7th is refused
    p2, f2 = fake_ffmpeg()
    oks = [act("pause" if i % 2 == 0 else "resume", f2, by="agent", session="sess-R")["ok"] for i in range(6)]
    r7 = act("pause", f2, by="agent", session="sess-R")
    check("rate limit: 6 actions pass, the 7th is refused", all(oks) and not r7["ok"] and "6" in r7["text"])
    check("another agent session has its own budget", act("pause", f2, by="agent", session="sess-S")["ok"])
    check("the person is never rate-limited", act("resume", f2, by="human")["ok"])

    # own: an agent acts only on its own tasks
    write_cfg({"control": {"agents": "own"}})
    real_agent_of = arm._World.agent_of
    arm._World.agent_of = lambda self, pid: None   # every dummy here runs under this test's own agent
    try:
        r = act("pause", "lease:" + lq0["id"] if lq0 else f2, by="agent", session="sess-other")
        check("agents=own: another session's task is refused", not r["ok"] and "own" in r["text"])
        r = act("resume", "lease:" + lq0["id"] if lq0 else f2, by="agent", session="sess-Q0")
        check("agents=own: its own task is allowed", r["ok"])
    finally:
        arm._World.agent_of = real_agent_of
    write_cfg({"control": {"agents": "off"}})
    r = act("pause", f2, by="agent", session="sess-off")
    check("agents=off: refused, nothing stopped", not r["ok"] and "off" in r["text"] and not stopped(p2.pid))
    check("agents=off: the person still can", act("pause", f2, by="human")["ok"] and stopped(p2.pid))
    act("resume", f2, by="human")
    write_cfg()

    # --- 8. MCP tools --------------------------------------------------------------------------
    listed = arm.mcp_handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    names = {t["name"] for t in listed["result"]["tools"]}
    check("MCP lists arm_tasks, arm_pause, arm_resume, arm_prioritize",
          {"arm_tasks", "arm_pause", "arm_resume", "arm_prioritize"} <= names)
    desc = next(t for t in listed["result"]["tools"] if t["name"] == "arm_prioritize")["description"]
    check("arm_prioritize description maps «дай ход моей задаче» to mine: true",
          "дай ход моей" in desc and "mine: true" in desc)

    def call(name, args):
        resp = arm.mcp_handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                               "params": {"name": name, "arguments": args}})
        return json.loads(resp["result"]["content"][0]["text"])
    snap = call("arm_tasks", {})
    ids = [t["id"] for t in snap["tasks"]]
    check("arm_tasks: task shape with the fake render and its actions",
          f2 in ids and next(t for t in snap["tasks"] if t["id"] == f2)["actions"] == ["pause", "prioritize"]
          and next(t for t in snap["tasks"] if t["id"] == f2)["kind"] == "render")
    out = call("arm_pause", {"id": f2, "reason": "mcp"})
    check("arm_pause via MCP: ok and stopped", out["ok"] and stopped(p2.pid))
    snap = call("arm_tasks", {})
    t2 = next((t for t in snap["tasks"] if t["id"] == f2), {})
    check("arm_tasks shows who paused it and that resume is valid",
          t2.get("state") == "paused" and str(t2.get("paused_by", "")).startswith("agent:") and "resume" in t2["actions"])
    out = call("arm_resume", {"id": f2})
    check("arm_resume via MCP: ok and running", out["ok"] and not stopped(p2.pid))
    out = call("arm_pause", {"id": "session:claude:x"})
    check("arm_pause of a session via MCP: refused, not an error", out["ok"] is False and out["text"])

    # --- 9. hang watch leaves a paused command alone, integrate lines --------------------------
    class FakeChild:
        pid = os.getpid()
    hw = arm.HangWatch({"watchdog": {"min_s": 0, "idle_s": 0}}, FakeChild(), "x", time.time() - 9999,
                       cpu=lambda pid: 1.0, waiting=lambda: 3, say=lambda m: None, paused=lambda: True)
    check("HangWatch: a paused command is never called hung", hw.tick() is None and hw.tick() is None)
    pr = arm.integrate("claude", "print", path=os.path.join(STATE, "settings.json"))
    check("integrate adds the two task lines (list, prioritize --mine)",
          len(pr.get("instructions", [])) == 2 and "active" in pr["instructions"][0]
          and "prioritize --mine" in pr["instructions"][1])
finally:
    kill_all()

sys.exit(check.done())
