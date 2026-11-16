# -*- coding: utf-8 -*-
"""Scheduler lock under contention: many agents queue builds at once while `ps` is slow.

Before the fix the lock was held across `ps` (2–4 s on a loaded Mac) and the classifier
run over every process, so other waiters gave up after SCHED_LOCK_WAIT: a disk-enforced
`swift test` exited 75 ("could not verify disk admission") and anything else ran without
a lease. Here:
  1. Nine real `arm run` processes queue at once with `ps` patched to take 2 s. None may
     raise, run without a lease, or exceed the pool limit; `ps` never runs under the lock,
     and each hold of the lock is short (bound below).
  2. The lock is held by someone else for longer than SCHED_LOCK_WAIT: a waiter stays
     queued and is granted once it frees; a short max_wait ends as a plain timeout.
  3. The hook keeps to its own wait budget while the lock is busy.

Sandbox: own DISKCARE_STATE_DIR, fake ps and free space, children are this test's own
short `python3 -c` sleeps. No signals to anything else.
"""
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import fcntl

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
ENGINE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ENGINE)
from _engine import Checks  # noqa: E402

STATE = os.path.realpath(tempfile.mkdtemp(prefix="arm-lock-"))
os.environ["DISKCARE_STATE_DIR"] = STATE
os.environ["DISKCARE_NO_THROTTLE"] = "1"
os.environ.pop("ARM_BYPASS", None)
import arm  # noqa: E402

assert arm.ARM_DIR.startswith(STATE)
check = Checks()
GB = arm.GB
CWD = os.path.join(STATE, "repo")
os.makedirs(os.path.join(CWD, ".build"))
N = 9                 # concurrent `arm run`s, as on the founder's Mac (6–8 agents)
LIMIT = 3             # compile slots
PS_DELAY = 2.0        # s: what `ps` took on the loaded Mac (measured 2.1–4.1 s)
WORK = 0.5            # s: each command's own run
# A decision under the lock reads a handful of small JSON files and writes one: ~6 ms
# median, 5–9 ms CPU at most, measured at load average 300–480. A hold that contains a
# `ps` call lasts at least PS_DELAY, so the max bound separates the two by construction
# (old code: every head decision 2.1 s); the p95 and CPU bounds keep the typical hold
# small without depending on how loaded the machine running the test is.
HOLD_MAX_S = PS_DELAY
HOLD_P95_S = 0.5
HOLD_CPU_MAX_S = 0.1


def setup(queue_mode):
    shutil.rmtree(arm.ARM_DIR, ignore_errors=True)
    arm._ensure_dirs()
    with open(arm.ENGINE_CONFIG, "w") as fh:
        json.dump({"heuristics": {"arm_disk_queue": queue_mode}}, fh)
    with open(arm.CONFIG_FILE, "w") as fh:
        json.dump({"poll_s": 0.3, "max_wait_s": 300, "reserve_cores": -100,
                   "pools": {"compile": {"limit": LIMIT, "min": 1, "max": LIMIT}}}, fh)


RUNNER = r'''
import json, os, sys, time
sys.path.insert(0, os.environ["T_ENGINE"])
import arm
GB = arm.GB
held, holds, cpu, ps_under, ps_all = [False], [], [], [0], [0]
orig_enter, orig_exit = arm.SchedLock.__enter__, arm.SchedLock.__exit__

def enter(self):
    r = orig_enter(self)
    held[0] = True
    self._t = (time.monotonic(), time.process_time())
    return r

def exit_(self, *exc):
    t = getattr(self, "_t", None)
    if t:
        holds.append(time.monotonic() - t[0])
        cpu.append(time.process_time() - t[1])
        self._t = None
    held[0] = False
    return orig_exit(self, *exc)

arm.SchedLock.__enter__, arm.SchedLock.__exit__ = enter, exit_

def slow_ps():
    ps_all[0] += 1
    if held[0]:
        ps_under[0] += 1
    time.sleep(float(os.environ["T_PS_DELAY"]))
    return [(os.getpid(), 1, 1, "python3 runner")]

arm.ps_table = slow_ps
arm._free_now = lambda: 100 * GB
arm.snapshot = lambda with_volumes=True: {
    "mem": {"pressure_level": 1}, "cpu": {"load1": 0.5, "ncpu": 10}, "thermal": {"level": 0},
    "volumes": [{"path": arm.DATA_VOLUME, "free": 100 * GB, "total": 200 * GB, "internal": True}]}
marker = sys.argv[2]
child = ("import json, os, sys, time\n"
         "d = os.environ['T_LEASES']; me = os.getppid(); own = 0; running = 0\n"
         "for n in os.listdir(d):\n"
         "    if not n.endswith('.json'): continue\n"
         "    try: x = json.load(open(os.path.join(d, n)))\n"
         "    except Exception: continue\n"
         "    running += x.get('expires') is None\n"
         "    own += x.get('pid') == me\n"
         "json.dump({'lease': own == 1, 'running': running}, open(sys.argv[1], 'w'))\n"
         "time.sleep(float(os.environ['T_WORK']))\n")
res = {"rc": None, "exc": None}
try:
    res["rc"] = arm.run([sys.executable, "-c", child, marker], cls="build", cwd=os.environ["T_CWD"], quiet=True)
except BaseException as exc:
    res["exc"] = repr(exc)
res.update(holds=holds, cpu=cpu, ps_under_lock=ps_under[0], ps_calls=ps_all[0])
with open(sys.argv[1], "w") as fh:
    json.dump(res, fh)
'''


