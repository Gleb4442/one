# -*- coding: utf-8 -*-
"""Сторож зависших сборок в ARM (13.11): когда сборка считается зависшей, когда её прерывают,
что видит агент. Песочница: своё состояние в $TMPDIR, время и процессор подменены; прерывается
только свой дочерний `sleep`.
"""
import json
import os
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
ENGINE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ENGINE)
from _engine import Checks  # noqa: E402

STATE = os.path.realpath(tempfile.mkdtemp(prefix="arm-hang-"))
os.environ["DISKCARE_STATE_DIR"] = STATE
import arm  # noqa: E402

assert arm.ARM_DIR.startswith(STATE)
check = Checks()
wd = arm.watchdog_cfg({})

# --- Время процессора из ps ----------------------------------------------------------------------------
check("ps TIME: мм:сс", arm.parse_cputime("1:02.50") == 62.5)
check("ps TIME: чч:мм:сс", arm.parse_cputime("01:00:01") == 3601)
check("ps TIME: дни", arm.parse_cputime("2-00:00:00") == 2 * 86400)
own = arm.tree_cpu_s(os.getpid())
check("свой процесс: время процессора читается", own is not None and own >= 0)

# --- Обычная длительность по истории -------------------------------------------------------------------
arm._ensure_dirs()
now = time.time()
with open(arm.TASK_LOG, "w", encoding="utf-8") as fh:
    for s in (40, 50, 60, 70, 80, 90, 100, 110, 120, 300):
        fh.write(json.dumps({"label": "swift test", "outcome": "ok", "run_s": s, "ended": now - 60}) + "\n")
    fh.write(json.dumps({"label": "swift test", "outcome": "hung", "run_s": 9000, "ended": now - 60}) + "\n")
    fh.write(json.dumps({"label": "xcodebuild", "outcome": "ok", "run_s": 50, "ended": now - 60}) + "\n")
check("p90 своих завершённых запусков; прерванные не в счёт", arm.typical_run_s("swift test", now) == 300)
check("мало истории — None", arm.typical_run_s("xcodebuild", now) is None)

# --- Правило -------------------------------------------------------------------------------------------
check("порог: не меньше 15 мин, даже если обычно 1 мин", arm.hang_limit_s(wd, 60) == 900)
check("порог: втрое дольше обычного", arm.hang_limit_s(wd, 600) == 1800)
check("порог без истории: 30 мин", arm.hang_limit_s(wd, None) == 1800)
idle = [(0, 100.0), (200, 100.5), (400, 101.0)]
busy = [(0, 100.0), (200, 160.0), (400, 220.0)]
check("рано — не трогаем", arm.hang_verdict(wd, 600, 60, idle, waiting=3) is None)
check("долго и без процессора, очередь ждёт — прервать", arm.hang_verdict(wd, 1200, 60, idle, waiting=3) == "stop")
check("долго и без процессора, никто не ждёт — только предупредить", arm.hang_verdict(wd, 1200, 60, idle, waiting=0) == "warn")
check("долго, но работает (процессор тратится) — не трогаем", arm.hang_verdict(wd, 1200, 60, busy, waiting=3) is None)
check("тишину ещё не видели 5 мин — не трогаем", arm.hang_verdict(wd, 1200, 60, idle[-2:], waiting=3) is None)
check("режим shadow — только предупреждение", arm.hang_verdict(dict(wd, mode="shadow"), 1200, 60, idle, waiting=3) == "warn")
check("режим off — ничего", arm.hang_verdict(dict(wd, mode="off"), 1200, 60, idle, waiting=3) is None)

# --- Сторож на настоящем дочернем процессе -------------------------------------------------------------
clock = [1000.0]
said = []


def watch_for(child, waiting, cpu_values):
    cpu_iter = iter(cpu_values)
    w = arm.HangWatch({}, child, "swift test", t_start=0.0, clock=lambda: clock[0],
                      cpu=lambda pid: next(cpu_iter), waiting=lambda: waiting, say=said.append)
    w.typical = 60
    return w


child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
try:
    w = watch_for(child, 2, [10.0] * 10)
    for t in (1000, 1200, 1400):
        clock[0] = t
        w.tick()
    check("предупреждение агенту: сколько идёт, сколько обычно, что будет",
          len(said) == 1 and "похоже, зависла" in said[0] and "прервёт" in said[0] and "~1 мин" in said[0])
    check("до конца отсрочки не прерывает", child.poll() is None and not w.stopped)
    clock[0] = 1400 + wd["grace_s"]
    w.tick()
    child.wait(timeout=30)
    check("после отсрочки прерывает свою сборку", w.stopped and child.poll() is not None)
    text = w.report(1500)
    check("объяснение в выводе: что случилось и что делать дальше",
          "ARM прервал «swift test»" in text and "Посмотри вывод выше" in text)
finally:
    if child.poll() is None:
        child.kill()

said.clear()
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
try:
    w = watch_for(child, 0, [10.0] * 10)
    for t in (1000, 1200, 1400, 1600, 1800):
        clock[0] = t
        w.tick()
    check("никто не ждёт: предупреждает один раз и не трогает", len(said) == 1 and "не трогает" in said[0]
          and child.poll() is None and not w.stopped)
finally:
    child.kill()
    child.wait()

said.clear()
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
try:
    w = watch_for(child, 3, [10.0, 10.0, 10.0, 80.0, 150.0])
    for t in (1000, 1200, 1400):
        clock[0] = t
        w.tick()
    clock[0] = 1400 + wd["grace_s"]
    w.tick()
    clock[0] += 200
    w.tick()
    check("ожила за время отсрочки — не прерывает", child.poll() is None and not w.stopped)
finally:
    child.kill()
    child.wait()

# --- Сборку остановил DiskPulse (SIGSTOP троттла) — это пауза, а не зависание (28.11) -------------
import signal  # noqa: E402
said.clear()
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
try:
    check("идущий процесс не считается остановленным", arm.tree_stopped(child.pid) is False)
    os.kill(child.pid, signal.SIGSTOP)
    for _ in range(50):
        if arm.tree_stopped(child.pid):
            break
        time.sleep(0.05)
    check("SIGSTOP виден по ps (состояние T)", arm.tree_stopped(child.pid) is True)
    cpu_iter = iter([10.0] * 20)
    w = arm.HangWatch({}, child, "swift test", t_start=900.0, clock=lambda: clock[0],
                      cpu=lambda pid: next(cpu_iter), waiting=lambda: 5, say=said.append)
    w.typical = 60
    for t in range(1000, 4000, 200):
        clock[0] = t
        w.tick()
    check("остановленную троттлом сборку не предупреждает и не прерывает",
          not said and not w.stopped and child.poll() is None)
    check("время на паузе не идёт в длительность", w.paused_s >= 2800)
    os.kill(child.pid, signal.SIGCONT)
    w.stopped_fn = lambda pid: False
    for t in (4000, 4200, 4400):
        clock[0] = t
        w.tick()
    check("после продолжения: прошло мало своего времени — не трогает", not said and not w.stopped)
finally:
    os.kill(child.pid, signal.SIGCONT)
    child.kill()
    child.wait()
check("ps не читается про чужой pid — None", arm.tree_stopped(2 ** 22 + 12345) is None)

import shutil  # noqa: E402
shutil.rmtree(STATE, ignore_errors=True)
sys.exit(check.done())
