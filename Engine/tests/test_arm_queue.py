# -*- coding: utf-8 -*-
"""Очередь на диск в ARM: зелёный и красный свет, резервы, номер при повторе, расчистка, симуляция.

Песочница: своё состояние в $TMPDIR, свободное место и ps подменены, настоящие сборки и настоящий
журнал не видны. Никаких сигналов и удалений вне песочницы.
"""
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from contextlib import redirect_stderr, redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
ENGINE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ENGINE)
from _engine import Checks  # noqa: E402

STATE = os.path.realpath(tempfile.mkdtemp(prefix="arm-queue-"))
os.environ["DISKCARE_STATE_DIR"] = STATE
os.environ.pop("ARM_BYPASS", None)
import arm  # noqa: E402

assert arm.QUEUE_LOG.startswith(STATE) and arm.ARM_DIR.startswith(STATE)
check = Checks()
GB = arm.GB
free_box = [20 * GB]
arm._free_now = lambda: free_box[0]
arm.observed = lambda managed=(), fresh=False: {}
arm.snapshot = lambda with_volumes=True: {"mem": {"pressure_level": 1}, "cpu": {"load1": 0.5, "ncpu": 10}, "thermal": {"level": 0},
                                          "volumes": [{"path": arm.DATA_VOLUME, "free": free_box[0], "total": 200 * GB, "internal": True}]}
CWD = os.path.join(STATE, "repo")
os.makedirs(os.path.join(CWD, ".build"))


def mode(m):
    with open(arm.ENGINE_CONFIG, "w") as fh:
        json.dump({"heuristics": {"arm_disk_queue": m}}, fh)


def reset(m="on", free=20):
    shutil.rmtree(arm.ARM_DIR, ignore_errors=True)
    arm._ensure_dirs()
    if os.path.exists(arm.QUEUE_LOG):
        os.unlink(arm.QUEUE_LOG)
    mode(m)
    free_box[0] = free * GB


def cfg(**k):
    c = arm.load_config()
    c.update(k)
    c["pools"]["compile"]["limit"] = c["pools"]["compile"]["max"] = 6
    return c


def ticket(tid, need=3, enq=None, parked=False, pid=None):
    t = {"id": tid, "class": "build", "pool": "compile", "priority": 0, "pid": pid or os.getpid(), "cwd": CWD, "label": "swift build",
         "enqueued": enq if enq is not None else time.time(), "need": int(need * GB), "queue_id": "q-" + tid, "source": "hook"}
    if parked:
        t.update(pid=None, parked_until=time.time() + 600)
    arm._write_json(os.path.join(arm.QUEUE, tid + ".json"), t)
    return t


def lease(lid, need=3, age=0, agent_pid=None, pool="compile"):
    now = time.time()
    data = {"id": lid, "class": "build", "pool": pool, "label": "swift build", "cwd": CWD, "started": now - age, "expires": now + 45,
            "need": int(need * GB), "typical_s": 900}
    if agent_pid:
        data["agent_pid"] = agent_pid
    arm._write_json(os.path.join(arm.LEASES, lid + ".json"), data)


def hook_in(uid, session="s1", cmd="swift build", cwd=CWD):
    return json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": cmd},
                       "tool_use_id": uid, "session_id": session, "cwd": cwd})


# --- Managed execution and shadow backfill ---------------------------------------------------------
reset(free=8)
wake_types = []
original_wake = arm.QueueWake


class TestWake:
    def wait(self, timeout):
        if timeout > 0:
            wake_types.append("space")
            free_box[0] = 20 * GB

    def close(self):
        wake_types.append("closed")


arm.QueueWake = TestWake
try:
    # The child can see the disk lease before it executes. A failed assertion
    # in the child propagates to the wrapper exit code.
    child_code = "import os; assert any(p.endswith('.json') for p in os.listdir(" + repr(arm.LEASES) + "))"
    rc = arm.run([sys.executable, "-c", child_code], cls="build", cwd=CWD, max_wait=3, quiet=True)
finally:
    arm.QueueWake = original_wake
check("managed run wakes, reserves and starts without a caller retry",
      rc == 0 and wake_types == ["space", "closed"] and not arm.leases())

reset()
empty_demand = {"queue_id": "q-empty", "target": 12 * GB, "reason": "test"}
first_empty = arm.record_clear(empty_demand, {}, True)
repeated = arm.record_clear(empty_demand, {}, True)
check("unchanged empty cleanup keeps one journal entry and a live count",
      first_empty["id"] == repeated["id"] and len(arm.read_queue_log()) == 1
      and arm.why("q-empty")["latest_clear"]["empty_checks"] == 2)
arm.record_clear(empty_demand, {"failed": ["snapshot failed"]}, True)
arm.record_clear(empty_demand, {"taken": [{"bytes": GB}]}, True)
check("failed and actual cleanup stay individually traceable",
      any(r.get("failed") for r in arm.read_queue_log())
      and any(r["event"] == "clear_summary" and r["empty_checks"] == 2 for r in arm.read_queue_log())
      and sum(bool(r.get("items")) for r in arm.read_queue_log()) == 1)

if hasattr(arm.select, "kqueue"):
    wake = arm.QueueWake()
    try:
        arm.record_clear({"target": 20 * GB}, {"taken": [{"bytes": GB}]}, False)
        check("shadow cleanup does not notify waiters", not wake.events.control(None, 3, 0))
        arm.record_clear({"target": 20 * GB}, {"taken": [{"bytes": GB}]}, True)
        check("real cleanup notifies waiters", bool(wake.events.control(None, 3, 0.5)))
        lease("wake-lease")
        wake.events.control(None, 3, 0)
        arm._unlink(os.path.join(arm.LEASES, "wake-lease.json"))
        check("lease release notifies waiters", bool(wake.events.control(None, 3, 0.5)))
    finally:
        wake.close()

reset(free=15)
c = cfg()
ticket("head", need=4, enq=time.time() - 60, parked=True)
ticket("second", need=4, enq=time.time() - 30, parked=True)
outcome, managed, decision, info = arm.acquire(c, "build", cwd=CWD, label="swift build", max_wait=0)
report = arm.queue_report(1)
# 13.11: only the head is held for, so a parked second in line no longer blocks a build that
# leaves the head its space (15 − 4 − 3 = 8): before, all four waiters' needs were summed.
check("the second in line no longer holds space: a build that spares the head starts",
      outcome == "granted" and managed is not None and not decision.get("disk_red"))
managed.release()
free_box[0] = 14 * GB
outcome, managed, decision, info = arm.acquire(c, "build", cwd=CWD, label="xcodebuild", max_wait=0)
report = arm.queue_report(1)
check("shadow separates candidates that would consume the head's reserve",
      outcome == "timeout" and managed is None and decision["disk_red"]
      and report["backfill_candidates"] == 1 and report["backfill_head_protected"] == 0)

