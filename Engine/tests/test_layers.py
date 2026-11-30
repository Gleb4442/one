# -*- coding: utf-8 -*-
"""Слои «Куда ушло место» и запас под сборки Xcode. Только чтение.

Всё в песочнице: дом, ~/Developer, DerivedData, симуляторы, задачи Claude,
/private/tmp и воркtree Codex — ненастоящие папки во $TMPDIR; объём тома,
тома APFS и рантаймы симулятора подменены. Состояние — DISKCARE_STATE_DIR.
"""
import json, os, plistlib, subprocess, sys, tempfile, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _engine
from _engine import Checks

check = Checks()
dc = _engine.load()
GB, MB, KB = dc.GB, dc.MB, 1024
BOX = os.path.realpath(tempfile.mkdtemp(prefix="diskcare-layers-"))
HOME = os.path.join(BOX, "home")
DEV = os.path.join(HOME, "Developer")


def make(path, size):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"x" * size)


def du(path):
    return int(subprocess.run(["du", "-skx", path], capture_output=True, text=True).stdout.split()[0]) * 1024


# --- песочница ---------------------------------------------------------------
REPO = os.path.join(DEV, "repoA")
WT = os.path.join(REPO, ".claude", "worktrees", "wt1")
REPO_C = os.path.join(DEV, "group", "repoC")
CODEX_WT = os.path.join(HOME, ".codex", "worktrees")
REPO_B = os.path.join(CODEX_WT, "abcd", "RepoB")
DERIVED = os.path.join(HOME, "Library/Developer/Xcode/DerivedData")
SIMS = os.path.join(HOME, "Library/Developer/CoreSimulator/Devices")
JOBS = os.path.join(HOME, ".claude", "jobs")
SHARED = os.path.join(BOX, "shared-tmp")
APPS = os.path.join(BOX, "Applications")
ASSETS = os.path.join(BOX, "AssetsV2")

subprocess.run(["git", "init", "-q", REPO], check=True)
make(os.path.join(REPO, ".gitignore"), 0)
with open(os.path.join(REPO, ".gitignore"), "w") as fh:
    fh.write("/build/\n")
make(os.path.join(REPO, "src", "main.swift"), 1 * MB)                 # worktrees
make(os.path.join(REPO, ".build", "debug", "obj"), 3 * MB)            # agent
make(os.path.join(REPO, "build", "out.o"), 1 * MB)                    # agent: git игнорирует
make(os.path.join(REPO, "tools", "build", "script.sh"), 256 * KB)     # «build» не игнорируется — исходник
make(os.path.join(REPO, "node_modules", "pkg", ".build", "x"), 256 * KB)   # внутри node_modules не ищем
os.makedirs(WT, exist_ok=True)
with open(os.path.join(WT, ".git"), "w") as fh:
    fh.write(f"gitdir: {REPO}/.git/worktrees/wt1\n")
make(os.path.join(WT, "Sources", "a.swift"), 1 * MB)                  # worktrees
make(os.path.join(WT, "Packages", "P", ".build", "release", "o"), 2 * MB)   # agent (вложенный)
os.makedirs(REPO_C, exist_ok=True)
subprocess.run(["git", "init", "-q", REPO_C], check=True)
make(os.path.join(REPO_C, ".build", "o"), 1536 * KB)
make(os.path.join(DEV, "notes.patch"), 256 * KB)                      # worktrees: файл в корне
SIDE = os.path.join(DEV, "repoA-side")                                # воркtree рядом с репозиторием
os.makedirs(SIDE)
with open(os.path.join(SIDE, ".git"), "w") as fh:
    fh.write(f"gitdir: {REPO}/.git/worktrees/repoA-side\n")
os.makedirs(REPO_B, exist_ok=True)
with open(os.path.join(REPO_B, ".git"), "w") as fh:
    fh.write("gitdir: /nowhere/.git/worktrees/abcd\n")
make(os.path.join(REPO_B, "main.py"), 1 * MB)                         # worktrees (Codex)
make(os.path.join(REPO_B, ".build", "o"), 1 * MB)                     # agent
make(os.path.join(HOME, ".codex", "sessions", "s.jsonl"), 1 * MB)     # data (без воркtree)

