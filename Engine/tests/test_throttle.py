# -*- coding: utf-8 -*-
"""Очередь сборок: SIGSTOP/SIGCONT подменены, ps и свободное место — заглушки."""
import os, sys, signal, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _engine import load, Checks
dc = load({})
GB = dc.GB
me = os.getuid()
check = Checks()

sent = []
starts = {}
dc._throttle_signal = lambda pid, sig: sent.append((pid, sig)) or True
dc.proc_start = lambda pid: starts.get(pid)
dc.notify = lambda t, x, **kwargs: notes.append((t, x))
notes = []


def P(pid, ppid, cmd, etime, stopped=False, uid=None):
    starts.setdefault(pid, f"{1_000_000 - etime}.000000")
    return {"pid": pid, "ppid": ppid, "uid": me if uid is None else uid, "stopped": stopped,
            "etime": etime, "cmd": cmd}


XB = "/Applications/Xcode.app/Contents/Developer/usr/bin/xcodebuild -project App.xcodeproj -scheme App build"
SB = "/Applications/Xcode.app/Contents/SharedFrameworks/SwiftBuild.framework/Versions/A/PlugIns/SWBBuildService.bundle/Contents/MacOS/SWBBuildService"


def world(stopped=()):
    """Две сборки xcodebuild (старая 100, молодая 200 с потомками), swift test, посторонние."""
    return [
        P(50, 1, "/bin/zsh -c xcodebuild -scheme Old", 4000),
        P(100, 50, XB.replace("App build", "Old build"), 3000, stopped=100 in stopped),
        P(200, 1, XB, 600, stopped=200 in stopped),
        P(201, 200, SB, 590, stopped=201 in stopped),
        P(202, 201, "/usr/bin/clang -cc1 x.c", 5, stopped=202 in stopped),
        P(203, 200, "/Applications/Simulator.app/Contents/MacOS/Simulator", 500),
        P(204, 200, "/usr/bin/foreign", 500, uid=me + 1),
        P(300, 1, "/usr/bin/swift-test --parallel", 1200, stopped=300 in stopped),
        P(400, 1, "/usr/bin/python3 app.py xcodebuild", 99999),
        P(401, 1, "/Applications/Xcode.app/Contents/MacOS/Xcode", 99999),
    ]


roots = sorted(r["pid"] for r in dc.build_roots(world()))
check("корни: xcodebuild 100, 200, swift-test 300 (не zsh -c, не python, не Xcode.app)", roots == [100, 200, 300])
check("cargo build — корень, cargo run — нет",
      dc.THROTTLE_ROOT_RX.match("/opt/rust/bin/cargo build --release") and not dc.THROTTLE_ROOT_RX.match("cargo run"))

# много места — ничего
r = dc.throttle_tick(free=20 * GB, procs=world())
check("20 ГБ — действий нет, сигналов нет", r["action"] is None and not sent)

# 3 ГБ, три сборки — приостановить самую молодую (200) с потомками, без приложения и чужого
r = dc.throttle_tick(free=3 * GB, procs=world())
check("3 ГБ → pause молодой 200", r["action"] == "pause" and r["target"]["pid"] == 200)
check("SIGSTOP корню первым, затем 201, 202", sent == [(200, signal.SIGSTOP), (201, signal.SIGSTOP), (202, signal.SIGSTOP)])
check("Simulator.app и чужой uid не тронуты", all(p not in (203, 204) for p, _ in sent))
saved = json.load(open(dc.THROTTLE_FILE))["paused"]
check("запись: pid + старт + потомки", saved[0]["pid"] == 200 and saved[0]["start"] == starts[200]
      and [c["pid"] for c in saved[0]["children"]] == [201, 202])
check("уведомление «приостановлена»", not notes)
check("статус показывает приостановленную", dc.throttle_summary()["paused"][0]["pid"] == 200)