# The founder's Mac 12.11: 10 GB free, four swift tests waiting (3 GB each), nothing running.
# Summing everyone ahead kept even the head red for hours; now the head starts on the idle
# floor and the fourth waits only for the head's 3 GB, not for 9.
reset(free=10)
c = cfg()
now = time.time()
for i, q in enumerate(("q1", "q2", "q3", "q4")):
    ticket(q, need=3, enq=now - 400 + i * 100)
waiting = arm.tickets(now)
head = arm.disk_gate(c, next(t for t in waiting if t["id"] == "q1"), waiting, {}, now)
fourth = arm.disk_gate(c, next(t for t in waiting if t["id"] == "q4"), waiting, {}, now)
check("idle disk at 10 GB: the head of four waiters starts (10 − 3 ≥ idle floor 6)", head["light"] == "green")
check("the fourth waits only for the head's need, not for all three ahead",
      fourth["ahead_need"] == 3 * GB and "первому в очереди нужно" in fourth["reason"])
lease("running", need=3)
held = arm.disk_gate(c, next(t for t in waiting if t["id"] == "q1"), waiting, {}, now)
check("with a build running, the full floor applies again", held["light"] == "red" and held["floor"] == 8 * GB)

# The founder's Mac 15.11: a sim script stood first for 3.7 h waiting for the sim slot (a booted
# simulator held it); its 1.5 GB kept five builds red at 12.4 GB free with the compile pool empty.
reset(free=12.4)
c = cfg()
c["pools"]["sim"]["limit"] = 1
now = time.time()
sim = dict(ticket("sim1", need=1.5, enq=now - 13000), **{"class": "sim", "pool": "sim", "label": "zsh"})
arm._write_json(os.path.join(arm.QUEUE, "sim1.json"), sim)
ticket("xb", need=4, enq=now - 12000)
waiting = arm.tickets(now)
g = arm.disk_gate(c, next(t for t in waiting if t["id"] == "xb"), waiting, {}, now)
check("a head with a free slot is held for (12.4 − 1.5 − 4 < floor 8)",
      g["light"] == "red" and g["ahead_need"] == int(1.5 * GB))
for occupied in (False, True):
    stale_state = "disk" if occupied else "slot"
    arm._write_json(os.path.join(arm.QUEUE, "sim1.json"), dict(sim, wait_on=stale_state))
    waiting = arm.tickets(now)
    observed_before = arm.observed
    obs = {"sim": [(999999, 600)]} if occupied else {}
    arm.observed = lambda *_args: obs
    g = arm.disk_gate(c, next(t for t in waiting if t["id"] == "xb"), waiting, obs, now)
    demand = arm.clear_demand(c, 9 * GB, now)
    arm.observed = observed_before
    check(f"the evictor uses current pool capacity (occupied={occupied})",
          demand and demand["queue_id"] == ("q-xb" if occupied else "q-sim1"))
    if not occupied:
        check("a head gets its disk protection back as soon as its slot opens", g["light"] == "red")
    else:
        check("a head that waits for its own slot holds no space: the build starts on the idle floor",
              g["light"] == "green" and g["ahead_need"] == 0 and g["ahead_on_slot"] == 1 and g["floor"] == 6 * GB)

# The same through acquire: the sim waiter marks itself, and a build behind it is granted.
import threading  # noqa: E402
reset(free=12.4)
c = cfg()
c["pools"]["sim"]["limit"] = 1
saved_observed = arm.observed
arm.observed = lambda managed=(), fresh=False: {"sim": [(999999, 600)]}   # a booted simulator
box = {}
waiter = threading.Thread(target=lambda: box.update(r=arm.acquire(c, "sim", cwd=CWD, label="zsh", max_wait=20)))
waiter.start()
marked = None
for _ in range(50):
    marked = next((t for t in arm.tickets() if t.get("class") == "sim"), None)
    if marked and marked.get("wait_on"):
        break
    time.sleep(0.1)
check("a waiter queued for a full pool marks itself wait_on=slot", bool(marked) and marked.get("wait_on") == "slot")
outcome, managed, decision, info = arm.acquire(c, "build", cwd=CWD, label="xcodebuild", max_wait=0)
check("a build behind it is granted at 12.4 GB free", outcome == "granted")
if outcome != "granted":
    print("   build decision:", decision.get("reason"))
if managed:
    managed.release()
if marked:
    arm.cancel(marked["id"])
waiter.join(5)
arm.observed = saved_observed
check("the cancelled sim waiter exits", not waiter.is_alive() and box.get("r", ("",))[0] == "cancelled")

# Admission must use the current pool state, even before a waiter has had a
# chance to update its last decision (or while it is parked and cannot update it).
for parked in (False, True):
    reset(free=11)
    c = cfg()
    c["pools"]["compile"].update(limit=1, max=1)
    c["pools"]["sim"].update(limit=1, max=1)
    arm._write_json(arm.CONFIG_FILE, c)
    now = time.time()
    sim = dict(ticket("live-sim", need=1.5, enq=now - 6405, parked=parked),
               **{"class": "sim", "pool": "sim", "label": "zsh", "wait_on": "disk"})
    arm._write_json(os.path.join(arm.QUEUE, sim["id"] + ".json"), sim)
    sim2 = dict(ticket("later-sim", need=1.5, enq=now - 6000),
                **{"class": "sim", "pool": "sim", "label": "zsh"})
    arm._write_json(os.path.join(arm.QUEUE, sim2["id"] + ".json"), sim2)
    observed_sim = arm.ObservedPools({"sim": [(999999, 7200)]}, labels={"999999": "launchd_sim"})
    arm.observed = lambda managed=(), fresh=False: observed_sim
    for tid, need in (("swift-test", 4.4), ("build-script", 3), ("last-build", 2.6)):
        ticket(tid, need=need, enq=now - 5000)
    xcode = ticket("xcode", need=4, enq=now - 5450, parked=True)
    xcode["argv_hash"] = "test-xcode"
    arm._write_json(os.path.join(arm.QUEUE, xcode["id"] + ".json"), xcode)
    output = io.StringIO()
    with redirect_stdout(output):
        arm.main(["queue"])
        arm.main(["why", sim["queue_id"]])
    reason = "ждёт слота пула sim"
    check("queue and why name the observed simulator even with a stale state",
          output.getvalue().count(reason) >= 2 and output.getvalue().count("симулятор PID 999999") >= 2)
    print(output.getvalue().replace(CWD, "~/repo").rstrip())
    outcome, managed, decision, _ = arm.acquire(
        c, "build", cwd=CWD, label="xcodebuild", max_wait=0,
        retry_ticket=xcode["queue_id"], argv_hash=xcode["argv_hash"])
    check(f"15.11: compile starts with an observed simulator and stale disk state (parked={parked})",
          outcome == "granted")
    print("   xcodebuild:", outcome, decision["reason"])
    if managed:
        managed.release()
    arm.observed = saved_observed

