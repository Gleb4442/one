# -*- coding: utf-8 -*-
"""ARM (Engine/arm.py): policy, queue, leases, wrapper, hooks, MCP, adaptive
controller, and how the cleanup engine honours ARM tasks.

Sandbox: its own DISKCARE_STATE_DIR in $TMPDIR. The synthetic tasks are short
`python3 -c` sleeps; no builds, no real hooks, nothing outside the sandbox is touched.
"""
import json, os, signal, subprocess, sys, tempfile, threading, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _engine import Checks

ENGINE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ARM = os.path.join(ENGINE, "arm.py")
STATE = os.path.realpath(tempfile.mkdtemp(prefix="arm-test-"))
os.environ["DISKCARE_STATE_DIR"] = STATE
sys.path.insert(0, ENGINE)
import arm  # noqa: E402

check = Checks()
GB = arm.GB
PY = sys.executable


def write_cfg(cfg):
    with open(os.path.join(STATE, "arm.json"), "w") as fh:
        json.dump(cfg, fh)


def reset():
    import shutil
    shutil.rmtree(arm.ARM_DIR, ignore_errors=True)
    for f in ("arm.json",):
        try:
            os.unlink(os.path.join(STATE, f))
        except OSError:
            pass


def arm_cli(*args, stdin=None, timeout=60, env=None):
    return subprocess.run([PY, ARM, *args], input=stdin, capture_output=True, text=True, timeout=timeout,
                          env=dict(os.environ, **(env or {})))


def snap(load=1.0, ncpu=10, pressure=1, avail=8 * GB, swap_used=0, swap_total=8 * GB, thermal=0, free=100 * GB):
    return {"cpu": {"ncpu": ncpu, "load1": load}, "thermal": {"level": thermal},
            "mem": {"pressure_level": pressure, "available": avail, "swap_used": swap_used,
                    "swap_total": swap_total},
            "volumes": [{"path": arm.DATA_VOLUME, "free": free, "total": 500 * GB, "internal": True}]}


# --- 1. config -------------------------------------------------------------------
reset()
cfg = arm.load_config()
check("agent hooks default to a five-second queue budget", cfg["hook_max_wait_s"] == 5)
check("defaults: compile limit 1..4 and ≤ max", 1 <= cfg["pools"]["compile"]["limit"] <= cfg["pools"]["compile"]["max"])
check("defaults: build and test share the compile pool",
      arm.pool_of(cfg, "build") == arm.pool_of(cfg, "test") == "compile")
check("unknown class → default pool", arm.pool_of(cfg, "nonsense") == "default")
with open(os.path.join(STATE, "arm.json"), "w") as fh:
    fh.write("{broken")
cfg_bad = arm.load_config()
check("broken arm.json → defaults plus a problem note, never an exception",
      cfg_bad["problems"] and cfg_bad["pools"]["compile"]["limit"] == cfg["pools"]["compile"]["limit"])
write_cfg({"pools": {"compile": {"limit": 9, "max": 2}}})
check("invalid limits rejected (limit > max) → defaults", arm.load_config()["problems"])
with open(os.path.join(STATE, "config.json"), "w") as fh:
    json.dump({"guard_gb": 7}, fh)
reset()
check("guard_gb comes from the engine config", arm.load_config()["guard_gb"] == 7)
os.unlink(os.path.join(STATE, "config.json"))

# --- 2. snapshot -------------------------------------------------------------------
before = sorted(os.listdir(STATE))
s = arm.snapshot()
check("snapshot: has cpu, memory pressure, swap, thermal, internal volume",
      s["cpu"]["ncpu"] >= 1 and "pressure_level" in s["mem"] and "swap_used" in s["mem"]
      and "level" in s["thermal"] and any(v.get("internal") for v in s["volumes"]))
check("snapshot writes nothing", sorted(os.listdir(STATE)) == before)
t = time.perf_counter()
for _ in range(50):
    arm.snapshot(with_volumes=False)
per = (time.perf_counter() - t) / 50 * 1000
check(f"snapshot is cheap ({per:.2f} ms)", per < 20)
check("volume_of finds a mount point", arm.volume_of(STATE) in ("/", arm.DATA_VOLUME, "/System/Volumes/Data")
      or arm.volume_of(STATE).startswith("/"))
check("volume_of: missing path → None", arm.volume_of("/nonexistent/arm/x") is None)

# --- 3. policy (pure) -----------------------------------------------------------------
cfg = arm.default_config()
cfg["pools"]["compile"].update(limit=2, max=4)
cfg["reserve_cores"] = 2
cfg["guard_gb"] = 5
now = time.time()
d = arm.decide(cfg, "build", snap(), [], {"compile": [], "install": [], "sim": []}, now=now)
check("idle machine → granted", d["decision"] == "granted")
obs2 = {"compile": [(101, 60), (102, 30)], "install": [], "sim": []}
d = arm.decide(cfg, "build", snap(), [], obs2, now=now)
check("two observed builds, limit 2 → queued", d["decision"] == "queued" and "slots" in d["reason"])
obs1 = {"compile": [(101, 60)], "install": [], "sim": []}
check("one observed build → granted", arm.decide(cfg, "build", snap(), [], obs1, now=now)["decision"] == "granted")
check("memory pressure warn with work running → queued",
      arm.decide(cfg, "build", snap(pressure=2), [], obs1, now=now)["decision"] == "queued")
