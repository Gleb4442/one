# -*- coding: utf-8 -*-
"""Объяснение кризиса места и вопросы «поставить сборку на паузу» (heuristics.crisis_explain).

Сценарий 2026-11-02: место падает 8 ГБ за 10 мин до 150 МБ, три параллельные сборки,
своп ~9 ГБ. SIGSTOP/SIGCONT, ps, lsof, уведомления — заглушки.
"""
import json
import os
import signal
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from _engine import load, Checks  # noqa: E402

dc = load({})
GB, MB = dc.GB, dc.MB
me = os.getuid()
check = Checks()

sent, notes, starts = [], [], {}
dc._throttle_signal = lambda pid, sig: sent.append((pid, sig)) or True
dc.proc_start = lambda pid: starts.get(pid)
dc.notify = lambda t, x: notes.append((t, x))
dc.decisions_ui_alive = lambda: True

XB = "/Applications/Xcode.app/Contents/Developer/usr/bin/xcodebuild"
SB = ("/Applications/Xcode.app/Contents/SharedFrameworks/SwiftBuild.framework/Versions/A/PlugIns/"
      "SWBBuildService.bundle/Contents/MacOS/SWBBuildService")
HOME = "/Users/me"


def P(pid, ppid, cmd, etime, stopped=False):
    starts.setdefault(pid, f"{1_000_000 - etime}.000000")
    return {"pid": pid, "ppid": ppid, "uid": me, "stopped": stopped, "etime": etime, "cmd": cmd}


def world(stopped=(), only=None):
    """Три сборки: две проекта Alpha (воркtree двух задач), одна проекта Beta."""
    procs = [
        P(100, 1, f"{XB} -project Alpha.xcodeproj -scheme Alpha build", 1800, 100 in stopped),
        P(101, 100, SB, 1790, 101 in stopped),
        P(200, 1, f"{XB} -project Alpha.xcodeproj -scheme Alpha test", 900, 200 in stopped),
        P(201, 200, SB, 890, 201 in stopped),
        P(300, 1, f"{XB} -workspace Beta.xcworkspace -scheme Beta build", 300, 300 in stopped),
        P(500, 1, "/Applications/ChatGPT.app/Contents/MacOS/ChatGPT", 99999),
    ]
    return [p for p in procs if only is None or p["pid"] in only or p["ppid"] in only]


CWDS = {100: f"{HOME}/dev/Alpha/.claude/worktrees/fix-map", 200: f"{HOME}/dev/Alpha/.claude/worktrees/chat-buttons",
        300: f"{HOME}/dev/Beta"}
JOBS = {"j1": {"worktree": CWDS[100], "cwd": CWDS[100], "name": "Починить зум карты", "terminal": False},
        "j2": {"worktree": CWDS[200], "cwd": CWDS[200], "name": "Кнопки в чате", "terminal": False}}
MEM = {"swap_used_bytes": 9 * GB, "top": [
    {"name": "ChatGPT", "kind": "app", "bytes": 3 * GB}, {"name": "Google Chrome", "kind": "app", "bytes": 2 * GB},
    {"name": "kernel_task", "kind": "system", "bytes": 5 * GB}, {"name": "Симулятор", "kind": "sim", "bytes": GB}]}
RATE = -8 * GB / 600   # 8 ГБ за 10 мин


def tick(free=150 * MB, procs=None, rate=RATE, **kw):
    return dc.crisis_explain_tick(free, rate, procs=procs if procs is not None else world(), jobs=JOBS,
                                  cwds=CWDS, mem=MEM, state={}, pressure={}, **kw)


def pending():
    return dc.load_decisions()["pending"]


# --- умолчания ---------------------------------------------------------------------------
check("crisis_explain по умолчанию on, остальное как было",
      dc.HEURISTICS["crisis_explain"] == "on" and dc.HEURISTICS["pressure_evict"] == "shadow"
      and dc.HEURISTICS["pressure_crisis"] == "shadow" and dc.HEURISTICS["arm_disk_queue"] == "shadow")