reset(free=7)
c = cfg()
c["pools"]["sim"].update(limit=1, max=1)
arm._write_json(arm.CONFIG_FILE, c)
arm.observed = lambda managed=(), fresh=False: observed_sim
stderr = io.StringIO()
before_refusal = time.time()
with redirect_stderr(stderr):
    rc = arm.run(["zsh", "-f", "-c", "exit 0"], cls="sim", cwd=CWD, max_wait=0, quiet=True)
refusal = stderr.getvalue().strip()
print("   run:", refusal)
check("run refuses on the actual pool limit even below the disk floor",
      rc == arm.EX_TEMPFAIL and reason in refusal and "красный свет" not in refusal)
parked_sim = next(t for t in arm.tickets() if t["parked_until"])
check("pool refusal parks for 15 minutes and wait-space reports the same blocker",
      before_refusal + 900 <= parked_sim["parked_until"] <= time.time() + 900
      and reason in arm.wait_space(CWD, timeout=0, ticket_id=parked_sim["queue_id"])["reason"])
arm.observed = saved_observed
free_box[0] = 20 * GB
check("wait-space is ready when the simulator releases its slot",
      arm.wait_space(CWD, timeout=0, ticket_id=parked_sim["queue_id"])["ready"])

reset(free=11)
c = cfg()
now = time.time()
for tid, pool in (("sim-first", "sim"), ("compile-second", "compile")):
    t = dict(ticket(tid, need=1.5, enq=now - 60), pool=pool)
    arm._write_json(os.path.join(arm.QUEUE, tid + ".json"), t)
install = dict(ticket("install-last", need=2, enq=now), pool="install")
arm._write_json(os.path.join(arm.QUEUE, install["id"] + ".json"), install)
waiting = arm.tickets()
g = arm.disk_gate(c, install, waiting, {}, now)
check("disk protects the ready heads of both pools", g["light"] == "red" and g["ahead_need"] == 3 * GB)
lease("cpu-in-use", need=0, pool="default")
normal_snapshot = arm.snapshot
arm.snapshot = lambda with_volumes=True: dict(normal_snapshot(with_volumes), mem={"pressure_level": 2})
g = arm.disk_gate(c, install, waiting, {}, now)
without_ps = arm.disk_gate(c, install, waiting, None, now)
arm.snapshot = normal_snapshot
check("memory-blocked heads in two pools hold no space for an install",
      g["light"] == "green" and g["ahead_need"] == 0)
check("heads eligible under fail-open admission still hold disk when ps is unavailable",
      without_ps["light"] == "red" and without_ps["ahead_need"] == 3 * GB)

reset(free=11)
c = cfg()
sim = dict(ticket("sim-ready", need=1.5, enq=time.time() - 60), pool="sim", **{"class": "sim"})
arm._write_json(os.path.join(arm.QUEUE, sim["id"] + ".json"), sim)
outcome, _, _, _ = arm.acquire(c, "build", cwd=CWD, label="xcodebuild", max_wait=0)
check("FIFO protects the ready sim head from a later build", outcome == "timeout")
outcome, managed, _, _ = arm.acquire(c, "build", cwd=CWD, label="xcodebuild", priority=10, max_wait=0)
check("--priority 10 moves a managed build ahead of a ready sim head", outcome == "granted")
if managed:
    managed.release()

reset(free=20)
c = cfg()
ticket("first-compile", enq=time.time() - 60)
outcome, _, decision, _ = arm.acquire(c, "test", cwd=CWD, label="swift test", max_wait=0)
check("same-pool FIFO still applies even with spare slots and disk",
      outcome == "timeout" and "в пуле compile" in decision["reason"])


# --- Прогноз ----------------------------------------------------------------------------------------
reset()
c = cfg()
n, why = arm.predict_need(c, "build", "xcodebuild", CWD)
check("нет истории: значение по умолчанию и честная причина", n == 4 * GB and "по умолчанию" in why)
for g in (1, 1, 2):
    arm.learn_need({"free0": 10 * GB, "cwd": CWD, "label": "xcodebuild"}, (10 - g) * GB, 0)
n, why = arm.predict_need(c, "build", "xcodebuild", CWD)
check("история этого репозитория с запасом", n == int(2 * GB * 1.25) and "история" in why)
check("при других работах рост не записываем", arm.learn_need({"free0": 10 * GB, "cwd": CWD, "label": "x"}, 5 * GB, 2) is None)
check("при других на старте тоже", arm.learn_need({"free0": 10 * GB, "cwd": CWD, "label": "x", "others_at_grant": 1}, 5 * GB, 0) is None)
fresh = os.path.join(STATE, "fresh")
os.makedirs(fresh)
n, why = arm.predict_need(c, "build", "swift build", fresh)
check("другой репозиторий: своя история", n == 3 * GB)
wt = os.path.join(STATE, "repo/.claude/worktrees/x")
os.makedirs(wt)
check("воркtree считается своим репозиторием", arm._repo_key(wt) == os.path.realpath(CWD))

# --- Свет: формула ------------------------------------------------------------------------------------
reset(free=20)
c = cfg()
g = arm.disk_gate(c, {"id": "a", "need": 3 * GB}, [], {}, time.time())
check("20 − 3 ≥ 8: зелёный", g["light"] == "green" and g["position"] == 1)
free_box[0] = 8 * GB
g = arm.disk_gate(c, {"id": "a", "need": 3 * GB}, [], {}, time.time())
check("8 − 3 < 6 (пол без идущих сборок): красный, и причина простыми словами", g["light"] == "red" and "пол" in g["reason"] and "свободно" in g["reason"])
free_box[0] = 14 * GB
lease("L1", need=4)
g = arm.disk_gate(c, {"id": "a", "need": 3 * GB}, [], {}, time.time())
check("резервы: две сборки не считают одно место", g["light"] == "red" and abs(g["reserves"] - 4 * GB) < 0.02 * GB)
free_box[0] = 15 * GB
g = arm.disk_gate(c, {"id": "a", "need": 3 * GB}, [], {}, time.time())
check("резервы хватает — зелёный", g["light"] == "green")
reset(free=16)
g = arm.disk_gate(c, {"id": "a", "need": 3 * GB}, [], {"compile": [(1, 5), (2, 5)]}, time.time())
check("сборки без хука: только учитываются, их резерв вычитается", g["reserves"] == 3 * GB and g["observed_reserved"] == 3 * GB)
g = arm.disk_gate(c, {"id": "a", "need": 3 * GB}, [], {"sim": [(1, 5)]}, time.time())
check("загруженный симулятор: не сборка, резерва нет", g["reserves"] == 0)
reset(free=30)
lease("L2", need=8, age=3600)
_, res = arm.reserves(c)
check("старая аренда: резерв сохраняется", res == 8 * GB)
lease("L3", need=8, age=3 * 3600)
expired = os.path.join(arm.LEASES, "L3.json")
arm._write_json(expired, dict(arm._read_json(expired), expires=time.time() - 1))
check("аренда, которую никто не закрыл: через 2 ч не считается", arm.reserves(c)[1] == 8 * GB)

