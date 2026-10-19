# -*- coding: utf-8 -*-
"""Временные папки вне дома, поиск неучтённого, журнал, паузы и сторож сборок.

Всё в песочнице во $TMPDIR: /private/tmp и папку копий приложений подменяют
DISKCARE_SHARED_TMP / DISKCARE_SIGN_CLONES, журнал — DISKCARE_REMOVED_LOG.
"""
import json, os, subprocess, sys, tempfile, time
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _engine
from _engine import Checks

check = Checks()
probe = _engine.load()
box = tempfile.mkdtemp(prefix="diskcare-discovery-", dir=probe.TMPDIR)
SHARED = os.path.join(box, "shared-tmp"); os.mkdir(SHARED)
CLONES = os.path.join(box, "X"); os.mkdir(CLONES)
os.environ["DISKCARE_SHARED_TMP"] = SHARED
os.environ["DISKCARE_SIGN_CLONES"] = CLONES
os.environ["DISKCARE_REMOVED_LOG"] = os.path.join(box, "removed.jsonl")
dc = _engine.load()
dc.repo_roots = lambda: []   # настоящие воркtree машины тест не обходит
GB, MB, H = dc.GB, dc.MB, dc.HOUR
OLD = time.time() - 3 * 86400
UID = os.getuid()


def raises(exc, fn):
    try:
        fn()
    except exc:
        return True
    return False


def make(path, data=b"x" * 8192):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)


def age_tree(root, when=OLD):
    for cur, dirs, files in os.walk(root, topdown=False):
        for n in files + dirs:
            os.utime(os.path.join(cur, n), (when, when), follow_symlinks=False)
    os.utime(root, (when, when))


class FakeLive:
    ps_ok = lsof_ok = True
    def __init__(self, busy=(), mentions=()):
        self._busy, self._mentions = set(busy), list(mentions)
    def busy(self, p):
        p = os.path.realpath(p)
        return any(p == b or p.startswith(b + "/") or b.startswith(p + "/") for b in self._busy)
    def cmd_mentions(self, needle):
        return any(needle in m for m in self._mentions)
    def cmd_matches(self, pattern):
        return False


class FakeCtx:
    def __init__(self, live=None, deep=False, ask=False, mode="manual"):
        self.live, self.deep, self.ask, self.mode = live or FakeLive(), deep, ask, mode
        self.trigger, self.now, self.emergency = mode, time.time(), False
        self.skipped, self.failed, self.deadline = [], [], None
    def out_of_time(self):
        return False


# --- 1. ключи: служебное во временных папках не открывается никогда --------
check("самопроверка с новыми корнями", dc.safety_selftest() == [])
for p in [SHARED, f"{SHARED}/claude-{UID}", f"{SHARED}/claude-{UID}/scratch/x", f"{SHARED}/tmux-{UID}",
          f"{SHARED}/com.apple.launchd.x", f"{SHARED}/.X11-unix", f"{SHARED}/b/SourcePackages",
          CLONES, f"{CLONES}/com.x.code_sign_clone", f"{CLONES}/com.x.Data/y",
          "/private/var/folders", os.path.dirname(dc.TMPDIR)]:
    check(f"отказ: {p.replace(box, '<box>')}", not (dc.permitted(p) and dc.second_key(p)))
check("разрешено: часть сборки", dc.permitted(f"{SHARED}/b/Build") and dc.second_key(f"{SHARED}/b/Build"))
check("разрешено: копия приложения",
      dc.permitted(f"{CLONES}/com.x.code_sign_clone/code_sign_clone.ab") and
      dc.second_key(f"{CLONES}/com.x.code_sign_clone/code_sign_clone.ab"))

# --- 2. сборки в /private/tmp: части уходят, SourcePackages остаётся --------
old_b = os.path.join(SHARED, "old-build")
make(f"{old_b}/info.plist"); make(f"{old_b}/Build/Products/a.o"); make(f"{old_b}/ModuleCache.noindex/m.pcm")
make(f"{old_b}/SourcePackages/checkouts/pkg/.git/HEAD"); make(f"{old_b}/Logs/Build/x.xcactivitylog")
age_tree(old_b)
fresh_b = os.path.join(SHARED, "fresh-build")
make(f"{fresh_b}/info.plist"); make(f"{fresh_b}/Build/Products/a.o"); age_tree(fresh_b)
make(f"{fresh_b}/Build/Products/new.o")          # сборка идёт
src = os.path.join(SHARED, "src-copy")
make(f"{src}/Package.swift"); make(f"{src}/.build/debug/x"); make(f"{src}/workspace-state.json"); age_tree(src)
busy_b = os.path.join(SHARED, "busy-build")
make(f"{busy_b}/info.plist"); make(f"{busy_b}/Build/x"); age_tree(busy_b)
spm = os.path.join(SHARED, "spm-scratch")
make(f"{spm}/workspace-state.json"); make(f"{spm}/arm64-apple-macosx/debug/x.o"); age_tree(spm)