# --- выше порога и не тает — молчим --------------------------------------------------------
check("6 ГБ и тает — не объясняем", tick(free=6 * GB) is None and not notes)
check("3 ГБ, но место не тает — не объясняем", tick(free=3 * GB, rate=0) is None and not notes)

# --- сводка: три сборки и своп ------------------------------------------------------------
sec = tick()
text = "\n".join(sec["lines"])
check("сводка есть", sec is not None and sec["active"])
check("сколько свободно, скорость и минуты до нуля",
      "Свободно 150 МБ" in sec["headline"] and "0,8 ГБ/мин" in sec["headline"]
      and "примерно через 1 мин" in sec["headline"])
check("три сборки, идут три", "сборки: 3 (идут 3, на паузе 0)" in text)
check("каждая: проект, воркtree, задача, сколько идёт",
      "проект Alpha, воркtree fix-map, задача «Починить зум карты»" in text
      and "воркtree chat-buttons, задача «Кнопки в чате»" in text
      and "проект Beta" in text and "идёт 30 мин" in text and "идёт 5 мин" in text)
check("своп на диске и кто ест память (без системного)",
      "Своп на диске: 9.0 ГБ" in text and "ChatGPT 3.0 ГБ" in text and "Google Chrome 2.0 ГБ" in text
      and "kernel_task" not in text)
check("программы — только совет, DiskPulse их не закрывает", "DiskPulse программы не закрывает" in text)
check("что сделано: «ничего»", "DiskPulse уже: ничего" in text)
check("сказано, что пауза продолжится сама от 8 ГБ", "продолжу сам, когда свободно станет 8 ГБ" in text)
check("секция для status.json", dc.crisis_explain_section()["headline"] == sec["headline"])
check("одно уведомление с кем и что делать",
      len(notes) == 1 and "150 МБ" in notes[0][0] and "Пишут 3 сб." in notes[0][1] and "своп 9.0 ГБ" in notes[0][1])

# --- вопросы: «поставить на паузу» каждой ----------------------------------------------------
pend = pending()
pause = [x for x in pend if x["sweep"] == "build_pause"]
check("вопрос о паузе для каждой из трёх сборок", sorted(x["target"]["pid"] for x in pause) == [100, 200, 300])
check("кнопка «Поставить на паузу», в тексте — что продолжу от 8 ГБ",
      all(x["verb"] == "Поставить на паузу" and "8 ГБ" in x["safe"] and "не завершается" in x["safe"] for x in pause))
tick()
check("повтор — без нового уведомления и с теми же id",
      len(notes) == 1 and sorted(x["id"] for x in pending() if x["sweep"] == "build_pause")
      == sorted(x["id"] for x in pause))

# вопросы о живых сборках к удалению остаются в том же списке
dc.update_decisions(lambda d: d["pending"].append({"id": "live1", "sweep": "live_build_ask", "path": "/x", "short": "/x",
                                                  "bytes": GB, "idle_s": 4000, "title": "t", "explain": "e",
                                                  "safe": "s", "identity": [1, 2, 3], "expires": 2e9}))
tick()
sweeps = [x["sweep"] for x in pending()]
check("пауза впереди, вопрос об удалении сборки — в том же списке",
      sweeps[:3] == ["build_pause"] * 3 and "live_build_ask" in sweeps)

# --- последняя сборка: вопрос тоже задаётся -------------------------------------------------
sec = tick(procs=world(only={300}))
one = [x for x in pending() if x["sweep"] == "build_pause"]
check("одна сборка — вопрос о паузе всё равно есть", [x["target"]["pid"] for x in one] == [300]
      and "последняя идущая сборка" in one[0]["explain"])

# --- согласие → SIGSTOP нужного pid, через очередь ---------------------------------------
dc.throttle_procs = lambda: world(only={300})
dc.free_bytes = lambda: 150 * MB
sent.clear()
res = dc.answer_decision(one[0]["id"], True, by="human")
check("согласие: SIGSTOP корню 300", res["ok"] and sent == [(300, signal.SIGSTOP)])
saved = dc.load_throttle()
check("запись очереди: по решению человека, продолжение от 8 ГБ",
      saved and saved[0]["pid"] == 300 and saved[0]["by"] == "human" and saved[0]["manual"]
      and saved[0]["resume_gb"] == 8)
