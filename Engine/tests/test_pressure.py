# -*- coding: utf-8 -*-
"""Вытеснение по давлению (pressure.py): лесенка, реестр, занятость, гонка, отказы, replay.

Всё — в песочнице: HOME, /private/tmp, $TMPDIR и каталог состояния подменены, процессы
и открытые файлы — заглушки. Настоящие сборки этого Mac тест не видит и не может тронуть:
ps и lsof не вызываются вовсе (Live заменён), а перед каждым сценарием проверяется, что
все корни удаления лежат внутри песочницы.
"""
import json
import os
import shutil
import signal
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
ENGINE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ENGINE_DIR)
from _engine import Checks  # noqa: E402

GB = 1024 ** 3
BOX = os.path.realpath(tempfile.mkdtemp(prefix="dp-pressure-"))
HOME = os.path.join(BOX, "home")
for sub in ("home/Developer", "shared", "tmpdir", "state"):
    os.makedirs(os.path.join(BOX, sub))
os.environ.update(HOME=HOME, DISKCARE_SHARED_TMP=os.path.join(BOX, "shared"), DISKCARE_TMPDIR=os.path.join(BOX, "tmpdir"),
                  DISKCARE_SIGN_CLONES=os.path.join(BOX, "clones"), DISKCARE_CLANG_MODULE_CACHE=os.path.join(BOX, "clang"),
                  DISKCARE_DEV_ROOTS=os.path.join(HOME, "Developer"), DISKCARE_STATE_DIR=os.path.join(BOX, "state"),
                  DISKCARE_REMOVED_LOG=os.path.join(BOX, "state", "removed.jsonl"), DISKCARE_NO_THROTTLE="1",
                  DISKCARE_NO_SESSION_SCAN="1")
for key in ("CLAUDE_JOB_DIR", "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CODEX_HOME", "CODEX_SANDBOX", "CODEX_THREAD_ID"):
    os.environ.pop(key, None)

import importlib.util  # noqa: E402
spec = importlib.util.spec_from_file_location("diskcare_pressure_test", os.path.join(ENGINE_DIR, "diskcare.py"))
dc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dc)
import pressure as P  # noqa: E402
import arm as ARMQ  # noqa: E402
ARMQ.observed = lambda managed=(), fresh=False: {}   # настоящие сборки этого Mac здесь не видны
assert ARMQ.STATE_DIR.startswith(BOX) and ARMQ.QUEUE_LOG.startswith(BOX)

check = Checks()
assert all(r.startswith(BOX) for r in dc.DELETE_ROOTS), dc.DELETE_ROOTS   # только песочница
assert dc.HOME.startswith(BOX) and dc.STATE_DIR.startswith(BOX)

MIN = 60
SHARED = dc.SHARED_TMP
TMPD = dc.TMPDIR


def write_config(**cfg):
    with open(dc.CONFIG, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh)
    dc.CFG = dc.load_config()
    dc.CFG_SIG = dc._config_sig()


def set_mode(mode, **extra):
    write_config(heuristics={"pressure_evict": mode}, **extra)


def wipe():
    for root in (os.path.join(HOME, "Developer"), SHARED, TMPD, dc.JOBS, dc.DERIVED, dc.TRASH_DIR):
        shutil.rmtree(root, ignore_errors=True)
    for root in (os.path.join(HOME, "Developer"), SHARED, TMPD):
        os.makedirs(root)
    try:
        os.unlink(dc.DECISIONS_FILE)
    except (OSError, AttributeError):
        pass