check("корень сборки Xcode: только пересобираемые части",
      [os.path.basename(p) for p in dc.tmp_build_parts(old_b)] == ["Build", "Logs", "ModuleCache.noindex"])
check("исходники с .build — не сборка", dc.tmp_build_parts(src) == [])
check("scratch SwiftPM распознан", [os.path.basename(p) for p in dc.tmp_build_parts(spm)] == ["arm64-apple-macosx"])

dc.TMP_BUILD_MIN = 1
ctx = FakeCtx(FakeLive(mentions=[f"xcodebuild -derivedDataPath {busy_b}"]))
items = list(dc.sweep_tmp_builds(ctx))
descs = " | ".join(i.desc for i in items)
check("старая сборка — в плане safe", any("old-build" in i.desc and i.tier == "safe" for i in items))
check("свежая сборка не в плане", "fresh-build" not in descs)
check("сборка, которую упоминает живой xcodebuild, не в плане", "busy-build" not in descs)
check("исходники не в плане", "src-copy" not in descs)

dc.DRY_RUN = False
quiet_live = FakeLive()
with patch.object(dc, "guard_live", return_value=quiet_live):
    res = dc.apply_items(ctx, [i for i in items if "old-build" in i.desc], quiet=True)
check("части старой сборки удалены", not os.path.exists(f"{old_b}/Build") and not os.path.exists(f"{old_b}/ModuleCache.noindex"))
check("SourcePackages и info.plist остались", os.path.exists(f"{old_b}/SourcePackages/checkouts/pkg/.git/HEAD")
      and os.path.exists(f"{old_b}/info.plist"))
rows = [json.loads(l) for l in open(dc.REMOVED_LOG, encoding="utf-8")]
check("журнал: строка с путями, причиной и источником",
      rows and rows[-1]["sweep"] == "tmp_builds" and rows[-1]["n_paths"] == 3
      and "old-build" in rows[-1]["why"] and rows[-1]["trigger"] == "manual" and rows[-1]["approved"] is False)
check("history читает журнал", any(r["sweep"] == "tmp_builds" for r in dc.read_journal(days=1)))

# --- 3. копии приложений для подписи ---------------------------------------
bundle = os.path.join(CLONES, "com.x.Browser.code_sign_clone")
clones = []
for n, ago in (("A", 3 * 86400), ("B", 2 * 86400), ("C", 5 * 3600), ("D", 2 * 3600)):
    c = os.path.join(bundle, f"code_sign_clone.{n}")
    make(f"{c}/Browser.app.bundle/Contents/MacOS/Browser")
    age_tree(c, time.time() - ago)
    clones.append(c)
young = os.path.join(CLONES, "com.y.Other.code_sign_clone", "code_sign_clone.Z")
make(f"{young}/Other.app.bundle/Contents/MacOS/Other"); age_tree(young, time.time() - 600)
held = clones[0]
ctx = FakeCtx(FakeLive(busy=[held], mentions=["/Applications/Browser.app/Contents/MacOS/Browser"]))
items = list(dc.sweep_sign_clones(ctx))
check("копии: один пункт (молодая копия другого приложения не в плане), приблизительный",
      len(items) == 1 and items[0].approx and "Browser" in items[0].desc)
with patch.object(dc, "guard_live", return_value=FakeLive(busy=[held])):
    dc.apply_items(ctx, items, quiet=True)
check("копия, которую держит процесс, осталась", os.path.exists(clones[0]))
check("брошенные копии удалены", not os.path.exists(clones[1]) and not os.path.exists(clones[2]))
check("самая свежая копия запущенного приложения осталась", os.path.exists(clones[3]))
check("копия младше часа осталась", os.path.exists(young))
plan2 = list(dc.sweep_sign_clones(FakeCtx(FakeLive(busy=[held]))))
check("приложение закрыто: и свежая копия D — в плане", len(plan2) == 1 and ": 1" in plan2[0].desc)