# Смерть держателя
reset(free=30)
dead = subprocess.Popen([sys.executable, "-c", "pass"])
dead.wait()
lease("L4", need=5, agent_pid=dead.pid)
check("смерть держателя аренды: место больше не держим", arm.reserves(c)[1] == 0)
lease("L5", need=5, agent_pid=os.getpid())
check("живой держатель: держим", abs(arm.reserves(c)[1] - 5 * GB) < 0.02 * GB)

# --- Порядок и голодание -------------------------------------------------------------------------------
reset(free=13)
now = time.time()
a = ticket("a", need=5, enq=now - 100)
b = ticket("b", need=1, enq=now - 50)
order = arm.disk_order(c, arm.tickets(now), now)
check("порядок: кто раньше", [t["id"] for t in order] == ["a", "b"])
ga = arm.disk_gate(c, a, arm.tickets(now), {}, now)
gb_ = arm.disk_gate(c, b, arm.tickets(now), {}, now)
check("первый получает своё", ga["light"] == "green" and ga["position"] == 1)
check("мелкий не перескакивает, если задержит большого", gb_["light"] == "red" and gb_["position"] == 2)
free_box[0] = 15 * GB
gb_ = arm.disk_gate(c, b, arm.tickets(now), {}, now)
check("мелкий проходит только когда места хватает обоим", gb_["light"] == "green")
reset(free=10)
now = time.time()
big = ticket("big", need=8, enq=now - 1000)
small = ticket("small", need=1, enq=now - 10)
free_box[0] = 15 * GB
g1, g2 = arm.disk_gate(c, big, arm.tickets(now), {}, now), arm.disk_gate(c, small, arm.tickets(now), {}, now)
check("голодание: большая не обойдена мелкой, пока ей копится место", g1["position"] == 1 and g2["light"] == "red")
now2 = time.time()
vip = ticket("vip", need=1, enq=now2)
vip["priority"] = 50
arm._write_json(os.path.join(arm.QUEUE, "vip.json"), vip)
check("приоритет как в ARM", arm.disk_order(c, arm.tickets(now2), now2)[0]["id"] == "vip")

# --- Хук: зелёный, красный, таймаут, номер -----------------------------------------------------------
reset(free=30)
c2 = {"hook_max_wait_s": 0.05, "poll_s": 0.01, "disk_queue": {"park_ttl_s": 900}, "pools": {"compile": {"limit": 6, "max": 6}}}
with open(arm.CONFIG_FILE, "w") as fh:
    json.dump(c2, fh)
code, out, err = arm.hook(hook_in("u1"), sleep=lambda s: None)
check("зелёный: команда идёт (код 0), текста агенту нет", code == 0 and not err)
leases_now = arm.leases(time.time(), include_expired=True)
check("зелёному записан резерв", leases_now and leases_now[0]["need"] == 3 * GB)
gr = [json.loads(x) for x in open(arm.QUEUE_LOG, encoding="utf-8")]
check("журнал: кто, команда без аргументов, свет, резервы, прогноз, пол, причина", gr[-1]["event"] == "grant" and gr[-1]["command"] == "swift build"
      and all(k in gr[-1] for k in ("free", "reserves", "need", "floor", "reason", "position", "ts", "cwd")))
reset(free=5)
with open(arm.CONFIG_FILE, "w") as fh:
    json.dump(c2, fh)
code, out, err = arm.hook(hook_in("u2", cmd="swift build --password hunter2"), sleep=lambda s: None)
check("таймаут хука и красный: не разрешено молча (код 2)", code == 2)
check("текст короткий и конкретный: номер, причина, что делать", "красный свет" in err and "1-й" in err and "повторите" in err and "ждите" not in err.lower()[:0])
check("секретов из аргументов нет ни в тексте, ни в журнале", "hunter2" not in err and "hunter2" not in open(arm.QUEUE_LOG, encoding="utf-8").read())
parked = arm.tickets(time.time())
check("номер сохранён: запись без живого ждущего", len(parked) == 1 and parked[0]["parked_until"] > time.time() and parked[0]["pid"] is None)
enq0 = parked[0]["enqueued"]
qid = parked[0]["queue_id"]
ticket("later", need=1, enq=time.time())
code, out, err = arm.hook(hook_in("u3", cmd="swift build --password hunter2"), sleep=lambda s: None)
check("повтор той же команды: тот же номер, тот же id, в тексте 1-й", code == 2 and "1-й" in err and qid in err)
after = [t for t in arm.tickets(time.time()) if t.get("queue_id") == qid]
check("повтор: одна запись и прежнее время в очереди", len(after) == 1 and after[0]["enqueued"] == enq0)
reset(free=5)
with open(arm.CONFIG_FILE, "w") as fh:
    json.dump(c2, fh)
arm.hook(hook_in("u4", session="A"), sleep=lambda s: None)
time.sleep(0.01)
code, out, err = arm.hook(hook_in("u5", session="B"), sleep=lambda s: None)
check("другая сессия: номер 2", code == 2 and "2-й" in err)
free_box[0] = 30 * GB
code, out, err = arm.hook(hook_in("u6", session="A"), sleep=lambda s: None)
check("место появилось: повторивший проходит", code == 0)
check("его запись в очереди снята", not [t for t in arm.tickets(time.time()) if t.get("session") == "A"])
# Просроченное место
reset(free=5)
t = ticket("old", parked=True)
t["parked_until"] = time.time() - 1
arm._write_json(os.path.join(arm.QUEUE, "old.json"), t)
check("не вернулся за park_ttl_s: место снято", arm.tickets(time.time()) == [])
# Смерть ждущего
dead = subprocess.Popen([sys.executable, "-c", "pass"])
dead.wait()
ticket("gone", pid=dead.pid)
check("смерть ждущего: запись убрана, не блокирует", arm.tickets(time.time()) == [])
# Ожидающие за спящим местом не держатся бесконечно
reset(free=30)
with open(arm.CONFIG_FILE, "w") as fh:
    json.dump(c2, fh)
