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
DEV = os.path.join(box, "dev"); os.mkdir(DEV)
os.environ["DISKCARE_DEV_ROOTS"] = DEV          # «~/Developer» песочницы: основные чекауты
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
    jctx.sessions = {"ids": {}, "cwds": {}, "complete": True}
    descs = [i.desc for i in dc.sweep_jobs_tmp(jctx)]
    check("tmp задачи: по пункту на каждый кэш; снимки задачи, к которой можно вернуться, — не сами",
          sum(d.startswith("кэш ") for d in descs) == 5 and not any(d.startswith("tmp задачи") for d in descs))
    jctx.jobs["0000feed"]["idle"] = 8 * dc.DAY
    descs = [i.desc for i in dc.sweep_jobs_tmp(jctx)]
    check("tmp задачи: остывшая задача (8 дней, сессии нет) — остаток со снимками отдельным пунктом",
          sum(d.startswith("кэш ") for d in descs) == 5 and descs[-1].startswith("tmp задачи 0000feed"))
    jctx.jobs["0000feed"]["idle"] = 3 * H
    jctx.jobs["0000feed"]["idle"] = 30 * 60
    check("tmp задачи: завершилась полчаса назад — не трогать", not list(dc.sweep_jobs_tmp(jctx)))

# Проверка несохранённой работы не должна сама освежать .git: иначе last_look
# того же запуска видит «запись за 15 мин» и пропускает tmp при каждом запуске.
grepo = os.path.join(box, "jobs-git", "tmp", "src")
make(f"{grepo}/a.txt")
genv = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t",
            GIT_COMMITTER_EMAIL="t@t")
for cmd in (["init", "-q"], ["add", "."], ["commit", "-qm", "x"]):
    subprocess.run(["git", "-c", "maintenance.auto=false", "-c", "gc.auto=0",
                             "-C", grepo, *cmd], env=genv, capture_output=True)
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

# --- 7и. простаивающие сборки SwiftPM: по самой сборке, каждая часть отдельно ---
class SpmLive:
    """Как настоящий Live: путь занят, если открыт он сам или что-то под ним.
    Открытая папка выше (cwd сессии в корне воркtree) части сборки не занимает."""
    ps_ok = lsof_ok = True
    own = ()
    def __init__(self, open_paths=(), procs=(), mentions=(), running=None):
        self.open = {os.path.realpath(p) for p in open_paths}
        self.procs, self._mentions, self._running = list(procs), list(mentions), running
    def busy(self, p):
        p = os.path.realpath(p)
        return any(o == p or o.startswith(p + "/") for o in self.open)
    def cmd_mentions(self, needle):
        return any(needle in m for m in self._mentions)
    def cmd_matches(self, pattern):
        import re
        return bool(self._running and re.search(pattern, self._running))


def spm_package(root, scratch=".build"):
    """Пакет с простаивающей (3 дн.) .build: служебное SwiftPM + пересобираемое."""
    b = os.path.join(root, scratch)
    make(f"{root}/Package.swift" if scratch == ".build" else f"{os.path.dirname(b)}/Package.swift")
    make(f"{root}/Sources/App/main.swift")
    make(f"{b}/workspace-state.json"); make(f"{b}/manifest.pif"); make(f"{b}/.lock")
    make(f"{b}/checkouts/dep/.git/HEAD"); make(f"{b}/checkouts/dep/Sources/d.swift")
    make(f"{b}/repositories/dep-1234/HEAD"); make(f"{b}/artifacts/x/y.xcframework/Info.plist")
    make(f"{b}/out/Products/Debug/App.o", b"o" * 65536); make(f"{b}/out/Intermediates/x/y/z.o")
    make(f"{b}/plugins/cache/p.o"); make(f"{b}/index-build/arm64-apple-macosx/debug/i.o")
    make(f"{b}/index-build/checkouts/dep/.git/HEAD")
    os.symlink("out/Products/Debug", f"{b}/debug")
    age_tree(root)
    return b


def spm_ctx(live, idle=2 * H):
    c = FakeCtx(live, deep=True)
    c.cache_idle = idle
    return c