DD_PROJ = os.path.join(DERIVED, "RepoA-abcdefgh")
make(os.path.join(DD_PROJ, "Build", "Products", "app"), 3 * MB)      # agent → место wt1
with open(os.path.join(DD_PROJ, "info.plist"), "wb") as fh:
    plistlib.dump({"WorkspacePath": os.path.join(WT, "RepoA.xcodeproj")}, fh)
make(os.path.join(DERIVED, "ModuleCache.noindex", "m"), 1 * MB)       # agent → общие кэши Xcode
make(os.path.join(SIMS, "UDID-1", "data", "img"), 1280 * KB)             # agent → симуляторы
make(os.path.join(JOBS, "1234abcd", "tmp", "dd", "x"), 1 * MB)        # agent → временные
make(os.path.join(JOBS, "1234abcd", "state.json"), 64 * KB)           # не tmp: остаток
make(os.path.join(SHARED, f"claude-{os.getuid()}", "scratch", "f"), 512 * KB)   # agent → временные
make(os.path.join(SHARED, "dd-x", "Build", "o"), 1 * MB)              # agent: корень сборки
make(os.path.join(SHARED, "dd-x", "info.plist"), 1 * KB)
make(os.path.join(SHARED, "notes", "n.txt"), 1 * MB)                  # не сборка: остаток
make(os.path.join(HOME, ".npm", "_cacache", "c"), 1 * MB)             # shared_caches
make(os.path.join(HOME, "Library", "Caches", "spm", "c"), 1 * MB)     # shared_caches (keep)
make(os.path.join(HOME, ".claude", "projects", "p", "t.jsonl"), 1 * MB)   # data (контекст)
make(os.path.join(HOME, ".claude", "settings.json"), 512 * KB)        # data (остальное в доме)
make(os.path.join(HOME, "AnyDemo", "v.mov"), 2 * MB)                  # data
make(os.path.join(HOME, "Documents", "d.pages"), 1 * MB)              # data, охраняется macOS
make(os.path.join(HOME, "Library", "Application Support", "App", "db"), 1 * MB)   # data, охраняется
make(os.path.join(HOME, "Library", "Logs", "l.log"), 1 * MB)          # остаток (environment)
make(os.path.join(APPS, "X.app", "bin"), 1 * MB)
make(os.path.join(ASSETS, "a"), 2 * MB)

dc.HOME = HOME
dc.DEV_ROOTS = [DEV]
dc.DERIVED, dc.SIM_DEVICES, dc.JOBS, dc.SHARED_TMP, dc.CODEX_WT = DERIVED, SIMS, JOBS, SHARED, CODEX_WT
dc.TCC_FOLDERS = [os.path.join(HOME, n) for n in ("Desktop", "Documents", "Downloads")]
dc.LAYER_APPS, dc.LAYER_ASSETS = APPS, ASSETS
dc.HOTSPOTS = [("DD", DERIVED, "agent"), ("Sims", SIMS, "agent"), ("Jobs", JOBS, "agent"),
               ("npm", os.path.join(HOME, ".npm"), "cache"), ("spm", os.path.join(HOME, "Library/Caches/spm"), "keep"),
               ("projects", os.path.join(HOME, ".claude/projects"), "context"),
               ("codex", os.path.join(HOME, ".codex"), "data"), ("work", DEV, "work"), ("apps", APPS, "system")]
TOTAL, FREE = 1000 * MB, 100 * MB
dc.layer_disk_totals = lambda: (TOTAL, FREE)
dc.apfs_other_volumes = lambda: 5 * MB
dc.sim_runtime_bytes = lambda: 1 * MB
BUILDING, WAITING = [[WT]], [[REPO_C]]
dc._running_build_paths = lambda now: BUILDING
dc._arm_waiting_paths = lambda now: WAITING


class FakeLive:
    """Открыт файл в воркtree wt1 и в папке симуляторов; lsof ответил."""
    lsof_ok = ps_ok = True
    arm_roots = ()

    def __init__(self):
        self.open_sorted = sorted([os.path.join(WT, "Sources", "a.swift"), os.path.join(SIMS, "UDID-1", "data", "img")])
        self.open_set = set(self.open_sorted)

    def busy(self, p):
        p = os.path.realpath(p)
        return any(o == p or o.startswith(p + "/") for o in self.open_sorted)

    def cmd_mentions(self, needle):
        return False