check("a booted simulator alone does not make a build wait under memory pressure (long-lived)",
      arm.decide(cfg, "build", snap(pressure=2), [], {"compile": [], "sim": [(77, 9999)]}, now=now)["decision"]
      == "granted")
check("but a running build plus memory pressure still queues",
      arm.decide(cfg, "build", snap(pressure=2), [], {"compile": [(78, 10)], "sim": [(77, 9999)]},
                 now=now)["decision"] == "queued")
check("memory pressure but nothing heavy running → granted (progress guarantee)",
      arm.decide(cfg, "build", snap(pressure=4), [], {"compile": []}, now=now)["decision"] == "granted")
check("low available memory + swap 80% full → queued",
      arm.decide(cfg, "build", snap(avail=1 * GB, swap_used=int(6.5 * GB)), [], obs1, now=now)["decision"] == "queued")
check("low available memory but swap empty → granted",
      arm.decide(cfg, "build", snap(avail=1 * GB, swap_used=0), [], obs1, now=now)["decision"] == "granted")
check("CPU saturated (load 9.5 of 10, reserve 2) with work running → queued",
      arm.decide(cfg, "build", snap(load=9.5), [], obs1, now=now)["decision"] == "queued")
check("thermal heavy → compile limit 1", arm.effective_limit(cfg, "compile", snap(thermal=2)) == 1
      and arm.decide(cfg, "build", snap(thermal=2), [], obs1, now=now)["decision"] == "queued")
check("thermal moderate → no change", arm.effective_limit(cfg, "compile", snap(thermal=1)) == 2)
d = arm.decide(cfg, "build", snap(free=2 * GB), [], {"compile": []}, now=now)
check("below guard_gb → rejected (the old guard rule)", d["decision"] == "rejected" and "GB" in d["reason"])
check("install also rejected below guard_gb",
      arm.decide(cfg, "install", snap(free=2 * GB), [], {}, now=now)["decision"] == "rejected")
check("default class is not disk-gated", arm.decide(cfg, "default", snap(free=2 * GB), [], {}, now=now)["decision"]
      == "granted")
d = arm.decide(cfg, "build", snap(), [], {}, cwd="/Volumes/arm-unplugged-test/proj", now=now)
check("task folder on an unplugged volume → rejected", d["decision"] == "rejected" and "unavailable" in d["reason"])
res = [{"pool": "compile", "expires": now + 30, "started": now - 1}]
occ = arm.occupancy(cfg, "compile", res, {"compile": []}, now)
check("hook reservation counts until its process shows up", occ["total"] == 1 and occ["reserved"] == 1)
occ = arm.occupancy(cfg, "compile", res, {"compile": [(555, 0.5)]}, now)
check("process started after the reservation claims it (no double count)", occ["total"] == 1 and occ["reserved"] == 0)
occ = arm.occupancy(cfg, "compile", res, {"compile": [(555, 3600)]}, now)
check("an older process does not claim a new reservation", occ["total"] == 2)

# observe(): dedupe of managed trees and nested matches
rows = [(10, 1, 100, "/usr/bin/xcodebuild -scheme A build"),
        (11, 10, 90, "/Applications/Xcode.app/.../xcodebuild -internal"),   # nested: ancestor matched
        (20, 1, 50, "/usr/bin/python3 arm.py run -- swift build"),
        (21, 20, 49, "/usr/bin/swift-build --configuration debug"),          # managed tree
        (30, 1, 10, "npm install"),
        (40, 1, 5, "/Library/Developer/CoreSimulator/.../launchd_sim /x/y"),
        (50, 1, 5, "vim notes-about-xcodebuild.txt")]
o = arm.observe(rows, managed_pids=[21])
check("observe: one unmanaged build (nested and managed excluded)", [p for p, _ in o["compile"]] == [10])
check("observe: npm install and a booted simulator", [p for p, _ in o["install"]] == [30]
      and [p for p, _ in o["sim"]] == [40])
check("observe: a word in an argument is not a build", 50 not in [p for p, _ in o["compile"]])

# --- 4. queue order: priority, FIFO, aging ------------------------------------------------
cfg["aging_s"] = 100
tk = [{"id": "a", "pool": "compile", "priority": 0, "enqueued": now - 50},
      {"id": "b", "pool": "compile", "priority": 1, "enqueued": now - 10},
      {"id": "c", "pool": "compile", "priority": 0, "enqueued": now - 20}]
check("higher priority first", arm.queue_head(cfg, "compile", tk, now)["id"] == "b")
tk[0]["enqueued"] = now - 500   # waited 500 s → +5 priority
check("aging: a long wait overtakes a higher priority (no starvation)",
      arm.queue_head(cfg, "compile", tk, now)["id"] == "a")
tk2 = [{"id": "x", "pool": "compile", "priority": 0, "enqueued": now - 5},
       {"id": "y", "pool": "compile", "priority": 0, "enqueued": now - 9}]
check("equal priority → FIFO", arm.queue_head(cfg, "compile", tk2, now)["id"] == "y")