check("ответ говорит, когда продолжу", "8 ГБ" in res["reason"])

# очередь не снимает паузу человека, пока нет 8 ГБ (даже если других сборок нет)
sent.clear()
r = dc.throttle_tick(free=3 * GB, procs=world(stopped={300}, only={300}))
check("3 ГБ, других нет — пауза человека держится", r["action"] is None and not sent)
sec = tick(procs=world(stopped={300}, only={300}))
res_q = [x for x in pending() if x["sweep"] == "build_resume"]
check("стоящей предлагают «Продолжить»", [x["target"]["pid"] for x in res_q] == [300]
      and res_q[0]["verb"] == "Продолжить" and "по вашему решению" in "\n".join(sec["lines"]))

# «Продолжить» — SIGCONT, и очередь её сама 15 мин не останавливает
dc.throttle_procs = lambda: world(stopped={300}, only={300})
sent.clear()
res = dc.answer_decision(res_q[0]["id"], True, by="human")
check("«Продолжить»: SIGCONT 300", res["ok"] and sent == [(300, signal.SIGCONT)] and dc.load_throttle() == [])
sent.clear()
r = dc.throttle_tick(free=500 * MB, eta_s=120, procs=world(only={300}))
check("после «Продолжить» очередь её не останавливает", r["action"] is None and not sent
      and r["skip"] == "человек попросил не останавливать")
dc._write_atomic(dc.THROTTLE_FILE, json.dumps({"paused": []}))

# --- pid сменился → отказ, сигналов нет -------------------------------------------------------
dc.throttle_procs = lambda: world()
tick()
q = next(x for x in pending() if x["sweep"] == "build_pause" and x["target"]["pid"] == 200)
starts[200] = "42.000000"   # pid переиспользован другим процессом
sent.clear()
try:
    dc.answer_decision(q["id"], True, by="human")
    refused = False
except dc.Refused as exc:
    refused = "ничего не сделано" in str(exc)
check("pid сменился → отказ, сигналов нет", refused and not sent and dc.load_throttle() == [])
starts[200] = f"{1_000_000 - 900}.000000"

# команда другая (тот же pid и старт, но не та сборка) → отказ
tick()
q = next(x for x in pending() if x["sweep"] == "build_pause" and x["target"]["pid"] == 300)
dc.throttle_procs = lambda: [dict(p, cmd=f"{XB} -scheme Other build") if p["pid"] == 300 else p for p in world()]
sent.clear()
try:
    dc.answer_decision(q["id"], True, by="human")
    refused = False
except dc.Refused:
    refused = True
check("другая команда под тем же pid → отказ", refused and not sent)
dc.throttle_procs = lambda: world()

# «Не трогать» — полчаса не спрашивать об этой сборке
tick()
q = next(x for x in pending() if x["sweep"] == "build_pause" and x["target"]["pid"] == 100)
dc.answer_decision(q["id"], False, by="human")
tick()
check("«Не трогать» — вопрос о ней снят, о других остался",
      sorted(x["target"]["pid"] for x in pending() if x["sweep"] == "build_pause") == [200, 300])

# --- автопауза очереди всегда сообщается -------------------------------------------------
notes.clear()
sent.clear()
quiet = dict(dc.config(), notify=False)   # так зовёт кризисный сценарий
r = dc.throttle_tick(free=3 * GB, procs=world(), cfg=quiet, eta_s=200)
check("очередь поставила на паузу молодую 300", r["action"] == "pause" and r["target"]["pid"] == 300)
check("уведомление есть даже при тихом сценарии: что, почему, когда продолжу",
      notes and "приостановлена" in notes[-1][0] and "Почему: свободно 3.0 ГБ" in notes[-1][1]
      and "Продолжу сам" in notes[-1][1] and "Ничего не удалено" in notes[-1][1])