def spm_items(ctx, cwds=None):
    with patch.object(dc, "process_cwds", lambda pids: {p: (cwds or {}).get(p) for p in pids}):
        return list(dc.sweep_spm_builds_idle(ctx))


dc.SPM_IDLE_MIN = 1
dc.APPROVED_IDENTITIES = None   # прошлые разделы подтверждали свои планы
dc.MEASURED_IDENTITIES.clear()
main_pkg = os.path.join(DEV, "app")
mb = spm_package(main_pkg)
lsp_lock = f"{mb}/index-build/arm64-apple-macosx/debug/index/lock.mdb"
make(lsp_lock); age_tree(f"{mb}/index-build")
check("часть .build основного чекаута в белом списке, служебное SwiftPM — нет",
      dc.permitted(f"{mb}/out") and dc.second_key(f"{mb}/out") and dc.permitted(f"{mb}/index-build")
      and not dc.permitted(f"{mb}/checkouts") and not dc.permitted(f"{mb}/repositories")
      and not dc.permitted(mb) and not dc.permitted(f"{main_pkg}/Sources")
      and not dc.permitted(f"{mb}/workspace-state.json"))
check("самопроверка правил по-прежнему чистая", dc.safety_selftest() == [])
check("часть сборки — пересоздаваемый кэш (служебный .git внутри index-build)",
      dc.disposable_cache(f"{mb}/index-build") and not dc.disposable_cache(f"{mb}/checkouts"))

lsp = SpmLive(open_paths=[lsp_lock])
items = spm_items(spm_ctx(lsp))
check("основной чекаут с простаивающей .build — в плане deep",
      [(i.sweep, i.tier, i.key) for i in items] == [("spm_builds_idle", "deep", mb)])
check("описание в стиле соседей",
      items and items[0].desc == "app: .build — сборка не менялась 3 дн., пересоберётся (index-build занят — остаётся)")

dc.DRY_RUN = False
with patch.object(dc, "guard_live", return_value=lsp), patch.object(dc, "process_cwds", lambda pids: {}):
    dc.apply_items(spm_ctx(lsp), items, quiet=True)
check("out, plugins и ссылка debug удалены",
      not os.path.exists(f"{mb}/out") and not os.path.exists(f"{mb}/plugins") and not os.path.lexists(f"{mb}/debug"))
check("занятая часть (index-build у sourcekit-lsp) осталась", os.path.exists(lsp_lock))
check("checkouts, repositories, artifacts, workspace-state.json и исходники остались",
      all(os.path.exists(p) for p in (f"{mb}/checkouts/dep/.git/HEAD", f"{mb}/repositories/dep-1234/HEAD",
                                      f"{mb}/artifacts/x/y.xcframework/Info.plist", f"{mb}/workspace-state.json",
                                      f"{main_pkg}/Package.swift", f"{main_pkg}/Sources/App/main.swift")))
rows = [json.loads(l) for l in open(dc.REMOVED_LOG, encoding="utf-8")]
check("журнал: spm_builds_idle", rows[-1]["sweep"] == "spm_builds_idle" and rows[-1]["n_paths"] == 3)

fresh_pkg = os.path.join(DEV, "fresh")
fb = spm_package(fresh_pkg)
make(f"{fb}/out/Intermediates/x/new.o")
def keys(ctx, cwds=None):
    return [i.key for i in spm_items(ctx, cwds)]


check("свежая запись в сборке → пропуск", fb not in keys(spm_ctx(SpmLive())))
recent = time.time() - 5 * 60
age_tree(fb, recent)
check("тишина короче RECENT_WRITE → пропуск даже при нулевом пороге", fb not in keys(spm_ctx(SpmLive(), idle=0)))
age_tree(fb, time.time() - 3 * H)
check("3 ч тишины: при пороге 6 ч — пропуск", fb not in keys(spm_ctx(SpmLive(), idle=6 * H)))
check("3 ч тишины: при пороге 2 ч — в плане", fb in keys(spm_ctx(SpmLive())))
age_tree(fb, OLD)