# --- 4. «с согласия»: только по подтверждению, без сокетов и git -------------
mystery = os.path.join(SHARED, "mystery"); make(f"{mystery}/blob.bin", b"y" * 65536); age_tree(mystery)
with_git = os.path.join(SHARED, "has-git"); make(f"{with_git}/repo/.git/HEAD"); make(f"{with_git}/repo/f"); age_tree(with_git)
with_sock = os.path.join(SHARED, "has-sock"); os.makedirs(with_sock)
os.mkfifo(os.path.join(with_sock, "pipe")); age_tree(with_sock)   # сокет: путь песочницы длиннее 104 байт
dc.ASK_MIN = 1
check("без ask пункты «с согласия» не собираются",
      not [i for i in dc.collect(FakeCtx(ask=False), only={"tmp_ask"}, quiet=True)])
asks = list(dc.sweep_tmp_ask(FakeCtx(ask=True)))
names = " | ".join(i.desc for i in asks)
check("незнакомая старая папка — пункт ask", any("mystery" in i.desc and i.tier == "ask" for i in asks))
check("папка с git — не предлагается", "has-git" not in names)
check("папка с каналом/сокетом — не предлагается", "has-sock" not in names)
check("сборки и служебное — не предлагаются", "old-build" not in names and "claude" not in names)
with patch.object(dc, "Live", FakeLive), patch.object(dc, "load_jobs", dict):
    check("фон и хук не видят ask, даже если попросить",
          not dc.Ctx("watch", ask=True).ask and not dc.Ctx("hook", ask=True).ask and dc.Ctx("app", ask=True).ask)
dc.ASK_PATHS = {os.path.realpath(with_git)}
check("--ask-path: чужие папки не попадают", not list(dc.sweep_tmp_ask(FakeCtx(ask=True))))
dc.ASK_PATHS = None

# --- 5. поиск неучтённого -----------------------------------------------------
os.makedirs(os.path.join(SHARED, f"claude-{UID}", "scratch"), exist_ok=True)
make(os.path.join(SHARED, f"claude-{UID}", "scratch", "big"), b"z" * 65536)
with patch.object(dc, "discover_roots", return_value=[SHARED, CLONES]):
    disc = dc.discover(budget=10, min_bytes=1)
kinds = {os.path.basename(i["path"]): i["kind"] for i in disc["items"]}
check("поиск: клоны и сборки — «уберётся само»",
      kinds.get("com.x.Browser.code_sign_clone") == "auto" and kinds.get("spm-scratch") == "auto")
check("поиск: остаток убранной сборки (SourcePackages) — не «с согласия»", kinds.get("old-build") == "unknown")
check("остаток сборки не предлагается на удаление", "old-build" not in " ".join(
    i.desc for i in dc.sweep_tmp_ask(FakeCtx(ask=True))))
check("поиск: незнакомая папка — «с согласия»", kinds.get("mystery") == "ask")
check("поиск: черновики сессий Claude пропущены", f"claude-{UID}" not in kinds)
tmux = os.path.join(SHARED, f"tmux-{UID}"); make(f"{tmux}/blob", b"t" * 65536)
check("поиск: служебная папка — «решает человек», не «с согласия»",
      dc.classify(tmux)[0] == "unknown")

big = {"ts": int(time.time()), "items": [{"path": "/private/tmp/x", "bytes": 3 * GB, "complete": True,
       "kind": "ask", "hint": "h", "idle_s": 99999, "grew": None}], "auto_bytes": 0, "ask_bytes": 3 * GB,
       "unknown_bytes": 0, "complete": True}
act = {"builds": 0, "booted_sims": 0, "live_jobs": 0, "claude_sessions": 0, "swap_used_bytes": 0, "orphans": []}
head = dc.headline("refilling", 5 * GB, None, act, disc=big)
check("статус не врёт «мусора нет», когда ждёт решение", "ждут решения" in head and "мусора нет" not in head)
check("совет называет путь", any("/private/tmp/x" in t for t in dc.advice("refilling", act, None, disc=big)))
stale = dict(big, ts=int(time.time()) - 13 * H)
check("устаревшая находка не показывается", dc.pending_decision(stale) is None)

sent = []
dc.notify = lambda t, x: sent.append(t)
dc.config = lambda: {"notify": True}
dc.discover = lambda **kw: big
dc.save_state = lambda s: None
dc.background_priority = lambda: None
st = {}
with patch.object(dc, "scan_decisions", return_value=[]):   # не трогать настоящий ~/Library/Caches
    dc.maybe_discover(st, "low", time.time())
    dc.maybe_discover(st, "low", time.time() + 4 * H)
