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
sys.exit(check.done())