ticket("p1", need=3, parked=True, enq=time.time() - 50)
code, _, _ = arm.hook(hook_in("u7", session="Z"), sleep=lambda s: None)
check("запись без ждущего не блокирует, если места хватает обоим", code == 0)

# --- Fail open ------------------------------------------------------------------------------------------
reset(free=5)
with open(arm.CONFIG_FILE, "w") as fh:
    json.dump(c2, fh)
real_res = arm.reserves
arm.reserves = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
code, _, _ = arm.hook(hook_in("u8"), sleep=lambda s: None)
check("ошибка очереди: отказ", code == 2)
arm.reserves = real_res
reset(free=5)
with open(arm.CONFIG_FILE, "w") as fh:
    json.dump(c2, fh)
real_free = arm._free_now
arm._free_now = lambda: None
code, _, _ = arm.hook(hook_in("u9"), sleep=lambda s: None)
check("диск не измерить: отказ", code == 2)
arm._free_now = real_free
code, out, err = 0, "", ""
os.environ["ARM_BYPASS"] = "1"
reset(free=1)
free_box[0] = 20 * GB
code, _, _ = arm.hook(hook_in("u10"), sleep=lambda s: None)
check("выключатель BYPASS соблюдён", code == 0)
del os.environ["ARM_BYPASS"]

# --- Режимы ----------------------------------------------------------------------------------------------
reset("shadow", free=6)
with open(arm.CONFIG_FILE, "w") as fh:
    json.dump(c2, fh)
t0 = time.time()
code, _, _ = arm.hook(hook_in("s1"), sleep=lambda s: None)
recs = [json.loads(x) for x in open(arm.QUEUE_LOG, encoding="utf-8")]
check("shadow: ничего не задерживает", code == 0 and time.time() - t0 < 1)
check("shadow: пишет «отказал бы»", any(r["event"] == "would_red" for r in recs))
reset("shadow", free=3)
with open(arm.CONFIG_FILE, "w") as fh:
    json.dump(dict(c2, guard_gb=5), fh)
code, _, err = arm.hook(hook_in("s2"), sleep=lambda s: None)
check("shadow: старый guard работает как раньше", code == 2 and "not started" in err)
check("отказ guard теперь считается", any(json.loads(x)["event"] == "guard_refused" for x in open(arm.QUEUE_LOG, encoding="utf-8")))
reset("on", free=3)
with open(arm.CONFIG_FILE, "w") as fh:
    json.dump(dict(c2, guard_gb=5), fh)
code, _, err = arm.hook(hook_in("s3"), sleep=lambda s: None)
check("on: вместо мгновенного отказа — ожидание и понятный красный", code == 2 and "красный" in err)
parked_id = next(t["queue_id"] for t in arm.tickets() if t.get("parked_until"))
check("red hook includes exact ticket for waiting", f"wait-space --ticket {parked_id}" in err)
check("wait-space: parked ticket stays red until there is room",
      not arm.wait_space(CWD, timeout=0, ticket_id=parked_id)["ready"])
free_box[0] = 40 * GB
check("wait-space: parked ticket turns green without consuming its place",
      arm.wait_space(CWD, timeout=0, ticket_id=parked_id)["ready"]
      and any(t.get("queue_id") == parked_id for t in arm.tickets()))
check("wait-space: expired ticket cannot give a false green",
      not arm.wait_space(CWD, timeout=0, ticket_id="expired")["ready"])
check("on + вытеснение в shadow: красный не обещает, что место расчищается",
      "расчищается" not in err and "сам движок место не освобождает" in err)
with open(arm.ENGINE_CONFIG, "w") as fh:
    json.dump({"heuristics": {"arm_disk_queue": "on", "pressure_evict": "on"}}, fh)
check("pressure_evict=on: красный говорит, что движок освобождает место",
      "движок освобождает место" in arm.red_text({"label": "swift build"}, {"position": 1, "reason": "мало"}, 5))
with open(arm.ENGINE_CONFIG, "w") as fh:
    json.dump({"heuristics": {"arm_disk_queue": "on", "pressure_crisis": "on"}}, fh)
check("pressure_crisis=on: тоже освобождает", "движок освобождает место" in arm.red_text({}, {}, 5))
with open(arm.ENGINE_CONFIG, "w") as fh:
    json.dump({"heuristics": {"arm_disk_queue": "on", "ask_live_builds": "off"}}, fh)
t = arm.red_text({}, {}, 5)
check("всё в shadow и вопросы выключены: про вопрос человеку не говорит",
      "не освобождает" in t and "вопрос" not in t and "расчищается" not in t)
reset("off", free=3)
with open(arm.CONFIG_FILE, "w") as fh:
    json.dump(dict(c2, guard_gb=0), fh)
code, _, _ = arm.hook(hook_in("o1"), sleep=lambda s: None)
check("off: очереди нет", code == 0 and not os.path.exists(arm.QUEUE_LOG))
write_cfg = dict(c2, guard_gb=5)
with open(arm.CONFIG_FILE, "w") as fh:
    json.dump(write_cfg, fh)
check("wait-space: ordinary guard reports low disk", not arm.wait_space(CWD, timeout=0)["ready"])
free_box[0] = int(5.25 * GB)
check("wait-space: requires headroom before giving the green light", not arm.wait_space(CWD, timeout=0)["ready"])

def space_returned(_delay):
    free_box[0] = 7 * GB

check("wait-space: ordinary guard becomes ready in the same call",
      arm.wait_space(CWD, timeout=10, sleep=space_returned)["ready"])
mode("on")
code, _, _ = arm.hook(json.dumps({"hook_event_name": "PreToolUse", "tool_input": {"command": "ls -la"}, "cwd": CWD}), sleep=lambda s: None)
check("лёгкая команда не затрагивается", code == 0)

for agent in ("codex", "claude"):
    reset(free=8)
    with open(arm.CONFIG_FILE, "w") as fh:
        json.dump(c2, fh)
    payload = json.loads(hook_in("first", session=agent))
    if agent == "codex":
        payload["turn_id"] = "turn"
        payload["tool_input"]["command"] = ["swift", "build"]
    code, _, err = arm.hook(json.dumps(payload))
    parked = next(t for t in arm.tickets() if t.get("parked_until"))
    check(f"{agent}: denial carries its own ticket", code == 2 and parked["queue_id"] in err)
    def recover_space(_):
        free_box[0] = 12 * GB
    ready = arm.wait_space(CWD, 3, parked["queue_id"], sleep=recover_space)
    payload["tool_use_id"] = "retry"
    code, _, _ = arm.hook(json.dumps(payload))
    check(f"{agent}: ready without banner, retry holds a lease", ready["ready"] and code == 0
          and arm._read_json(os.path.join(arm.LEASES, "h-retry.json"))["agent"] == agent)
    payload["session_id"] += "-concurrent"
    payload["tool_use_id"] = "parallel"
    code, _, _ = arm.hook(json.dumps(payload))
    check(f"{agent}: second launch cannot spend the same bytes", code == 2)