check("уведомление о находке — одно на путь за 6 ч", len(sent) == 1)
check("в норме поиск не идёт", dc.maybe_discover({}, "ok", time.time()) is None)
with patch.object(dc, "scan_decisions", return_value=[{"title": "Удалить кэш приложения?", "short": "~/x", "bytes": GB}]):
    sent.clear(); dc.maybe_discover({}, "low", time.time())
check("новое решение без панели DiskPulse — своё уведомление (плюс о находке)", len(sent) == 2)

# --- 6. паузы: хук не откладывает аварийную чистку, пустые чистки не режут тренд
now = 1_800_000_000
class C: pass
c = C(); c.emergency = False; c.deep = False; c.free_before = 2 * GB
s6 = {"last_auto": {"ts_epoch": now - 1200}}
dc.record_clean(s6, c, {}, 2 * GB, "hook", [])
s6["last_clean"]["ts_epoch"] = now - 60
check("хук минуту назад, автоуборка 20 мин назад → авария чистит",
      dc.decide(s6, "critical", 2 * GB, None, now)[0] == "emergency")
check("хук не записан как автоуборка", s6["last_auto"]["ts_epoch"] == now - 1200)
samples = [[now - 1800 + i * 300, int(10 * GB - i * GB)] for i in range(7)]
s7 = {"samples": samples, "last_clean": {"ts_epoch": now - 120}, "last_jump_epoch": 0}
r = dc.fill_rate(s7, now)
check("пустая чистка не сбрасывает тренд", r is not None and r < 0)
s7["last_jump_epoch"] = now - 120
check("чистка, вернувшая место, сбрасывает тренд", dc.fill_rate(s7, now) is None)
c.free_before = 1 * GB
s8 = {}
dc.record_clean(s8, c, {"jobs_tmp": 3 * GB}, 4 * GB, "watch", [])
check("большая чистка ставит last_jump_epoch", s8.get("last_jump_epoch", 0) > 0)

# --- 7. сторож: третья сборка при < 20 ГБ ------------------------------------
cfg = {"guard_gb": 5}
check("2 сборки + 10 ГБ → третья xcodebuild отказ",
      dc.guard_verdict("xcodebuild -scheme A build", 10 * GB, cfg, builds=lambda: 2) is not None)
check("1 сборка → пропуск", dc.guard_verdict("xcodebuild build", 10 * GB, cfg, builds=lambda: 1) is None)
check("xcodebuild -list не сборка", dc.guard_verdict("xcodebuild -list", 10 * GB, cfg, builds=lambda: 5) is None)
check("25 ГБ → пропуск без ps", dc.guard_verdict("xcodebuild build", 25 * GB, cfg,
                                                   builds=lambda: (_ for _ in ()).throw(AssertionError())) is None)
check("npm install при 10 ГБ не трогается", dc.guard_verdict("npm install", 10 * GB, cfg, builds=lambda: 9) is None)
check("ниже guard_gb — прежний отказ", dc.guard_verdict("npm install", 3 * GB, cfg) is not None)

# --- 7б. /tmp и /private/tmp — один и тот же путь для проверки команд
live = dc.Live.__new__(dc.Live)
live.ps_ok = True
live.procs = [(1, 1, 10, "xcodebuild -derivedDataPath /tmp/agent-dd build")]
check("команда с /tmp/… узнаётся для /private/tmp/…", live.cmd_mentions("/private/tmp/agent-dd"))
live.procs = [(1, 1, 10, "tool --cache /var/folders/ab/cd/X/com.x.code_sign_clone/code_sign_clone.Q")]
check("команда с /var/… узнаётся для /private/var/…",
      live.cmd_mentions("/private/var/folders/ab/cd/X/com.x.code_sign_clone/code_sign_clone.Q"))