dc.Live = FakeLive


def files_snapshot():
    out = []
    for cur, dirs, files in os.walk(BOX):
        out += [os.path.join(cur, f) for f in files]
    return sorted(out)


before = files_snapshot()
res, measured = dc.compute_layers(budget_s=60, interactive=True, prev={})
L = {layer["id"]: layer for layer in res["layers"]}
SLACK = 256 * KB   # каталоги и блоки ФС


def near(value, expected, slack=SLACK):
    return value is not None and expected - 4 * KB <= value <= expected + slack


# --- 1. Форма и слои ------------------------------------------------------------
check("форма: v, поля тома, пять слоёв по порядку",
      res["v"] == 1 and res["total_bytes"] == TOTAL and res["free_bytes"] == FREE and res["used_bytes"] == TOTAL - FREE
      and [layer["id"] for layer in res["layers"]] == list(dc.LAYER_IDS) and res["complete"] is True)
agent_expected = (3 + 1 + 2) * MB + 1280 * KB + 3 * MB + 1 * MB + 1 * MB + 1 * MB + 512 * KB + 1 * MB + 1536 * KB
check(f"agent_builds ≈ {agent_expected // KB} КБ (DerivedData, .build, build, сим, tmp)",
      near(L["agent_builds"]["bytes"], agent_expected, 20 * SLACK))
check("shared_caches ≈ 2 МБ (npm + склад SPM)", near(L["shared_caches"]["bytes"], 2 * MB))
wt_expected = 3 * MB + 256 * KB + 256 * KB + 256 * KB   # исходники трёх чекаутов, notes.patch, tools/build, node_modules
check(f"worktrees ≈ {wt_expected // KB} КБ: исходники без выходов сборки",
      near(L["worktrees"]["bytes"], wt_expected, 8 * SLACK))
check("worktrees.count = 5 чекаутов (repoA, repoA-side, group/repoC, wt1, Codex RepoB)", L["worktrees"]["count"] == 5)
# проекты, остальное в .claude (settings, state.json задачи), .codex без воркtree, AnyDemo, Документы, App Support
data_expected = 1 * MB + 512 * KB + 64 * KB + 1 * MB + 2 * MB + 1 * MB + 1 * MB
check(f"data ≈ {data_expected // KB} КБ (контекст, дом, данные программ)", near(L["data"]["bytes"], data_expected, 8 * SLACK))

# --- 2. Без двойного счёта ------------------------------------------------------
roots = [DEV, DERIVED, SIMS, os.path.join(SHARED, f"claude-{os.getuid()}"), os.path.join(SHARED, "dd-x"),
         os.path.join(HOME, ".npm"), os.path.join(HOME, "Library/Caches/spm"), os.path.join(HOME, ".claude"),
         os.path.join(HOME, ".codex"), os.path.join(HOME, "AnyDemo"), os.path.join(HOME, "Documents"),
         os.path.join(HOME, "Library/Application Support")]
four = sum(L[i]["bytes"] for i in dc.LAYER_IDS[:4])
check("сумма четырёх слоёв = du непересекающихся корней (вложенное вычтено, не задвоено)",
      abs(four - sum(du(r) for r in roots)) <= 64 * KB)
check("вложенный .build воркtree не в worktrees: worktrees < исходники + 1 МБ",
      L["worktrees"]["bytes"] < wt_expected + 1 * MB)

# --- 3. Окружение — остаток, не меньше нуля -------------------------------------
env = L["environment"]
check("environment = used − четыре слоя", env["bytes"] == TOTAL - FREE - four)
check("parts: macOS = тома + ассеты без рантайма, рантайм, приложения",
      env["parts"]["sim_runtime"] == 1 * MB and near(env["parts"]["apps"], 1 * MB)
      and near(env["parts"]["macos"], 5 * MB + du(ASSETS) - 1 * MB, 8 * KB))
dc.layer_disk_totals = lambda: (20 * MB, 10 * MB)   # занято меньше, чем намерили
small, _ = dc.compute_layers(budget_s=60, interactive=True, prev={})
check("environment не уходит в минус", small["layers"][4]["bytes"] == 0)
dc.layer_disk_totals = lambda: (TOTAL, FREE)