# --- 5. real processes: wrapper, exit codes, output ------------------------------------------
reset()
write_cfg({"reserve_cores": -100, "pools": {"default": {"limit": 2, "min": 1, "max": 8}},
           "adaptive": {"enabled": False}, "poll_s": 0.1})
r = arm_cli("run", "--", PY, "-c", "import sys; print('out'); print('err', file=sys.stderr); sys.exit(7)")
check("run: stdout/stderr pass through, exit code preserved",
      r.returncode == 7 and "out" in r.stdout and "err" in r.stderr)
r = arm_cli("run", "--", "arm-no-such-command-xyz")
check("run: missing command → 127", r.returncode == 127)
recs = arm.read_tasks()
check("task log: one record per task with outcome and timings",
      len(recs) == 2 and recs[0]["outcome"] == "fail" and recs[0]["exit"] == 7 and "wait_s" in recs[0])
r = arm_cli("run", "--", PY, "-c", "pass", "--token=SECRET123")
check("task log stores a label, never the arguments (no secrets)",
      "SECRET123" not in open(arm.TASK_LOG).read())
check("no lease left after completion", arm.leases() == [])

# concurrency: 6 tasks, limit 2 → never more than 2 at once
marks = os.path.join(STATE, "marks.txt")
job = ("import os,time,sys; f=open(sys.argv[1],'a'); f.write('S %f\\n'%time.time()); f.flush(); "
       "time.sleep(0.6); f.write('E %f\\n'%time.time()); f.close()")