# --- 7в. решения человека: очередь, «оставить», «удалить» --------------------
CACHES = os.path.join(box, "Caches"); os.mkdir(CACHES)
dc.CACHES = CACHES
DD = os.path.join(box, "DerivedData"); os.mkdir(DD)
dc.DERIVED = DD   # поиск решений не видит настоящих сборок Xcode этого Mac
dc.ALLOWED.append(dc._glob_re(DD + "/*"))
dc.ALLOWED.append(dc._glob_re(CACHES + "/*"))
dc.CACHE_ASK_MIN = 1
dc.DECISION_MAX = 20   # в песочнице кандидатов больше трёх
big_cache = os.path.join(CACHES, "com.example.Big"); make(f"{big_cache}/blob", b"c" * 65536); age_tree(big_cache)
sys_cache = os.path.join(CACHES, "com.apple.Something"); make(f"{sys_cache}/blob", b"c" * 65536); age_tree(sys_cache)
fresh_cache = os.path.join(CACHES, "com.example.Fresh"); make(f"{fresh_cache}/blob", b"c" * 65536)
busy_cache = os.path.join(CACHES, "com.example.Busy"); make(f"{busy_cache}/blob", b"c" * 65536); age_tree(busy_cache)
cache_items = list(dc.sweep_caches_ask(FakeCtx(FakeLive(busy=[busy_cache]), ask=True)))
names = " | ".join(i.desc for i in cache_items)
check("кэш: старый незнакомый — пункт ask с путём",
      any(i.target == big_cache and i.tier == "ask" for i in cache_items))
check("кэш: системный, свежий и занятый — не предлагаются",
      "com.apple" not in names and "Fresh" not in names and "Busy" not in names)
check("кэш: Library/Caches com.apple.* закрыт ключами",
      not (dc.permitted(dc.H("Library/Caches/com.apple.Safari")) and dc.second_key(dc.H("Library/Caches/com.apple.Safari"))))

def scan(free=10 * GB):
    return dc.scan_decisions(free, ctx=FakeCtx(FakeLive(busy=[busy_cache]), ask=True))

new = scan()
pend = dc.load_decisions()["pending"]
check("решения: кандидаты попали в очередь с объяснением",
      new and all(x["title"] and x["explain"] and x["safe"] and x["identity"] for x in pend))
check("решения: повторный поиск не создаёт новых", scan() == [])
check("решения: при 50 ГБ свободно мелочь не спрашивается",
      (lambda: (dc._write_atomic(dc.DECISIONS, "{}"), dc.scan_decisions(50 * GB, ctx=FakeCtx(ask=True)))[1])() == [])
scan()
cache_dec = next(x for x in dc.load_decisions()["pending"] if x["path"] == big_cache)
check("решение: незнакомый id — отказ", raises(dc.Refused, lambda: dc.answer_decision("nope", True)))
dc.answer_decision(cache_dec["id"], False)
check("«оставить»: убрано из очереди, запомнено", not any(x["path"] == big_cache for x in dc.load_decisions()["pending"])
      and big_cache in dc.load_decisions()["declined"] and os.path.exists(big_cache))
scan()
check("«оставить»: снова не спрашивается", not any(x["path"] == big_cache for x in dc.load_decisions()["pending"]))
check("«оставить» — в журнале", any(r.get("kept") for r in dc.read_journal(days=1)))
dc.DECLINE_REGROW = 1
make(f"{big_cache}/more", b"m" * 65536); age_tree(big_cache)
scan()
check("выросло — спросит снова", any(x["path"] == big_cache for x in dc.load_decisions()["pending"]))
dc.DECLINE_REGROW = dc.GB

# «удалить»: настоящий decide — свежий lsof/ps, все проверки, удаляется тот же inode
target = next(x for x in dc.load_decisions()["pending"] if x["path"] == big_cache)
res = dc.answer_decision(target["id"], True)
check("«удалить»: удалено, освобождено > 0", res["ok"] and not os.path.exists(big_cache) and res["freed"] > 0)
check("после решения фильтр путей сброшен", dc.ASK_PATHS is None)
row = [r for r in dc.read_journal(days=1) if r.get("sweep") == "caches_ask" and not r.get("kept")][-1]
check("«удалить»: журнал — подтверждено человеком, путь", row["approved"] is True and row["trigger"] == "decision"
      and row["paths"] and "com.example.Big" in row["paths"][0])
# подмена после показа: тот же путь, другой объект — не удаляется
swap = os.path.join(CACHES, "com.example.Swap"); make(f"{swap}/blob", b"s" * 65536); age_tree(swap)
scan()
sw = next(x for x in dc.load_decisions()["pending"] if x["path"] == swap)
os.rename(swap, swap + "-orig"); make(f"{swap}/blob", b"t" * 65536); age_tree(swap)
res = dc.answer_decision(sw["id"], True)
check("подменённая папка не удалена", not res["ok"] and os.path.exists(f"{swap}/blob") and os.path.exists(swap + "-orig"))
# устаревшее решение
old_cache = os.path.join(CACHES, "com.example.Old"); make(f"{old_cache}/blob", b"o" * 65536); age_tree(old_cache)
scan()
d = dc.load_decisions()
for x in d["pending"]:
    x["expires"] = 1
