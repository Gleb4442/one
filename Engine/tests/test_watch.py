# -*- coding: utf-8 -*-
"""Тик автоуборки: тренд, уровни, решения, уведомления. Ничего не удаляет."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _engine import load, Checks
dc = load({"spm_store": "~/Library/Caches/my-spm"})
GB, H = dc.GB, dc.HOUR
now = 1_800_000_000
check = Checks()

# Runtime registration is distinct from a leftover plist or stale heartbeat.
from unittest.mock import patch
with patch.object(dc, "run", return_value=None), patch.object(dc, "pressure_section") as pressure:
    auto = dc.maintenance_status({}, now)
    check("unloaded services are reported off", not auto["installed"] and not auto["pressure_loaded"]
          and not pressure.called)
with patch.object(dc, "run", return_value="service"), patch.object(dc, "pressure_section", return_value={"stale": True}):
    auto = dc.maintenance_status({"auto_idle_build_cache": True}, now)
    check("loaded monitor with stale heartbeat is distinct from healthy",
          auto["installed"] and auto["pressure_loaded"] and not auto["pressure_fresh"] and auto["idle_build_cache"])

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
# --- память (секция memory_tick) и диск: только чтение, права чистки не растут ---
check("swap: запятая вместо точки (ru-локаль)",
      dc._parse_swap("total = 8192,00M  used = 6568,50M  free = 1623,50M  (encrypted)")["used"] == int(6568.5 * dc.MB))
check("swap: точка и гигабайты",
      dc._parse_swap("total = 2.00G  used = 1.50G  free = 0.50G")["free"] == GB // 2)
check("swap: мусор → None (нет сигнала)", dc._parse_swap("???") is None and dc._parse_swap(None) is None)
crit = {"level": "critical", "headline": "Память: критично", "swap_used_bytes": 7 * GB}
mode, why = dc.decide({}, "tight", 25 * GB, None, now, mem=crit)
check("tight + память critical → clean (safe), с причиной про память", mode == "clean" and "памят" in why)
check("tight + память critical, чистили 10 мин назад → ждём",
      dc.decide({"last_clean": {"ts_epoch": now - 600}}, "tight", 25 * GB, None, now, mem=crit)[0] is None)
check("tight + память pressure → ничего (не повод чистить диск)",
      dc.decide({"last_clean": {"ts_epoch": now - 3600}}, "tight", 25 * GB, None, now,
                mem={"level": "pressure"})[0] is None)
check("ok + память critical → не чистим диск при 40 ГБ",
      dc.decide({"last_clean": {"ts_epoch": now - 3600}}, "ok", 40 * GB, None, now, mem=crit)[0] is None)
check("память critical никогда не даёт emergency сама",
      dc.decide({}, "tight", 25 * GB, None, now, mem=crit)[0] != "emergency")
check("decide без mem работает как раньше", dc.decide({}, "tight", 25 * GB, None, now)[0] == "routine")
check("deep от памяти не включается", not dc.deep_allowed(False, False, 25 * GB, {}))
actm = {"builds": 0, "booted_sims": 0, "live_jobs": 0, "claude_sessions": 0, "swap_used_bytes": 7 * GB,
        "orphans": [], "dead_translocated": 0}
check("совет про своп есть, пока у памяти нет своей тревоги",
      any("Своп" in t for t in dc.advice("low", actm, None, mem={"level": "ok"})))
check("память не в порядке → совет про своп не дублируется (он в секции памяти)",
      not any("Своп" in t for t in dc.advice("low", actm, None, mem=crit)))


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

# --- 2026-10-17: план 24,6 ГБ заблокирован проверками ≠ «мусора нет» -----------
# Было: clean пропускал всё, а watch писал «мусора нет», удваивал паузу до 4 ч
# и ставил refilling.
bctx = C(); bctx.emergency = False; bctx.deep = True; bctx.free_before = 6 * GB; bctx.failed = []
bctx.skipped = []; bctx.out_of_time = lambda: False
blocking = [dc.Item("worktree_caches", "deep", f"r/w{i}: .build (воркtree без активности 40 ч)", 2 * GB,
                    lambda: (_ for _ in ()).throw(dc.Skipped("Не удалось полностью проверить свежие записи")))
            for i in range(3)]
real_live = dc.guard_live
dc.guard_live = lambda fresh=False: None
dc.DRY_RUN = True
res = dc.apply_items(bctx, blocking, quiet=True)
dc.guard_live = real_live
check("заблокированные пункты собраны отдельно от «нечего чистить»",
      res == {} and len(bctx.blocked) == 3 and bctx.blocked[0]["reason"].startswith("Не удалось"))
sb = {"cooldown": 2 * H}
rec = dc.record_clean(sb, bctx, res, 6 * GB, "watch", [])
check("заблокировано: не useless, blocked_bytes = 6 ГБ", not rec["useless"] and rec["blocked_bytes"] == 6 * GB)
check("заблокировано: пауза не удваивается, а сокращается до 15 мин", sb["cooldown"] == dc.BLOCKED_RETRY)
melt = [[now - 1800 + i * 300, int(8 * GB - i * 0.35 * GB)] for i in range(7)]
sb2 = dict(sb, samples=melt, last_clean=dict(rec, ts_epoch=now - 60))
rb = dc.fill_rate(sb2, now)
check("тает −4,2 ГБ/ч", rb is not None and rb < -4 * GB / H)
lb, eb = dc.assess(sb2, 6 * GB, rb, now)
check("заблокировано + тает быстро → low, а не refilling", lb == "low")
bsum = dc.blocked_summary(sb2["last_clean"], now)
act0 = {"builds": 0, "booted_sims": 0, "live_jobs": 0, "claude_sessions": 0, "swap_used_bytes": 0,
        "orphans": [], "dead_translocated": 0}
head = dc.headline(lb, 6 * GB, rb, act0, blocked=bsum)
check("заголовок: план заблокирован проверками, с причиной",
      "заблокирован" in head and "6.0 ГБ" in head and "свежие записи" in head and "мусора нет" not in head)
check("совет называет заблокированный пункт", any("Заблокировано" in t for t in dc.advice(lb, act0, rb, blocked=bsum)))
dc.config = lambda: {"notify": True}
sent_b = []
dc.notify = lambda t, x: sent_b.append((t, x))
dc.save_state = lambda st: None
check("уведомление о блокировке отправлено", dc.maybe_notify_blocked(sb2, sb2["last_clean"], now) and len(sent_b) == 1)
check("повтор того же набора через минуту — тихо", not dc.maybe_notify_blocked(sb2, sb2["last_clean"], now + 60))
check("через 2 ч — напомнить", dc.maybe_notify_blocked(sb2, sb2["last_clean"], now + 2 * H + 1))
dc.notify = orig_notify
status = {"level": lb, "headline": head, "updated": "t", "activity": act0, "rate_bytes_per_hour": int(rb * H),
          "eta_hours_to_critical": eb, "last_clean": sb2["last_clean"], "blocked": bsum, "note": None,
          "advice": [], "auto": {"installed": True}, "running": None}
rep = dc.render_report(status)
check("report.md перечисляет заблокированное с причиной",
      "заблокировано проверками" in rep and "r/w0: .build" in rep and "свежие записи" in rep)
check("мелкая блокировка (< 512 МБ) — обычная пустая чистка",
      dc.blocked_summary({"ts_epoch": now, "blocked_bytes": 100 * dc.MB}, now) is None)

# --- прогноз и паузы: чистить заранее, не спать при обвале -------------------
check("порог простоя: 25 ГБ → сутки", dc.cache_idle_after(25 * GB) == dc.DAY)
check("порог простоя: < 20 ГБ → 6 ч", dc.cache_idle_after(15 * GB) == 6 * H)
check("порог простоя: < 8 ГБ → 2 ч", dc.cache_idle_after(6 * GB) == 2 * H)
r6 = -6 * GB / H
check("24 ГБ, −6 ГБ/ч: до 20 ГБ 40 мин → чистка заранее",
      dc.decide({}, "tight", 24 * GB, None, now, rate=r6)[0] == "forecast")
check("30 ГБ, −6 ГБ/ч: до 20 ГБ 1,7 ч → не трогаем",
      dc.decide({"last_clean": {"ts_epoch": now - 600}}, "tight", 30 * GB, None, now, rate=r6)[0] is None)
check("прогноз не чистит чаще раза в 30 мин",
      dc.decide({"last_clean": {"ts_epoch": now - 600}}, "tight", 24 * GB, None, now, rate=r6)[0] is None)
slow = {"last_clean": {"ts_epoch": now - 20 * 60, "useless": True}, "cooldown": 4 * H}
check("low, пауза отката 4 ч, место стоит → ждём", dc.decide(slow, "refilling", 10 * GB, None, now)[0] is None)
check("low, пауза отката 4 ч, тает −3 ГБ/ч → через 15 мин чистим",
      dc.decide(slow, "refilling", 10 * GB, None, now, rate=-3 * GB / H)[0] == "clean")
blk = {"last_clean": {"ts_epoch": now - 20 * 60, "blocked_bytes": 5 * GB, "blocked": []}, "cooldown": 4 * H}
check("low, прошлый план заблокирован → повтор через 15 мин, не через 4 ч",
      dc.decide(blk, "low", 10 * GB, None, now)[0] == "clean")

# --- сироты: сам завершает только сборщиков в удалённой папке и карантинные копии ---
XB = "/Applications/Xcode.app/Contents/Developer/usr/bin/xcodebuild -scheme A build"
orph = [
    (21, 1, 2 * H, XB),                                                       # сирота, папка удалена
    (22, 1, 2 * H, "/usr/bin/swift-frontend -frontend -c x.swift"),           # сирота, папка жива
    (23, 1, 30 * 60, "/opt/homebrew/bin/node vite.js"),                       # моложе часа
    (24, 4242, 5 * H, "/opt/homebrew/bin/node server.js"),                    # родитель жив (сессия)
    (25, 1, 5 * H, "/usr/bin/python3 server.py"),                             # не инструмент сборки
    (26, 1, 3 * H, "/usr/bin/clang -c a.c"),                                  # сирота, папка удалена, PID сменился
    (11, 1, 2 * H, procs[0][3]),                                              # карантинная копия
]
check("кандидаты: только сборщики-сироты старше часа",
      [p[0] for p in dc.build_orphan_candidates(orph)] == [21, 22, 26])
gone = {21, 26}
signals = []
cmds = {p[0]: p[3] for p in orph}
cmds[26] = "/usr/bin/other-process"   # PID переиспользован другим процессом
killed = dc.reap_orphans(orph, token=lambda pid: f"tok{pid}",
                         kill=lambda pid, tok: signals.append((pid, tok)),
                         cwd_gone=lambda pid: pid in gone, current_cmd=lambda pid: cmds[pid])
check("завершены: сборщик в удалённой папке и карантинная копия",
      sorted(k["pid"] for k in killed) == [11, 21] and sorted(signals) == [(11, "tok11"), (21, "tok21")])
check("причина записана", {k["pid"]: k["why"] for k in killed}[21] == "рабочая папка удалена")
signals.clear()
killed = dc.reap_orphans(orph, token=lambda pid: None, kill=lambda pid, tok: signals.append(pid),
                         cwd_gone=lambda pid: True, current_cmd=lambda pid: cmds[pid])
check("нет сверки с ядром (чужой uid / не сирота) → сигнала нет", killed == [] and signals == [])
def refusing(pid, tok): raise dc.Refused("changed")
check("процесс сменился перед сигналом → не в списке завершённых",
      dc.reap_orphans(orph, token=lambda pid: "t", kill=refusing, cwd_gone=lambda pid: True,
                      current_cmd=lambda pid: cmds[pid]) == [])

sys.exit(check.done())