build_pkg = os.path.join(DEV, "building")
bb = spm_package(build_pkg)
builder = SpmLive(procs=[(4242, 1, 60, "/usr/bin/swift-build --configuration debug")])
check("идущая сборка в каталоге пакета (cwd) → весь .build пропущен",
      fb in [i.key for i in spm_items(spm_ctx(builder), {4242: build_pkg + "/Sources"})]
      and bb not in [i.key for i in spm_items(spm_ctx(builder), {4242: build_pkg + "/Sources"})])
driver = SpmLive(procs=[(4243, 1, 60, f"swift test --package-path {build_pkg}")])
check("сборка, чья команда называет пакет → пропуск", bb not in [i.key for i in spm_items(spm_ctx(driver), {4243: "/"})])
check("cwd сборки не узнать → пропуск", bb not in [i.key for i in spm_items(spm_ctx(builder), {4242: None})])
check("сборка в другом пакете не мешает",
      bb in [i.key for i in spm_items(spm_ctx(builder), {4242: os.path.join(DEV, "other")})])
check("редактор с cwd в пакете — не сборка", bb in [i.key for i in spm_items(
    spm_ctx(SpmLive(procs=[(4244, 1, 60, "/usr/bin/vim Package.swift")])), {4244: build_pkg})])

# Сборка стартовала, пока план собирался: повторная проверка перед удалением.
item = next(i for i in spm_items(spm_ctx(SpmLive())) if i.key == bb)
with patch.object(dc, "guard_live", return_value=builder), \
        patch.object(dc, "process_cwds", lambda pids: {4242: build_pkg}):
    lc = spm_ctx(builder)
    late = dc.apply_items(lc, [item], quiet=True)
check("сборка стартовала после плана → ничего не удалено", late == {} and os.path.exists(f"{bb}/out/Products/Debug/App.o")
      and any("идёт сборка" in m for m in lc.skipped))
make(f"{bb}/plugins/cache/new.o")
with patch.object(dc, "guard_live", return_value=SpmLive()), patch.object(dc, "process_cwds", lambda pids: {}):
    lc = spm_ctx(SpmLive())
    late = dc.apply_items(lc, [item], quiet=True)
check("свежая запись после плана → ничего не удалено", late == {} and os.path.exists(f"{bb}/out/Products/Debug/App.o")
      and any("свежая запись" in m for m in lc.skipped))

# Воркtree, в корне которого стоит простаивающая сессия (cwd), а sourcekit-lsp держит
# index-build: сам воркtree занят, но его .build/out — нет (21.10, причины 2 и 3).
repo = os.path.join(DEV, "mono")
wt = os.path.join(repo, ".claude", "worktrees", "feature")
rb = spm_package(repo)
wb = spm_package(wt)
pb = spm_package(wt, "Packages/Kit/.build")
make(f"{wt}/web/node_modules/left-pad/index.js", b"j" * 65536); age_tree(wt)
wt_lock = f"{wb}/index-build/arm64-apple-macosx/debug/index/lock.mdb"
make(wt_lock); age_tree(f"{wb}/index-build")
session = SpmLive(open_paths=[wt, wt_lock])
dc.repo_roots = lambda: [repo]
w_items = spm_items(spm_ctx(session))
check("воркtree с сессией в корне: .build и Packages/*/.build в плане",
      {wb, pb} <= {i.key for i in w_items})
check("Packages/*/.build: подпись с путём от корня воркtree",
      any(i.desc.startswith("mono/feature: Packages/Kit/.build — ") for i in w_items))
check("подпись воркtree: mono/feature",
      any(i.desc.startswith("mono/feature: .build — ") and "index-build занят" in i.desc for i in w_items))
check("сборка в другом пакете не держит воркtree", wb in [i.key for i in spm_items(
    spm_ctx(SpmLive(procs=[(4245, 1, 60, "/usr/bin/swift-build")])), {4245: os.path.join(DEV, "app", "x")})])
in_wt = SpmLive(procs=[(4246, 1, 60, "/usr/bin/swift-build")])
got = keys(spm_ctx(in_wt), {4246: wt})
check("сборка в воркtree держит только его, основной чекаут репо — в плане", rb in got and wb not in got)
wc = FakeCtx(FakeLive(), deep=True); wc.cache_idle = 86400
with patch.object(dc, "du", return_value=100 * MB):
    old_cache = [i.key for i in dc.sweep_worktree_caches(wc)]