dc._write_atomic(dc.DECISIONS, json.dumps(d))
oid = next(x["id"] for x in d["pending"] if x["path"] == old_cache)
check("устаревшее «удалить» — отказ, папка цела", raises(dc.Refused, lambda: dc.answer_decision(oid, True)) and os.path.exists(old_cache))

# --- 7в. сборка Xcode живого проекта: спросить после 6 ч тишины -------------
import plistlib, datetime as _dt
dc.DERIVED_ASK_MIN = 1
def project(name, wt_name, accessed_h, wt_fresh=False, ws_exists=True):
    wt = os.path.join(box, "Repo", ".claude", "worktrees", wt_name)
    ws = os.path.join(wt, "App.xcodeproj")
    if ws_exists:
        make(f"{ws}/project.pbxproj"); age_tree(wt)
        if wt_fresh:
            os.utime(wt, None)
    dd = os.path.join(DD, name)
    make(f"{dd}/Build/Products/blob", b"d" * 65536)
    with open(f"{dd}/info.plist", "wb") as fh:
        plistlib.dump({"WorkspacePath": ws, "LastAccessedDate":
                       _dt.datetime.utcnow() - _dt.timedelta(hours=accessed_h)}, fh)
    age_tree(dd, time.time() - accessed_h * H)
    return dd, wt
idle_dd, idle_wt = project("App-idle", "quiet", 10)
fresh_dd, _ = project("App-fresh", "busy-work", 10, wt_fresh=True)
recent_dd, _ = project("App-recent", "recent", 2)
gone_dd, _ = project("App-gone", "gone", 10, ws_exists=False)
held_dd, held_wt = project("App-held", "held", 10)
asks = list(dc.sweep_derived_ask(FakeCtx(FakeLive(busy=[held_wt]), ask=True)))
targets = {i.target for i in asks}
check("сборка: тихий воркtree 10 ч — вопрос с путём", idle_dd in targets and all(i.tier == "ask" for i in asks))
check("сборка: свежая работа в воркtree, открыта 2 ч назад, проекта нет, воркtree занят — не спрашивать",
      not targets & {fresh_dd, recent_dd, gone_dd, held_dd})
built_dd, _ = project("App-built", "built", 10)
make(f"{built_dd}/Logs/Build/LogStoreManifest.plist")   # только что собирали
with patch.object(dc, "recently_written", return_value=None):   # огромная сборка: обход не успел
    huge = {i.target for i in dc.sweep_derived_ask(FakeCtx(FakeLive(busy=[held_wt]), ask=True))}
check("сборка: свежий лог сборки — не спрашивать; обход не успел — решают метки Xcode",
      built_dd not in huge and idle_dd in huge)
low_ctx = FakeCtx(FakeLive(busy=[held_wt]), ask=True); low_ctx.free_before = 6 * GB
low_targets = {i.target for i in dc.sweep_derived_ask(low_ctx)}
check("сборка: мало места — спросить и про открытую 2 ч назад; занятая и с работой — нет",
      recent_dd in low_targets and idle_dd in low_targets and not low_targets & {fresh_dd, held_dd})
check("сборка: без флага ask не предлагается",
      not [i for i in dc.collect(FakeCtx(ask=False), only={"derived_ask"}, quiet=True)])
deep_idle_dd, _ = project("App-day", "day", 30)
both = dc.collect(FakeCtx(deep=True, ask=True), only={"derived_idle", "derived_ask"}, quiet=True)
check("сборка: что deep уберёт сам, не спрашивается второй раз",
      [i.tier for i in both if i.target == deep_idle_dd] == ["deep"])
dc._write_atomic(dc.DECISIONS, "{}")
dc.scan_decisions(10 * GB, ctx=FakeCtx(FakeLive(busy=[held_wt]), ask=True))
dd_dec = next((x for x in dc.load_decisions()["pending"] if x["path"] == os.path.realpath(idle_dd)), None)
check("сборка: в очереди решений с названием проекта",
      dd_dec and dd_dec["title"] == "Удалить сборку Xcode?" and "Repo · quiet" in dd_dec["explain"])
res = dc.answer_decision(dd_dec["id"], True)
if not res.get("ok"):
    print("     decision reply:", res)   # диагностика: под нагрузкой lsof может не ответить
check("сборка: «удалить» убирает сборку, проект цел",
      res["ok"] and not os.path.exists(idle_dd) and os.path.exists(f"{idle_wt}/App.xcodeproj/project.pbxproj"))

