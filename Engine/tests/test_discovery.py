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
dc.maybe_discover(st, "low", time.time())
dc.maybe_discover(st, "low", time.time() + 4 * H)
check("уведомление о находке — одно на путь за 6 ч", len(sent) == 1)
check("в норме поиск не идёт", dc.maybe_discover({}, "ok", time.time()) is None)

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

# --- 8. ручной clean --ask без поимённого согласия — отказ ---------------------
engine = _engine.ENGINE
env = dict(os.environ)
out = subprocess.run([sys.executable, engine, "clean", "--ask", "--only", "tmp_ask"],
                     capture_output=True, text=True, env=env, timeout=120)
check("clean --ask без --ask-path отказывает", out.returncode != 0 and "ask-path" in (out.stderr + out.stdout))

sys.exit(check.done())