# следующий проход: работают 100 и 300 — приостановить 300 (моложе 100)
sent.clear()
r = dc.throttle_tick(free=3 * GB, procs=world(stopped={200, 201, 202}))
check("второй проход → pause 300", r["action"] == "pause" and r["target"]["pid"] == 300)
# третий: работает одна 100 — её не трогать
sent.clear()
r = dc.throttle_tick(free=2 * GB, procs=world(stopped={200, 201, 202, 300}))
check("одна работает — её не трогаем", r["action"] is None and not sent)

# 6 ГБ — между порогами: ничего
r = dc.throttle_tick(free=6 * GB, procs=world(stopped={200, 201, 202, 300}))
check("6 ГБ (гистерезис) — ничего", r["action"] is None and not sent)

# 9 ГБ — продолжить старейшую из приостановленных (300 стартовала раньше 200)
r = dc.throttle_tick(free=9 * GB, procs=world(stopped={200, 201, 202, 300}))
check("9 ГБ → resume старейшей 300", r["action"] == "resume" and r["target"]["pid"] == 300 and sent == [(300, signal.SIGCONT)])
sent.clear()
dc.config = lambda: {"notify_build_ready": True}
r = dc.throttle_tick(free=9 * GB, procs=world(stopped={200, 201, 202}))
check("затем 200: потомки и корень", r["action"] == "resume" and sorted(p for p, _ in sent) == [200, 201, 202]
      and all(s == signal.SIGCONT for _, s in sent))
check("очередь пуста", dc.load_throttle() == [])
check("уведомление «продолжена»", len(notes) == 1 and "продолжилась" in notes[-1][0])

# работающих не осталось, но места нет — не продолжать: иначе последняя сборка добивает диск
sent.clear()
dc.throttle_tick(free=3 * GB, procs=world())   # pause 200
w = [p for p in world(stopped={200, 201, 202}) if p["pid"] not in (100, 300)]
sent.clear()
r = dc.throttle_tick(free=1.6 * GB, procs=w)
check("работающих нет, 1,6 ГБ → пауза держится", r["action"] is None and not sent)
# …место вернулось до порога паузы — продолжить, не дожидаясь 8 ГБ
r = dc.throttle_tick(free=5 * GB, procs=w)
check("работающих нет, 5 ГБ → resume", r["action"] == "resume" and r["target"]["pid"] == 200)
# …или ждёт дольше THROTTLE_MAX_HOLD_LAST и не у нуля — продолжить, чтобы не висела вечно
sent.clear()
dc.throttle_tick(free=3 * GB, procs=world())   # pause 200
q = json.load(open(dc.THROTTLE_FILE))
q["paused"][0]["ts"] -= dc.THROTTLE_MAX_HOLD_LAST + 1
dc._write_atomic(dc.THROTTLE_FILE, json.dumps(q))
sent.clear()
r = dc.throttle_tick(free=0.5 * GB, procs=w)
check("долгая пауза, но 0,5 ГБ → держится", r["action"] is None)
r = dc.throttle_tick(free=2 * GB, procs=w)
check("долгая пауза, 2 ГБ → resume", r["action"] == "resume" and r["target"]["pid"] == 200)

# переиспользованный pid: старт другой — сигнала нет, запись вычищена
sent.clear()
dc.throttle_tick(free=3 * GB, procs=world())   # pause 200
starts[200] = "42.000000"
sent.clear()
r = dc.throttle_tick(free=9 * GB, procs=world(stopped={200, 201, 202}))
check("pid переиспользован → корню сигнала нет", (200, signal.SIGCONT) not in sent)
check("потомков ушедшего корня продолжили", sorted(p for p, _ in sent) == [201, 202])
check("запись вычищена", dc.load_throttle() == [] and r["dropped"])
starts[200] = f"{1_000_000 - 600}.000000"