# The same shell handoff works for both hook payloads, with no original
# arguments in diagnostics and without a second call to the original command.
for agent in ("codex", "claude"):
    reset(free=8)
    c = cfg(hook_max_wait_s=0)
    arm._write_json(arm.CONFIG_FILE, c)
    payload = json.loads(hook_in("managed-" + agent, session=agent, cmd="swift build --jobs 2"))
    if agent == "codex":
        payload["turn_id"] = "turn"
    code, _, err = arm.hook(json.dumps(payload))
    parked = arm.tickets()[0]
    qid = parked["queue_id"]
    check(f"{agent}: managed retry is discoverable without arguments",
          code == 2 and f"run --ticket {qid}" in err and "--jobs" not in err)
    free_box[0] = 15 * GB
    wrong = arm.acquire(c, "build", cwd=CWD, label="swift build", retry_ticket=qid,
                        argv_hash=arm.argv_digest(["swift", "build", "--jobs", "1"]), max_wait=0)
    check(f"{agent}: changed argv cannot claim the ticket", wrong[0] == "rejected" and len(arm.tickets()) == 1)
    args_hash = arm.argv_digest(["swift", "build", "--jobs", "2"])
    result, managed, _, _ = arm.acquire(c, "build", cwd=CWD, label="swift build",
                                         retry_ticket=qid, argv_hash=args_hash, max_wait=0)
    check(f"{agent}: managed command keeps position and agent attribution",
          result == "granted" and managed.data["queue_id"] == qid
          and managed.data["agent"] == agent and not arm.tickets())
    again = arm.acquire(c, "build", cwd=CWD, label="swift build",
                        retry_ticket=qid, argv_hash=args_hash, max_wait=0)
    check(f"{agent}: ticket cannot start the same operation twice", again[0] == "rejected")
    managed.release()

check("compound shell cannot be offered as direct Swift argv",
      arm.hook_swift_argv("swift test && echo done") is None)

reset(free=15)
c = cfg()
c["disk_queue"] = {"backfill": "on"}
first = ticket("install", need=4, enq=time.time() - 50, parked=True)
first["pool"] = "install"
arm._write_json(os.path.join(arm.QUEUE, first["id"] + ".json"), first)
ticket("dormant", need=5, enq=time.time() - 30, parked=True)
outcome, managed, _, _ = arm.acquire(c, "test", cwd=CWD, label="swift test", max_wait=0, backfill=True)
check("opt-in: short test starts only with space reserved for the first request",
      outcome == "granted")
managed.release()
free_box[0] = 14 * GB
outcome, managed, _, _ = arm.acquire(c, "test", cwd=CWD, label="swift test", max_wait=0, backfill=True)
check("backfill cannot use the first request's reserve", outcome == "timeout" and managed is None)
free_box[0] = 15 * GB
first["pool"] = "compile"
arm._write_json(os.path.join(arm.QUEUE, first["id"] + ".json"), first)
outcome, managed, _, _ = arm.acquire(c, "test", cwd=CWD, label="swift test", max_wait=0, backfill=True)
# The head's space is still spared (15 − 4 − 3 = 8), so the plain gate admits it now.
check("a test that spares the head's space starts even in the head's pool", outcome == "granted")
managed.release()

scratch = os.path.join(CWD, "scratch")
os.mkdir(scratch)
check("scratch telemetry takes only explicit paths inside cwd",
      arm.swift_scratch(["swift", "build", "--scratch-path", "scratch"], CWD) == scratch
      and arm.swift_scratch(["swift", "build", "--scratch-path", ".."], CWD) is None)
with open(os.path.join(scratch, "data"), "wb") as fh:
    fh.write(os.urandom(16384))
os.symlink(__file__, os.path.join(scratch, "symlink"))
check("scratch telemetry counts allocated blocks and does not follow symlinks",
      arm.allocated_bytes(scratch) == os.stat(os.path.join(scratch, "data")).st_blocks * 512)
# Use an unrelated empty queue to isolate the reservation measurement.
reset(free=20)
outcome, measured, _, _ = arm.acquire(c, "build", cwd=CWD, label="swift build", max_wait=0)
arm.publish_scratch_growth(measured, scratch, 0)
items, total = arm.reserves(c)
check("live scratch estimate does not reduce the enforced reserve",
      outcome == "granted" and items[0]["estimated_remaining_bytes"] < total
      and items[0]["bytes"] == total)
measured.release()
shutil.rmtree(scratch)

reset(free=12)
# Both contenders share a state directory and begin acquiring on the same barrier.
read_fd, write_fd = os.pipe()
workers = []
for idx in range(2):
    pid = os.fork()
    if pid == 0:
        os.close(write_fd)
        os.read(read_fd, 1)
        outcome, _, _, _ = arm.acquire(cfg(), "build", cwd=CWD, label="swift build",
                                       max_wait=0.2, reservation_ttl=60)
        os._exit(0 if outcome == "granted" else 1 if outcome == "timeout" else 2)
    workers.append(pid)
os.close(read_fd)
os.write(write_fd, b"xx")
os.close(write_fd)
statuses = [os.waitpid(pid, 0)[1] >> 8 for pid in workers]
check("two simultaneous acquisitions: exactly one gets the reservation", sorted(statuses) == [0, 1])

# --- Красный не трогает запущенную работу ---------------------------------------------------------------
reset(free=1)
with open(arm.CONFIG_FILE, "w") as fh:
    json.dump(c2, fh)
kills = []
real_kill = os.kill
os.kill = lambda pid, sig: (kills.append((pid, sig)) if sig else None) or real_kill(pid, sig)
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(5)"])
lease("running", need=3, agent_pid=os.getpid())
code, _, err = arm.hook(hook_in("r1"), sleep=lambda s: None)
os.kill = real_kill
check("красный: сигналов нет никому, запущенная идёт", code == 2 and not kills and child.poll() is None)
child.terminate(); child.wait()
src = open(os.path.join(ENGINE, "arm.py"), encoding="utf-8").read()
section = src[src.index("# --- Disk queue"):src.index("# --- hooks (Claude Code")]
check("в коде очереди нет сигналов и переписывания команд", "os.kill" not in section and "SIGSTOP" not in section and "updatedInput" not in section and "chdir" not in section)