check("worktree_caches больше не берёт .build (их берёт spm_builds_idle), node_modules — берёт",
      not any(k.endswith(".build") for k in old_cache) and f"{wt}/web/node_modules" in old_cache)
dc.repo_roots = lambda: []

# --- 7к. кэш uv: при простое — safe, живой uv держит его ----------------------
uv = os.path.join(box, "uv-cache")
make(f"{uv}/archive-v0/abc/lib/site-packages/x.py"); make(f"{uv}/wheels-v5/pypi/x/x.whl")
make(f"{uv}/.lock"); make(f"{uv}/CACHEDIR.TAG"); age_tree(uv)
quiet = SpmLive()


class UvCtx:
    now = time.time()
    deep = False
    live = quiet
    skipped = []


def uv_items(live):
    UvCtx.live = live
    with patch.object(dc, "UV_CACHE", uv), patch.object(dc, "run", return_value=""), \
            patch.object(dc, "DEVICE_SUPPORT", os.path.join(box, "none")), \
            patch.object(dc, "du", return_value=200 * MB):
        return [i for i in dc.sweep_tool_caches(UvCtx()) if "uv" in i.desc]


got = uv_items(quiet)
check("простаивающий кэш uv — safe-пункт", [i.tier for i in got] == ["safe"] and got[0].key == uv)
check("в белом списке разделы кэша uv, а не сам кэш и не соседи",
      dc.permitted(dc.H(".cache/uv/archive-v0")) and not dc.permitted(dc.H(".cache/uv"))
      and not dc.permitted(dc.H(".cache/other/x")) and not dc.permitted(dc.H(".local/share/uv/tools/x")))
with patch.object(dc, "UV_CACHE", uv):
    parts = dc.uv_cache_idle_parts(UvCtx())
check("удаляются разделы, .lock и CACHEDIR.TAG остаются",
      sorted(os.path.basename(p) for p in parts) == ["archive-v0", "wheels-v5"])
check("запущенный uvx держит кэш", uv_items(SpmLive(running="/Users/me/.local/bin/uvx mcp-server-x")) == [])
check("открытый файл в кэше (python из archive-v0) держит кэш",
      uv_items(SpmLive(open_paths=[f"{uv}/archive-v0/abc/lib/site-packages/x.py"])) == [])
dc.DRY_RUN = False
with patch.object(dc, "guard_live", return_value=SpmLive(running="uv pip install x")):
    uc = spm_ctx(quiet)
    late = dc.apply_items(uc, got, quiet=True)
check("uv запустили после плана → кэш остался", late == {} and any("uv или uvx снова запущен" in m for m in uc.skipped)
      and os.path.exists(f"{uv}/archive-v0/abc/lib/site-packages/x.py"))
make(f"{uv}/wheels-v5/pypi/x/new.whl")
check("в кэш писали меньше часа назад — пропуск", uv_items(quiet) == [])

# 22.10: uv кладёт в sdists-v10 пустой файл .git (чтобы git не искал репозиторий
# выше) — второй ключ принимал раздел за репозиторий и отказывал всему пункту.
sd = os.path.join(box, "uv-marker", "sdists-v10")
os.makedirs(sd); open(os.path.join(sd, ".git"), "w").close()
check("пустой файл .git — не репозиторий", not dc.is_git_marker(os.path.join(sd, ".git")))
with patch.object(dc, "DELETE_ROOTS", dc.DELETE_ROOTS + [os.path.dirname(sd)]):
    check("раздел uv с пустым .git проходит второй ключ", dc.second_key(sd))
    check("…и не считается несохранённой работой", dc.unsaved_git_work(os.path.dirname(sd)) is None)
real_repo = os.path.join(box, "uv-marker", "real")
subprocess.run(["git", "init", "-q", real_repo], check=True)
gitfile = os.path.join(box, "uv-marker", "linked")
os.makedirs(gitfile); open(os.path.join(gitfile, ".git"), "w").write("gitdir: /elsewhere\n")
check("каталог .git и файл «gitdir:» — репозиторий",
      dc.is_git_marker(os.path.join(real_repo, ".git")) and dc.is_git_marker(os.path.join(gitfile, ".git")))