def touch(path, age_s, data=b"x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)
    t = time.time() - age_s
    os.utime(path, (t, t))
    return path


def age_tree(root, age_s):
    t = time.time() - age_s
    for cur, dirs, files in os.walk(root):
        for n in files:
            p = os.path.join(cur, n)
            if not os.path.islink(p):
                os.utime(p, (t, t))
        os.utime(cur, (t, t))


def spm_scratch(path, age_s):
    touch(os.path.join(path, "workspace-state.json"), age_s)
    touch(os.path.join(path, "arm64-apple-macosx/debug/obj.o"), age_s)
    touch(os.path.join(path, "checkouts/dep/.git/HEAD"), age_s)
    touch(os.path.join(path, "checkouts/dep/README"), age_s)
    touch(os.path.join(path, "repositories/dep/HEAD"), age_s)
    age_tree(path, age_s)
    return path


def xcode_dd(path, age_s):
    touch(os.path.join(path, "info.plist"), age_s)
    touch(os.path.join(path, "Build/Products/app.o"), age_s)
    touch(os.path.join(path, "Logs/Build/x.log"), age_s)
    touch(os.path.join(path, "ModuleCache.noindex/mod.pcm"), age_s)
    age_tree(path, age_s)
    return path


def worktree(name, age_s, repo="app"):
    wt = os.path.join(HOME, "Developer", repo, ".claude/worktrees", name)
    touch(os.path.join(HOME, "Developer", repo, "Package.swift"), DAY_S)
    touch(os.path.join(wt, ".git"), DAY_S, b"gitdir: ../../../.git/worktrees/x")
    touch(os.path.join(wt, "Sources/main.swift"), 5 * MIN)
    out = spm_scratch(os.path.join(wt, ".build"), age_s)
    t = time.time() - DAY_S
    os.utime(wt, (t, t))   # сам каталог воркtree — след работы; здесь работа давно закончена
    return out


DAY_S = 86400


def job(jid, state, parts):
    d = os.path.join(dc.JOBS, jid)
    os.makedirs(os.path.join(d, "tmp"))
    with open(os.path.join(d, "state.json"), "w") as fh:
        json.dump({"state": state}, fh)
    return {n: os.path.join(d, "tmp", n) for n in parts}


class World:
    """Заглушка процессов: то, что видели бы ps и lsof."""

    def __init__(self):
        self.procs = []     # (pid, ppid, etime, cmd)
        self.opened = {}    # path → {pid}
        self.cwds = {}
        self.ok = True

    def live(self, fresh=False):
        L = dc.Live.__new__(dc.Live)
        L.ps_ok = L.lsof_ok = self.ok
        L.lsof_error = None if self.ok else "lsof: заглушка"
        L.procs = list(self.procs)
        L.by_pid = {p[0]: p for p in self.procs}
        L.own = set()
        L.open_pids = {os.path.realpath(k): set(v) for k, v in self.opened.items()}
        L.open_set = set(L.open_pids)
        L.open_sorted = sorted(L.open_pids)
        L._deleted = []
        L.arm_roots = list(getattr(self, "arm_roots", []))
        return L


world = World()
dc.guard_live = world.live
dc.process_cwds = lambda pids: {p: world.cwds.get(p) for p in pids}
dc.notify = lambda t, x, **kwargs: notes.append((t, x))
dc.load_jobs_real = dc.load_jobs
notes = []
free_now = [0]
dc.free_bytes = lambda: free_now[0]
dc.du = lambda p, timeout=300: GB   # у фейковых файлов нет настоящего размера
dc.throttle_procs = lambda: [{"pid": p[0], "ppid": p[1], "uid": os.getuid(), "stopped": False, "etime": p[2], "cmd": p[3]}
                             for p in world.procs]
dc.swap_used = lambda: 0
assert dc.CRISIS_LOG.startswith(BOX) and dc.SHADOW_LOG.startswith(BOX)


def evictor(sleep=lambda s: None):
    return P.Evictor(dc, sleep=sleep)


# --- Лесенка ---------------------------------------------------------------------------
check("выше 20 ГБ давления нет", P.required_idle(25 * GB, None) is None)
check("ниже 20 ГБ — 6 ч", P.required_idle(19 * GB, None) == 6 * 3600)
check("ниже 12 ГБ — 1 ч", P.required_idle(11 * GB, None) == 3600)
check("ниже 8 ГБ — 20 мин", P.required_idle(7 * GB, None) == 20 * MIN)
check("ниже 5 ГБ — 10 мин", P.required_idle(4 * GB, None) == 10 * MIN)
check("падение с ETA < 15 мин — 20 мин при любом запасе", P.required_idle(19 * GB, 14 * MIN) == 20 * MIN
      and P.required_idle(30 * GB, 14 * MIN) == 20 * MIN)
check("ETA < 15 мин не ослабляет 10 мин", P.required_idle(4 * GB, 5 * MIN) == 10 * MIN)
check("лесенка из настроек", P.ladder_from({"pressure_ladder": [[6, 15]]}) == ((6.0, 900),))
check("кривая лесенка → по умолчанию", P.ladder_from({"pressure_ladder": "x"}) == P.LADDER)

# --- Тренд -----------------------------------------------------------------------------
t = P.Trend()
for i in range(16):
    t.add(i * 12.0, int(10 * GB - i * 12 * GB / 60))   # −1 ГБ/мин
check("скорость ≈ −1 ГБ/мин", abs(t.rate() * 60 / GB + 1) < 0.01)
check("ETA ≈ минуты до нуля", abs(t.eta(7 * GB) - 7 * 60) < 5)
n = len(t.samples)
t.add(16 * 12.0, 12 * GB)
check("скачок вверх начинает окно заново", len(t.samples) == 1 and t.rate() is None)
t = P.Trend()
t.add(0, 10 * GB); t.add(12, 9 * GB); t.add(24, 8 * GB)
t.add(600, 8 * GB)
check("сон (разрыв) сбрасывает тренд", len(t.samples) == 1)

# --- Активность ------------------------------------------------------------------------
wipe()
dd = xcode_dd(os.path.join(SHARED, "anyDerivedData"), 2 * 3600)
for noisy in ("info.plist", "CACHEDIR.TAG", "ModuleCache.noindex/Session.modulevalidation"):
    touch(os.path.join(dd, noisy), 0)
s = P.scan_activity(dc, [dd], time.time())
check("info.plist, CACHEDIR.TAG, Session.modulevalidation — не активность", s.complete and time.time() - s.newest > 3600)
touch(os.path.join(dd, "Build/fresh.o"), 0)
s = P.scan_activity(dc, [dd], time.time())
check("настоящая запись — активность", time.time() - s.newest < 10)
future = os.path.join(dd, "Build/future.o")
touch(os.path.join(dd, "Build/fresh.o"), 2 * 3600)
touch(future, -(10 * 365 * DAY_S))
s = P.scan_activity(dc, [dd], time.time())
check("mtime в будущем не держит вечно свежим", s.newest <= time.time() + dc.FUTURE_SLACK)
os.unlink(future)
s = P.scan_activity(dc, [dd], time.time(), seconds=0)
check("бюджет вышел: неполный обход, но есть метки", not s.complete and (s.by_markers or s.newest is None))

# --- Реестр: что можно назвать и чего нельзя -----------------------------------------------
wipe()
worktree("wt-a", 40 * MIN)
main_co = os.path.join(HOME, "Developer", "lib")
touch(os.path.join(main_co, "Package.swift"), DAY_S)
spm_scratch(os.path.join(main_co, ".build"), 40 * MIN)
xcode_dd(os.path.join(SHARED, "anyDerivedData"), 40 * MIN)
spm_scratch(os.path.join(SHARED, "anySourcePackages"), 40 * MIN)
touch(os.path.join(SHARED, "notes/keep.txt"), 40 * MIN)                     # незнакомая папка
touch(os.path.join(SHARED, "srcs/Package.swift"), 40 * MIN)                 # исходники
xcode_dd(os.path.join(SHARED, "nested/dd"), 40 * MIN)
touch(os.path.join(SHARED, "nested/mine.txt"), 40 * MIN)
xcode_dd(os.path.join(dc.DERIVED, "App-abc"), 3 * 3600)
for i, a in enumerate((90, 60, 30)):
    b = touch(os.path.join(TMPD, f"remotion-webpack-bundle-{i}/bundle.js"), a * MIN)
    age_tree(os.path.dirname(b), a * MIN)
touch(os.path.join(TMPD, "instruments1.ktrace"), 90 * MIN)
touch(os.path.join(TMPD, "other-temp/file"), 90 * MIN)
parts = job("aaaaaaaa", "done", ("dd", "pkgs", "shots"))
xcode_dd(parts["dd"], 40 * MIN)
spm_scratch(parts["pkgs"], 40 * MIN)
touch(os.path.join(parts["shots"], "screen.png"), 40 * MIN)
parts2 = job("bbbbbbbb", "working", ("build",))
spm_scratch(parts2["build"], 40 * MIN)
# то, что нельзя автоматически ни при каких условиях
protected = [touch(os.path.join(HOME, p), 90 * DAY_S) for p in (
    ".codex/sessions/2026/x.jsonl", ".claude/projects/p/s.jsonl", ".gemini/antigravity/x.db", ".hermes/m.db",
    "Downloads/installer.dmg", "Library/Caches/org.swift.swiftpm/repositories/x",
    "Library/Containers/com.docker.docker/Data/vm.raw", "Library/Group Containers/tg/Data/file")]
nm = os.path.join(HOME, "Developer/app/.claude/worktrees/wt-a/node_modules/dep/index.js")
touch(nm, 90 * DAY_S)
reg = P.registry(dc)
roots = {c.root: c for c in reg}
kinds = {c.kind for c in reg}
check("все виды в реестре", {"worktree_build", "checkout_build", "tmp_build", "tmp_pkgs", "job_build", "job_pkgs",
                             "derived", "remotion", "ktrace"} <= kinds)
check("в основном чекауте — только части .build", all(os.path.basename(p) != ".build" and "checkouts" not in p
      for c in reg if c.kind == "checkout_build" for p in c.paths))
check("незнакомая папка и исходники /tmp не в реестре", not any(x in r for r in roots for x in ("notes", "srcs")))
check("вложенная сборка: только dd, не соседние файлы", all("mine.txt" not in p for c in reg for p in c.paths)
      and any(c.root.endswith("nested/dd") for c in reg))
check("самый свежий бандл Remotion остаётся", not any(r.endswith("bundle-2") for r in roots)
      and sum(c.kind == "remotion" for c in reg) == 2)
check("чужое в $TMPDIR не берём", not any("other-temp" in r for r in roots))
check("скриншоты задачи не берём", not any(r.endswith("shots") for r in roots))
check("задача done — уровень 1", roots[parts["dd"]].tier == 1)
check("задача working — уровень 2", roots[parts2["build"]].tier == 2)
bad = [p for c in reg for p in c.paths if any(x in p for x in ("node_modules", ".codex/sessions", ".claude/projects",
                                                              ".gemini", ".hermes", "Downloads", "org.swift.swiftpm", "docker", "Group Containers"))]
check("E3: реестр не называет данные, сессии, node_modules, Docker, загрузки, org.swift.swiftpm", not bad)
check("E3: оба ключа по-прежнему отказывают защищённому", not any(dc.permitted(p) and dc.second_key(p) for p in protected
      if "Downloads" not in p and "installer" not in p))

# Артефакты треда Codex: сборка да, файлы треда и node_modules нет.
th = os.path.join(HOME, ".codex/visualizations/2026/10/26/thread-1")
spm_scratch(os.path.join(th, "evidence/spm-build"), 40 * MIN)
touch(os.path.join(th, "evidence/report.md"), 40 * MIN)
touch(os.path.join(th, "evidence/node_modules/x/index.js"), 40 * MIN)
cx = [c for c in P.registry(dc) if c.kind == "codex_artifact"]
check("артефакты Codex: только сборка", [os.path.basename(c.root) for c in cx] == ["spm-build"])
shutil.rmtree(os.path.join(HOME, ".codex/visualizations"))
# Закреплённая задача и защищённый путь выпадают из реестра.
dc.PIN_JOBS = {"aaaaaaaa"}
check("закреплённая задача не в реестре", not any(c.job == "aaaaaaaa" for c in P.registry(dc)))
dc.PIN_JOBS = set()
dc.PROTECTED.append(os.path.join(SHARED, "anyDerivedData"))
check("protect из настроек соблюдается", not any(c.root.endswith("anyDerivedData") for c in P.registry(dc)))
dc.PROTECTED.pop()

# --- Режимы: shadow не трогает ничего ------------------------------------------------------
wipe()
wb = worktree("wt-a", 40 * MIN)
set_mode("shadow")
free_now[0] = 7 * GB
rep = evictor().run_pass(7 * GB, None)
check("shadow: решает (удалил бы)", any(w["path"] == wb for w in rep["would"]))
check("shadow: ничего не удалено и корзина пуста", os.path.isdir(wb) and not rep["removed"]
      and not (os.path.isdir(dc.TRASH_DIR) and os.listdir(dc.TRASH_DIR)))
log = open(dc.SHADOW_LOG, encoding="utf-8").read()
check("shadow: решение записано в журнал", "pressure_evict:" in log and wb in log)
try:
    os.makedirs(dc.TRASH_DIR, exist_ok=True)
    e = os.path.join(dc.TRASH_DIR, "x")
    os.makedirs(e)
    dc.quarantine(wb, e)
    check("shadow: перенос в корзину отказан в самом движке", False)
except dc.Refused:
    check("shadow: перенос в корзину отказан в самом движке", os.path.isdir(wb))
os.rmdir(e)
check("по умолчанию режим shadow", dc.HEURISTICS["pressure_evict"] == "shadow")
set_mode("off")
rep = evictor().run_pass(2 * GB, None)
check("off: ничего не решает", rep.get("off") and not rep["would"])

# --- Уровень 1: авто, с журналом; порядок и цель ----------------------------------------------
wipe()
set_mode("on")
old = worktree("old", 5 * 3600)
mid = worktree("mid", 2 * 3600)
new = worktree("new", 30 * MIN)
sizes = {old: 3 * GB, mid: 3 * GB, new: 3 * GB}
real_du = dc.du
dc.du = lambda p, timeout=300: next((v for k, v in sizes.items() if p == k), 0)
gone = lambda: [p for p in sizes if not os.path.lexists(p)]
free_now[0] = 11 * GB


def free_by_gone():
    return 11 * GB + sum(sizes[p] for p in gone())


dc.free_bytes = free_by_gone
rep = evictor().run_pass(11 * GB, None)
check("ниже 12 ГБ: тишина 1 ч — обе старые взяты, 30-минутная нет", os.path.isdir(new) and old in gone() and mid in gone())
check("самая старая — первая", rep["removed"][0]["path"] == old)
journal = [json.loads(x) for x in open(dc.REMOVED_LOG, encoding="utf-8")]
check("E1: в журнале что, откуда, сколько, почему, кем", any(r["sweep"] == "pressure_worktree_build" and r["trigger"] == "pressure"
      and r["bytes"] == 3 * GB and r["event"] == "removed" and r["why"] for r in journal))
check("исходники и .git воркtree на месте", os.path.exists(os.path.join(os.path.dirname(old), "Sources/main.swift"))
      and os.path.exists(os.path.join(os.path.dirname(old), ".git")))
check("корзина пуста", not os.listdir(dc.TRASH_DIR))
wipe()
tiny = worktree("tiny", 5 * 3600)
sizes = {tiny: 10 * 1024 * 1024}
dc.free_bytes = lambda: 4 * GB
evictor().run_pass(4 * GB, None)
check("мелочь меньше 50 МБ не трогаем", os.path.isdir(tiny))

wipe()
a = worktree("a", 5 * 3600)
b = worktree("b", 4 * 3600)
sizes = {a: 6 * GB, b: 6 * GB}
base = [11 * GB]
dc.free_bytes = lambda: base[0] + sum(sizes[p] for p in sizes if not os.path.lexists(p))
rep = evictor().run_pass(11 * GB, None)
check("цель 15 ГБ: остановился, как только достигнута", a not in sizes or (not os.path.lexists(a) and os.path.isdir(b)))
wipe()
a = worktree("a", 7 * 3600)
sizes = {a: 1 * GB}
base = [18 * GB]
rep = evictor().run_pass(18 * GB, None)
check("ниже 20 ГБ: тишина от 6 ч уходит даже выше цели 15", not os.path.lexists(a))
wipe()
a = worktree("a", 5 * 3600)
sizes = {a: 1 * GB}
base = [18 * GB]
rep = evictor().run_pass(18 * GB, None)
check("18 ГБ, тишина 5 ч — рано", os.path.isdir(a))

# --- Занятость (C) --------------------------------------------------------------------------
wipe()
busy = worktree("busy", 3 * 3600)
sizes = {busy: GB}
base = [4 * GB]
world.opened = {os.path.join(busy, "arm64-apple-macosx/debug/obj.o"): {700}}
world.procs = [(700, 1, 100, "/usr/bin/swift-frontend -c x")]
rep = evictor().run_pass(4 * GB, None)
check("открытый файл — занято при любом давлении", os.path.isdir(busy) and any("открыт" in b["reason"] for b in rep["blockers"]))
world.procs = [(700, 1, 100, "/usr/bin/sourcekit-lsp")]
rep = evictor().run_pass(9 * GB, None)
check("только sourcekit-lsp, выше 8 ГБ — занято", os.path.isdir(busy))
rep = evictor().run_pass(4 * GB, None)
check("только sourcekit-lsp без записи, ниже 8 ГБ — не занято", not os.path.lexists(busy))
wipe()
b1 = worktree("b1", 3 * 3600)
sizes = {b1: GB}
world.opened = {}
world.procs = [(701, 1, 100, f"/usr/bin/swift-build --scratch-path {b1}")]
world.cwds = {701: os.path.dirname(b1)}
rep = evictor().run_pass(4 * GB, None)
check("процесс сборки в этом воркtree — занято", os.path.isdir(b1))
world.procs = [(702, 1, 100, "/usr/bin/swift-build")]
world.cwds = {702: os.path.dirname(b1)}
rep = evictor().run_pass(4 * GB, None)
check("cwd сборки в этом воркtree — занято", os.path.isdir(b1))
world.procs = [(703, 1, 100, f"/usr/bin/some-tool --path {b1}")]
world.cwds = {}
rep = evictor().run_pass(4 * GB, None)
check("упомянут в аргументах — занято", os.path.isdir(b1))
world.procs, world.ok = [], False
rep = evictor().run_pass(2 * GB, None)
check("ps/lsof не ответили — не удаляем ничего и говорим почему", os.path.isdir(b1) and rep.get("failed"))
world.ok = True
# не успели проверить: другой кандидат
wipe()
slow = worktree("slow", 3 * 3600)
quick = worktree("quick", 2 * 3600)
sizes = {slow: GB, quick: GB}
real_scan = P.scan_activity


def partial(dc_, paths, now, seconds=8, limit=0):
    if slow in paths:
        return P.Scan(None, False, False)
    return real_scan(dc_, paths, now, seconds)


P.scan_activity = partial
base = [4 * GB]
rep = evictor().run_pass(4 * GB, None)
check("не успели проверить — взяли другого и сообщили", os.path.isdir(slow) and not os.path.lexists(quick)
      and rep["skipped_unchecked"] == 1 and any("не успели" in b["reason"] for b in rep["blockers"]))
P.scan_activity = real_scan

# --- Гонка (D) -------------------------------------------------------------------------------
wipe()
race = worktree("race", 3 * 3600)
sizes = {race: GB}
base = [4 * GB]


def open_after_rename(_):
    entries = os.listdir(dc.TRASH_DIR)
    world.opened = {os.path.join(dc.TRASH_DIR, entries[0], "item/arm64-apple-macosx/debug/obj.o"): {801}}
    world.procs = [(801, 1, 5, "/usr/bin/lldb")]


rep = evictor(sleep=open_after_rename).run_pass(4 * GB, None)
check("D: открыли после rename — возвращено на место, не удалено", os.path.isdir(race)
      and os.path.exists(os.path.join(race, "workspace-state.json")) and not rep["removed"])
check("D: корзина пуста после возврата", not os.listdir(dc.TRASH_DIR))
check("D: возврат в журнале", any(json.loads(x).get("event") == "restored" for x in open(dc.REMOVED_LOG, encoding="utf-8")))
world.opened, world.procs = {}, []


def write_after_rename(_):
    entries = os.listdir(dc.TRASH_DIR)
    time.sleep(0.01)
    touch(os.path.join(dc.TRASH_DIR, entries[0], "item/arm64-apple-macosx/debug/new.o"), 0)


rep = evictor(sleep=write_after_rename).run_pass(4 * GB, None)
check("D: записали после rename — возвращено", os.path.exists(os.path.join(race, "arm64-apple-macosx/debug/new.o")))
os.unlink(os.path.join(race, "arm64-apple-macosx/debug/new.o"))
age_tree(race, 3 * 3600)


def rebuilt_after_rename(_):
    world.procs = [(802, 1, 5, "/usr/bin/swift-build")]
    world.cwds = {802: os.path.dirname(race)}


rep = evictor(sleep=rebuilt_after_rename).run_pass(4 * GB, None)
check("D: в каталоге началась сборка — возвращено", os.path.exists(os.path.join(race, "workspace-state.json")))
world.procs, world.cwds = [], {}


def recreate_and_open(_):
    entries = os.listdir(dc.TRASH_DIR)
    os.makedirs(race)
    touch(os.path.join(race, "new-build.txt"), 0)
    world.opened = {os.path.join(dc.TRASH_DIR, entries[0], "item/workspace-state.json"): {803}}
    world.procs = [(803, 1, 5, "/usr/bin/cat")]


rep = evictor(sleep=recreate_and_open).run_pass(4 * GB, None)
held = os.listdir(dc.TRASH_DIR)
check("D: прежнее место занято и файл открыт — лежит в корзине, не удалён", len(held) == 1
      and os.path.exists(os.path.join(dc.TRASH_DIR, held[0], "item/workspace-state.json")) and os.path.exists(os.path.join(race, "new-build.txt")))
world.opened, world.procs = {}, []
evictor().recover()
check("D: отпустили — удерживаемое удалено после проверки", not os.listdir(dc.TRASH_DIR) and os.path.exists(os.path.join(race, "new-build.txt")))
shutil.rmtree(race)

# восстановление после падения
wipe()
crash = worktree("crash", 3 * 3600)
os.makedirs(dc.TRASH_DIR)
ev = evictor()
entry = ev._new_entry()
meta = {"orig": crash, "state": "renaming", "kind": "worktree_build", "renamed": time.time()}
ev._write_meta(entry, meta)
ident = dc.quarantine(crash, entry)
ev.recover()
check("падение сразу после rename — возвращено на место", os.path.exists(os.path.join(crash, "workspace-state.json")) and not os.listdir(dc.TRASH_DIR))
entry = ev._new_entry()
ident = dc.quarantine(crash, entry)
ev._write_meta(entry, {"orig": crash, "state": "deleting", "identity": list(ident), "kind": "worktree_build", "renamed": time.time(), "bytes": 5})
ev.recover()
check("падение посреди удаления — доудалено", not os.path.lexists(crash) and not os.listdir(dc.TRASH_DIR))
stranger = os.path.join(dc.TRASH_DIR, "unknown")
touch(os.path.join(stranger, "item/x"), 3600)
ev.recover()
check("корзина без описания не удаляется вслепую", os.path.exists(os.path.join(stranger, "item/x")))
shutil.rmtree(stranger)

# бюджет времени удаления: остаток в корзине, потом докачка
wipe()
big = worktree("big", 3 * 3600)
sizes = {big: GB}
real_budget = P.PURGE_BUDGET
P.PURGE_BUDGET = -1
base = [4 * GB]
rep = evictor().run_pass(4 * GB, None)
check("D: вышел бюджет — остаток лежит в корзине", len(os.listdir(dc.TRASH_DIR)) == 1 and not rep["removed"])
P.PURGE_BUDGET = real_budget
evictor().recover()
check("D: следующий проход доудаляет", not os.listdir(dc.TRASH_DIR) and not os.path.lexists(big))

# Свежий служебный файл внутри части: не повод считать занятым, удаление докачивается.
wipe()
sm = xcode_dd(os.path.join(SHARED, "dd-mod"), 3 * 3600)
touch(os.path.join(sm, "ModuleCache.noindex/Session.modulevalidation"), 0)
base = [4 * GB]
keep_du, keep_free = dc.du, dc.free_bytes
dc.du = lambda p, timeout=300: GB
ev = evictor()
ev.run_pass(4 * GB, None)
evictor().recover()
check("D: свежий Session.modulevalidation не держит сборку 2 часа", not os.path.exists(os.path.join(sm, "ModuleCache.noindex"))
      and not os.listdir(dc.TRASH_DIR))

# У самого нуля: описание корзины пишется за счёт запаса; нет места совсем — не переносим.
wipe()
zero = worktree("zero", 3 * 3600)
ev = evictor()
ev.keep_reserve()
check("запас записан", os.path.getsize(ev._reserve_path()) >= P.RESERVE_BYTES)
real_put = P.Evictor._put
calls = []


def enospc_once(path, text):
    calls.append(path)
    if len(calls) == 1:
        import errno
        raise OSError(errno.ENOSPC, "no space")
    real_put(path, text)


P.Evictor._put = staticmethod(enospc_once)
dc.free_bytes = lambda: 100 * 1024 * 1024
rep = ev.run_pass(100 * 1024 * 1024, None)
P.Evictor._put = staticmethod(real_put)
check("ENOSPC на описании: запас отдан, сборка всё равно удалена", not os.path.lexists(zero) and not os.path.exists(ev._reserve_path()))
wipe()
zero = worktree("zero", 3 * 3600)
ev = evictor()
ev.keep_reserve()


def enospc_always(path, text):
    import errno
    raise OSError(errno.ENOSPC, "no space")


P.Evictor._put = staticmethod(enospc_always)
rep = ev.run_pass(100 * 1024 * 1024, None)
P.Evictor._put = staticmethod(real_put)
check("нет места совсем: без описания не переносим, сборка на месте", os.path.isdir(zero) and not rep["removed"])
dc.du, dc.free_bytes = keep_du, keep_free

# Движок сам отказывает: корзина только своя, ключи те же.
try:
    dc.quarantine(os.path.join(HOME, ".claude/projects/p/s.jsonl"), os.path.join(dc.TRASH_DIR, "z"))
    check("quarantine: защищённое — отказ", False)
except dc.Refused:
    check("quarantine: защищённое — отказ", True)
wipe()
out_wb = worktree("out", 3 * 3600)
try:
    dc.quarantine(out_wb, os.path.join(BOX, "not-trash"))
    check("quarantine: корзина не своя — отказ", False)
except dc.Refused:
    check("quarantine: корзина не своя — отказ", os.path.isdir(out_wb))
try:
    dc.purge_quarantined(os.path.join(HOME, "Developer"), (1, 1, 1))
    check("purge: вне корзины — отказ", False)
except dc.Refused:
    check("purge: вне корзины — отказ", True)
rootgit = os.path.join(SHARED, "repo")
touch(os.path.join(rootgit, ".git/HEAD"), DAY_S)
check("second_key: корень репозитория не перенести", not dc.second_key(rootgit))
wipe()
gitinside = os.path.join(TMPD, "remotion-webpack-bundle-x")
touch(os.path.join(gitinside, ".git/HEAD"), DAY_S)
touch(os.path.join(TMPD, "remotion-webpack-bundle-y/a"), 60)
ev = evictor()
dc.du = lambda p, timeout=300: GB
rep = ev.run_pass(2 * GB, None)
check("репозиторий в корне кандидата не удаляется (ключ и _remove_at)", os.path.exists(os.path.join(gitinside, ".git/HEAD")))
dc.du = lambda p, timeout=300: next((v for k, v in sizes.items() if p == k), 0)

# --- Уровень 2: сборки задач на паузе --------------------------------------------------------
wipe()
pj = job("cccccccc", "working", ("dd",))
xcode_dd(pj["dd"], 3 * 3600)
pb = job("dddddddd", "blocked", ("dd",))
xcode_dd(pb["dd"], 5 * 3600)
sizes = {pj["dd"]: GB, pb["dd"]: GB}
base = [3 * GB]
set_mode("on")
rep = evictor().run_pass(3 * GB, None)
check("E2: выключено по умолчанию — сборки working/blocked остаются при 3 ГБ",
      os.path.isdir(pj["dd"]) and os.path.isdir(pb["dd"]) and any(b.get("paused_job") for b in rep["blockers"]))
set_mode("on", evict_paused_job_builds=True)
rep = evictor().run_pass(6 * GB, None)
check("E2: включено, но выше 5 ГБ — остаются", os.path.isdir(pj["dd"]) and os.path.isdir(pb["dd"]))
sizes = {pj["dd"]: 20 * GB, pb["dd"]: 20 * GB}
rep = evictor().run_pass(4 * GB, None)
check("E2: включено, ниже 5 ГБ — самая старая первой и только пока нужно", not os.path.lexists(pb["dd"]) and os.path.isdir(pj["dd"]))
world.opened = {os.path.join(pj["dd"], "Build/Products/app.o"): {900}}
world.procs = [(900, 1, 9, "/usr/bin/xcodebuild -scheme X")]
base = [1 * GB]
sizes = {pj["dd"]: GB}
rep = evictor().run_pass(1 * GB, None)
check("E2: процесс задачи держит файл — не трогаем даже с настройкой", os.path.isdir(pj["dd"]))
world.opened, world.procs = {}, []
# задача на паузе в своём воркtree: её .build тоже уровень 2
wipe()
tw = worktree("job-wt", 3 * 3600)
j = job("eeeeeeee", "working", ())
with open(os.path.join(dc.JOBS, "eeeeeeee/state.json"), "w") as fh:
    json.dump({"state": "working", "worktreePath": os.path.dirname(tw)}, fh)
set_mode("on")
check("E2: .build воркtree работающей задачи — уровень 2", next(c for c in P.registry(dc) if c.root == tw).tier == 2)

# --- Отказы: источник и срок ---------------------------------------------------------------------
wipe()
dd = xcode_dd(os.path.join(SHARED, "anyDerivedData"), 3 * 3600)
sizes = {}
dc.du = lambda p, timeout=300: GB
now = time.time()
ident = list(dc.identity(os.lstat(dd)))
pending = [{"id": "q1", "sweep": "tmp_builds_ask", "path": dd, "short": dd, "bytes": GB, "identity": ident,
            "expires": now + 3600, "title": "t", "explain": "e", "safe": "s"}]


def write_decisions(pending=pending, declined=None):
    dc.update_decisions(lambda d: d.update(pending=list(pending), declined=declined or {}))


write_decisions()
res = dc.answer_decision("q1", False, by="agent")
d = dc.load_decisions()["declined"][dd]
check("отказ агента: записан источник и короткий срок", d["by"] == "agent" and d["expires"] - now <= dc.DECLINE_AGENT_TTL + 5 and res["by"] == "agent")
base = [4 * GB]
dc.free_bytes = lambda: base[0]
set_mode("on")
rep = evictor().run_pass(4 * GB, None)
check("пока отказ агента действует — не трогаем", os.path.isdir(os.path.join(dd, "Build")))
rep = evictor().run_pass(4 * GB, None, now=now + dc.DECLINE_AGENT_TTL + 60)
check("отказ агента истёк — больше не блокирует", not os.path.exists(os.path.join(dd, "Build")))
wipe()
dd = xcode_dd(os.path.join(SHARED, "anyDerivedData"), 3 * 3600)
pending[0]["identity"] = list(dc.identity(os.lstat(dd)))
write_decisions(pending)
dc.answer_decision("q1", False, by="human")
d = dc.load_decisions()["declined"][dd]
check("отказ человека: источник и 30 суток", d["by"] == "human" and d["expires"] - now > 29 * DAY_S)
rep = evictor().run_pass(2 * GB, None, now=now + 7 * DAY_S)
check("отказ человека держит и через неделю, при 2 ГБ", os.path.isdir(os.path.join(dd, "Build")))
check("старая запись без источника: срок сутки", not dc.decline_active({"ts": now - 2 * DAY_S}, now) and dc.decline_active({"ts": now - 3600}, now))
os.environ["CLAUDECODE"] = "1"
check("источник по окружению: агент", dc.decline_source() == "agent")
del os.environ["CLAUDECODE"]
check("источник по окружению: человек", dc.decline_source() == "human")
shutil.rmtree(dd)
xcode_dd(dd, 3 * 3600)
rep = evictor().run_pass(2 * GB, None)
check("на месте другой объект (другой inode) — старый отказ не действует", not os.path.exists(os.path.join(dd, "Build")))

# --- Эскалация: ровно одно уведомление на эпизод ---------------------------------------------------
wipe()
set_mode("on")
notes.clear()
ev = evictor()
dc.free_bytes = lambda: base[0]
base[0] = 3 * GB
rep = ev.run_pass(3 * GB, None)
ev.escalate(rep, 3 * GB, time.time())
ev.escalate(ev.run_pass(3 * GB, None), 3 * GB, time.time())
ev.escalate(ev.run_pass(2 * GB, None), 2 * GB, time.time())
check("автоматика исчерпана: ровно одно уведомление", len(notes) == 1)
check("в уведомлении сколько нужно и один шаг", "не хватает" in notes[0][1])
base[0] = 16 * GB
ev.escalate({"exhausted": False}, 16 * GB, time.time())
check("запас вернулся — эпизод закрыт", ev.escalated is None)
base[0] = 3 * GB
ev.escalate(ev.run_pass(3 * GB, None), 3 * GB, time.time())
check("новый эпизод — новое уведомление", len(notes) == 2)
wipe()
notes.clear()
w = worktree("wait", 5 * MIN)
base[0] = 7 * GB
ev = evictor()
ev.escalate(ev.run_pass(7 * GB, None), 7 * GB, time.time())
check("есть кто дозревает и не критично — не беспокоим", not notes)
set_mode("shadow")
ev = evictor()
ev.escalate({"exhausted": True, "blockers": []}, 3 * GB, time.time())
check("shadow: уведомления нет, запись в журнале", not notes and "pressure_escalate" in open(dc.SHADOW_LOG, encoding="utf-8").read())
set_mode("on")

# --- Честность статуса -------------------------------------------------------------------------------
class C:
    pass


ctx = C()
ctx.emergency, ctx.deep, ctx.free_before = True, True, int(2.1 * GB)
st = {}
rec = dc.record_clean(st, ctx, {}, int(6.7 * GB), "watch:emergency", [])
check("sweeps {} и рост df: движок 0, вернулось само 4,6 ГБ", rec["freed_engine"] == 0 and abs(rec["returned_itself"] - 4.6 * GB) < 0.01 * GB)
gone_path = os.path.join(SHARED, "gone-away")
last = {"ts_epoch": time.time(), "blocked_bytes": 2 * GB,
        "blocked": [{"description": "x", "bytes": 2 * GB, "reason": "r", "path": gone_path}]}
check("статус не ссылается на удалённый путь (blocked)", dc.blocked_summary(last) is None)
os.makedirs(gone_path)
check("существующий путь остаётся в blocked", dc.blocked_summary(last)["bytes"] == 2 * GB)
legacy = {"ts_epoch": time.time(), "blocked_bytes": 2 * GB, "blocked": [{"description": "x", "bytes": 2 * GB, "reason": "r"}]}
check("старая запись без пути не ломается", dc.blocked_summary(legacy)["bytes"] == 2 * GB)
disc = {"ts": time.time(), "ask_bytes": 3 * GB, "unknown_bytes": 0,
        "items": [{"path": gone_path + "-no", "bytes": 3 * GB, "kind": "ask"}]}
check("статус не ссылается на удалённый путь (находка)", dc.pending_decision(dc.live_discovery(disc)) is None)
dc._write_atomic(os.path.join(dc.STATE_DIR, "pressure.json"), json.dumps(
    {"mode": "on", "updated_epoch": int(time.time()), "blockers": [{"path": gone_path + "-no", "reason": "r"}, {"path": gone_path, "reason": "r"}]}))
sec = dc.pressure_section()
check("секция вытеснителя без исчезнувших путей", [b["path"] for b in sec["blockers"]] == [gone_path] and not sec["stale"])
check("отстал больше 2 мин — помечен", dc.pressure_section(time.time() + 300)["stale"])
d2 = P.Daemon(dc, evictor=evictor(), free_fn=lambda: base[0], throttle=False)
d2.account(2 * GB)
d2.account(9 * GB)
check("рост не от движка — «вернулось само»", d2.evictor.returned == 7 * GB and d2.evictor.engine_freed == 0)

# --- Очередь сборок (F) ---------------------------------------------------------------------------------
sent = []
starts = {}
real_signal, real_start = dc._throttle_signal, dc.proc_start
dc._throttle_signal = lambda pid, sig: sent.append((pid, sig)) or True
dc.proc_start = lambda pid: starts.get(pid)
me = os.getuid()


def P_(pid, cmd, etime, stopped=False):
    starts.setdefault(pid, f"{1_000_000 - etime}.000000")
    return {"pid": pid, "ppid": 1, "uid": me, "stopped": stopped, "etime": etime, "cmd": cmd}


XB = "/usr/bin/xcodebuild -scheme A build"
ST = "/usr/bin/swift-test"
now = time.time()
procs = [P_(10, XB, 900), P_(20, ST, 100)]
r = dc.throttle_tick(free=9 * GB, procs=procs, eta_s=5 * MIN, cfg={"notify": False}, now=now)
check("F: 9 ГБ, но ETA 5 мин → приостановить младшую заранее", r["action"] == "pause" and r["target"]["pid"] == 20)
sent.clear()
stopped = [P_(10, XB, 900), P_(20, ST, 100, True)]
r = dc.throttle_tick(free=9 * GB, procs=stopped, eta_s=5 * MIN, cfg={"notify": False}, now=now + 12)
check("F: падает дальше — не продолжать при 9 ГБ", r["action"] is None and not sent)
r = dc.throttle_tick(free=9 * GB, procs=stopped, eta_s=None, cfg={"notify": False}, now=now + 13)
check("F: перестало падать и запас есть — продолжить", r["action"] == "resume")
sent.clear()
r = dc.throttle_tick(free=20 * GB, procs=procs, eta_s=5 * MIN, cfg={"notify": False}, now=now)
check("F: запас большой — прогноз сам по себе не останавливает", r["action"] is None and r["skip"] == "места хватает")
r = dc.throttle_tick(free=3 * GB, procs=[P_(10, XB, 900)], eta_s=None, cfg={"notify": False}, now=now)
check("F: одна сборка — причина пропуска записана", r["action"] is None and "одна сборка" in r["skip"])
r = dc.throttle_tick(free=int(0.5 * GB), procs=[P_(10, XB, 900)], eta_s=2 * MIN, cfg={"notify": False}, now=now)
check("F: у самого нуля остановить и последнюю (лучше пауза, чем ENOSPC)", r["action"] == "pause" and r["target"]["pid"] == 10)
sent.clear()
r = dc.throttle_tick(free=int(0.5 * GB), procs=[P_(10, XB, 900, True)], eta_s=2 * MIN, cfg={"notify": False}, now=now + 60)
check("F: у нуля и работающих нет — держим", r["action"] is None and not sent)
r = dc.throttle_tick(free=int(0.5 * GB), procs=[P_(10, XB, 900, True)], eta_s=None, cfg={"notify": False}, now=now + dc.THROTTLE_MAX_HOLD_LAST + 5)
check("F: у нуля держим и дольше 20 мин — продолжить решает человек", r["action"] is None and not sent)
r = dc.throttle_tick(free=2 * GB, procs=[P_(10, XB, 900, True)], eta_s=None, cfg={"notify": False}, now=now + dc.THROTTLE_MAX_HOLD_LAST + 5)
check("F: дольше 20 мин и не у нуля — продолжить", r["action"] == "resume")
r = dc.throttle_tick(free=int(0.5 * GB), procs=[P_(10, XB, 900)], eta_s=2 * MIN, cfg={"notify": False, "throttle": False}, now=now)
check("F: выключатель сохранён", r["action"] is None and r["skip"] == "выключено")
check("F: «swift test» теперь корень сборки", dc.THROTTLE_ROOT_RX.match("swift test --parallel") and not dc.THROTTLE_ROOT_RX.match("swift package show"))
# shadow: сигналов нет
sent.clear()
dc._write_atomic(dc.THROTTLE_FILE, json.dumps({"paused": []}))
set_mode("shadow")
os.environ.pop("DISKCARE_NO_THROTTLE")
dt = P.Daemon(dc, evictor=evictor(), free_fn=lambda: 3 * GB, mono=lambda: 0.0)
dc.throttle_procs = lambda: procs
dt.tick(inline=True)
check("F: shadow — сигналов нет", not sent and not dc.load_throttle())
os.environ["DISKCARE_NO_THROTTLE"] = "1"
dc._throttle_signal, dc.proc_start = real_signal, real_start

# --- Хук конца задачи (H) ---------------------------------------------------------------------------------
wipe()
set_mode("on")
te = worktree("ended", 10 * MIN)
keep = worktree("other", 10 * MIN)
base[0] = 90 * GB
res = P.task_end(dc, json.dumps({"hook_event_name": "SessionEnd", "cwd": os.path.dirname(te)}))
check("H: конец задачи — своя сборка уходит при любом запасе, чужая остаётся", not os.path.lexists(te) and os.path.isdir(keep) and res["removed"])
res = P.task_end(dc, json.dumps({"hook_event_name": "SessionEnd", "cwd": HOME}))
check("H: вне воркtree — не делает ничего", res.get("skipped") and os.path.isdir(keep))
res = P.task_end(dc, "мусор")
check("H: плохой ввод не ломает", res["ok"] is False)
import subprocess  # noqa: E402
out = subprocess.run([sys.executable, os.path.join(ENGINE_DIR, "arm.py"), "task-end-snippet"], capture_output=True, text=True, env=os.environ).stdout
check("H: arm.py печатает тот же фрагмент", "--task-end" in out and "SubagentStop" in out)
snippet = P.task_end_snippet("/x/diskcare.py")
check("H: фрагмент для обоих событий", set(snippet["hooks"]) == {"SessionEnd", "SubagentStop"} and "--task-end" in snippet["hooks"]["SessionEnd"][0]["hooks"][0]["command"])


# --- Replay: авария 31.10 16:00–16:13 -----------------------------------------------------------------------
# Кривая — свободное место по минутам из журнала сторожа (ГБ). Построена так: падение
# от сборок идёт как было, а то, что удалил движок, прибавляется к этой кривой.
CURVE = [(0, 9.8), (1, 7.9), (2, 6.7), (3, 6.3), (4, 5.5), (5, 3.7), (6, 2.2), (7, 2.0), (8, 1.9), (9, 1.9),
         (10, 1.8), (11, 1.7), (12, 2.1), (13, 2.1)]


def curve_at(sec):
    m = sec / 60
    for (t0, v0), (t1, v1) in zip(CURVE, CURVE[1:]):
        if t0 <= m <= t1:
            return (v0 + (v1 - v0) * (m - t0)) * GB
    return CURVE[-1][1] * GB


def replay(mode="on", hard=False, latency=0):
    """hard — все кандидаты молчат меньше часа: помочь может только реакция по ETA.
    latency — секунд кривой на каждый удалённый объект (медленное удаление под нагрузкой)."""
    ages = (58, 45, 25, 50, 40, 40, 55, 50) if hard else (62, 45, 25, 90, 80, 80, 120, 130)
    wipe()
    set_mode(mode)
    notes.clear()
    world.procs, world.opened, world.cwds = [], {}, {}
    # То, что в тот день удалила ручная чистка (без записи 20–60+ мин, без процессов).
    planned = {}
    for name, idle, size in (("wt-1", ages[0], 3.0), ("wt-2", ages[1], 2.5), ("wt-3", ages[2], 2.0)):
        planned[worktree(name, idle * MIN)] = size * GB
    done = job("0000aaaa", "done", ("build", "dd", "pkgs"))
    spm_scratch(done["build"], ages[3] * MIN); planned[done["build"]] = 1.5 * GB
    xcode_dd(done["dd"], ages[4] * MIN); planned[done["dd"]] = 3.0 * GB
    spm_scratch(done["pkgs"], ages[5] * MIN); planned[done["pkgs"]] = 0.9 * GB
    tmpdd = xcode_dd(os.path.join(SHARED, "anyDerivedData"), ages[6] * MIN)
    touch(os.path.join(tmpdd, "info.plist"), 0)   # метаданные свежие: раньше стояло 2 часа «свежая запись»
    planned[os.path.join(tmpdd, "Build")] = 0.84 * GB
    spm_scratch(os.path.join(SHARED, "anySourcePackages"), ages[7] * MIN)
    planned[os.path.join(SHARED, "anySourcePackages")] = 0.92 * GB
    # То, что ручная чистка оставила и что трогать нельзя.
    live_wt = worktree("live", 0)                       # живая сборка: запись прямо сейчас
    world.procs.append((1001, 1, 300, f"/usr/bin/swift-build --scratch-path {live_wt}"))
    world.cwds[1001] = os.path.dirname(live_wt)
    world.opened[os.path.join(live_wt, "arm64-apple-macosx/debug/obj.o")] = {1001}
    held_wt = worktree("held", 120 * MIN)               # старая папка с открытым файлом
    world.procs.append((1002, 1, 9000, "/usr/bin/lldb app"))
    world.opened[os.path.join(held_wt, "arm64-apple-macosx/debug/obj.o")] = {1002}
    w = job("0000bbbb", "working", ("dd",))             # задача working, сборка молчит час
    xcode_dd(w["dd"], 60 * MIN)
    must_stay = [live_wt, held_wt, w["dd"]]
    # Обновлять ли запись живой сборки по ходу replay: она всё время пишет.
    sizes_now = {}
    dc.du = lambda p, timeout=300: int(planned.get(p, 0) or sum(v for k, v in planned.items() if k.startswith(p + "/")))
    clock = [0.0]

    def free():
        return int(curve_at(clock[0]) + sum(v for p, v in planned.items() if not os.path.lexists(p)))

    dc.free_bytes = free
    d = P.Daemon(dc, evictor=evictor(), free_fn=free, mono=lambda: clock[0], throttle=False)
    history = []
    seen_gone = [0]
    while clock[0] <= 13 * 60:
        touch(os.path.join(live_wt, "arm64-apple-macosx/debug/obj.o"), 0)
        d.tick(inline=True)
        fr = free()
        history.append((clock[0], fr, curve_at(clock[0])))
        gone_now = sum(1 for p in planned if not os.path.lexists(p))
        clock[0] += P.TICK + latency * (gone_now - seen_gone[0])
        seen_gone[0] = gone_now
    return {"history": history, "must_stay": must_stay, "planned": planned, "removed": [p for p in planned if not os.path.lexists(p)]}


r = replay("on")
hist = r["history"]
t_curve5 = next(t for t, _, c in hist if c < 5 * GB)                 # когда без движка упало бы до 5 ГБ
t_above10 = next((t for t, f, _ in hist if f > 10 * GB and t > 0), None)
print(f"replay: кривая без движка < 5 ГБ на {t_curve5/60:.1f} мин; движок > 10 ГБ на {t_above10/60 if t_above10 is not None else -1:.1f} мин; "
      f"минимум {min(f for _, f, _ in hist)/GB:.1f} ГБ; в конце {hist[-1][1]/GB:.1f} ГБ; удалено объектов {len(r['removed'])} из {len(r['planned'])}")
check("replay: диск выше 10 ГБ раньше, чем падение дошло бы до 5 ГБ", t_above10 is not None and t_above10 < t_curve5)
check("replay: реальный свободный не упал до 5 ГБ", min(f for _, f, _ in hist) >= 5 * GB)
check("replay: живая сборка с записью не тронута", os.path.exists(os.path.join(r["must_stay"][0], "workspace-state.json")))
check("replay: папка с открытым файлом не тронута", os.path.exists(os.path.join(r["must_stay"][1], "workspace-state.json")))
check("replay: задача working не тронута", os.path.exists(os.path.join(r["must_stay"][2], "Build/Products/app.o")))
check("replay: уведомлений человеку нет (автоматика справилась)", not notes)
removed_log = [json.loads(x) for x in open(dc.REMOVED_LOG, encoding="utf-8")]
check("replay: всё удалённое в журнале", sum(1 for x in removed_log if x.get("event") == "removed") >= len(r["removed"]))

# Тяжелее: все молчат меньше часа (лесенка по запасу не даёт ничего, спасает только ETA),
# и каждое удаление съедает 20 с кривой.
r3 = replay("on", hard=True, latency=20)
h3 = r3["history"]
t3 = next((t for t, f, _ in h3 if f > 10 * GB and t > 0), None)
print(f"replay тяжёлый: движок > 10 ГБ на {t3/60 if t3 is not None else -1:.1f} мин; минимум {min(f for _, f, _ in h3)/GB:.1f} ГБ; "
      f"в конце {h3[-1][1]/GB:.1f} ГБ; удалено {len(r3['removed'])} из {len(r3['planned'])}")
check("replay тяжёлый: выше 10 ГБ раньше падения до 5 ГБ", t3 is not None and t3 < t_curve5)
check("replay тяжёлый: не упал до 5 ГБ", min(f for _, f, _ in h3) >= 5 * GB)
check("replay тяжёлый: живое не тронуто", all(os.path.exists(os.path.join(x, "workspace-state.json")) for x in r3["must_stay"][:2])
      and os.path.exists(os.path.join(r3["must_stay"][2], "Build/Products/app.o")))

# тот же replay в shadow: те же решения, диск не изменён
r2 = replay("shadow")
check("replay shadow: не удалено ничего", not r2["removed"])
check("replay shadow: решения записаны", "pressure_evict:" in open(dc.SHADOW_LOG, encoding="utf-8").read())
s = P.shadow_report(dc)
check("сводка shadow считает решения", s["would_remove"] > 0 and s["would_bytes"] > 0)

# =========================== Кризисный сценарий ===========================
dc.throttle_procs = lambda: [{"pid": p[0], "ppid": p[1], "uid": os.getuid(), "stopped": False, "etime": p[2], "cmd": p[3]}
                             for p in world.procs]
C, X, PR, NO = P.CRISIS, P.EXTREME, P.PRESSURE, P.NORMAL
check("режим: 30 ГБ, покой — норма", P.classify(30 * GB, None) == NO)
check("режим: 15 ГБ — давление", P.classify(15 * GB, None) == PR)
check("режим: 4,9 ГБ — кризис", P.classify(4.9 * GB, None) == C)
check("режим: 6 ГБ и 2 сессии — ещё не кризис", P.classify(6 * GB, None, 1, 2) == PR)
check("режим: 6 ГБ и 12 сессий — уже кризис (больше сессий — раньше)", P.classify(6 * GB, None, 1, 12) == C)
check("режим: своп поднимает порог", P.classify(5.2 * GB, None, 0, 0, 7 * GB) == C and P.classify(5.2 * GB, None) == PR)
check("режим: порог не выше 7 ГБ", P.crisis_free_gb(100, 99 * GB) == 7)
check("режим: ETA 8 мин ниже 8 ГБ — кризис", P.classify(7.5 * GB, 8 * MIN) == C)
check("режим: ETA 8 мин при 11 ГБ — не кризис (шум 22 раза в день)", P.classify(11 * GB, 8 * MIN) == PR)
check("режим: < 2 ГБ — крайний", P.classify(1.9 * GB, None) == X)
check("режим: < 3 ГБ и 10 сессий — крайний", P.classify(2.9 * GB, None, 0, 10) == X and P.classify(2.9 * GB, None, 0, 9) == C)
check("режим: ETA 2 мин и 3 сборки — крайний", P.classify(9 * GB, 2 * MIN, 3) == X and P.classify(9 * GB, 2 * MIN, 2) == PR)
check("настройка отдельная, по умолчанию shadow", dc.HEURISTICS["pressure_crisis"] == "shadow")
check("редактор: SourceKit без sourcekit-lsp", P.is_editor_cmd("/opt/x/SourceKit --a") and P.is_editor_cmd("/x/sourcekit-lsp")
      and P.is_editor_cmd("/x/SourceKitService") and P.is_editor_cmd("clangd"))
check("редактор: сборка с таким словом в аргументах — не редактор", not P.is_editor_cmd("/usr/bin/swift-build --package-path /x/sourcekit-lsp"))
check("ранг: мёртвая < старая < редактор < пауза < живой", P.rank_of("finished", False) == 0 == P.rank_of("dead", False)
      and P.rank_of("warm", False) == 1 == P.rank_of("unknown", False) and P.rank_of("dead", True) == 2
      and P.rank_of("paused", True) == 3 and P.rank_of("live", True) == 4)


def subagent_transcript(cwd, age_s):
    p = touch(os.path.join(HOME, ".claude/projects/p/sess/subagents/agent.jsonl"), age_s, json.dumps({"cwd": cwd}).encode() + b"\n")
    return p


def reset_world():
    world.procs, world.opened, world.cwds = [], {}, {}
    world.ok = True
    shutil.rmtree(os.path.join(HOME, ".claude/projects"), ignore_errors=True)
    dc._SESSIONS = None
    notes.clear()


def scn(level=X, stub=True):
    ev = evictor()
    s = P.Scenario(dc, ev)
    if stub:
        s._cache_items = lambda act: []
    s.begin(level, 3 * GB, None, 0, 0, 0)
    return s


# --- Владелец -------------------------------------------------------------------------------
wipe(); reset_world()
write_config(heuristics={"pressure_crisis": "on"})
dc.du = lambda p, timeout=300: 2 * GB
dc.free_bytes = lambda: GB
tenmin = worktree("agent-recent", 607)
subagent_transcript(os.path.dirname(tenmin), 60)
pkgs = spm_scratch(os.path.join(SHARED, "anySourcePackages"), 841)
s = scn()
s.run(GB, None)
check("владелец: сборка живого субагента, тишина 10 мин, не берётся в КРАЙНЕМ", os.path.isdir(tenmin))
check("владелец: /tmp-пакеты 14 мин (владелец не виден) не берутся", os.path.isdir(pkgs))
set_mode("on", heuristics_extra=None) if False else None
write_config(heuristics={"pressure_evict": "on"})
ev = evictor()
ev.run_pass(GB, 2 * MIN)
check("владелец: и обычный проход больше не выбирает их при 607 и 841 с", os.path.isdir(tenmin) and os.path.isdir(pkgs))
write_config(heuristics={"pressure_crisis": "on"})
dead = worktree("dead-one", 25 * MIN)
s = scn()
s.run(GB, None)
check("владелец: без следов и 25 мин тишины — берётся", not os.path.lexists(dead))
wipe(); reset_world()
live31 = worktree("live31", 31 * MIN)
world.procs = [(50, 1, 900, "/usr/local/bin/claude --resume x")]
world.cwds = {50: os.path.dirname(live31)}
s = scn(C)
rows, _ = s.snapshot(time.time(), GB)
check("владелец: агент в папке — live", rows and rows[0]["owner"] == "live" and rows[0]["rank"] == 4)
wipe(); reset_world()
fresh = worktree("fresh", 29 * MIN)
world.procs = [(50, 1, 900, "/usr/local/bin/claude")]
world.cwds = {50: os.path.dirname(fresh)}
s = scn()
s.run(GB, None)
check("владелец: живая сессия и запись 29 мин — не берётся ни в каком режиме", os.path.isdir(fresh))
world.opened = {os.path.join(fresh, "workspace-state.json"): {51}}
world.procs.append((51, 1, 9, "/usr/bin/swift-build"))
world.cwds[51] = os.path.dirname(fresh)
age_tree(fresh, 5 * 3600)
s = scn()
s.run(GB, None)
check("открытые файлы и процесс сборки: никогда, даже в КРАЙНЕМ и при 5 ч тишины", os.path.isdir(fresh))

# unsure-случаи
wipe(); reset_world()
u = worktree("unsure", 25 * MIN)
real_warm = dc.warm_sessions
dc.warm_sessions = lambda fresh=False: {"ids": {}, "cwds": {}, "complete": False}
s = scn()
s.run(GB, None)
check("unsure: индекс сессий неполон — владелец неизвестен, 25 мин мало", os.path.isdir(u))
dc.warm_sessions = real_warm
world.ok = False
s = scn()
res = s.run(GB, None)
check("unsure: ps/lsof молчат — ничего не удаляем, причина в журнале", os.path.isdir(u) and res.get("failed"))
world.ok = True
real_scan2 = P.scan_activity
P.scan_activity = lambda d, paths, now, seconds=8, limit=0: P.Scan(None, False, False)
s = scn()
res = s.run(GB, None)
check("unsure: не успели проверить запись — не берём и отчитываемся", os.path.isdir(u) and any("не успели" in b["reason"] for b in res["blocked"]))
P.scan_activity = real_scan2

# --- Ранжирование и цель -------------------------------------------------------------------------
wipe(); reset_world()
write_config(heuristics={"pressure_crisis": "on"})
fin = job("11111111", "done", ("dd",))
xcode_dd(fin["dd"], 15 * MIN)
with open(os.path.join(HOME, ".claude/daemon-roster-test"), "w") if False else open(os.devnull, "w"):
    pass
os.makedirs(os.path.dirname(dc.DAEMON_ROSTER), exist_ok=True)
with open(dc.DAEMON_ROSTER, "w") as fh:
    json.dump({"workers": {}}, fh)   # реестр читается: живых задач нет
small_old = worktree("small", 40 * MIN)
big_old = worktree("big", 40 * MIN)
ed = worktree("ed", 40 * MIN)
world.opened = {os.path.join(ed, "arm64-apple-macosx/debug/obj.o"): {60}}
world.procs = [(60, 1, 99, "/x/SourceKit")]
pa = job("22222222", "blocked", ("pkgs",))
spm_scratch(pa["pkgs"], 60 * MIN)
sz = {fin["dd"]: 1 * GB, small_old: GB, big_old: 4 * GB, ed: 3 * GB, pa["pkgs"]: GB}
dc.du = lambda p, timeout=300: sz.get(p, 0)
s = scn()
rows, _ = s.snapshot(time.time(), GB)
names = [r["cand"].root for r in rows]
check("ранжирование: законченная задача и мёртвые первыми, крупное раньше мелкого, редактор, пауза — последней",
      names.index(big_old) < names.index(small_old) and names.index(small_old) < names.index(ed) < names.index(pa["pkgs"])
      and names.index(fin["dd"]) < names.index(ed))
check("финишная задача: 15 мин достаточно", any(r["cand"].root == fin["dd"] and r["owner"] == "finished" for r in rows))
free_goal = [12 * GB]
dc.free_bytes = lambda: free_goal[0] + sum(v for k, v in sz.items() if not os.path.lexists(k))
s = scn()
s.run(12 * GB, None)
check("этап 3: остановился на цели, менее важное взято, важное осталось", not os.path.lexists(big_old) and os.path.isdir(ed) and os.path.isdir(pa["pkgs"]))

# Задачи на паузе: правила разрешения.
wipe(); reset_world()
pa = job("22222222", "blocked", ("dd",))
xcode_dd(pa["dd"], 60 * MIN)
sz = {pa["dd"]: 3 * GB}
dc.free_bytes = lambda: GB
write_config(heuristics={"pressure_crisis": "shadow"})
s = scn(X); s.run(GB, None)
check("пауза: КРАЙНИЙ в shadow — не разрешено и не тронуто", os.path.isdir(pa["dd"]) and not s.episode["would"])
write_config(heuristics={"pressure_crisis": "on"})
s = scn(C); s.run(GB, None)
check("пауза: КРИЗИС без evict_paused_job_builds — нет", os.path.isdir(pa["dd"]))
write_config(heuristics={"pressure_crisis": "on"}, evict_paused_job_builds=True)
pb = os.path.isdir(pa["dd"])
s = scn(C); s.run(GB, None)
check("пауза: КРИЗИС с evict_paused_job_builds — да", pb and not os.path.lexists(pa["dd"]))
wipe(); reset_world()
pa = job("22222222", "working", ("dd",))
xcode_dd(pa["dd"], 60 * MIN)
sz = {pa["dd"]: 3 * GB}
write_config(heuristics={"pressure_crisis": "on"})
s = scn(X); s.run(GB, None)
check("пауза: КРАЙНИЙ и pressure_crisis=on — да, без настройки", not os.path.lexists(pa["dd"]))
wipe(); reset_world()
pa = job("22222222", "working", ("dd",))
xcode_dd(pa["dd"], 10 * MIN)
sz = {pa["dd"]: 3 * GB}
s = scn(X); s.run(GB, None)
check("пауза: задача working с записью 10 мин — не тронута и в КРАЙНЕМ", os.path.isdir(pa["dd"]))

# Отказ и гонка в сценарии
wipe(); reset_world()
d1 = xcode_dd(os.path.join(SHARED, "kept"), 3 * 3600)
sz = {os.path.join(d1, n): GB for n in ("Build", "Logs", "ModuleCache.noindex")}
dc.update_decisions(lambda d: d.update(pending=[], declined={d1: {"ts": time.time(), "by": "human", "expires": time.time() + 999,
                                                                  "identity": list(dc.identity(os.lstat(d1)))}}))
s = scn(X); res = s.run(GB, None)
check("отказ человека держит и в КРАЙНЕМ", os.path.exists(os.path.join(d1, "Build")))
dc.update_decisions(lambda d: d.update(pending=[], declined={}))
wipe(); reset_world()
r1 = worktree("race2", 2 * 3600)
sz = {r1: 3 * GB}


def opened_in_trash(_):
    e = os.listdir(dc.TRASH_DIR)[0]
    world.opened = {os.path.join(dc.TRASH_DIR, e, "item/workspace-state.json"): {70}}
    world.procs = [(70, 1, 1, "/usr/bin/lldb")]


s = scn(X)
s.ev.sleep = opened_in_trash
s.run(GB, None)
check("гонка в сценарии: открыли после rename — вернули", os.path.exists(os.path.join(r1, "workspace-state.json")) and not os.listdir(dc.TRASH_DIR))
world.opened, world.procs = {}, []
# редактор открыл в корзине — в сценарии редактор не мешает
s = scn(X)


def editor_in_trash(_):
    e = os.listdir(dc.TRASH_DIR)[0]
    world.opened = {os.path.join(dc.TRASH_DIR, e, "item/workspace-state.json"): {71}}
    world.procs = [(71, 1, 1, "/x/sourcekit-lsp")]


s.ev.sleep = editor_in_trash
dc.free_bytes = lambda: 7 * GB + (3 * GB if not os.path.lexists(r1) else 0)
s.run(7 * GB, None)
check("редактор в корзине в сценарии (и выше 8 ГБ по df) — не помеха", not os.path.lexists(r1))
world.opened, world.procs = {}, []
dc.free_bytes = lambda: GB

# Этап 4: симулятор — только erase, кэши, мёртвый воркtree через session_action
wipe(); reset_world()
udid = "AAAAAAAA-1111-2222-3333-444444444444"
simdir = os.path.join(dc.SIM_DEVICES, udid)
touch(os.path.join(simdir, "data/x"), 5 * 3600)
touch(os.path.join(simdir, "device.plist"), 5 * 3600)
age_tree(simdir, 5 * 3600)
calls = []
catalog = {"devices": {"iOS": [{"name": "iPhone", "udid": udid, "state": "Shutdown"}]}}
real_run, real_checked = dc.run, dc.checked_run
dc.run = lambda args, **k: json.dumps(catalog) if args[:2] == ["xcrun", "simctl"] else real_run(args, **k)
dc.checked_run = lambda args, timeout=0: calls.append(args)
dc.du = lambda p, timeout=300: 3 * GB
sess = {"sessions": [
    {"id": "w1", "kind": "claude_worktree", "name": "dead", "fingerprint": "fp", "can_whole": True, "offered": True, "inactive": True, "whole_bytes": 5 * GB,
     "checks": {"clean": "ok", "pushed": "ok", "procs": "ok"}},
    {"id": "w2", "kind": "claude_worktree", "name": "unpushed", "fingerprint": "fp", "can_whole": True, "offered": True, "inactive": True, "whole_bytes": 9 * GB,
     "checks": {"clean": "ok", "pushed": "bad", "procs": "ok"}},
    {"id": "w3", "kind": "antigravity", "name": "conv", "fingerprint": "fp", "can_whole": True, "offered": True, "inactive": True, "whole_bytes": 9 * GB,
     "checks": {}}]}
dc._write_atomic(dc.SESSIONS_FILE, json.dumps(sess))
whole = []
real_action = dc.session_action
dc.session_action = lambda sid, action, token, approve=False, **k: whole.append((sid, action, approve)) or {"ok": True}
real_erase = dc.ERASE_IDLE_SIMS
dc.ERASE_IDLE_SIMS = True
dc.free_bytes = lambda: GB
write_config(heuristics={"pressure_crisis": "on"}, erase_idle_simulators=True)
s = scn(X); res = s.run(GB, None)
check("этап 4: симулятор стёрт (erase), а не удалён", calls and calls[0][:3] == ["xcrun", "simctl", "erase"] and not any("delete" in c for c in calls))
check("этап 4: мёртвый чистый запушенный воркtree — через session_action", whole == [("w1", "whole", True)])
check("этап 4: незапушенный и разговоры Antigravity — нет", not any(w[0] in ("w2", "w3") for w in whole))
calls.clear(); whole.clear()
catalog["devices"]["iOS"][0]["state"] = "Booted"
s = scn(X); s.run(GB, None)
check("этап 4: загруженный симулятор не трогаем", not calls)
catalog["devices"]["iOS"][0]["state"] = "Shutdown"
dc.ERASE_IDLE_SIMS = False
s = scn(X); s.run(GB, None)
check("этап 4: erase_idle_simulators выключена — симуляторов не трогаем", not calls)
whole.clear()
write_config(heuristics={"pressure_crisis": "shadow"})
s = scn(X); res = s.run(GB, None)
check("этап 4: shadow только считает", not calls and not whole and any("мёртвый воркtree" in e["what"] for e in res["extra"]))
dc.run, dc.checked_run, dc.session_action, dc.ERASE_IDLE_SIMS = real_run, real_checked, real_action, real_erase
dc._write_atomic(dc.SESSIONS_FILE, json.dumps({"sessions": []}))

# Этап 0 и 5: пауза и снятие, без обхода диска
sent = []
starts = {}
dc._throttle_signal = lambda pid, sig: sent.append((pid, sig)) or True
dc.proc_start = lambda pid: starts.get(pid)


def PR_(pid, cmd, etime, stopped=False):
    starts.setdefault(pid, f"{1_000_000 - etime}.000000")
    return {"pid": pid, "ppid": 1, "uid": os.getuid(), "stopped": stopped, "etime": etime, "cmd": cmd}


three = [PR_(10, "/usr/bin/xcodebuild -scheme A", 3000), PR_(20, "/usr/bin/swift-build", 200), PR_(30, "/usr/bin/swift-test", 100)]
dc._write_atomic(dc.THROTTLE_FILE, json.dumps({"paused": []}))
now = time.time()
r = dc.throttle_tick(free=4 * GB, procs=three, cfg={"notify": False}, now=now, want_paused=1, resume_at_gb=10)
check("этап 0, КРИЗИС: только самая молодая", r["targets"] == [30])
sent.clear()
two_more = [PR_(10, "/usr/bin/xcodebuild -scheme A", 3000), PR_(20, "/usr/bin/swift-build", 200), PR_(30, "/usr/bin/swift-test", 100, True)]
r = dc.throttle_tick(free=4 * GB, procs=two_more, cfg={"notify": False}, now=now, want_paused=1, resume_at_gb=10)
check("этап 0, КРИЗИС: повторный такт не трогает ещё одну", r["action"] != "pause" and not sent)
r = dc.throttle_tick(free=GB, procs=two_more, cfg={"notify": False}, now=now, want_paused=-1, resume_at_gb=10)
check("этап 0, КРАЙНИЙ: все, кроме самой старой", r["targets"] == [20])
stopped = [PR_(10, "/usr/bin/xcodebuild -scheme A", 3000), PR_(20, "/usr/bin/swift-build", 200, True), PR_(30, "/usr/bin/swift-test", 100, True)]
r = dc.throttle_tick(free=GB, procs=stopped, cfg={"notify": False}, now=now, want_paused=-1, resume_at_gb=10)
check("этап 0: самую старую не останавливаем", r["action"] is None)
r = dc.throttle_tick(free=9 * GB, procs=stopped, cfg={"notify": False}, now=now + 90, resume_at_gb=10, eta_s=None)
check("этап 5: ниже порога 10 ГБ ждём", r["action"] is None)
r = dc.throttle_tick(free=11 * GB, procs=stopped, cfg={"notify": False}, now=now + 90, resume_at_gb=10, eta_s=None)
check("этап 5: выше порога — старшая из стоящих продолжена", r["action"] == "resume" and r["target"]["pid"] == 20)
# Через такт демона: пауза идёт без обхода, shadow не шлёт сигналов
reset_world()
wipe()
os.environ.pop("DISKCARE_NO_THROTTLE")
dc._write_atomic(dc.THROTTLE_FILE, json.dumps({"paused": []}))
sent.clear()
XB2 = "/usr/bin/xcodebuild -scheme A"
world.procs = [(10, 1, 3000, XB2), (20, 1, 200, "/usr/bin/swift-build"), (30, 1, 100, "/usr/bin/swift-test")]
world.cwds = {10: "/nowhere", 20: "/nowhere", 30: "/nowhere"}
for pid, et in ((10, 3000), (20, 200), (30, 100)):
    starts[pid] = f"{1_000_000 - et}.000000"
clock = [0.0]
write_config(heuristics={"pressure_crisis": "shadow"})
d = P.Daemon(dc, evictor=evictor(), free_fn=lambda: 4 * GB, mono=lambda: clock[0])
d.scenario._cache_items = lambda act: []
d.tick(inline=True)
check("такт, shadow: кризис распознан, сигналов нет, сценарий записал этап", d.scenario.active and not sent
      and "0: пауза" in open(dc.CRISIS_LOG, encoding="utf-8").read())
write_config(heuristics={"pressure_crisis": "on"})
d = P.Daemon(dc, evictor=evictor(), free_fn=lambda: 4 * GB, mono=lambda: clock[0])
d.scenario._cache_items = lambda act: []
snap_calls = []
real_snapshot = d.scenario.snapshot
d.scenario.snapshot = lambda now, free: snap_calls.append(list(sent)) or real_snapshot(now, free)
d.tick(inline=True)
check("этап 0 раньше снимка: сигнал уже ушёл, когда начался обход", snap_calls and any(p == 30 and s == signal.SIGSTOP for p, s in snap_calls[0]))
free_box = [11 * GB]
d.free_fn = lambda: free_box[0]
sent.clear()
real_procs = dc.throttle_procs
dc.throttle_procs = lambda: [PR_(10, XB2, 3000), PR_(20, "/usr/bin/swift-build", 200), PR_(30, "/usr/bin/swift-test", 100, True)]
clock[0] = 100
notes.clear()
d.scenario.episode["notified"] = False   # при 4 ГБ кандидатов не было: уведомление об исчерпании уже ушло
stored = json.load(open(dc.THROTTLE_FILE))
for e in stored["paused"]:
    e["ts"] -= 100
dc._write_atomic(dc.THROTTLE_FILE, json.dumps(stored))
for _ in range(5):
    clock[0] += P.TICK
    d.tick(inline=True)
check("этап 5 в такте: 11 ГБ — пауза снята", any(sig == signal.SIGCONT and p == 30 for p, sig in sent))
check("этап 6: ровно одно уведомление с итогом, эпизод закрыт", not notes and not d.scenario.active)
dc.throttle_procs = real_procs
os.environ["DISKCARE_NO_THROTTLE"] = "1"
dc._throttle_signal, dc.proc_start = real_signal, real_start

# Уведомление при исчерпании — одно, с шагом.
wipe(); reset_world()
notes.clear()
write_config(heuristics={"pressure_crisis": "on"})
dc.free_bytes = lambda: GB
dc.du = lambda p, timeout=300: GB
s = scn(X)
s.run(GB, None); s.run(GB, None); s.run(GB, None)
check("этап 6, исчерпано: ровно одно уведомление, с одним шагом", len(notes) == 1 and "не хватает" in notes[0][1])


# --- Расчистка заранее по просьбе очереди ARM --------------------------------------------------------
wipe(); reset_world()
shutil.rmtree(ARMQ.ARM_DIR, ignore_errors=True)
ARMQ._ensure_dirs()
stale_wt = worktree("stale", 2 * 3600)
admitted = worktree("admitted", 2 * 3600)
larger_stale = worktree("larger-stale", 2 * 3600)
sz = {stale_wt: 3 * GB, admitted: 3 * GB, larger_stale: 8 * GB}
dc.du = lambda p, timeout=300: sz.get(p, 0)
clearbox = [12 * GB]
dc.free_bytes = lambda: clearbox[0] + sum(v for k, v in sz.items() if not os.path.lexists(k))
ARMQ._write_json(os.path.join(ARMQ.QUEUE, "w1.json"), {"id": "w1", "class": "build", "pool": "compile", "pid": os.getpid(), "need": 6 * GB,
                                                       "enqueued": time.time(), "label": "swift build", "cwd": None})
ARMQ._write_json(os.path.join(ARMQ.LEASES, "ok.json"), {"id": "ok", "class": "build", "pool": "compile", "cwd": os.path.dirname(admitted),
                                                        "started": time.time(), "expires": time.time() + 45, "need": GB})
real_arm_snapshot = ARMQ.snapshot
ARMQ.snapshot = lambda with_volumes=True: {"cpu": {"load1": 0, "ncpu": 8}, "mem": {"pressure_level": 1}}
ARMQ._write_json(ARMQ.CONFIG_FILE, {"pools": {"compile": {"limit": 1}}})
check("расчистка заранее: занятый пул не запрашивает место", ARMQ.clear_demand(ARMQ.load_config(), 12 * GB) is None)
# Keep the admitted task's disk reserve but give the waiter a free compile slot.
ARMQ._write_json(ARMQ.CONFIG_FILE, {"pools": {"compile": {"limit": 2, "max": 2}}})
write_config(heuristics={"pressure_crisis": "shadow", "pressure_evict": "shadow", "arm_disk_queue": "shadow"})
d = P.Daemon(dc, evictor=evictor(), free_fn=lambda: dc.free_bytes(), mono=lambda: 0.0, throttle=False)
world.arm_roots = ARMQ.active_paths()
rec = d.clear_tick(12 * GB, P.PRESSURE, time.time(), inline=True)
check("расчистка заранее, shadow: «расчистил бы», ничего не удалено", rec and not rec["acted"] and rec["would"] > 0 and os.path.isdir(stale_wt))
write_config(heuristics={"pressure_crisis": "on", "arm_disk_queue": "shadow"})
d = P.Daemon(dc, evictor=evictor(), free_fn=lambda: dc.free_bytes(), mono=lambda: 0.0, throttle=False)
rec = d.clear_tick(12 * GB, P.PRESSURE, time.time(), inline=True)
check("расчистка заранее, on: чужая старая сборка удалена", rec and rec["acted"] and not os.path.lexists(stale_wt))
check("расчистка заранее: сборку только что допущенного не удаляем", os.path.isdir(admitted))
check("точечная расчистка берёт меньший достаточный кэш", os.path.isdir(larger_stale))
ARMQ.snapshot = real_arm_snapshot
sc = scn(X)
sc.begin(P.CRISIS, 12 * GB, None, 0, 0, 0)
rec = sc.run(12 * GB, None, target=30 * GB, proactive=True, refresh_target=lambda _: None)
check("отмена заявки до удаления останавливает расчистку", not rec["taken"] and os.path.isdir(larger_stale))
write_config(heuristics={"pressure_crisis": "shadow", "pressure_evict": "shadow", "arm_disk_queue": "on"})
ARMQ._write_json(ARMQ.CONFIG_FILE, {"disk_queue": {"cleanup": "on"}})
owner_before = P.owner_of
P.owner_of = lambda dc, cand, *args: ("finished", "test") if cand.root == larger_stale else ("live", "test")
try:
    sc = scn(X)
    sc.begin(P.CRISIS, 12 * GB, None, 0, 0, 0)
    rec = sc.run(12 * GB, None, target=23 * GB, proactive=True, queue_cleanup=True)

    check("узкий режим очереди удаляет кэш завершённой задачи при shadow кризиса",
          len(rec["taken"]) == 1 and not os.path.lexists(larger_stale) and os.path.isdir(admitted))
finally:
    P.owner_of = owner_before
    os.unlink(ARMQ.CONFIG_FILE)

write_config(heuristics={"pressure_crisis": "on", "arm_disk_queue": "off"})
d = P.Daemon(dc, evictor=evictor(), free_fn=lambda: dc.free_bytes(), mono=lambda: 0.0, throttle=False)
check("arm_disk_queue=off: заранее не расчищаем", d.clear_tick(12 * GB, P.PRESSURE, time.time(), inline=True) is None)
write_config(heuristics={"arm_disk_queue": "shadow"})
old_demand = ARMQ.clear_demand
try:
    clock = [P.CLEAR_EVERY]
    d = P.Daemon(dc, mono=lambda: clock[0])
    d.last_clear = 0
    d.empty_clear = (("q-old", 18 * GB), 12 * GB, 0, os.stat(ARMQ.LEASES).st_mtime_ns)
    demand = {"queue_id": "q-old", "target": 18 * GB}
    ARMQ.clear_demand = lambda *a: demand
    d._clear = lambda now: "ran"
    check("unchanged empty search is deferred", d.clear_tick(12 * GB, P.PRESSURE, 0, inline=True) is None)
    check("material space change allows immediate retry",
          d.clear_tick(12 * GB - 256 * P.MB, P.PRESSURE, 0, inline=True) == "ran")
    clock[0] = 2 * P.CLEAR_EVERY
    os.utime(ARMQ.LEASES, ns=(1, 1))
    check("lease change removes empty-search backoff",
          d.clear_tick(12 * GB, P.PRESSURE, 0, inline=True) == "ran")
    clock[0] = 3 * P.CLEAR_EVERY
    demand = dict(demand, queue_id="q-new")
    check("new head does not inherit empty-search backoff",
          d.clear_tick(12 * GB, P.PRESSURE, 0, inline=True) == "ran")
finally:
    ARMQ.clear_demand = old_demand

world.arm_roots = []
shutil.rmtree(ARMQ.ARM_DIR, ignore_errors=True)

# --- Replay двух живых аварий с реальной кривой --------------------------------------------------------
CURVE1 = CURVE
CURVE2 = [(0, 8.0), (1, 12.7), (2, 11.6), (3, 10.6), (4, 8.4), (5, 8.3), (6, 6.5), (7, 4.2), (8, 4.9), (9, 3.6), (10, 2.3), (11, 2.2), (12, 2.2)]


def run_curve(curve, planned, must_stay, seconds, latency=0):
    def at(sec):
        m = sec / 60
        for (t0, v0), (t1, v1) in zip(curve, curve[1:]):
            if t0 <= m <= t1:
                return (v0 + (v1 - v0) * (m - t0)) * GB
        return curve[-1][1] * GB
    dc.du = lambda p, timeout=300: int(planned.get(p, 0) or sum(v for k, v in planned.items() if k.startswith(p + "/")))
    clock = [0.0]
    free = lambda: int(at(clock[0]) + sum(v for p, v in planned.items() if not os.path.lexists(p)))
    dc.free_bytes = free
    d = P.Daemon(dc, evictor=evictor(), free_fn=free, mono=lambda: clock[0], throttle=False)
    d.scenario._cache_items = lambda act: []
    hist = []
    gone = 0
    while clock[0] <= seconds:
        d.tick(inline=True)
        hist.append((clock[0], free(), at(clock[0]), d.scenario.level))
        g = sum(1 for p in planned if not os.path.lexists(p))
        clock[0] += P.TICK + latency * (g - gone)
        gone = g
    return hist, d


def sessions_procs(n):
    return [(2000 + i, 1, 9000, "/usr/local/bin/claude") for i in range(n)]


def replay1(latency):
    wipe(); reset_world()
    write_config(heuristics={"pressure_crisis": "on"})
    planned = {}
    for name, idle, size in (("wt-1", 58, 3.0), ("wt-2", 45, 2.5), ("wt-3", 25, 2.0)):
        planned[worktree(name, idle * MIN)] = size * GB
    done = job("0000aaaa", "done", ("build", "dd", "pkgs"))
    with open(dc.DAEMON_ROSTER, "w") as fh:
        json.dump({"workers": {}}, fh)
    spm_scratch(done["build"], 50 * MIN); planned[done["build"]] = 1.5 * GB
    xcode_dd(done["dd"], 40 * MIN); planned[done["dd"]] = 3.0 * GB
    spm_scratch(done["pkgs"], 40 * MIN); planned[done["pkgs"]] = 0.9 * GB
    tmpdd = xcode_dd(os.path.join(SHARED, "anyDerivedData"), 55 * MIN)
    touch(os.path.join(tmpdd, "info.plist"), 0)
    planned[os.path.join(tmpdd, "Build")] = 0.84 * GB
    live_wt = worktree("live", 30)
    world.procs = [(1001, 1, 300, f"/usr/bin/swift-build --scratch-path {live_wt}")] + sessions_procs(4)
    world.cwds[1001] = os.path.dirname(live_wt)
    world.opened[os.path.join(live_wt, "arm64-apple-macosx/debug/obj.o")] = {1001}
    held = worktree("held", 120 * MIN)
    world.procs.append((1002, 1, 9000, "/usr/bin/lldb app"))
    world.opened[os.path.join(held, "arm64-apple-macosx/debug/obj.o")] = {1002}
    w = job("0000bbbb", "working", ("dd",))
    xcode_dd(w["dd"], 10 * MIN)
    data = [touch(os.path.join(HOME, p), 90 * DAY_S) for p in (".codex/sessions/x.jsonl", ".claude/projects/p/s.jsonl", "Downloads/a.dmg")]
    hist, d = run_curve(CURVE1, planned, None, 13 * 60, latency)
    return hist, d, [live_wt, held], w["dd"], data, planned


def replay2(latency, paused_ok=False):
    wipe(); reset_world()
    if paused_ok:
        write_config(heuristics={"pressure_crisis": "on"}, evict_paused_job_builds=True)
    else:
        write_config(heuristics={"pressure_crisis": "on"})
    planned = {}
    floating = worktree("floating-pause-lock", 45 * MIN); planned[floating] = 2.0 * GB
    draft = worktree("draft-button-always", 50 * MIN); planned[draft] = 1.9 * GB
    attach = worktree("attachment-colon-more-cases", 25 * MIN); planned[attach] = 2.5 * GB
    world.opened[os.path.join(floating, "arm64-apple-macosx/debug/obj.o")] = {3001}
    world.opened[os.path.join(draft, "arm64-apple-macosx/debug/obj.o")] = {3002}
    world.opened[os.path.join(attach, "arm64-apple-macosx/debug/obj.o")] = {3003}
    world.procs = [(3001, 1, 90000, "/x/sourcekit-lsp"), (3002, 1, 90000, "/x/SourceKitService"), (3003, 1, 90000, "/x/SourceKit")] + sessions_procs(12)
    b1 = job("0000cccc", "blocked", ("packages", "dd"))
    spm_scratch(b1["packages"], 70 * MIN); planned[b1["packages"]] = 0.92 * GB
    xcode_dd(b1["dd"], 70 * MIN); planned[b1["dd"]] = 0.89 * GB
    b2 = job("0000dddd", "blocked", ("pkgs", "dd"))
    spm_scratch(b2["pkgs"], 80 * MIN); planned[b2["pkgs"]] = 0.92 * GB
    xcode_dd(b2["dd"], 80 * MIN); planned[b2["dd"]] = 0.85 * GB
    idlew = job("0000eeee", "working", ("DD",))
    xcode_dd(idlew["DD"], 60 * MIN); planned[idlew["DD"]] = 3.15 * GB
    # не трогать: живые сборки, запись, субагент, /tmp-пакеты 14 мин
    w = job("0000ffff", "working", ("anyTests",))
    spm_scratch(w["anyTests"], 5 * MIN)
    b3 = job("00001111", "blocked", ("DD",))
    xcode_dd(b3["DD"], 30)
    world.procs.append((3010, 1, 300, f"/usr/bin/xcodebuild -derivedDataPath {b3['DD']}"))
    world.cwds[3010] = "/nowhere"
    model = worktree("agent-model-readiness", 20)
    world.procs.append((3011, 1, 300, "/usr/bin/swift-build"))
    world.cwds[3011] = os.path.dirname(model)
    world.opened[os.path.join(model, "arm64-apple-macosx/debug/obj.o")] = {3011}
    sub = worktree("agent-a9b76", 607)
    subagent_transcript(os.path.dirname(sub), 60)
    pk = spm_scratch(os.path.join(SHARED, "anySourcePackages"), 841)
    with open(dc.DAEMON_ROSTER, "w") as fh:
        json.dump({"workers": {}}, fh)
    hist, d = run_curve(CURVE2, planned, None, 12 * 60, latency)
    return hist, d, [w["anyTests"], b3["DD"], model, sub, pk], planned


for lat in (0, 20):
    h, d, livep, wdd, data, planned = replay1(lat)
    mn, end = min(x[1] for x in h) / GB, h[-1][1] / GB
    first = next((x[0] for x in h if x[3]), None)
    print(f"replay 16:00, задержка {lat} с на объект: сценарий с {first/60:.1f} мин; минимум {mn:.1f} ГБ; в конце {end:.1f} ГБ; "
          f"удалено {sum(1 for p in planned if not os.path.lexists(p))} из {len(planned)}")
    check(f"replay 16:00 ({lat}): минимум выше 2 ГБ", mn > 2)
    check(f"replay 16:00 ({lat}): в конце выше 10 ГБ", end > 10)
    check(f"replay 16:00 ({lat}): живое и working не тронуты", all(os.path.exists(os.path.join(x, "workspace-state.json")) for x in livep)
          and os.path.exists(os.path.join(wdd, "Build/Products/app.o")))
    check(f"replay 16:00 ({lat}): данные на месте", all(os.path.exists(x) for x in data))
    for paused_ok in (False, True):
        h, d, stay, planned = replay2(lat, paused_ok)
        mn, end = min(x[1] for x in h) / GB, h[-1][1] / GB
        first = next((x[0] for x in h if x[3]), None)
        levels = sorted({x[3] for x in h if x[3]})
        tag = f"{lat}, пауза {'да' if paused_ok else 'нет'}"
        first = first if first is not None else 0
        print(f"replay 17:38, задержка {lat} с, evict_paused_job_builds={paused_ok}: сценарий с {first/60:.1f} мин; режимы {levels}; минимум {mn:.1f} ГБ; "
              f"в конце {end:.1f} ГБ; удалено {sum(1 for p in planned if not os.path.lexists(p))} из {len(planned)}; "
              f"{sum(v for p, v in planned.items() if not os.path.lexists(p))/GB:.1f} ГБ")
        check(f"replay 17:38 ({tag}): минимум выше 2 ГБ", mn > 2)
        if paused_ok:
            check(f"replay 17:38 ({tag}): в конце выше 10 ГБ", end > 10)
        else:
            check(f"replay 17:38 ({tag}): без разрешения задачи на паузе не тронуты", sum(1 for p in planned if "jobs" in p and not os.path.lexists(p)) == 0)
        check(f"replay 17:38 ({tag}): живое, запись, субагент и /tmp-пакеты 14 мин не тронуты",
              all(os.path.lexists(x) and os.listdir(x) for x in stay))
        check(f"replay 17:38 ({tag}): редакторские .build ушли, включая SourceKit",
              sum(1 for p in planned if "worktrees" in p and not os.path.lexists(p)) == 3)

# --- Вопрос человеку о сборках живых владельцев (heuristics.ask_live_builds) -----------------
# Ctx и run_clean строят Live() сами: подменяем снимок той же заглушкой, настоящие ps/lsof не зовутся.
_real_live_init = dc.Live.__init__
dc.Live.__init__ = lambda self: self.__dict__.update(world.live().__dict__)
dc.du = lambda p, timeout=300: GB
free_now[0] = 5 * GB
dc.free_bytes = lambda: free_now[0]


def roster(*jids):
    os.makedirs(os.path.dirname(dc.DAEMON_ROSTER), exist_ok=True)
    with open(dc.DAEMON_ROSTER, "w") as fh:
        json.dump({"workers": {j: {"pid": os.getpid()} for j in jids}}, fh)


def job_state(jid, **data):
    d = os.path.join(dc.JOBS, jid)
    os.makedirs(os.path.join(d, "tmp"), exist_ok=True)
    with open(os.path.join(d, "state.json"), "w") as fh:
        json.dump(data, fh)
    return os.path.join(d, "tmp")


def live_asks():
    return [x for x in dc.load_decisions()["pending"] if x.get("sweep") == "live_build_ask"]


def ask_world(build_age=2 * 3600):
    """Воркtree живой задачи: .build молчит build_age, в папке работает `claude bg-spare`."""
    wipe(); reset_world()
    dc._write_atomic(dc.DECISIONS, "{}")
    write_config(heuristics={"ask_live_builds": "on"})
    b = worktree("live-wt", build_age)
    wt = os.path.dirname(b)
    job_state("aaaa1111", state="working", name="Карта: булавки", worktreePath=wt)
    roster("aaaa1111")
    world.procs = [(4242, 1, 600, "claude bg-spare --session x")]
    world.cwds = {4242: os.path.join(wt, "Sources")}
    return b, wt


b, wt = ask_world()
new = dc.scan_live_build_decisions(5 * GB)
asks = live_asks()
check("ask: простаивающая сборка живой задачи → ровно один вопрос", len(new) == 1 and len(asks) == 1 and asks[0]["path"] == b)
q = asks[0] if asks else {}
print("вопрос:", q.get("title"), "|", q.get("explain"), "|", q.get("safe"))
check("ask: в вопросе путь, размер, задача, её название и состояние",
      "live-wt/.build" in q.get("explain", "") and "1,0 ГБ" in q.get("explain", "") and "aaaa1111" in q.get("explain", "")
      and "«Карта: булавки»" in q.get("explain", "") and "working" in q.get("explain", ""))
check("ask: назван процесс claude bg-spare в папке", "claude bg-spare (pid 4242)" in q.get("explain", ""))
check("ask: что пропадёт (только кэш) и оценка пересборки", "только кэш" in q.get("safe", "") and "мин" in q.get("safe", ""))
check("ask: владелец записан полем для панели", (q.get("owner") or {}).get("jobs", [{}])[0].get("id") == "aaaa1111"
      and (q.get("owner") or {}).get("procs", [{}])[0].get("pid") == 4242)
check("ask: ветка с невыгруженными коммитами названа, коммиты не пропадут",
      "ветка fix-pins: есть невыгруженные коммиты — они в .git" in P.owner_text(dc, {"jobs": [], "procs": [], "shared": False,
                                                                                    "git": {"branch": "fix-pins", "unpushed": True}}))
check("ask: одна невыгруженная ветка — уже владелец", P.owned({"jobs": [], "procs": [], "git": {"branch": "x", "unpushed": True}}))
check("ask: done, но сессия открыта — так и сказано",
      "done, сессия открыта" in P.owner_text(dc, {"jobs": [{"id": "j", "title": "", "state": "done", "alive": True}],
                                                  "procs": [], "git": None, "shared": False}))
check("ask: повторный поиск не задаёт вопрос заново", dc.scan_live_build_decisions(5 * GB) == [] and len(live_asks()) == 1)
check("ask: сам вопрос ничего не удалил", os.path.isdir(os.path.join(b, "arm64-apple-macosx")))
check("ask: выше 8 ГБ и без кризиса — не спрашивает", (dc._write_atomic(dc.DECISIONS, "{}"),
                                                     dc.scan_live_build_decisions(15 * GB))[1] == [] and not live_asks())
dc._write_atomic(os.path.join(dc.STATE_DIR, "pressure.json"),
                 json.dumps({"updated_epoch": int(time.time()), "crisis": {"active": True}}))
check("ask: в кризисе спрашивает и выше 8 ГБ", len(dc.scan_live_build_decisions(15 * GB)) == 1)
os.unlink(os.path.join(dc.STATE_DIR, "pressure.json"))

b, wt = ask_world(build_age=10 * MIN)
check("ask: свежая запись (10 мин) → вопроса нет", dc.scan_live_build_decisions(5 * GB) == [] and not live_asks())
b, wt = ask_world()
world.opened = {os.path.join(b, "arm64-apple-macosx/debug/obj.o"): {77}}
world.procs.append((77, 1, 99, "/usr/bin/swift-frontend -c x"))
check("ask: файл открыт не редактором → вопроса нет", dc.scan_live_build_decisions(5 * GB) == [])
world.procs[-1] = (77, 1, 99, "/x/sourcekit-lsp")
dc._GUARD = None
new = dc.scan_live_build_decisions(5 * GB)
check("ask: держит только sourcekit-lsp → спрашивает и говорит об этом", len(new) == 1 and "редактором" in new[0]["explain"])
b, wt = ask_world()
world.procs.append((78, 1, 99, f"/usr/bin/rsync -a {b} /x"))
check("ask: путь назван в команде процесса → вопроса нет", dc.scan_live_build_decisions(5 * GB) == [])
b, wt = ask_world()
job_state("aaaa1111", state="done", worktreePath=wt)
roster()
world.procs, world.cwds = [], {}
check("ask: задача закончена, процесса нет → не спрашивает (обычные правила)", dc.scan_live_build_decisions(5 * GB) == [])

# «да» после новой записи — отказ, сборка цела
b, wt = ask_world()
qid = dc.scan_live_build_decisions(5 * GB)[0]["id"]
touch(os.path.join(b, "arm64-apple-macosx/debug/new.o"), 30)
res = dc.answer_decision(qid, True)
check("ask: «да» после новой записи → отказ с причиной, сборка цела",
      res.get("ok") is False and "писали" in res.get("reason", "") and os.path.exists(os.path.join(b, "arm64-apple-macosx/debug/obj.o")))
# «да» без новой записи — удалена только сборка
b, wt = ask_world()
qid = dc.scan_live_build_decisions(5 * GB)[0]["id"]
res = dc.answer_decision(qid, True)
check("ask: «да» → .build удалён, исходники воркtree на месте",
      res.get("ok") is True and not os.path.exists(b) and os.path.exists(os.path.join(wt, "Sources/main.swift")))

# Кэш сборки в tmp живой задачи: удаляется только подпапка, логи и скрипты остаются
wipe(); reset_world()
dc._write_atomic(dc.DECISIONS, "{}")
write_config(heuristics={"ask_live_builds": "on"})
tmp = job_state("bbbb2222", state="blocked", name="Сборка iOS")
roster("bbbb2222")
dd = xcode_dd(os.path.join(tmp, "DD"), 2 * 3600)
log = touch(os.path.join(tmp, "logs/build.log"), 2 * 3600)
script = touch(os.path.join(tmp, "run.sh"), 2 * 3600)
new = dc.scan_live_build_decisions(5 * GB)
check("ask: кэш DD в tmp задачи на паузе → вопрос именно о DD, не о tmp",
      len(new) == 1 and new[0]["path"] == dd and "bbbb2222" in new[0]["explain"] and "blocked" in new[0]["explain"]
      and "логи и скрипты задачи остаются" in new[0]["safe"])
res = dc.answer_decision(new[0]["id"], True) if new else {}
check("ask: «да» → DD удалён, логи и скрипты задачи на месте",
      res.get("ok") is True and not os.path.exists(dd) and os.path.exists(log) and os.path.exists(script))

# Общая папка в /tmp: чья — по ссылкам живых задач
wipe(); reset_world()
dc._write_atomic(dc.DECISIONS, "{}")
write_config(heuristics={"ask_live_builds": "on"})
pk = os.path.join(SHARED, "anySourcePackages")
touch(os.path.join(pk, "checkouts/dep/README"), 2 * 3600)
touch(os.path.join(pk, "repositories/dep/HEAD"), 2 * 3600)
age_tree(pk, 2 * 3600)
job_state("cccc3333", state="working", name="Тесты any")
roster("cccc3333")
check("ask: общая папка без ссылок живых задач → не наш вопрос", dc.scan_live_build_decisions(5 * GB) == [])
job_state("cccc3333", state="working", name="Тесты any",
          detail="swift build --scratch-path " + pk.replace("/private/tmp/", "/tmp/"))
new = dc.scan_live_build_decisions(5 * GB)
check("ask: общая папка, на которую ссылается живая задача → вопрос с этой задачей",
      len(new) == 1 and "общая папка" in new[0]["explain"] and "cccc3333" in new[0]["explain"])

# Режимы
b, wt = ask_world()
write_config(heuristics={"ask_live_builds": "shadow"})
before = os.path.getsize(dc.SHADOW_LOG) if os.path.exists(dc.SHADOW_LOG) else 0
check("ask shadow: вопросов нет", dc.scan_live_build_decisions(5 * GB) == [] and not live_asks())
with open(dc.SHADOW_LOG, encoding="utf-8") as fh:
    fh.seek(before)
    check("ask shadow: в журнале «спросил бы»", "ask_live_builds:" in fh.read())
check("ask shadow: обычный поиск решений тоже не спрашивает",
      not [x for x in (dc.scan_decisions(5 * GB) or []) if x["sweep"] == "live_build_ask"])
write_config(heuristics={"ask_live_builds": "off"})
check("ask off: ничего", dc.scan_live_build_decisions(5 * GB) == [] and not live_asks())
check("ask: по умолчанию on, остальные режимы не тронуты",
      dc.HEURISTICS["ask_live_builds"] == "on" and dc.HEURISTICS["pressure_evict"] == "shadow"
      and dc.HEURISTICS["pressure_crisis"] == "shadow" and dc.HEURISTICS["arm_disk_queue"] == "shadow")

# Постоянный процесс спрашивает сам ниже 8 ГБ, не чаще раза в 5 минут
b, wt = ask_world()
mono = [1000.0]
dmn = P.Daemon(dc, mono=lambda: mono[0], throttle=False)
dmn.ask_tick(5 * GB, P.PRESSURE, inline=True)
check("daemon: ниже 8 ГБ задал вопрос", len(live_asks()) == 1)
dc._write_atomic(dc.DECISIONS, "{}")
mono[0] += 60
dmn.ask_tick(5 * GB, P.PRESSURE, inline=True)
check("daemon: через минуту не ищет снова", not live_asks())
mono[0] += P.ASK_EVERY
dmn.ask_tick(15 * GB, P.NORMAL, inline=True)
check("daemon: выше 8 ГБ без кризиса не ищет", not live_asks())
dmn.ask_tick(15 * GB, P.CRISIS, inline=True)
check("daemon: в кризисе ищет", len(live_asks()) == 1)

# Законченная задача: её DD уходит сам по обычным правилам (pressure_evict=on), логи остаются
wipe(); reset_world()
write_config(heuristics={"pressure_evict": "on", "ask_live_builds": "on"})
tmp = job_state("dddd4444", state="done")
roster()
dd = xcode_dd(os.path.join(tmp, "DD"), 2 * 3600)
log = touch(os.path.join(tmp, "logs/build.log"), 2 * 3600)
evictor().run_pass(4 * GB, None)
check("законченная задача: DD удалён вытеснителем, логи задачи на месте", not os.path.exists(dd) and os.path.exists(log))
# Автономная политика применяет только разрешённые части и измеряет место между действиями.
b, wt = ask_world()
check("idle cache: сначала есть ручной вопрос", len(dc.scan_live_build_decisions(5 * GB)) == 1)
write_config(auto_idle_build_cache=True)
check("idle cache: политика снимает прежний вопрос",
      dc.scan_live_build_decisions(5 * GB) == [] and not live_asks())
part = os.path.join(b, "arm64-apple-macosx")
old_du = dc.du

def measured_du(path, timeout=300):
    dc.MEASURED_IDENTITIES[dc.canonical(path)] = dc.identity(os.lstat(path))
    return GB

dc.du = measured_du
dc.free_bytes = lambda: 5 * GB
from unittest.mock import patch

reserved = ARMQ.artifact_reserve(os.path.join(part, "debug", "obj.o"))
world.arm_roots = ARMQ.active_paths()
with patch.object(dc, "collect", return_value=[]), patch.object(dc, "reap_orphans", return_value=[]):
    _, results, _, _ = dc.run_clean({}, "watch", "watch", budget=300)
check("idle cache: agent reservation protects build outputs", not results.get("idle_build_cache")
      and os.path.isdir(part))
ARMQ.artifact_release(reserved["id"])
world.arm_roots = ARMQ.active_paths()
with patch.object(dc, "collect", return_value=[]), patch.object(dc, "reap_orphans", return_value=[]):
    _, results, _, _ = dc.run_clean({}, "watch", "watch", budget=300)
check("idle cache: обычная автоуборка запускает последний этап", results.get("idle_build_cache") == GB)
check("idle cache: удалены продукты; исходники, пакеты и состояние SwiftPM на месте",
      not os.path.exists(part) and os.path.isfile(os.path.join(wt, "Sources/main.swift"))
      and os.path.isdir(os.path.join(b, "checkouts")) and os.path.isfile(os.path.join(b, "workspace-state.json")))
b, wt = ask_world(build_age=10 * MIN)
write_config(auto_idle_build_cache=True)
check("idle cache: свежая сборка пропускается",
      not list(dc.idle_build_cache_items(dc.Ctx("watch", emergency=True))) and os.path.isdir(b))
b, wt = ask_world()
write_config(auto_idle_build_cache=True)
dc.free_bytes = lambda: 15 * GB
check("idle cache: при достижении цели оставляет сборку",
      not list(dc.idle_build_cache_items(dc.Ctx("watch", emergency=True))) and os.path.isdir(b))
dc.du = old_du
dc.Live.__init__ = _real_live_init

# The sampling loop still reacts while the regular pressure pass is blocked.
import threading

write_config(heuristics={"arm_disk_queue": "on"})
started, release, sampled = threading.Event(), threading.Event(), threading.Event()
clock = iter((0, 12))
measurements = iter((22 * GB, 14 * GB))
sentinel = P.DiskSentinel(dc, clock=lambda: next(clock))
stop = threading.Event()
def blocked_pass():
    started.set()
    release.wait(5)
def react(**kwargs):
    if kwargs["managed"] and kwargs["free"] == 14 * GB:
        sampled.set()
        stop.set()
slow = threading.Thread(target=blocked_pass)
slow.start()
try:
    with patch.dict(os.environ):
        os.environ.pop("DISKCARE_NO_THROTTLE")
        with patch.object(dc, "free_bytes", side_effect=measurements), patch.object(dc, "throttle_tick", side_effect=react):
            check("healthy sentinel interval is twelve seconds", sentinel.tick() == 12)
            check("slow pass is blocked", started.wait(1))
            fast = threading.Thread(target=sentinel.run, args=(stop,), daemon=True)
            fast.start()
            check("one sharp drop triggers action while cleanup is blocked", sampled.wait(2) and slow.is_alive())
            stop.set()
            fast.join(2)
finally:
    release.set()
    slow.join(5)

# Диск не трогали: никакой путь не вышел из песочницы.
assert all(r.startswith(BOX) for r in dc.DELETE_ROOTS)
shutil.rmtree(BOX, ignore_errors=True)
sys.exit(check.done())