# чужая остановка (человек сам остановил) не считается работающей и не продолжается
sent.clear()
r = dc.throttle_tick(free=9 * GB, procs=world(stopped={100}))
check("остановленную не нами не продолжаем", r["action"] is None and not sent)
r = dc.throttle_tick(free=3 * GB, procs=world(stopped={100}))
check("при 3 ГБ работают 200 и 300 → pause 200", r["action"] == "pause" and r["target"]["pid"] == 200)
sent.clear()
r = dc.throttle_tick(free=3 * GB, procs=world(stopped={100, 200, 201, 202}))
check("…и больше никого (300 — последняя работающая)", r["action"] is None and not sent)

# dry-run: ни сигналов, ни записи
dc._write_atomic(dc.THROTTLE_FILE, json.dumps({"paused": []}))
sent.clear()
r = dc.throttle_tick(act=False, free=3 * GB, procs=world())
check("dry-run: было бы pause, сигналов и записи нет",
      r["action"] == "pause" and not sent and dc.load_throttle() == [])

# выключатель: не приостанавливать, приостановленное — продолжить
dc.throttle_tick(free=3 * GB, procs=world())
sent.clear()
r = dc.throttle_tick(free=1 * GB, procs=world(stopped={200, 201, 202}), cfg={"throttle": False})
check("throttle: false → продолжить приостановленное", r["action"] == "resume")
r = dc.throttle_tick(free=1 * GB, procs=world(), cfg={"throttle": False})
check("throttle: false → не приостанавливать", r["action"] is None)

# пороги из config
check("пороги из config", dc._throttle_limits({"throttle_pause_gb": 2, "throttle_resume_gb": 5}) == (2.0, 5.0))
check("плохие пороги → по умолчанию", dc._throttle_limits({"throttle_pause_gb": "x", "throttle_resume_gb": True}) == (4.0, 8.0))
check("resume не ниже pause", dc._throttle_limits({"throttle_pause_gb": 10}) == (10.0, 10.0))

# блокировка: занятый flock → busy, ничего не делает
import fcntl
with open(dc.THROTTLE_LOCK, "a+") as fh:
    fcntl.flock(fh, fcntl.LOCK_EX)
    import subprocess
    code = ("import sys; sys.path.insert(0, %r); from _engine import load; dc = load({}); "
            "import os; dc.STATE_DIR = %r; dc.THROTTLE_LOCK = %r; "
            "print(dc.throttle_tick(act=False, free=1, procs=[]).get('busy'))"
            % (os.path.dirname(os.path.abspath(__file__)), dc.STATE_DIR, dc.THROTTLE_LOCK))
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True).stdout.strip()
check("занятая блокировка → busy", out == "True")

import arm
from unittest.mock import patch

dc._save_throttle([], {})
sent.clear()
binding = {"class": "build", "source": "run", "child_pid": 200, "child_start": starts[200]}
limits = {"throttle_pause_gb": 9, "throttle_resume_gb": 11}
with patch.object(arm, "leases", return_value=[binding]):
    rep = dc.throttle_tick(free=8 * GB, cfg=limits, managed=True, procs=world())
    check("reserve breach pauses the sole verified managed build", rep["action"] == "pause"
          and sent == [(200, signal.SIGSTOP), (201, signal.SIGSTOP), (202, signal.SIGSTOP)])
    sent.clear()
    restarted = load({})
    restarted.STATE_DIR = dc.STATE_DIR
    restarted.THROTTLE_FILE, restarted.THROTTLE_LOCK = dc.THROTTLE_FILE, dc.THROTTLE_LOCK
    restarted.proc_start, restarted._throttle_signal = dc.proc_start, dc._throttle_signal
    stopped = world(stopped={200, 201, 202})
    rep = restarted.throttle_tick(free=10 * GB, cfg=limits, managed=True, procs=stopped)
    check("restart leaves the build paused below the recovery threshold", rep["action"] is None and not sent)
    rep = restarted.throttle_tick(free=12 * GB, cfg=limits, managed=True, procs=stopped)
    check("restart resumes only the journaled process tree", rep["action"] == "resume"
          and sent == [(201, signal.SIGCONT), (202, signal.SIGCONT), (200, signal.SIGCONT)])

sys.exit(check.done())