with patch.object(dc, "DELETE_ROOTS", dc.DELETE_ROOTS + [os.path.join(box, "uv-marker")]):
    check("настоящий репозиторий и воркtree второй ключ по-прежнему не пускает",
          not dc.second_key(real_repo) and not dc.second_key(gitfile))

# --- 7л. 22.10: сборки в /private/tmp при нехватке места и вложенные корни ------
# Ночью при 4–5 ГБ свободного аварийная чистка раз за разом говорила «удалять
# нечего»: сборка 776 МБ в /private/tmp/<x> молчала 2+ ч (deep ждал 6 ч), вопрос о
# ней не задавался, а DerivedData в /private/tmp/<x>/dd движок не видел вовсе.
dc.TMP_BUILD_MIN = 1
NOW = time.time()


def xcode_root(root, quiet_s, extra=()):
    for rel in ("info.plist", "Build/Products/Debug/a.o", "Build/Intermediates.noindex/x.o",
                "ModuleCache.noindex/m.pcm", "CompilationCache.noindex/c", "Logs/Build/x.xcactivitylog",
                "SourcePackages/checkouts/pkg/.git/HEAD", *extra):
        make(os.path.join(root, rel))
    age_tree(root, NOW - quiet_s)


def tctx(free, deep=True, live=None, emergency=False, ask=False):
    c = FakeCtx(live or FakeLive(), deep=deep, ask=ask)
    c.free_before, c.emergency = free, emergency
    c.cache_idle = 2 * H if emergency else dc.cache_idle_after(free)
    return c


def tmp_items(c, only="tmp_builds"):
    fn = dc.sweep_tmp_builds if only == "tmp_builds" else dc.sweep_tmp_builds_ask
    return {i.key: i for i in fn(c)}


em = os.path.join(SHARED, "em-build")
xcode_root(em, 3 * H)
check("порог deep: авария/< 8 ГБ — 2 ч, < 20 ГБ — 6 ч, иначе сутки",
      dc.tmp_builds_need(tctx(4 * GB, emergency=True)) == 2 * H and dc.tmp_builds_need(tctx(15 * GB)) == 6 * H
      and dc.tmp_builds_need(tctx(30 * GB)) == dc.DAY)
check("порог deep не короче RECENT_WRITE", dc.tmp_builds_need(type("C", (), {"cache_idle": 60})()) == dc.RECENT_WRITE)
got = tmp_items(tctx(4 * GB, emergency=True))
check("авария: корень Xcode молчит 3 ч — deep-пункт", em in got and got[em].tier == "deep")
check("…текст — с настоящей тишиной", em in got and "не трогали 3 ч" in got[em].desc)
check("…удаляются только части, не SourcePackages и info.plist",
      em in got and em not in tmp_items(tctx(4 * GB, deep=False, emergency=True)))
check("свободно 30 ГБ — 3 ч тишины мало, пункта нет", em not in tmp_items(tctx(30 * GB)))
check("свободно 15 ГБ (порог 6 ч) — пункта нет", em not in tmp_items(tctx(15 * GB)))
xcode_root(os.path.join(SHARED, "em-fresh"), 1 * H)
check("авария, но писали час назад — пропуск", os.path.join(SHARED, "em-fresh") not in tmp_items(tctx(4 * GB, emergency=True)))
check("safe по-прежнему только после суток", em not in {k for k, i in tmp_items(tctx(4 * GB, deep=False)).items()})

# Вложенный корень: /private/tmp/x/dd, рядом — рабочие файлы сессии, свежие.
sess = os.path.join(SHARED, "onb-session")
dd = os.path.join(sess, "dd")
xcode_root(dd, 3 * H)
make(f"{sess}/take1.aiff"); make(f"{sess}/scripts/run.sh"); make(f"{sess}/out.wav")   # пишутся прямо сейчас
check("вложенный корень найден, хотя рядом свежие файлы сессии", dd in tmp_items(tctx(4 * GB, emergency=True)))
session_live = FakeLive(busy=[f"{sess}/take1.aiff"])   # сессия держит свой файл в x
check("сессия держит свои файлы в x — сборке dd не помеха", dd in tmp_items(tctx(4 * GB, emergency=True, live=session_live)))
check("вложенный корень: свободно 30 ГБ — нет", dd not in tmp_items(tctx(30 * GB)))
check("сама папка сессии — не корень сборки и не пункт", sess not in tmp_items(tctx(4 * GB, emergency=True)))
check("вложенный: текст — соседнее остаётся", "остальное в" in tmp_items(tctx(4 * GB, emergency=True))[dd].desc)