def crowd(queue_mode):
    setup(queue_mode)
    runner = os.path.join(STATE, "runner.py")
    with open(runner, "w") as fh:
        fh.write(RUNNER)
    env = dict(os.environ, T_ENGINE=ENGINE, T_PS_DELAY=str(PS_DELAY), T_WORK=str(WORK),
               T_CWD=CWD, T_LEASES=arm.LEASES)
    procs = []
    for i in range(N):
        out, marker = os.path.join(STATE, f"res-{i}.json"), os.path.join(STATE, f"ran-{i}.json")
        procs.append((subprocess.Popen([sys.executable, "-I", runner, out, marker], env=env,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True), out, marker))
    t0 = time.time()
    results, markers, stderr = [], [], ""
    for p, out, marker in procs:
        try:
            _o, e = p.communicate(timeout=max(1, 400 - (time.time() - t0)))
        except subprocess.TimeoutExpired:
            p.kill()   # our own runner only
            _o, e = p.communicate()
        stderr += e
        results.append(arm._read_json(out) or {"rc": None, "exc": "no result"})
        markers.append(arm._read_json(marker))
    try:
        with open(arm.ERROR_LOG) as fh:
            errors = fh.read()
    except OSError:
        errors = ""
    holds = [h for r in results for h in r.get("holds") or []]
    cpu = [c for r in results for c in r.get("cpu") or []]
    return {"results": results, "markers": markers, "stderr": stderr, "errors": errors,
            "holds": holds, "cpu": cpu, "elapsed": time.time() - t0,
            "ps_under": sum(r.get("ps_under_lock") or 0 for r in results),
            "ps_calls": sum(r.get("ps_calls") or 0 for r in results)}


for queue_mode in ("on", "off"):
    r = crowd(queue_mode)
    holds, cpu = sorted(r["holds"]), sorted(r["cpu"])
    p95 = holds[int(len(holds) * 0.95)] if holds else 0
    print(f"queue {queue_mode}: {N} runs in {r['elapsed']:.1f} s; lock taken {len(holds)} times, hold "
          f"median {statistics.median(holds) * 1000 if holds else 0:.1f} ms, p95 {p95 * 1000:.1f} ms, "
          f"max {holds[-1] * 1000 if holds else 0:.1f} ms; CPU under lock max {cpu[-1] * 1000 if cpu else 0:.1f} ms; "
          f"ps runs {r['ps_calls']}, under lock {r['ps_under']}")
    excs = [x["exc"] for x in r["results"] if x.get("exc")]
    check(f"queue {queue_mode}: no exception escapes acquire/run ({excs[:2]})", not excs)
    check(f"queue {queue_mode}: no 'scheduler lock is busy' error, no fallback",
          "lock is busy" not in r["errors"] and "running without a lease" not in r["stderr"]
          and "could not verify disk admission" not in r["stderr"])
    rcs = [x.get("rc") for x in r["results"]]
    check(f"queue {queue_mode}: every run was granted and finished (exit codes {rcs})", rcs == [0] * N)
    check(f"queue {queue_mode}: every command ran holding its own lease",
          all(m and m.get("lease") for m in r["markers"]))
    check(f"queue {queue_mode}: never more than {LIMIT} at once",
          all(m and m.get("running", 99) <= LIMIT for m in r["markers"]))
    check(f"queue {queue_mode}: ps never runs while the scheduler lock is held", r["ps_under"] == 0)
    check(f"queue {queue_mode}: each hold of the lock is short (max {holds[-1] if holds else 0:.2f} s < {HOLD_MAX_S} s, "
          f"p95 {p95:.2f} s < {HOLD_P95_S} s, CPU {cpu[-1] if cpu else 0:.3f} s < {HOLD_CPU_MAX_S} s)",
          holds and holds[-1] < HOLD_MAX_S and p95 < HOLD_P95_S and cpu[-1] < HOLD_CPU_MAX_S)