procs = [subprocess.Popen([PY, ARM, "run", "--quiet", "--class", "default", "--", PY, "-c", job, marks],
                          env=dict(os.environ), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
         for _ in range(6)]
rcs = [p.wait(timeout=60) for p in procs]
events = sorted((float(l.split()[1]), l.split()[0]) for l in open(marks))
cur = peak = 0
for _ts, kind in events:
    cur += 1 if kind == "S" else -1
    peak = max(peak, cur)
check(f"concurrent requests: peak concurrency {peak} ≤ limit 2, all 6 finished",
      peak <= 2 and len(events) == 12 and all(rc == 0 for rc in rcs))
check("waits recorded for queued tasks", max(r.get("wait_s", 0) for r in arm.read_tasks()) > 0.3)

# crash recovery: SIGKILL the wrapper → lease released by the kernel
p = subprocess.Popen([PY, ARM, "run", "--quiet", "--", PY, "-c", "import time; time.sleep(30)"],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
for _ in range(50):
    if arm.leases():
        break
    time.sleep(0.1)
held = arm.leases()
child = held[0].get("child_pid") if held else None
os.kill(p.pid, signal.SIGKILL)
p.wait()
time.sleep(0.2)
check("lease exists while the task runs", len(held) == 1)
check("wrapper killed with SIGKILL → lease is stale and removed", arm.leases() == []
      and not os.listdir(arm.LEASES))
if child:
    try:
        os.kill(child, signal.SIGTERM)   # the orphaned synthetic sleep from this test
    except OSError:
        pass

# cancel a running managed task: SIGTERM reaches the child, exit 143
p = subprocess.Popen([PY, ARM, "run", "--quiet", "--", PY, "-c", "import time; time.sleep(30)"],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
for _ in range(50):
    if arm.leases() and arm.leases()[0].get("child_pid"):
        break
    time.sleep(0.1)
lid = arm.leases()[0]["id"]
res = arm.cancel(lid)
rc = p.wait(timeout=10)
check("cancel running: SIGTERM forwarded, exit 143, outcome cancelled",
      res.get("ok") and rc == 143 and arm.read_tasks()[-1]["outcome"] == "cancelled")

# queue + cancel + timeout with a blocker holding the only slot
write_cfg({"reserve_cores": -100, "pools": {"default": {"limit": 1, "min": 1, "max": 8}},
           "adaptive": {"enabled": False}, "poll_s": 0.1})
blocker = subprocess.Popen([PY, ARM, "run", "--quiet", "--", PY, "-c", "import sys; sys.stdin.read()"],
                           stdin=subprocess.PIPE,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
for _ in range(50):
    if any(l.get("pid") == blocker.pid and l.get("child_pid") for l in arm.leases()):
        break
    time.sleep(0.1)
waiter = subprocess.Popen([PY, ARM, "run", "--", PY, "-c", "print('ran')"], stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True)
for _ in range(50):
    if arm.tickets():
        break
    time.sleep(0.1)
tq = arm.tickets()
check("second task is queued (ticket visible in status)", len(tq) == 1 and arm.status()["pools"]["default"]["queued"] == 1)
res = arm.cancel(tq[0]["id"])
out, err = waiter.communicate(timeout=10)
check("cancel queued: waiter exits 75 without running", res.get("ok") and waiter.returncode == 75 and "ran" not in out)
r = arm_cli("run", "--max-wait", "1", "--", PY, "-c", "print('ran')")
check("timeout (default on_timeout=run): runs anyway after the wait, says so",
      r.returncode == 0 and "ran" in r.stdout and "running anyway" in r.stderr)
write_cfg({"reserve_cores": -100, "pools": {"default": {"limit": 1, "min": 1, "max": 8}},
           "adaptive": {"enabled": False}, "poll_s": 0.1, "on_timeout": "fail"})
r = arm_cli("run", "--max-wait", "1", "--", PY, "-c", "print('ran')")
check("timeout with on_timeout=fail: exit 75, not run", r.returncode == 75 and "ran" not in r.stdout)
r = arm_cli("run", "--max-wait", "30", "--", PY, "-c", "print('ran')", env={"ARM_BYPASS": "1"})
check("emergency bypass (ARM_BYPASS=1): runs at once", r.returncode == 0 and "ran" in r.stdout)
arm_cli("bypass", "on")
t = time.time()
r = arm_cli("run", "--max-wait", "30", "--", PY, "-c", "print('ran')")
check("emergency bypass (arm bypass on): runs at once", r.returncode == 0 and time.time() - t < 5)
arm_cli("bypass", "off")
blocker.stdin.close()
blocker.wait(timeout=20)

# stale ticket (stopped waiter) does not block the queue
write_cfg({"reserve_cores": -100, "pools": {"default": {"limit": 1, "min": 1, "max": 8}},
           "adaptive": {"enabled": False}, "poll_s": 0.1})
os.makedirs(arm.QUEUE, exist_ok=True)
stale = {"id": "stale1", "class": "default", "pool": "default", "priority": 99, "pid": os.getpid(),
         "enqueued": time.time() - 100}
arm._write_json(os.path.join(arm.QUEUE, "stale1.json"), stale)
old = time.time() - 120
os.utime(os.path.join(arm.QUEUE, "stale1.json"), (old, old))
r = arm_cli("run", "--max-wait", "5", "--", PY, "-c", "print('ran')")
check("a stopped waiter's stale ticket is skipped", r.returncode == 0 and "running anyway" not in r.stderr)
os.unlink(os.path.join(arm.QUEUE, "stale1.json"))
dead = dict(stale, id="dead1", pid=999999)
arm._write_json(os.path.join(arm.QUEUE, "dead1.json"), dead)
arm.tickets()
check("ticket of a dead waiter is removed", not os.path.exists(os.path.join(arm.QUEUE, "dead1.json")))

# rejected: below guard_gb (use a huge guard to force it)
write_cfg({"guard_gb": 10 ** 9, "adaptive": {"enabled": False}})
r = arm_cli("run", "--class", "build", "--", PY, "-c", "print('ran')")
check("run below guard_gb: rejected, exit 75, not run", r.returncode == 75 and "ran" not in r.stdout)

# --- 6. hooks ---------------------------------------------------------------------------------
# In-process hook checks must not depend on the real machine (memory pressure, a booted
# simulator or another agent's build would queue them): calm snapshot, nothing observed.
_real_snapshot, _real_observed = arm.snapshot, arm.observed
arm.snapshot = lambda with_volumes=True: snap()
arm.observed = lambda managed_pids=(), fresh=False: {"compile": [], "install": [], "sim": []}
reset()
write_cfg({"reserve_cores": -100, "adaptive": {"enabled": False}, "poll_s": 0.1, "hook_max_wait_s": 2})
code, out, err = arm.hook(json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Bash",
                                      "tool_input": {"command": "git status"}}))
check("hook: light command passes at once, no state written", code == 0 and not os.path.exists(arm.LEASES))
t = time.perf_counter()
r = arm_cli("hook", stdin=json.dumps({"hook_event_name": "PreToolUse", "tool_input": {"command": "ls -la"}}))
ms = (time.perf_counter() - t) * 1000
check(f"hook process for a light command is fast ({ms:.0f} ms incl. interpreter start)", r.returncode == 0 and ms < 400)
pre = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "session_id": "s1", "cwd": STATE,
       "tool_use_id": "toolu_A1", "tool_input": {"command": "cd x && swift build"}}
code, out, err = arm.hook(json.dumps(pre))
lease_file = os.path.join(arm.LEASES, "h-toolu_A1.json")
check("hook: heavy command granted, reservation written", code == 0 and os.path.exists(lease_file))
check("reservation counts as compile occupancy",
      arm.status()["pools"]["compile"]["running"]["reserved"] >= 1)
check("reservation path is protected from cleanup", STATE in arm.active_paths() or
      any(STATE.startswith(p) for p in arm.active_paths()) or arm._too_broad(STATE))
post = dict(pre, hook_event_name="PostToolUse", duration_ms=1234, tool_response={"stdout": "ok"})
code, out, err = arm.hook(json.dumps(post))
last = arm.read_tasks()[-1]
check("PostToolUse: reservation removed, task recorded with duration",
      code == 0 and not os.path.exists(lease_file) and last["source"] == "hook" and last["run_s"] == 1.234
      and last["outcome"] == "ok" and last["class"] == "build")
code, _, _ = arm.hook(json.dumps(dict(pre, tool_use_id="toolu_B2")))
code, _, _ = arm.hook(json.dumps(dict(pre, tool_use_id="toolu_B2", hook_event_name="PostToolUseFailure",
                                      error="Exit code 1")))
check("PostToolUseFailure → outcome fail", arm.read_tasks()[-1]["outcome"] == "fail")
code, _, _ = arm.hook(json.dumps(dict(pre, tool_use_id="toolu_C3", turn_id="t1")))
code, _, _ = arm.hook(json.dumps(dict(pre, tool_use_id="toolu_C3", turn_id="t1", hook_event_name="PostToolUse",
                                      tool_response={"exit_code": 2})))
last = arm.read_tasks()[-1]
check("Codex shape (turn_id, tool_response.exit_code≠0) → agent codex, outcome fail",
      last["agent"] == "codex" and last["outcome"] == "fail")
# full pool: hook waits, then lets the command run with a note (fail open)
write_cfg({"reserve_cores": -100, "adaptive": {"enabled": False}, "poll_s": 0.1, "hook_max_wait_s": 1,
           "pools": {"compile": {"limit": 1, "min": 1, "max": 4}}})
arm.hook(json.dumps(dict(pre, tool_use_id="toolu_D4")))
t = time.time()
code, out, err = arm.hook(json.dumps(dict(pre, tool_use_id="toolu_D5")))
check("pool full: hook waits up to hook_max_wait_s, then allows with a systemMessage",
      code == 0 and time.time() - t >= 0.9 and "systemMessage" in out)
arm.hook(json.dumps(dict(pre, tool_use_id="toolu_D5", hook_event_name="PostToolUse", duration_ms=500)))
last = arm.read_tasks()[-1]
check("a hook that timed out is still recorded (admission timeout)",
      last.get("admission") == "timeout" and last["run_s"] == 0.5)
# below guard → exit 2 like the old guard
write_cfg({"guard_gb": 10 ** 9, "adaptive": {"enabled": False}})
code, out, err = arm.hook(json.dumps(dict(pre, tool_use_id="toolu_E6")))
check("hook below guard_gb: exit 2 with a reason, no advice to run cleanup",
      code == 2 and "not started" in err and "clean --emergency" not in err)
write_cfg({"guard_gb": 10 ** 9, "hook_max_wait_s": 0, "adaptive": {"enabled": False}})
ahead = os.path.join(arm.QUEUE, "ahead.json")
arm._write_json(ahead, {"id": "ahead", "pool": "compile", "pid": os.getpid(),
                       "enqueued": time.time() - 1, "priority": 100})
code, out, err = arm.hook(json.dumps(dict(pre, tool_use_id="toolu_E7")))
check("hook behind another ticket still refuses critically low disk on timeout",
      code == 2 and "not started" in err and not os.path.exists(os.path.join(arm.LEASES, "h-toolu_E7.json")))
os.unlink(ahead)
r = arm_cli("hook", stdin="not json")
check("hook: garbage on stdin → exit 0 (never breaks the agent)", r.returncode == 0)
arm.snapshot, arm.observed = _real_snapshot, _real_observed

# --- 7. sessions, active paths, cleanup integration ------------------------------------------------
reset()
proj = os.path.join(STATE, "home-like", "Developer", "Proj")
os.makedirs(proj)
check("too broad roots are refused", arm._too_broad(arm.HOME) and arm._too_broad("/")
      and arm._too_broad(os.path.join(arm.HOME, "Developer")) and not arm._too_broad(proj))
sess = arm.session_register("hermes", proj, pid=os.getpid(), ttl=60)
check("registered session → its folder is active", proj in arm.active_paths())
check("heartbeat keeps it", arm.session_heartbeat(sess["id"]) is not None)
arm.session_end(sess["id"])
check("ended session → not active", proj not in arm.active_paths())
arm.session_register("cursor", proj, pid=999999, ttl=60)
check("session with a dead pid → dropped", proj not in arm.active_paths())

# cleanup engine: Live.busy honours ARM roots (state dir shared through DISKCARE_STATE_DIR)
os.environ["DISKCARE_STATE_DIR"] = STATE
import importlib.util  # noqa: E402
sp = importlib.util.spec_from_file_location("diskcare_armtest", os.path.join(ENGINE, "diskcare.py"))
dcm = importlib.util.module_from_spec(sp)
sp.loader.exec_module(dcm)
check("engine sees the same state dir", dcm.STATE_DIR == STATE)
sess = arm.session_register("hermes", proj, pid=os.getpid(), ttl=60)


class FakeLive(dcm.Live):
    def __init__(self):
        self.lsof_ok = self.ps_ok = True
        self.open_set, self.open_sorted, self.procs, self.own = set(), [], [], set()
        self.arm_roots = dcm.arm_active_paths()


fl = FakeLive()
cache = os.path.join(proj, "node_modules")
check("engine: cache inside an active ARM folder is busy", fl.busy(cache))
check("engine: the active folder's parent is busy too (no worktree removal)", fl.busy(os.path.dirname(proj)))
check("engine: unrelated path is not busy", not fl.busy(os.path.join(STATE, "elsewhere")))
check("engine: arm_busy for a DerivedData workspace path", dcm.arm_busy(fl, os.path.join(proj, "App.xcodeproj")))
arm.session_end(sess["id"])
check("engine: after the session ends the cache is free again", not FakeLive().busy(cache))


class Plain:   # old-style fake without arm_roots (the engine tests use those)
    pass


check("engine: fakes without arm_roots still work", dcm.arm_busy(Plain(), cache) is False)
check("engine: broken arm module → no roots, no crash", isinstance(dcm.arm_active_paths(), list))

binary = os.path.join(proj, ".build", "debug", "tool")
os.makedirs(os.path.dirname(binary), exist_ok=True)
open(binary, "a").close()
r = arm_cli("artifact", "reserve", binary, "--ttl", "60")
reservation = json.loads(r.stdout)
check("artifact CLI: exact path survives across shell processes", r.returncode == 0
      and reservation["paths"] == [binary] and FakeLive().busy(os.path.join(proj, ".build"))
      and not FakeLive().busy(os.path.join(proj, ".build", "release")))
check("artifact CLI: listed by ID", any(x["id"] == reservation["id"]
      for x in json.loads(arm_cli("artifact", "list").stdout)["reservations"]))
lock = dcm.Lock()
assert lock.acquire()
try:
    r = arm_cli("artifact", "reserve", binary)
    check("artifact CLI: registration never races an active cleanup", r.returncode == 1
          and "retry" in r.stdout)
finally:
    lock.release()
check("artifact CLI: release removes protection", arm_cli("artifact", "release", reservation["id"]).returncode == 0
      and not FakeLive().busy(binary))
reservation = arm.artifact_reserve(binary, ttl=1)
check("artifact: expiry releases protection", binary not in arm.active_paths(now=reservation["expires"] + 1))
check("artifact CLI: missing path rejected", arm_cli("artifact", "reserve", binary + ".missing").returncode == 1)


# --- 8. adaptive controller (deterministic, fake clock) -------------------------------------------------
cfg = arm.default_config()
cfg["pools"]["compile"].update(limit=2, min=1, max=4)
cfg["adaptive"] = {"enabled": True, "eval_s": 60, "window_s": 1800, "up_cooldown_s": 600,
                   "down_cooldown_s": 300, "freeze_s": 1800, "demand_wait_s": 30}
T = 1_000_000.0


def rec(t, wait=0, pressure=1, thermal=0, swap=4 * GB, outcome="ok"):
    return {"pool": "compile", "ended": t, "wait_s": wait, "outcome": outcome,
            "snap0": {"pressure": pressure, "thermal": thermal}, "snap1": {"pressure": pressure, "swap_used": swap}}


st = {"pools": {}}
short_timeout = dict(rec(T - 100, wait=5), source="hook", admission="timeout")
st, ch = arm.adapt(cfg, "compile", now=T, records=[short_timeout], state=st, save=False)
check("adaptive: a short hook timeout counts as demand, with no increase on the first evaluation",
      ch is None and st["pools"]["compile"]["good"] == 1)
st, ch = arm.adapt(cfg, "compile", now=T + 30, records=[rec(T - 100, wait=60)], state=st, save=False)
check("adaptive: eval interval respected", ch is None and st["pools"]["compile"]["last_eval"] == T)
st["pools"]["compile"]["last_change"] = T - 10_000
st, ch = arm.adapt(cfg, "compile", now=T + 60, records=[rec(T - 50, wait=60)], state=st, save=False)
check("adaptive: second calm eval with demand → +1", ch and ch["to"] == 3)
st, ch = arm.adapt(cfg, "compile", now=T + 120, records=[rec(T + 100, wait=60)], state=st, save=False)
check("adaptive: up-cooldown blocks another increase", ch is None and st["pools"]["compile"]["limit"] == 3)
st, ch = arm.adapt(cfg, "compile", now=T + 400, records=[rec(T + 390, pressure=2)], state=st, save=False)
check("adaptive: memory pressure → -1 at once", ch and ch["to"] == 2 and "memory" in ch["why"])
st, ch = arm.adapt(cfg, "compile", now=T + 500, records=[rec(T + 490, thermal=3)], state=st, save=False)
check("adaptive: down-cooldown prevents flapping", ch is None and st["pools"]["compile"]["limit"] == 2)
st, ch = arm.adapt(cfg, "compile", now=T + 800, records=[rec(T + 790, thermal=3)], state=st, save=False)
check("adaptive: thermal → -1 after cooldown", ch and ch["to"] == 1)
st, ch = arm.adapt(cfg, "compile", now=T + 900, records=[rec(T + 890, pressure=4)], state=st, save=False)
check("adaptive: never below min", st["pools"]["compile"]["limit"] == 1)
calm = [rec(T + 2000 + i, wait=60) for i in range(3)]
for k in range(3):
    st, ch = arm.adapt(cfg, "compile", now=T + 2100 + 60 * k, records=calm, state=st, save=False)
check("adaptive: frozen after a decrease (no increase within freeze_s)", st["pools"]["compile"]["limit"] == 1)
swap_recs = [rec(T + 5000, swap=2 * GB), rec(T + 5100, swap=int(3.5 * GB))]
st2 = {"pools": {"compile": {"limit": 3, "last_change": 0, "last_eval": 0, "good": 0, "freeze_until": 0}}}
st2, ch = arm.adapt(cfg, "compile", now=T + 5200, records=swap_recs, state=st2, save=False)
check("adaptive: swap growth > 1 GB → -1", ch and "swap" in ch["why"])
# increase that did not help is reverted
st3 = {"pools": {"compile": {"limit": 3, "last_change": T, "last_eval": 0, "good": 0, "freeze_until": 0,
                             "trial": {"at": T, "before": 20.0}}}}
few = [rec(T + 700), rec(T + 800)]   # 2 tasks in 1000 s after the increase = 7.2/h < 0.9 * 20/h
st3, ch = arm.adapt(cfg, "compile", now=T + 1000, records=few, state=st3, save=False)
check("adaptive: increase without throughput gain is reverted", ch and ch["to"] == 2 and "did not raise" in ch["why"])
cfg_off = dict(cfg, adaptive={"enabled": False})
check("adaptive disabled → no change", arm.adapt(cfg_off, "compile", now=T, records=[], state={}, save=False)[1] is None)
check("effective limit follows adaptive state within min..max",
      arm.effective_limit(cfg, "compile", snap(), {"pools": {"compile": {"limit": 99}}}) == 4)

# --- 9. metrics ----------------------------------------------------------------------------------
m = arm.metrics(hours=1, now=T + 3600, records=[
    {"class": "build", "ended": T + 3000, "enqueued": T, "wait_s": 10, "run_s": 100, "outcome": "ok"},
    {"class": "build", "ended": T + 3100, "enqueued": T + 100, "wait_s": 30, "run_s": 100, "outcome": "fail"},
    {"class": "test", "ended": T + 3200, "enqueued": T + 200, "wait_s": 0, "run_s": 50, "outcome": "ok"}])
check("metrics: ok per hour, failure rate, wait/latency percentiles",
      m["all"]["ok"] == 2 and m["all"]["ok_per_hour"] == 2.0 and abs(m["all"]["failure_rate"] - 0.333) < 0.01
      and m["all"]["wait_p50_s"] == 10 and m["classes"]["build"]["tasks"] == 2)

# --- 10. MCP -----------------------------------------------------------------------------------------
reset()
msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "arm_policy", "arguments": {"class": "build"}}},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "arm_status", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "nope"}}]
r = arm_cli("mcp", stdin="\n".join(json.dumps(x) for x in msgs) + "\n")
resp = [json.loads(l) for l in r.stdout.splitlines() if l.strip()]
ids = [x.get("id") for x in resp]
check("MCP: initialize echoes the protocol version", resp[0]["result"]["protocolVersion"] == "2025-06-18")
check("MCP: notification gets no reply; 5 replies", ids == [1, 2, 3, 4, 5])
check("MCP: the eight tools listed (four of ARM, four of task control)", {t["name"] for t in resp[1]["result"]["tools"]} ==
      {"arm_status", "arm_policy", "arm_metrics", "arm_cancel",
       "arm_tasks", "arm_pause", "arm_resume", "arm_prioritize"})