# Не дублировать: подпапки корня глубины 1 — части, а не вложенные корни.
fake_nested = os.path.join(em, "Index.noindex")
make(f"{fake_nested}/info.plist"); make(f"{fake_nested}/Logs/x"); make(f"{fake_nested}/Build/y"); age_tree(em, NOW - 3 * H)
roots = list(dc._tmp_build_roots(tctx(4 * GB)))
check("корень глубины 1 внутрь не просматривается", em in roots and fake_nested not in roots and len(roots) == len(set(roots)))
check("ссылка на сборку — не корень", (os.symlink(dd, os.path.join(sess, "link")) or True)
      and os.path.join(sess, "link") not in list(dc._tmp_build_roots(tctx(4 * GB))))

# Пропуски: упоминание в команде, идущая сборка из x, свежая запись, занятая часть.
check("dd упоминает живой xcodebuild — пропуск",
      dd not in tmp_items(tctx(4 * GB, emergency=True, live=FakeLive(mentions=[f"xcodebuild -derivedDataPath {dd}"]))))
with patch.object(dc, "spm_builds", return_value=[("xcodebuild -derivedDataPath dd", sess)]):
    check("сборка идёт из x (cwd) — пропуск", dd not in tmp_items(tctx(4 * GB, emergency=True)))
with patch.object(dc, "spm_builds", return_value=[("xcodebuild -derivedDataPath dd", None)]):
    check("cwd сборки не узнали — пропуск", dd not in tmp_items(tctx(4 * GB, emergency=True)))
check("файл внутри dd открыт живым процессом — пропуск всего корня",
      dd not in tmp_items(tctx(4 * GB, emergency=True, live=FakeLive(busy=[f"{dd}/Build/Products/Debug/a.o"]))))
make(f"{dd}/ModuleCache.noindex/new/m2.pcm")   # сборка ожила
check("свежая запись в части dd — пропуск", dd not in tmp_items(tctx(4 * GB, emergency=True)))
age_tree(dd, NOW - 3 * H)

# Удаление: только части dd; файлы сессии, info.plist и SourcePackages целы.
item = tmp_items(tctx(4 * GB, emergency=True))[dd]
dc.DRY_RUN = False
with patch.object(dc, "guard_live", return_value=FakeLive()):
    dc.apply_items(tctx(4 * GB, emergency=True), [item], quiet=True)
check("части dd удалены", not any(os.path.exists(f"{dd}/{p}") for p in
                                   ("Build", "ModuleCache.noindex", "CompilationCache.noindex", "Logs")))
check("соседние файлы x, info.plist и SourcePackages dd целы",
      all(os.path.exists(p) for p in (f"{sess}/take1.aiff", f"{sess}/scripts/run.sh", f"{sess}/out.wav",
                                       f"{dd}/info.plist", f"{dd}/SourcePackages/checkouts/pkg/.git/HEAD")))
# Сборка стартовала из x после плана — повторная проверка перед удалением.
xcode_root(dd, 3 * H)
item = tmp_items(tctx(4 * GB, emergency=True))[dd]
lc = tctx(4 * GB, emergency=True)
with patch.object(dc, "guard_live", return_value=FakeLive()), \
        patch.object(dc, "spm_builds", return_value=[("xcodebuild -derivedDataPath dd", sess)]):
    dc.apply_items(lc, [item], quiet=True)
check("сборка из x стартовала после плана — части остались", os.path.exists(f"{dd}/Build"))

