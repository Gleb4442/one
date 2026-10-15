# -*- coding: utf-8 -*-
"""Тик автоуборки: тренд, уровни, решения, уведомления. Ничего не удаляет."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _engine import load, Checks
dc = load({"spm_store": "~/Library/Caches/my-spm"})
GB, H = dc.GB, dc.HOUR
now = 1_800_000_000
check = Checks()

# тренд: −6 ГБ/ч за 30 мин
st = {"samples": [[now - 1800 + i * 300, int(30 * GB - i * 0.5 * GB)] for i in range(7)]}
r = dc.fill_rate(st, now)
check("rate ≈ −6 ГБ/ч", r is not None and abs(r * H / GB + 6) < 0.01)
lvl, eta = dc.assess(st, 25 * GB, r, now)
check("25 ГБ, тает 6/ч → tight (eta 3.7 ч)", lvl == "tight" and abs(eta - 22/6) < 0.01)
lvl, eta = dc.assess(st, 8 * GB, r, now)
check("8 ГБ → low", lvl == "low")
check("low → clean", dc.decide(st, lvl, 8 * GB, eta, now)[0] == "clean")
check("2 ГБ → critical/emergency", dc.decide(st, dc.assess(st, 2 * GB, r, now)[0], 2 * GB, None, now)[0] == "emergency")
# быстрое падение при большом запасе: 21 ГБ, −20 ГБ/ч → чистить заранее
st2 = {"samples": [[now - 1800 + i * 300, int(31 * GB - i * (20/12) * GB)] for i in range(7)]}
r2 = dc.fill_rate(st2, now); lvl2, eta2 = dc.assess(st2, 21 * GB, r2, now)
check("21 ГБ, −20 ГБ/ч → low по горизонту", lvl2 == "low" and eta2 < 1)
# пауза после чистки
st3 = {"last_clean": {"ts_epoch": now - 600, "useless": False}, "cooldown": 1800}
check("чистка 10 мин назад → ждём", dc.decide(st3, "low", 10 * GB, None, now)[0] is None)
# бесполезная чистка → refilling
st4 = {"last_clean": {"ts_epoch": now - 900, "useless": True}}
check("бесполезная чистка + low → refilling", dc.assess(st4, 10 * GB, None, now)[0] == "refilling")
# замеры до чистки не входят в тренд
st5 = {"samples": st["samples"], "last_clean": {"ts_epoch": now - 400}}
check("тренд после чистки: мало замеров → None", dc.fill_rate(st5, now) is None)
# ok и плановая
check("40 ГБ → ok", dc.assess({}, 40 * GB, None, now)[0] == "ok")
check("ok, давно не чистили → routine", dc.decide({}, "ok", 40 * GB, None, now)[0] == "routine")
check("ok, чистили час назад → ничего", dc.decide({"last_clean": {"ts_epoch": now - 3600}}, "ok", 40 * GB, None, now)[0] is None)

# откат паузы
class C: pass
ctx = C(); ctx.emergency = False; ctx.deep = True; ctx.free_before = 10 * GB
s6 = {"cooldown": 1800}
dc.record_clean(s6, ctx, {"pif": 10 * dc.MB}, 10 * GB, "watch", [])
check("бесполезная → пауза 1 ч", s6["cooldown"] == 3600)
for _ in range(5): dc.record_clean(s6, ctx, {}, 10 * GB, "watch", [])
check("пауза не больше 4 ч", s6["cooldown"] == 4 * H)
dc.record_clean(s6, ctx, {"jobs_tmp": 5 * GB}, 15 * GB, "watch", [])
check("полезная → пауза 30 мин", s6["cooldown"] == 1800)

# уведомления: гистерезис
sent = []
orig_notify = dc.notify
dc.notify = lambda t, x: sent.append(t)
dc.config = lambda: {"notify": True}
s7 = {"level": "ok"}
dc.maybe_notify(s7, "low", "h", now); s7["level"] = "low"
dc.maybe_notify(s7, "tight", "h", now + 60); s7["level"] = "tight"
dc.maybe_notify(s7, "low", "h", now + 120); s7["level"] = "low"
check("low↔tight не спамит (1 уведомление)", len(sent) == 1)
dc.maybe_notify(s7, "refilling", "h", now + 180); s7["level"] = "refilling"
check("хуже → новое уведомление", len(sent) == 2)
dc.maybe_notify(s7, "refilling", "h", now + 240)
check("то же через минуту — тихо", len(sent) == 2)
dc.maybe_notify(s7, "refilling", "h", now + 180 + 2 * H)
check("то же через 2 ч — напомнить", len(sent) == 3)
dc.notify = orig_notify

# сироты карантинных копий
procs = [(11, 1, 2 * H, "/private/var/folders/x/T/AppTranslocation/ABC/d/Visual Studio Code.app/Contents/Frameworks/Code Helper.app/Contents/MacOS/Code Helper"),
         (12, 1, 2 * H, "/Applications/Visual Studio Code.app/Contents/MacOS/Electron"),
         (13, 500, 2 * H, "/private/var/folders/x/T/AppTranslocation/ABC/d/Foo.app/Contents/MacOS/Foo"),
         (14, 1, 60, "/private/var/folders/x/T/AppTranslocation/ABC/d/Bar.app/Contents/MacOS/Bar")]
check("карантинная сирота найдена только одна", [p[0] for p in dc.dead_translocated(procs)] == [11])

# белый список не сломан
for p in ["~/.claude/projects/x", "~/.claude/jobs/abc/state.json", "~/Library/Caches/my-spm/x",
          "~/Library/Caches/org.swift.swiftpm/x", "~/.claude/file-history/x", "~/Documents/a"]:
    check("защищено " + p, not dc.permitted(os.path.expanduser(p)))

# сессии
check("spare-хост — не сессия", not dc.is_claude_session("claude bg-pty-host --bg-pty-host /tmp/cc/spare/a.pty.sock"))
check("pty-хост — сессия", dc.is_claude_session("/x/claude --bg-pty-host /tmp/cc/pty/a.sock"))
check("интерактивная — сессия", dc.is_claude_session("claude --dangerously-skip-permissions"))
check("claude agents — не сессия", not dc.is_claude_session("claude agents"))

# --- авария 2026-10: −27 ГБ/ч, пауза отката, сорванный lsof -----------------
# обвал под паузой отката: пауза больше не держит
fall = {"samples": [[now - 1200 + i * 300, int(19 * GB - i * 2 * GB)] for i in range(5)],
        "last_clean": {"ts_epoch": now - 25 * 60, "useless": True, "failed": []}, "cooldown": 4 * H}
rf = dc.fill_rate(fall, now)
lf, ef = dc.assess(fall, 11 * GB, rf, now)
check("обвал −24 ГБ/ч при 11 ГБ → refilling, до аварии < 1 ч", lf == "refilling" and ef < 1)
check("обвал: пауза отката 4 ч урезана до 30 мин → ждём ещё 5 мин",
      dc.decide(fall, lf, 11 * GB, ef, now)[0] is None)
check("обвал: через 30 мин после прошлой чистки → чистим",
      dc.decide(fall, lf, 11 * GB, ef, now + 6 * 60)[0] == "clean")
check("стоячее место: пауза отката по-прежнему держит",
      dc.decide(fall, "refilling", 11 * GB, None, now + 6 * 60)[0] is None)
# до аварии минуты — аварийная чистка заранее, не дожидаясь < 3 ГБ
check("до аварии 10 мин при 7 ГБ → emergency заранее",
      dc.decide(fall, "refilling", 7 * GB, 10 / 60, now)[0] == "emergency")
check("до аварии 10 мин, но аварийная чистка была 5 мин назад → ждём",
      dc.decide({"last_clean": {"ts_epoch": now - 300}}, "refilling", 7 * GB, 10 / 60, now)[0] is None)
# сорванная проверка процессов — повтор через 2 мин, а не через 10
failed_last = {"last_clean": {"ts_epoch": now - 150, "failed": ["lsof: не ответил за 30 с"], "freed_estimate": 0}}
check("авария, прошлая чистка сорвалась 2,5 мин назад → повтор",
      dc.decide(failed_last, "critical", GB // 2, None, now)[0] == "emergency")
check("авария, прошлая чистка удалась 2,5 мин назад → ждём",
      dc.decide({"last_clean": {"ts_epoch": now - 150, "failed": [], "freed_estimate": GB}},
                "critical", GB // 2, None, now)[0] is None)

# откат паузы копит только автоуборка; сбой — не «мусора нет»
s8 = {"cooldown": 1800}
dc.record_clean(s8, ctx, {}, 10 * GB, "hook", [])
check("пустая чистка хука не удлиняет паузу watch", s8["cooldown"] == 1800)
dc.record_clean(s8, ctx, {}, 10 * GB, "watch:emergency", [])
check("пустая аварийная чистка watch — удлиняет", s8["cooldown"] == 3600)
fctx = C(); fctx.emergency = True; fctx.deep = True; fctx.free_before = GB; fctx.failed = ["lsof: код 1"]
rec = dc.record_clean(s8, fctx, {}, GB, "watch:emergency", [])
check("сбой проверки: не useless, пауза не растёт", not rec["useless"] and s8["cooldown"] == 3600)
check("бесполезная чистка ≠ сбой: refilling не включается от сбоя",
      dc.assess({"last_clean": {"ts_epoch": now - 60, "useless": False}}, 10 * GB, None, now)[0] == "low")

# deep: авария его включает (если не выключено), обычный низкий уровень — только с auto_deep
check("deep: 10 ГБ без auto_deep → нет", not dc.deep_allowed(False, False, 10 * GB, {}))
check("deep: 10 ГБ с auto_deep → да", dc.deep_allowed(False, False, 10 * GB, {"auto_deep": True}))
check("deep: 25 ГБ с auto_deep → нет", not dc.deep_allowed(False, False, 25 * GB, {"auto_deep": True}))
check("deep: авария → да", dc.deep_allowed(False, True, GB, {}))
check("deep: авария с emergency_deep=false → нет", not dc.deep_allowed(False, True, GB, {"emergency_deep": False}))
check("deep: свободное неизвестно → нет", not dc.deep_allowed(False, True, None, {}))
check("deep: явный --deep → да", dc.deep_allowed(True, False, 50 * GB, {}))

# lsof: повтор после срыва, отказ только когда сорвались все попытки
import subprocess as _sp
class R:
    def __init__(self, rc, out, err=""): self.returncode, self.stdout, self.stderr = rc, out, err
seq = iter([_sp.TimeoutExpired("lsof", 30), R(0, "p1\nn/x\n")])
def runner(t):
    v = next(seq)
    if isinstance(v, Exception): raise v
    return v
out, ok, why = dc.snapshot_open_files(runner=runner)
check("lsof: таймаут, затем успех → снимок есть", ok and out.startswith("p1"))
out, ok, why = dc.snapshot_open_files(attempts=(1, 1), runner=lambda t: R(1, "p1\n", "lsof: WARNING"))
check("lsof: все попытки неполные → отказ с причиной", not ok and out == "" and "код 1" in why)
check("lsof: пустой вывод — не снимок", not dc.lsof_verdict(0, "", "")[0])
check("lsof: stderr — не снимок", not dc.lsof_verdict(0, "p1\n", "lsof: WARNING: can't stat()")[0])

# guard: тяжёлое ниже порога — отказ, остальное и выше порога — пропуск
# builds=0: проверка порога guard_gb не должна зависеть от сборок, идущих на машине
g = lambda cmd, free, cfg=None: dc.guard_verdict(cmd, free, cfg or {}, builds=lambda: 0)
check("guard: xcodebuild при 2 ГБ → отказ", g("cd app && xcodebuild -scheme A build", 2 * GB))
check("guard: swift build при 2 ГБ → отказ", g("swift build -c release", 2 * GB))
check("guard: pnpm install при 2 ГБ → отказ", g("pnpm install --frozen-lockfile", 2 * GB))
check("guard: simctl boot при 2 ГБ → отказ", g("xcrun simctl boot X", 2 * GB))
check("guard: xcodebuild при 8 ГБ → пропуск", g("xcodebuild build", 8 * GB) is None)
check("guard: df при 1 ГБ → пропуск", g("df -h /", 1 * GB) is None)
check("guard: rm при 1 ГБ → пропуск", g("rm -rf ~/Library/Developer/Xcode/DerivedData/X", 1 * GB) is None)
check("guard: сама чистка при 1 ГБ → пропуск", g("python3 diskcare.py clean --emergency", 1 * GB) is None)
check("guard: grep по слову xcodebuild → пропуск", g("grep -n 'myxcodebuild' log", 1 * GB) is None)
check("guard: порог из config", g("xcodebuild", 8 * GB, {"guard_gb": 10}) and not g("xcodebuild", 2 * GB, {"guard_gb": 0}))
check("guard: свободное неизвестно → пропуск", g("xcodebuild", None) is None)

# доставка уведомлений: когда DiskPulse запущен — в очередь notify-queue.json, иначе osascript
orig_is_running = dc.is_diskpulse_running
orig_run = dc.run
try:
    dc.is_diskpulse_running = lambda: True
    q_file = os.path.join(dc.STATE_DIR, "notify-queue.json")
    if os.path.exists(q_file): os.unlink(q_file)
    dc.notify("Тест заголовок", "Тест текст")
    check("DiskPulse запущен: уведомление попало в notify-queue.json", os.path.exists(q_file))
    q_data = dc._read_json(q_file, [])
    check("содержимое очереди валидно", len(q_data) == 1 and q_data[0]["title"] == "Тест заголовок")
    
    osascript_calls = []
    dc.is_diskpulse_running = lambda: False
    dc.run = lambda args, **kw: osascript_calls.append(args) or ""
    dc.notify("Фоллбэк", "Без приложения")
    check("DiskPulse выключен: вызов osascript в фоллбэке", len(osascript_calls) == 1 and osascript_calls[0][0] == "osascript")
finally:
    dc.is_diskpulse_running = orig_is_running
    dc.run = orig_run

sys.exit(check.done())