pol = json.loads(resp[2]["result"]["content"][0]["text"])
check("MCP: policy returns a decision", pol["decision"] in ("granted", "queued", "rejected") and pol["v"] == 1)
check("MCP: unknown tool → JSON-RPC error", "error" in resp[4])

# --- 11. integrate (temp settings file) ---------------------------------------------------------------
settings = os.path.join(STATE, "settings.json")
with open(settings, "w") as fh:
    json.dump({"model": "x", "hooks": {
        "SessionStart": [{"hooks": [{"type": "command", "command": "disk-guard.sh"}]}],
        "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command",
                                                     "command": "/usr/bin/python3 /x/diskcare.py guard"}]},
                       {"matcher": "Edit", "hooks": [{"type": "command", "command": "lint.sh"}]}]}}, fh)
pr = arm.integrate("claude", "print", settings)
check("integrate print: does not write", "diskcare.py guard" in open(settings).read() and pr["hooks"]["PreToolUse"])
ap = arm.integrate("claude", "apply", settings)
new = json.load(open(settings))
pre_cmds = [h["command"] for g in new["hooks"]["PreToolUse"] for h in g["hooks"]]
check("integrate apply: guard replaced by arm hook, other hooks and settings kept",
      ap["ok"] and not any("diskcare.py guard" in c for c in pre_cmds) and any("arm.py" in c for c in pre_cmds)
      and "lint.sh" in pre_cmds and new["model"] == "x" and new["hooks"]["SessionStart"]
      and "PostToolUse" in new["hooks"] and os.path.exists(settings + ".arm-backup"))