# --- 4. Места агентов и их состояние ---------------------------------------------
places = {p["label"]: p for p in L["agent_builds"]["places"]}
check("не больше 6 мест, по убыванию", len(places) <= 6 and
      [p["bytes"] for p in L["agent_builds"]["places"]] == sorted((p["bytes"] for p in L["agent_builds"]["places"]), reverse=True))
w = places.get("repoA · wt1")
check("DerivedData воркtree и его Packages/*/.build — одно место «repoA · wt1»", w is not None and near(w["bytes"], 5 * MB))
check("wt1: идёт сборка", w and w["state"] == "building" and w["idle_s"] is None)
a = places.get("repoA")
check("repoA: сборка во вложенном воркtree и открытый там файл — не его; простаивает",
      a is not None and a["state"] == "idle" and isinstance(a["idle_s"], int) and near(a["bytes"], 4 * MB))
c = places.get("repoC")
check("repoC: ждёт очереди ARM", c is not None and c["state"] == "queued")
s = places.get(dc.LAYER_SIMS_LABEL)
check("симуляторы: открыт файл → live", s is not None and s["state"] == "live" and s["path"].endswith("Devices"))
t = places.get(dc.LAYER_TMP_LABEL)
check("временные папки сессий: jobs/*/tmp + claude-uid + корень сборки в tmp",
      t is not None and near(t["bytes"], 1 * MB + 512 * KB + 1 * MB, 4 * SLACK))
check("Codex-воркtree подписан «RepoB · abcd»", dc.checkout_label(REPO_B) == "RepoB · abcd")
check("подпись воркtree рядом с репозиторием: «repoA · repoA-side»", dc.checkout_label(SIDE) == "repoA · repoA-side")

# --- 5. Охраняемое macOS из фона не читается --------------------------------------
bg, bg_measured = dc.compute_layers(budget_s=60, interactive=False, prev={})
check("фон: Документы и App Support не читаются, названы в unreadable",
      any(u.endswith("/Documents") for u in bg["unreadable"]) and any(u.endswith("Application Support") for u in bg["unreadable"])
      and os.path.join(HOME, "Documents") not in bg_measured)
check("фон: их байты не в data", bg["layers"][3]["bytes"] <= L["data"]["bytes"] - 2 * MB + 64 * KB)
bg2, _ = dc.compute_layers(budget_s=60, interactive=False, prev={"sizes": measured})
check("фон: берётся последний замер человека, unreadable пуст", bg2["unreadable"] == []
      and abs(bg2["layers"][3]["bytes"] - L["data"]["bytes"]) <= 64 * KB)

# --- 6. Ничего не удалено ----------------------------------------------------------
check("песочница цела: ни один файл не удалён", files_snapshot() == before)

# --- 7. Кэш: раз в 3 ч, неполный не заменяет свежий полный ---------------------------
spawned = []
t0 = 1_800_000_000
check("первый тик: пересчёт запущен", dc.maybe_refresh_layers(t0, spawn=lambda: spawned.append(1)) and len(spawned) == 1)
check("через минуту — нет", not dc.maybe_refresh_layers(t0 + 60, spawn=lambda: spawned.append(1)) and len(spawned) == 1)
check("через 2 ч 59 мин — нет", not dc.maybe_refresh_layers(t0 + 3 * 3600 - 60, spawn=lambda: spawned.append(1)))
fh = dc._flock(dc.LAYERS_LOCK, blocking=False)
check("через 3 ч, но считает другой процесс — нет",
      not dc.maybe_refresh_layers(t0 + 3 * 3600, spawn=lambda: spawned.append(1)) and len(spawned) == 1)
fh.close()
check("через 3 ч — да", dc.maybe_refresh_layers(t0 + 3 * 3600, spawn=lambda: spawned.append(1)) and len(spawned) == 2)