# --- Защита только что допущенного ---------------------------------------------------------------------
reset(free=30)
with open(arm.CONFIG_FILE, "w") as fh:
    json.dump(c2, fh)
wt2 = os.path.join(STATE, "some/deep/worktree")
os.makedirs(wt2)
arm.hook(hook_in("g1", cwd=wt2), sleep=lambda s: None)
check("допущенный: его папка в active_paths", os.path.realpath(wt2) in arm.active_paths())
time.sleep(0.01)
lp = os.path.join(arm.LEASES, arm._hook_id("g1") + ".json")
d = arm._read_json(lp)
d["expires"] = time.time() - 1
arm._write_json(lp, d)
check("…и после конца короткой брони, пока нет PostToolUse", os.path.realpath(wt2) in arm.active_paths())
reset(free=1)
with open(arm.CONFIG_FILE, "w") as fh:
    json.dump(c2, fh)
wt3 = os.path.join(STATE, "some/deep/waiting")
os.makedirs(wt3)
arm.hook(hook_in("g2", cwd=wt3), sleep=lambda s: None)
check("ждущий: его сборку тоже не трогаем", os.path.realpath(wt3) in arm.active_paths())

# --- Расчистка заранее -----------------------------------------------------------------------------------
reset(free=9)
c = cfg()
check("очереди нет: место не расчищаем", arm.clear_demand(c, 9 * GB) is None)
ticket("w1", need=4, enq=time.time() - 9)
ticket("w2", need=2, enq=time.time() - 5)
ticket("w3", need=9, enq=time.time() - 1)
d = arm.clear_demand(c, 9 * GB)
check("цель: потребность первой + пол", d and d["target"] == 12 * GB and d["waiting"] == 3
      and d["queue_id"] == "q-w1")
check("место для первой есть: расчистка не нужна", arm.clear_demand(c, 12 * GB) is None)
rec = arm.record_clear(d, {"taken": [{"path": "~/x", "bytes": GB}]}, False)
check("shadow: только «расчистил бы»", rec["would"] == GB and rec["freed"] == 0)
reset(free=5)
with open(arm.CONFIG_FILE, "w") as fh:
    json.dump(c2, fh)
arm.record_clear({"target": GB}, {"taken": []}, False)
_, _, err = arm.hook(hook_in("w9"), sleep=lambda s: None)
recs = [json.loads(x) for x in open(arm.QUEUE_LOG, encoding="utf-8")]
check("решение ссылается на расчистку", recs[-1].get("clear", {}).get("id", "").startswith("c-"))

# --- why, queue, report, audit ------------------------------------------------------------------------------
qid = next(r["id"] for r in recs if r.get("event") == "timeout_red")
w = arm.why(qid)
check("why: понятный текст с числами", w["found"] and "красный" in w["text"] and "Свободно" in w["text"] and "пол" in w["text"])
arm.record_task({"id": "completed-attempt", "queue_id": qid, "ended": time.time(),
                 "outcome": "fail", "exit": 23, "wait_s": 4, "run_s": 1,
                 "git_head_start": "a" * 40, "git_head_end": "b" * 40})
arm.record_clear({"queue_id": qid}, {"taken": [{"bytes": GB}]}, True)
trace = arm.why(qid)
check("why joins queue, cleanup and result by public ticket ID",
      trace["results"][-1]["exit"] == 23 and "изменился" in trace["text"]
      and "Расчистка по заявке" in trace["text"])
check("why finds a result even without a queue decision", arm.why("completed-attempt")["found"])
check("why: неизвестный id", not arm.why("nope")["found"])
q = arm.queue_view()
check("queue: номер и потребность", q["queue"][0]["n"] == 1 and q["queue"][0]["parked"])
r = arm.queue_report(1)
check("report: числа", r["red"] >= 1 and r["min_free"] == 5 * GB)
out = subprocess.run([sys.executable, os.path.join(ENGINE, "arm.py"), "why", qid], capture_output=True, text=True, env=os.environ)
check("why из командной строки", out.returncode == 0 and "красный" in out.stdout)
# audit на заглушках ps
arm.ps_table = lambda: [(10, 1, 600, "/usr/local/bin/claude --x"), (11, 1, 100, "/usr/local/bin/claude"), (12, 1, 90, "/usr/local/bin/claude"),
                        (20, 10, 300, "/usr/bin/swift-build"),
                        (30, 11, 200, "/bin/zsh -c while [ $(df -k /x | tail -1) -lt 100 ]; do sleep 30; done; xcodebuild")]
cwdmap = {10: os.path.join(STATE, "a"), 20: os.path.join(STATE, "a"), 11: os.path.join(STATE, "b"), 30: os.path.join(STATE, "b"), 12: os.path.join(STATE, "c")}
arm._proc_cwds = lambda pids: {p: cwdmap[p] for p in pids if p in cwdmap}
arm._recent_refusals = lambda *a, **k: ([{"transcript": "t", "count": 2, "last_command": "swift test", "last_free_gb": 4.2}], True)
arm.HOME = STATE
os.makedirs(os.path.join(STATE, ".claude/jobs/j1"))
with open(os.path.join(STATE, ".claude/jobs/j1/state.json"), "w") as fh:
    json.dump({"state": "blocked"}, fh)
a = arm.audit()
check("audit: задачи по состоянию", a["jobs_by_state"] == {"blocked": 1})
states = {s["pid"]: s["state"] for s in a["sessions"]}
check("audit: в сборке", states[10] == "в сборке")
check("audit: ждёт в своём цикле df", states[11] == "ждёт места в своём цикле df" and a["wait_loops"][0]["pid"] == 30)
check("audit: нельзя определить — так и пишет", states[12] == "неизвестно")
check("audit: отказы guard и источники", a["guard_refusals_2h"][0]["count"] == 2 and "ps" in a["sources"])


# --- Симуляция: 12 агентов, авария 18:20–18:40 -----------------------------------------------------------------
# Модель, не настоящий прогон. Старт 8,2 ГБ (начало кривой из журнала), 12 сборок по 2–4 ГБ за 6 минут
# каждая. Сборка падает, если места нет. Упавшая оставляет написанное, и через 10 минут агент повторяет,
# продолжая с того же места (модель в пользу хаоса: на деле часть работы теряется).
# Вытеснитель может вернуть 6,6 ГБ старого (столько вернула чистка 18:39) и сборки, закончившиеся
# 30+ минут назад. Формула света — настоящая disk_gate, с настоящими резервами.
START = 8.2
OLD = 6.6
SIZES = [2, 3, 4, 2.5, 3.5, 2, 3, 4, 2.5, 3, 2, 3.5]
BUILD_S = 360
STEP = 10
HORIZON = 4 * 3600