# --- 7г. кто покажет вопрос: панель DiskPulse или уведомление
check("нет отметки панели — спросим уведомлением", not dc.decisions_ui_alive())
open(dc.DECISIONS_UI, "w").write("1")
check("свежая отметка — спросит панель", dc.decisions_ui_alive())
os.utime(dc.DECISIONS_UI, (time.time() - 3600, time.time() - 3600))
check("отметка часовой давности — снова уведомление", not dc.decisions_ui_alive())

# --- 7д. tmp завершённой задачи: кэши сборок и моделей — отдельными пунктами
jobs_root = os.path.join(box, "jobs")
jtmp = os.path.join(jobs_root, "0000feed", "tmp")
make(f"{jtmp}/DD/info.plist"); make(f"{jtmp}/DD/Build/Products/a.o")
make(f"{jtmp}/pkgs/workspace-state.json"); make(f"{jtmp}/pkgs/checkouts/Sparkle/.git/HEAD")
make(f"{jtmp}/spm/checkouts/x/a"); make(f"{jtmp}/spm/repositories/x/b")
make(f"{jtmp}/uv/CACHEDIR.TAG", b"Signature: 8a477f597d28d172789f06886806bc55\n"); make(f"{jtmp}/uv/w")
make(f"{jtmp}/hf/hub/models--org--m/blob")
make(f"{jtmp}/fake/CACHEDIR.TAG", b"not a cache tag"); make(f"{jtmp}/shots/a.png")
make(f"{jtmp}/repo/Package.swift"); make(f"{jtmp}/repo/checkouts/x"); make(f"{jtmp}/repo/repositories/y")
for d in ("DD", "pkgs", "spm", "uv", "hf", "shots"):
    make(f"{jtmp}/{d}/blob.bin", b"x" * (2 * MB))
age_tree(os.path.join(jobs_root, "0000feed"))
with patch.object(dc, "JOBS", jobs_root):
    found = {os.path.basename(p) for p in dc.job_tmp_caches(jtmp)}
    check("tmp задачи: DerivedData, SwiftPM, CACHEDIR.TAG и HuggingFace — кэши; снимки, исходники, "
          "поддельная метка — нет", found == {"DD", "pkgs", "spm", "uv", "hf"})
    check("tmp задачи: кэш внутри — пересоздаваемый, сам tmp — нет",
          dc.disposable_cache(f"{jtmp}/pkgs") and not dc.disposable_cache(jtmp)
          and not dc.disposable_cache(f"{jtmp}/shots"))
    check("tmp задачи: служебный git-чекаут кэша — не «несохранённая работа»",
          dc.unsaved_git_work(jtmp, skip=dc.job_tmp_caches(jtmp)) is None)
    jctx = FakeCtx()
    jctx.job_settle = 2 * H
    jctx.jobs = {"0000feed": {"dir": os.path.join(jobs_root, "0000feed"), "state": "done",
                              "idle": 3 * H, "terminal": True, "alive": False}}
    descs = [i.desc for i in dc.sweep_jobs_tmp(jctx)]
    check("tmp задачи: по пункту на каждый кэш и остаток со снимками отдельно",
          sum(d.startswith("кэш ") for d in descs) == 5 and descs[-1].startswith("tmp задачи 0000feed"))
    jctx.jobs["0000feed"]["idle"] = 30 * 60
    check("tmp задачи: завершилась полчаса назад — не трогать", not list(dc.sweep_jobs_tmp(jctx)))

# Проверка несохранённой работы не должна сама освежать .git: иначе last_look
# того же запуска видит «запись за 15 мин» и пропускает tmp при каждом запуске.
grepo = os.path.join(box, "jobs-git", "tmp", "src")
make(f"{grepo}/a.txt")
genv = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t",
            GIT_COMMITTER_EMAIL="t@t")
for cmd in (["init", "-q"], ["add", "."], ["commit", "-qm", "x"]):
    subprocess.run(["git", "-C", grepo, *cmd], env=genv, capture_output=True)
age_tree(os.path.join(box, "jobs-git"))
before = os.stat(f"{grepo}/.git").st_mtime
dc.unsaved_git_work(os.path.dirname(grepo))
check("unsaved_git_work не меняет mtime .git", os.stat(f"{grepo}/.git").st_mtime == before
      and dc.recently_written(os.path.dirname(grepo)) is not True)