good = dict(res, updated_epoch=int(time.time()) - 3600)
dc.save_layers(good, measured)
check("status: layers_section — последний полный", dc.layers_section()["updated_epoch"] == good["updated_epoch"])
partial = dict(res, complete=False, updated_epoch=int(time.time()))
kept = dc.save_layers(partial, {})
check("неполный не заменяет полный моложе суток", kept["complete"] is True and kept["updated_epoch"] == good["updated_epoch"])
check("…но попытка записана (attempt_epoch)", dc.load_layers()["attempt_epoch"] >= partial["updated_epoch"])
dc.save_layers(dict(res, updated_epoch=int(time.time()) - 2 * 86400), measured)
stale = dc.save_layers(dict(partial), {})
check("полный старше суток — неполный его заменяет, complete=false", stale["complete"] is False)

# --- 8. CLI и status.json --------------------------------------------------------------
out = subprocess.run([sys.executable, dc.__file__, "layers", "--json"], capture_output=True, text=True,
                     env=dict(os.environ))
check("layers --json печатает кэш", out.returncode == 0 and json.loads(out.stdout)["v"] == 1)
dc._write_atomic(dc.STATUS, json.dumps({"level": "ok", "headline": "x"}))
dc._patch_status(dc.layers_section(), key="layers")
check("ключ layers в status.json", json.load(open(dc.STATUS))["layers"]["v"] == 1)

# --- 9. Запас под сборки Xcode ------------------------------------------------------------
import arm   # тот же STATE_DIR песочницы (DISKCARE_STATE_DIR задан до импорта)
check("arm смотрит в песочницу", arm.STATE_DIR == dc.STATE_DIR)
os.makedirs(arm.QUEUE, exist_ok=True)
with open(arm.CONFIG_FILE, "w") as fh:
    json.dump({"disk_queue": {"floor_gb": 5, "floor_idle_gb": 4}}, fh)
arm.observed = lambda managed=(), fresh=False: {}   # без настоящих сборок машины
cap = dc.build_capacity(free=20 * GB, now=time.time(), arm_mod=arm)
check("пусто: пол простоя из arm.json (4 ГБ), need по умолчанию 4 ГБ, влезает (20−4)//4 = 4",
      cap["floor_bytes"] == 4 * GB and cap["need_bytes"] == 4 * GB and cap["fits"] == 4 and cap["queued"] == 0
      and cap["reserved_bytes"] == 0)
with open(arm.NEED_HISTORY, "w") as fh:
    json.dump({"/r|xcodebuild": [1 * GB, 2 * GB, 4 * GB], "/q|xcodebuild": [8 * GB], "/r|swift test": [50 * GB]}, fh)
need, why = dc.typical_build_need(arm.load_config(), arm)
check("need: p90 истории xcodebuild × margin 1.25 = 10 ГБ (swift test не в счёт)", need == 10 * GB)
with open(os.path.join(arm.QUEUE, "t1.json"), "w") as fh:
    json.dump({"id": "t1", "pool": "compile", "pid": os.getpid(), "cwd": REPO}, fh)
with open(os.path.join(arm.QUEUE, "t2.json"), "w") as fh:
    json.dump({"id": "t2", "pool": "install", "pid": os.getpid()}, fh)
with open(os.path.join(arm.QUEUE, "t3.json"), "w") as fh:
    json.dump({"id": "t3", "pool": "compile", "pid": 999999}, fh)   # ждущего нет
cap = dc.build_capacity(free=30 * GB, now=time.time(), arm_mod=arm)
check("очередь: 1 ждёт в compile (install и мёртвый — нет), пол обычный 5 ГБ, (30−5)//10 = 2",
      cap["queued"] == 1 and cap["floor_bytes"] == 5 * GB and cap["fits"] == 2)
check("заявки не удалены (только чтение)", os.path.exists(os.path.join(arm.QUEUE, "t3.json")))
arm.reserves = lambda cfg, now=None, obs=None, skip=None: ([{"bytes": 6 * GB}], 6 * GB)
cap = dc.build_capacity(free=30 * GB, now=time.time(), arm_mod=arm)
check("резервы идущих вычитаются: (30−5−6)//10 = 1", cap["fits"] == 1 and cap["reserved_bytes"] == 6 * GB)
cap = dc.build_capacity(free=3 * GB, now=time.time(), arm_mod=arm)
check("места меньше пола — 0, не минус", cap["fits"] == 0)
check("build_capacity_safe не роняет статус", dc.build_capacity_safe(free=1 * GB) is None
      or isinstance(dc.build_capacity_safe(free=1 * GB), dict))

sys.exit(check.done())