def chaos():
    free, old = START, OLD
    jobs = [{"size": s, "written": 0.0, "state": "run", "start": 0, "tries": 1, "fail": 0} for s in SIZES]
    mn, t, fails = free, 0, 0
    while t < HORIZON and any(j["state"] != "done" for j in jobs):
        for j in jobs:
            if j["state"] == "retry" and t >= j["start"]:
                j["state"] = "run"   # написанное остаётся: повтор продолжает с того же места
                j["tries"] += 1
            if j["state"] == "run":
                dw = j["size"] / BUILD_S * STEP
                if free < dw:
                    j["state"], j["start"] = "retry", t + 600
                    j["fail"] += 1
                    fails += 1
                    continue
                j["written"] += dw
                free -= dw
                if j["written"] >= j["size"] - 1e-6:
                    j.update(state="done", end=t)
        # вытеснитель без очереди: аварийно ниже 3 ГБ, как 31.10; всё, что готово 30+ мин, и остатки упавших
        if free < 3:
            free += old
            old = 0
            for j in jobs:
                if j["state"] == "done" and t - j["end"] >= 1800 and not j.get("evicted"):
                    j["evicted"] = True
                    free += j["size"]
        mn = min(mn, free)
        t += STEP
    done = sum(j["state"] == "done" for j in jobs)
    return {"min": mn, "done": done, "fails": fails, "end_s": t, "wait_max": 0}


def previous_clear_target(cfg, free, now):
    floor = arm.disk_cfg(cfg)["floor_gb"] * GB
    _, reserved = arm.reserves(cfg, now, {})
    order = arm.disk_order(cfg, arm.tickets(now), now)
    needed = sum(t["need"] for t in order[:2]) if order else 6 * GB
    target = floor + reserved + needed
    return {"target": target} if free < target else None


def queued(clear_target=arm.clear_demand):
    reset("on", free=int(START))
    free_box[0] = int(START * GB)
    c = cfg()
    c["pools"]["compile"]["limit"] = 2
    state = {"free": START, "old": OLD}
    arm._free_now = lambda: int(state["free"] * GB)
    jobs = [{"id": f"j{i}", "size": s, "written": 0.0, "state": "wait", "enq": i * 0.001, "tid": None} for i, s in enumerate(SIZES)]
    t0 = time.time()
    for j in jobs:
        ticket(j["id"], need=j["size"], enq=t0 - 100000 + j["enq"])
    mn, t, cleared = state["free"], 0, 0.0
    limit = c["pools"]["compile"]["limit"]
    while t < HORIZON and any(j["state"] != "done" for j in jobs):
        # Настоящие резервы: аренды с потребностью, тают как в проде (часы подменяем возрастом).
        for f in os.listdir(arm.LEASES):
            os.unlink(os.path.join(arm.LEASES, f))
        for j in jobs:
            if j["state"] == "run":
                lease(j["id"], need=max(0.0, j["size"] - j["written"]), age=0)
        running = sum(j["state"] == "run" for j in jobs)
        now = time.time()
        ts = arm.tickets(now)
        # Просьба к вытеснителю: тот же clear_demand, что у постоянного процесса.
        d = clear_target(c, int(state["free"] * GB), now=now)
        if d and state["free"] * GB < d["target"]:
            if state["old"] > 0:
                state["free"] += state["old"]
                cleared += state["old"]
                state["old"] = 0
            for j in jobs:
                if j["state"] == "done" and t - j["end"] >= 1800 and not j.get("evicted"):
                    j["evicted"] = True
                    state["free"] += j["size"]
                    cleared += j["size"]
        for j in jobs:
            if j["state"] == "wait" and running < limit:
                g = arm.disk_gate(c, {"id": j["id"], "need": int(j["size"] * GB)}, ts, {}, now, free=int(state["free"] * GB))
                if g["light"] == "green" and g["position"] == 1:
                    os.unlink(os.path.join(arm.QUEUE, j["id"] + ".json"))
                    j.update(state="run", started=t)
                    running += 1
                    lease(j["id"], need=j["size"], age=0)
                    ts = arm.tickets(now)
                break
        for j in jobs:
            if j["state"] == "run":
                dw = j["size"] / BUILD_S * STEP
                j["written"] += dw
                state["free"] -= dw
                if j["written"] >= j["size"] - 1e-6:
                    j.update(state="done", end=t)
        mn = min(mn, state["free"])
        t += STEP
    waits = sorted(j.get("started", HORIZON) for j in jobs)
    return {"min": mn, "done": sum(j["state"] == "done" for j in jobs), "fails": 0, "end_s": t, "wait_median": waits[len(waits) // 2],
            "wait_max": waits[-1], "cleared": cleared, "unstarted": sum(j["state"] == "wait" for j in jobs)}


a1 = chaos()
a2 = queued()
previous = queued(previous_clear_target)
print(f"сравнение целей расчистки: старый режим {previous['done']} задач за {previous['end_s'] // 60} мин, "
      f"удалено {previous['cleared']:.1f} ГБ; новый {a2['done']} задач за {a2['end_s'] // 60} мин, "
      f"удалено {a2['cleared']:.1f} ГБ")
# 13.11: with only the head held for, the queue no longer stalls behind summed needs (the same
# twelve tasks took 221 min before, 161 after), and both clear targets then remove the same.
check("точечная цель в сценарии сохраняет темп и удаляет не больше",
      a2["done"] == previous["done"] and a2["end_s"] <= previous["end_s"] and a2["cleared"] <= previous["cleared"])
print(f"симуляция без очереди: минимум {a1['min']:.1f} ГБ; завершилось {a1['done']} из 12; падений от нехватки места {a1['fails']}; всё заняло {a1['end_s']//60} мин")
print(f"симуляция с очередью: минимум {a2['min']:.1f} ГБ; завершилось {a2['done']} из 12; падений 0; всё заняло {a2['end_s']//60} мин; "
      f"ждали медиана {a2['wait_median']//60} мин, максимум {a2['wait_max']//60} мин; расчищено {a2['cleared']:.1f} ГБ; не начались {a2['unstarted']}")
check("симуляция: без очереди падает диск до нуля", a1["min"] < 1 and a1["fails"] > 0)
check("симуляция: с очередью минимум выше критического", a2["min"] >= 5)
check("симуляция: с очередью ни одного падения и не меньше завершённых", a2["fails"] == 0 and a2["done"] >= a1["done"])

shutil.rmtree(STATE, ignore_errors=True)
sys.exit(check.done())
