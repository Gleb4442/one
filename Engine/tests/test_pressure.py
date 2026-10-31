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
    return spm_scratch(os.path.join(wt, ".build"), age_s)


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
        L.arm_roots = []
        return L


world = World()
dc.guard_live = world.live
dc.process_cwds = lambda pids: {p: world.cwds.get(p) for p in pids}
dc.notify = lambda t, x: notes.append((t, x))
dc.load_jobs_real = dc.load_jobs
notes = []
free_now = [0]
dc.free_bytes = lambda: free_now[0]
dc.du = lambda p, timeout=300: GB   # у фейковых файлов нет настоящего размера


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
check("в уведомлении сколько нужно и один шаг", "не хватает" in notes[0][1] and "Шаг" in notes[0][1])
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
check("F: дольше 20 мин не держим даже у нуля", r["action"] == "resume")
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

# Диск не трогали: никакой путь не вышел из песочницы.
assert all(r.startswith(BOX) for r in dc.DELETE_ROOTS)
shutil.rmtree(BOX, ignore_errors=True)
sys.exit(check.done())