# --- 8. ручной clean --ask без поимённого согласия — отказ ---------------------
engine = _engine.ENGINE
env = dict(os.environ)
out = subprocess.run([sys.executable, engine, "clean", "--ask", "--only", "tmp_ask"],
                     capture_output=True, text=True, env=env, timeout=120)
check("clean --ask без --ask-path отказывает", out.returncode != 0 and "ask-path" in (out.stderr + out.stdout))

# --- 7е. при нехватке места спросить о недавно замолчавших сборках -------------
check("порог вопроса: < 12 ГБ — 30 мин", dc.ask_idle_after(5 * GB, 6 * H) == 30 * 60)
check("порог вопроса: места хватает — обычный", dc.ask_idle_after(20 * GB, 6 * H) == 6 * H)
check("порог вопроса: место неизвестно — обычный", dc.ask_idle_after(None, 6 * H) == 6 * H)
quiet_b = os.path.join(SHARED, "quiet-build")
make(f"{quiet_b}/info.plist"); make(f"{quiet_b}/Build/Products/a.o"); make(f"{quiet_b}/Logs/Build/x.log")
age_tree(quiet_b, time.time() - 45 * 60)
loud_b = os.path.join(SHARED, "loud-build")
make(f"{loud_b}/info.plist"); make(f"{loud_b}/Build/Products/a.o"); age_tree(loud_b, time.time() - 45 * 60)
make(f"{loud_b}/Build/Products/new.o")
dc.ASK_MIN = 1
low = FakeCtx(FakeLive(), ask=True); low.free_before = 6 * GB
plenty = FakeCtx(FakeLive(), ask=True); plenty.free_before = 40 * GB
asks = list(dc.sweep_tmp_builds_ask(low))
names = [os.path.basename(i.target) for i in asks]
check("мало места: сборка, молчащая 45 мин, — вопрос", names == ["quiet-build"] and asks[0].tier == "ask")
check("сборка, в которую пишут, — не вопрос", "loud-build" not in names)
check("места хватает — вопросов о свежих сборках нет", list(dc.sweep_tmp_builds_ask(plenty)) == [])
mentioned = FakeCtx(FakeLive(mentions=[f"xcodebuild -derivedDataPath {quiet_b}"]), ask=True)
mentioned.free_before = 6 * GB
check("сборку упоминает живой xcodebuild — не вопрос", list(dc.sweep_tmp_builds_ask(mentioned)) == [])
check("текст вопроса", dc._decision_text(asks[0], 45 * 60)[0] == "Удалить временную сборку?")
check("старая сборка остаётся за tmp_builds, не вопрос",
      all("old-build" not in i.target for i in asks))
check("tmp_builds_ask — уборка решений", "tmp_builds_ask" in dc.ASK_SWEEPS)

# --- 7ж. общие кэши Xcode в DerivedData — не «сборка проекта без info.plist» ---
shared_sdk = os.path.join(DD, "SDKExplicitPrecompiledModules")
make(f"{shared_sdk}/iphonesimulator/UIKit.pcm"); age_tree(shared_sdk)
orphan_like = os.path.join(DD, "Gone-abcdefghijklmnopqrstuvwxyzab")
make(f"{orphan_like}/Build/x.o"); age_tree(orphan_like)
oc = FakeCtx(); oc.noplist_age = 3600
orphans = {os.path.basename(i.key) for i in dc.sweep_derived_orphans(oc)}
check("общий кэш SDKExplicitPrecompiledModules не считается сиротой", "SDKExplicitPrecompiledModules" not in orphans)
check("сборка «Имя-хеш» без info.plist — по-прежнему сирота", "Gone-abcdefghijklmnopqrstuvwxyzab" in orphans)
check("общие кэши Xcode не числятся проектами",
      not any(d["name"] == "SDKExplicitPrecompiledModules" for d in dc.derived_projects()))

# --- 7з. scratch SwiftPM со swiftbuild: продукты в out/, debug — ссылка ---------
sb = os.path.join(SHARED, "spm-swiftbuild")
make(f"{sb}/workspace-state.json"); make(f"{sb}/CACHEDIR.TAG")
make(f"{sb}/out/Products/Debug/App.o", b"o" * 65536); make(f"{sb}/checkouts/pkg/Sources/x.swift")
os.symlink("out/Products/Debug", f"{sb}/debug")
check("swiftbuild: out/ — пересобираемая часть, исходники пакетов — нет",
      [os.path.basename(p) for p in dc.tmp_build_parts(sb)] == ["debug", "out"])

sys.exit(check.done())