# Ключи: части на глубине 2 — да; SourcePackages, служебное и глубже — нет.
check("самопроверка: части вложенного корня", dc.safety_selftest() == [])
for p in [f"{SHARED}/b/dd/SourcePackages", f"{SHARED}/claude-{UID}/x/Build", f"{SHARED}/tmux-{UID}/x/Build",
          f"{SHARED}/com.apple.x/dd/Build", f"{SHARED}/.hidden/dd/Build", f"{SHARED}/b/dd/x/Build",
          f"{SHARED}/b/dd/notes"]:
    check(f"отказ: {p.replace(box, '<box>')}", not (dc.permitted(p) and dc.second_key(p)))
check("пересобираемая часть вложенного корня — кэш", dc.disposable_cache(f"{dd}/Build"))
check("рабочий файл сессии — не кэш", not dc.disposable_cache(f"{sess}/scripts"))

# Причина №1: вопрос tmp_builds_ask не задавался никогда. du мерил только части,
# у корня не было отпечатка, и scan_decisions молча отбрасывал пункт; а «удалить»
# отказало бы частям: в подтверждённом были только корень.
dc.DRY_RUN = True
qb = os.path.join(SHARED, "audit-build")
xcode_root(qb, 50 * 60)
dc.ASK_MIN = 1
with patch.object(dc, "ASK_SWEEPS", {"tmp_builds_ask"}):
    dc._write_atomic(dc.DECISIONS, "{}")
    dc.scan_decisions(5 * GB, ctx=tctx(5 * GB, deep=False, ask=True))
pend = [x for x in dc.load_decisions()["pending"] if x["sweep"] == "tmp_builds_ask"]
mine = next((x for x in pend if x["path"] == qb), None)
check("вопрос о сборке, молчащей 50 мин при 5 ГБ, задан", mine is not None)
check("…с отпечатками частей, не SourcePackages", mine and sorted(os.path.basename(p) for p in mine["parts"])
      == ["Build", "CompilationCache.noindex", "Logs", "ModuleCache.noindex"])
check("…тишина — настоящая", mine and 45 * 60 <= mine["idle_s"] <= 60 * 60)
deep_ctx = tctx(5 * GB, deep=True, ask=True); deep_ctx.cache_idle = 40 * 60
check("deep уже берёт сборку (тишина ≥ порога) — вопроса нет, пункт не двоится",
      qb not in tmp_items(deep_ctx, only="ask") and qb in tmp_items(deep_ctx)
      and qb in tmp_items(tctx(5 * GB, deep=False, ask=True), only="ask"))
check("части чужого корня в решение не пролезут",
      dc._decision_parts({"path": qb, "parts": {f"{SHARED}/other/Build": [1, 2, 3], f"{qb}/Build/x": [1, 2, 3]}}) == {})
# Большой Build/: пофайловый обход не уложился в бюджет, маркеров нет — добор по каталогам.
big = f"{qb}/CompilationCache.noindex"
for i in range(12):
    make(f"{big}/d{i}/obj{i}")
age_tree(qb, NOW - 50 * 60)
check("большая часть сборки: обход не уложился — решают каталоги, не «неизвестно»",
      dc.recently_written(big, limit=3) is False)
plain = os.path.join(box, "plain-dir"); [make(f"{plain}/d{i}/f") for i in range(6)]; age_tree(plain)
check("обычная папка без маркеров при нехватке бюджета — по-прежнему «неизвестно»",
      dc.recently_written(plain, limit=3) is None)
make(f"{big}/d99/fresh")
check("…а свежая подпапка в большой части — «пишут»", dc.recently_written(big, limit=3) is True)
age_tree(qb, NOW - 50 * 60)
with patch.object(dc, "ASK_SWEEPS", {"tmp_builds_ask"}):
    dc.scan_decisions(5 * GB, ctx=tctx(5 * GB, deep=False, ask=True))
mine = next(x for x in dc.load_decisions()["pending"] if x["path"] == qb)
with patch.object(dc, "free_bytes", return_value=5 * GB):
    res = dc.answer_decision(mine["id"], True)
check("«удалить» по вопросу: части удалены", res.get("ok") and not os.path.exists(f"{qb}/Build")
      and not os.path.exists(big))
check("…info.plist и SourcePackages целы", os.path.exists(f"{qb}/info.plist")
      and os.path.exists(f"{qb}/SourcePackages/checkouts/pkg/.git/HEAD"))

sys.exit(check.done())