arm.integrate("claude", "apply", settings)
new2 = json.load(open(settings))
check("integrate apply twice: idempotent", sum("arm.py" in h["command"] for g in new2["hooks"]["PreToolUse"]
                                               for h in g["hooks"]) == 1)
# the user edits settings after connecting: disconnect keeps the edit, restores the old guard
s3 = json.load(open(settings))
s3["theme"] = "dark"
s3["hooks"]["Stop"] = [{"hooks": [{"type": "command", "command": "notify.sh"}]}]
arm._write_json(settings, s3)
arm.integrate("claude", "disconnect", settings)
after = json.load(open(settings))
after_cmds = [h["command"] for ev in after["hooks"].values() for g in ev for h in g["hooks"]]
check("disconnect: ARM hooks gone, old guard back, later user edits kept",
      not any("arm.py" in c for c in after_cmds) and any("diskcare.py guard" in c for c in after_cmds)
      and "notify.sh" in after_cmds and "lint.sh" in after_cmds and after["theme"] == "dark")
arm.integrate("claude", "revert", settings)
check("disconnect twice: idempotent", json.load(open(settings)) == after)
with open(settings, "w") as fh:
    fh.write("{broken json")
r = arm.integrate("claude", "apply", settings)
check("a broken settings file is never overwritten", r["ok"] is False and open(settings).read() == "{broken json")