summ = dc.throttle_summary()
check("строка статуса: что, почему, когда",
      "сборка xcodebuild Beta" in summ["paused"][0]["text"] and "Почему" in summ["paused"][0]["text"]
      and "Продолжу сам" in summ["paused"][0]["text"] and summ["notice"]["action"] == "pause")
sec = tick(procs=world(stopped={300}))
check("в сводке: «поставил на паузу» и сборка на паузе (DiskPulse)",
      "поставил на паузу xcodebuild Beta" in "\n".join(sec["lines"]) and "(DiskPulse)" in "\n".join(sec["lines"]))
ws = dc.write_status({}, 150 * MB, RATE, "critical", 0.0, {"builds": 3, "booted_sims": 0, "live_jobs": 0,
                                                            "swap_used_bytes": 9 * GB, "orphans": []}, persist=False)
check("status.json: crisis_explain и строка паузы", ws["crisis_explain"]["headline"] == sec["headline"]
      and ws["throttle"]["paused"][0]["text"])
check("report.md: сводка и пауза", "кризис места" in dc.render_report(ws) and "На паузе с" in dc.render_report(ws))

# --- ниже 1 ГБ второй раз не сообщаем, выход — вопросы сняты ----------------------------------
n = len(notes)
tick(free=100 * MB, procs=world(stopped={300}))
check("ниже 1 ГБ уже сказано на входе — без повтора", len(notes) == n)
check("место вернулось (9 ГБ) — сводка снята", tick(free=9 * GB, rate=0) is None and dc.crisis_explain_section() is None)
check("…и вопросы о паузе сняты, остальные на месте",
      not any(dc.is_build_decision(x) for x in pending()) and any(x["sweep"] == "live_build_ask" for x in pending()))

# --- пауза человека снимается сама от 8 ГБ ------------------------------------------------
dc._write_atomic(dc.THROTTLE_FILE, json.dumps({"paused": []}))
dc.throttle_procs = lambda: world(only={100})
dc.throttle_manual("pause", 100, starts[100], "xcodebuild Alpha")
sent.clear()
r = dc.throttle_tick(free=9 * GB, procs=world(stopped={100, 101}, only={100}))
check("9 ГБ — пауза человека продолжена сама", r["action"] == "resume" and r["target"]["pid"] == 100
      and sorted(p for p, _ in sent) == [100, 101])
dc.throttle_procs = lambda: world()

# --- off: молчит -----------------------------------------------------------------------------
with open(os.path.join(dc.STATE_DIR, "config.json"), "w") as fh:
    json.dump({"heuristics": {"crisis_explain": "off"}}, fh)
notes.clear()
check("off — ни сводки, ни уведомления", tick() is None and not notes)
with open(os.path.join(dc.STATE_DIR, "config.json"), "w") as fh:
    json.dump({}, fh)

# --- постоянный процесс зовёт объяснение не чаще раза в 20 с ----------------------------------
import pressure as PR  # noqa: E402
calls = []
dc.crisis_explain_tick = lambda free, rate, crisis=False: calls.append((free, crisis)) or {"active": True}
clock = [1000.0]
d = PR.Daemon(dc, free_fn=lambda: 150 * MB, mono=lambda: clock[0], throttle=False)
d.explain_tick(150 * MB, RATE, PR.NORMAL, inline=True)
d.explain_tick(150 * MB, RATE, PR.NORMAL, inline=True)
clock[0] += 21
d.explain_tick(150 * MB, RATE, PR.CRISIS, inline=True)
check("daemon: раз в 20 с, кризис передаётся", calls == [(150 * MB, False), (150 * MB, True)])
d2 = PR.Daemon(dc, free_fn=lambda: 20 * GB, mono=lambda: clock[0], throttle=False)
check("daemon: 20 ГБ без кризиса — не зовёт", d2.explain_tick(20 * GB, RATE, PR.NORMAL, inline=True) is None
      and len(calls) == 2)

sys.exit(check.done())