# --- 2. the lock is busy for longer than SCHED_LOCK_WAIT ------------------------------------
arm._free_now = lambda: 100 * GB
arm.snapshot = lambda with_volumes=True: {
    "mem": {"pressure_level": 1}, "cpu": {"load1": 0.5, "ncpu": 10}, "thermal": {"level": 0},
    "volumes": [{"path": arm.DATA_VOLUME, "free": 100 * GB, "total": 200 * GB, "internal": True}]}
arm.observed = lambda managed_pids=(), fresh=False: {"compile": [], "install": [], "sim": []}


def hold_lock(seconds, started):
    fd = os.open(arm.SCHED_LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    started.set()
    time.sleep(seconds)
    os.close(fd)


def busy_for(seconds):
    started = threading.Event()
    t = threading.Thread(target=hold_lock, args=(seconds, started), daemon=True)
    t.start()
    started.wait()
    return t


for queue_mode in ("on", "off"):
    setup(queue_mode)
    cfg = arm.load_config()
    reasons = []
    holder = busy_for(arm.SCHED_LOCK_WAIT + 1.5)
    t = time.time()
    try:
        out = arm.acquire(cfg, "build", cwd=CWD, label="swift build", max_wait=60,
                          on_wait=lambda d, w: reasons.append(d.get("reason")))
    except Exception as exc:
        out = ("raised", None, {"reason": repr(exc)}, {})
    waited = time.time() - t
    holder.join()
    check(f"queue {queue_mode}: lock busy {arm.SCHED_LOCK_WAIT + 1.5:.1f} s: waiter stays queued, then granted "
          f"after {waited:.1f} s ({out[0]}: {out[2].get('reason')})",
          out[0] == "granted" and waited >= arm.SCHED_LOCK_WAIT)
    check(f"queue {queue_mode}: while busy the waiter says so ({reasons[:1]})", any("busy" in (x or "") for x in reasons))
    if out[1] is not None:
        out[1].release()

    setup(queue_mode)
    cfg = arm.load_config()
    holder = busy_for(4)
    t = time.time()
    try:
        out = arm.acquire(cfg, "build", cwd=CWD, label="swift build", max_wait=1.5)
    except Exception as exc:
        out = ("raised", None, {"reason": repr(exc)}, {})
    waited = time.time() - t
    check(f"queue {queue_mode}: max_wait shorter than the busy lock ends as a timeout, not an error "
          f"({out[0]} after {waited:.1f} s)", out[0] == "timeout" and out[1] is None and waited < 3.5)
    check(f"queue {queue_mode}: a timed-out waiter leaves no ticket", not os.listdir(arm.QUEUE))
    holder.join()

# `arm run` with a disk-enforced class while the lock stays busy past max_wait: not started,
# and the command does not run without a lease.
setup("on")
holder = busy_for(4)
flag = os.path.join(STATE, "ran-busy")
rc = arm.run([sys.executable, "-c", f"open({flag!r}, 'w').close()"], cls="build", cwd=CWD, max_wait=1.5, quiet=True)
check(f"run, queue on, lock busy past max_wait: not started (exit {rc}), command did not run",
      rc == arm.EX_TEMPFAIL and not os.path.exists(flag))
holder.join()

# --- 3. the hook keeps to its own wait budget ------------------------------------------------
setup("on")
with open(arm.CONFIG_FILE, "w") as fh:
    json.dump({"poll_s": 0.2, "hook_max_wait_s": 2, "reserve_cores": -100}, fh)
holder = busy_for(5)
t = time.time()
try:
    code, _out, err = arm.hook(json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Bash", "session_id": "s1",
                                           "cwd": CWD, "tool_use_id": "toolu_L1",
                                           "tool_input": {"command": "swift build"}}))
except Exception as exc:
    code, err = None, repr(exc)
waited = time.time() - t
check(f"hook, lock busy: answers within its budget, no exception ({code} after {waited:.1f} s)",
      code is not None and waited < 4)
check("hook, lock busy, queue on: held back or granted with a reservation, never let through unadmitted",
      code == 2 or (code == 0 and os.path.exists(os.path.join(arm.LEASES, "h-toolu_L1.json"))))
holder.join()

shutil.rmtree(STATE, ignore_errors=True)
sys.exit(check.done())