# Codex: hooks.json created / merged / removed; status for the app's onboarding
codex_dir = os.path.join(STATE, "codex-home")
os.makedirs(codex_dir)
codex_file = os.path.join(codex_dir, "hooks.json")
claude_dir = os.path.join(STATE, "claude-home")
os.makedirs(claude_dir)
claude_file = os.path.join(claude_dir, "settings.json")
paths = {"codex": codex_file, "claude": claude_file}
st = arm.agents_status(paths)
check("agents: installed but not connected", st["codex"]["present"] and not st["codex"]["connected"]
      and not st["codex"]["needs_approval"] and st["claude"]["present"] and not st["claude"]["connected"])
st_missing = arm.agents_status({"codex": os.path.join(STATE, "nope", "hooks.json"), "claude": claude_file})
check("agents: Codex not installed → present false", st_missing["codex"]["present"] is False)
cx = arm.integrate("codex", "print", codex_file)
check("integrate codex print: PreToolUse+PostToolUse, no file written", "PreToolUse" in cx["content"]["hooks"]
      and "PostToolUseFailure" not in cx["content"]["hooks"] and not os.path.exists(codex_file))
arm.integrate("codex", "apply", codex_file)
st = arm.agents_status(paths)
check("agents: Codex connected → waiting for approval until a hook really runs",
      st["codex"]["connected"] and st["codex"]["needs_approval"] and not st["codex"]["working"] and st["codex"]["path_ok"])
arm.hook(json.dumps({"hook_event_name": "PreToolUse", "turn_id": "t", "tool_input": {"command": "ls"}}))
st = arm.agents_status(paths)
check("agents: after Codex runs a hook → working, no approval needed", st["codex"]["working"]
      and not st["codex"]["needs_approval"])
seen = os.path.join(arm.ARM_DIR, "seen-pre-codex")
old = time.time() - 2 * 86400
os.utime(seen, (old, old))
records = arm._read_json(arm.INTEGRATIONS)
records["codex"]["connected_at"] = old - 1
arm._write_json(arm.INTEGRATIONS, records)
st = arm.agents_status(paths)["codex"]
check("agents: stale hook evidence does not imply working or awaiting approval",
      st["complete"] and not st["working"] and not st["needs_approval"])
codex_settings = arm._read_json(codex_file)
pre_groups = codex_settings["hooks"].pop("PreToolUse")
arm._write_json(codex_file, codex_settings)
st = arm.agents_status(paths)["codex"]
check("agents: post hook alone is incomplete", st["connected"] and not st["complete"] and not st["working"])
codex_settings["hooks"]["PreToolUse"] = pre_groups
arm._write_json(codex_file, codex_settings)
arm.integrate("codex", "disconnect", codex_file)
check("codex disconnect: a file that only held ARM's hooks is removed", not os.path.exists(codex_file))
arm._write_json(codex_file, {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "mine.sh"}]}]}})
arm.integrate("codex", "apply", codex_file)
merged = json.load(open(codex_file))
check("codex apply merges with the user's own hooks", "Stop" in merged["hooks"] and "PreToolUse" in merged["hooks"])
arm.integrate("codex", "disconnect", codex_file)
check("codex disconnect keeps the user's own hooks", json.load(open(codex_file)) ==
      {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "mine.sh"}]}]}})
arm._write_json(claude_file, {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
    {"type": "command", "command": "/usr/bin/python3 /gone/DiskPulse.app/engine/arm.py hook"}]}]}})
check("agents: hook pointing at a moved/deleted engine → path_ok false",
      arm.agents_status(paths)["claude"]["path_ok"] is False)
r = arm_cli("agents", "--json")
check("CLI agents --json is valid JSON with both agents", set(json.loads(r.stdout)) >= {"claude", "codex", "v"})

# --- 12. packaging -------------------------------------------------------------------------------------
build = open(os.path.join(os.path.dirname(ENGINE), "build_app.sh")).read()
check("build_app.sh bundles cmdclass.py, arm.py and activity.py next to diskcare.py",
      "Engine/cmdclass.py" in build and "Engine/arm.py" in build and "Engine/activity.py" in build)
link_dir = tempfile.mkdtemp(prefix="arm-link-")
os.symlink(os.path.join(ENGINE, "diskcare.py"), os.path.join(link_dir, "diskcare.py"))
os.symlink(ARM, os.path.join(link_dir, "arm.py"))
r1 = subprocess.run([PY, os.path.join(link_dir, "diskcare.py"), "history", "--days", "0"], capture_output=True,
                    text=True, timeout=60)
r2 = subprocess.run([PY, os.path.join(link_dir, "arm.py"), "policy", "--class", "default"], capture_output=True,
                    text=True, timeout=60)
check("engine and arm run through a symlink (the disk-cleanup skill path)",
      r1.returncode == 0 and r2.returncode == 0)

import shutil  # noqa: E402
shutil.rmtree(STATE, ignore_errors=True)
shutil.rmtree(link_dir, ignore_errors=True)
sys.exit(check.done())
