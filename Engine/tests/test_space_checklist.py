# -*- coding: utf-8 -*-
"""Одно окно «что удалить прямо сейчас» (heuristics.space_checklist): space-options и space-apply.

Всё в песочнице: HOME, /private/tmp, $TMPDIR и каталог состояния подменены; ps, lsof, docker,
сигналы — заглушки. Настоящие файлы и процессы этого Mac тест не видит.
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

GB, MB = 1024 ** 3, 1024 ** 2
BOX = os.path.realpath(tempfile.mkdtemp(prefix="dp-space-"))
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
spec = importlib.util.spec_from_file_location("diskcare_space_test", os.path.join(ENGINE_DIR, "diskcare.py"))
dc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dc)

check = Checks()
assert all(r.startswith(BOX) for r in dc.DELETE_ROOTS), dc.DELETE_ROOTS
assert dc.HOME.startswith(BOX) and dc.STATE_DIR.startswith(BOX) and dc.REMOVED_LOG.startswith(BOX)
SHARED = dc.SHARED_TMP
HOUR = 3600


def touch(path, age_s, data=b"x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)
    t = time.time() - age_s
    os.utime(path, (t, t))
    return path


def age_tree(root, age_s):
    t = time.time() - age_s
    for cur, dirs, files in os.walk(root, topdown=False):
        for n in files + dirs:
            p = os.path.join(cur, n)
            if not os.path.islink(p):
                os.utime(p, (t, t))
        os.utime(cur, (t, t))


class World:
    def __init__(self):
        self.procs, self.opened = [], {}

    def live(self, fresh=False):
        L = dc.Live.__new__(dc.Live)
        L.ps_ok = L.lsof_ok = True
        L.lsof_error = None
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
dc.process_cwds = lambda pids: {}
dc.notify = lambda t, x: None
dc.du = lambda p, timeout=300: GB
dc.throttle_procs = lambda: []
dc.attached_images = lambda: []
free_now = [3 * GB]
dc.free_bytes = lambda: free_now[0]

docker_calls = []
docker_up = [True]
DF = "\n".join(json.dumps(r) for r in [
    {"Type": "Images", "Reclaimable": "2.1GB (60%)"}, {"Type": "Containers", "Reclaimable": "300MB (100%)"},
    {"Type": "Local Volumes", "Reclaimable": "9GB (90%)"}, {"Type": "Build Cache", "Reclaimable": "300MB"}])


def fake_docker(args, timeout=30):
    docker_calls.append(list(args))
    if not docker_up[0]:
        return None
    if args[:1] == ["info"]:
        return "27.3.1\n"
    if args[:2] == ["system", "df"]:
        return DF
    if args[:2] == ["system", "prune"]:
        free_now[0] += int(2.7 * GB)   # место вернулось — его и покажет df
        return "Deleted Images: ...\nTotal reclaimed space: 2.7GB\n"
    return None


dc.docker_exe = lambda: "/usr/local/bin/docker"
dc.docker_cmd = fake_docker

# --- мир: общие пакеты в /tmp, остатки установщика Docker, сборки выпуска ---------------------
PKGS = os.path.join(SHARED, "anySourcePackages")
touch(os.path.join(PKGS, "checkouts/dep/README"), 3 * HOUR)
touch(os.path.join(PKGS, "checkouts/dep/.git/HEAD"), 3 * HOUR)
touch(os.path.join(PKGS, "repositories/dep/HEAD"), 3 * HOUR)
age_tree(PKGS, 3 * HOUR)

INST = os.path.join(HOME, "Library/Application Support/com.docker.install")
touch(os.path.join(INST, "in_progress/Docker.app/Contents/Info.plist"), 3 * HOUR)
age_tree(INST, 3 * HOUR)

REPO = os.path.join(HOME, "Developer", "app")
touch(os.path.join(REPO, "Package.swift"), 5 * 86400)
WA = os.path.join(REPO, ".claude/worktrees/old-wt")
WB = os.path.join(REPO, ".claude/worktrees/release-wt")
for wt in (WA, WB):
    touch(os.path.join(wt, ".git"), 5 * 86400, b"gitdir: ../../../.git/worktrees/x")
OLD_02 = touch(os.path.join(WA, "dist/release/App-0.2.0.dmg"), 3 * 86400)
OLD_10 = touch(os.path.join(WA, "dist/release/App-1.0.0.dmg"), 2 * 86400)
NEW_10 = touch(os.path.join(WB, "dist/release/App-1.0.0.dmg"), 5 * HOUR)   # самая новая — опубликованная

# --- умолчания --------------------------------------------------------------------------------
check("space_checklist по умолчанию on, остальное как было",
      dc.HEURISTICS["space_checklist"] == "on" and dc.HEURISTICS["pressure_evict"] == "shadow"
      and dc.HEURISTICS["pressure_crisis"] == "shadow" and dc.HEURISTICS["arm_disk_queue"] == "shadow"
      and dc.HEURISTICS["crisis_explain"] == "on" and dc.HEURISTICS["ask_live_builds"] == "on")

# --- белый список: ровно новые места, не шире ------------------------------------------------------
check("белый список: содержимое com.docker.install — да, сама папка — нет",
      dc.permitted(os.path.join(INST, "in_progress")) and not dc.permitted(INST))
check("белый список: dist/release воркtree — да, основного чекаута и исходники воркtree — нет",
      dc.permitted(OLD_02) and not dc.permitted(os.path.join(REPO, "dist/release/App-1.0.0.dmg"))
      and not dc.permitted(os.path.join(WA, "dist/other.txt")) and not dc.permitted(os.path.join(WA, "Sources/a.swift")))
SRC_PKGS = os.path.join(SHARED, "proj")
touch(os.path.join(SRC_PKGS, "checkouts/x"), 3 * HOUR)
touch(os.path.join(SRC_PKGS, "repositories/x"), 3 * HOUR)
touch(os.path.join(SRC_PKGS, "Package.swift"), 3 * HOUR)
check("склад пакетов /tmp — пересоздаваемый кэш, папка с исходниками — нет",
      dc.disposable_cache(PKGS) and not dc.disposable_cache(SRC_PKGS))
shutil.rmtree(SRC_PKGS)

# --- выбор новейшей сборки выпуска --------------------------------------------------------------
arts = dc.release_artifacts()
picks = dc.release_offers(arts)
offered = [a["path"] for old, _keep in picks.values() for a in old]
check("сборки выпуска: найдены все три", sorted(a["path"] for v in arts.values() for a in v)
      == sorted(map(os.path.realpath, (OLD_02, OLD_10, NEW_10))))
check("новейшая (опубликованная) не предлагается", os.path.realpath(NEW_10) not in offered
      and sorted(offered) == sorted(map(os.path.realpath, (OLD_02, OLD_10))))
single = {"r": [{"path": "/x/App-2.0.0.dmg", "version": "2.0.0", "mtime": 1, "worktree": True, "where": "/x"}]}
check("единственная копия новейшей версии — не предлагается даже в воркtree", dc.release_offers(single) == {})
mixed = {"r": [{"path": "/a/App-1.10.0.zip", "version": "1.10.0", "mtime": 1, "worktree": True, "where": "/a"},
               {"path": "/b/App-1.9.0.zip", "version": "1.9.0", "mtime": 9, "worktree": True, "where": "/b"}]}
check("версии сравниваются числами (1.10 новее 1.9)",
      [a["path"] for a in dc.release_offers(mixed)["r"][0]] == ["/b/App-1.9.0.zip"])

# --- окно -------------------------------------------------------------------------------------
rep = dc.space_options()
pub = dc.space_public(rep)
kinds = {it["kind"]: it for it in pub["items"]}
print("\n".join(dc.space_lines(pub)))
check("в окне: общие пакеты /tmp, установщик Docker, старые сборки, Docker",
      {"tmp_pkgs", "docker_installer", "release", "docker"} <= set(kinds))
check("у каждой строки id, название, размер, что это, что пропадёт, класс, действие",
      all(it.get("id") and it.get("title") and isinstance(it.get("bytes"), int) and it.get("explain")
          and it.get("lost") and it.get("safety") and it.get("action") for it in pub["items"]))
check("наружу не уходят внутренние отпечатки", all("check" not in it for it in pub["items"]))
check("заголовок: сколько свободно, сколько нужно, вопрос",
      "свободно 3,0 ГБ" in pub["header"] and "нужно освободить 5,0 ГБ" in pub["header"]
      and pub["header"].endswith("Что из этого удалить?") and pub["need_bytes"] == 5 * GB)
check("Docker: оценка без томов (2,1 ГБ + 300 МБ + 300 МБ)",
      kinds["docker"]["bytes"] == int(2.1 * 1000 ** 3) + 600 * 1000 ** 2 and "Тома не трогаю" in kinds["docker"]["explain"])
check("Docker: действие — prune без --volumes", kinds["docker"]["action"]["argv"][:3] == ["docker", "system", "prune"]
      and not any("volume" in a for a in kinds["docker"]["action"]["argv"]))
check("пакеты: скачаются заново", "скачаются заново" in kinds["tmp_pkgs"]["lost"]
      and "anySourcePackages" in kinds["tmp_pkgs"]["title"])
check("сборки выпуска: 0.2.0 и 1.0.0, опубликованная 1.0.0 остаётся",
      "0.2.0 и 1.0.0" in kinds["release"]["title"] and "Опубликованная 1.0.0 остаётся" in kinds["release"]["lost"]
      and "release-wt" in kinds["release"]["lost"])
check("внизу — что не трогаю и почему", pub["footer"] is None or pub["footer"].startswith("Не трогаю:"))
check("паузы нет: сборок не идёт", "pause" not in kinds)

# Docker не запущен — строки нет
docker_up[0] = False
check("Docker не отвечает — строки Docker нет", all(it["kind"] != "docker" for it in dc.space_options()["items"]))
docker_up[0] = True
dc.docker_exe = lambda: None
check("нет CLI docker — строки Docker нет, CLI не зовётся",
      (docker_calls.clear(), all(it["kind"] != "docker" for it in dc.space_options()["items"]))[1] and not docker_calls)
dc.docker_exe = lambda: "/usr/local/bin/docker"

# идёт установка Docker — остатков установщика не предлагаем
world.procs = [(900, 1, 60, "/Applications/Docker.app/Contents/MacOS/install --accept-license")]
check("идёт установка Docker — остатки не предлагаются",
      all(it["kind"] != "docker_installer" for it in dc.space_options()["items"]))
world.procs = []

# --- согласие после новой записи → отказ ------------------------------------------------------
rep = dc.space_options()
ids = {it["kind"]: it["id"] for it in rep["items"]}
touch(os.path.join(PKGS, "checkouts/dep/new.swift"), 30)
res = dc.space_apply([ids["tmp_pkgs"]])
row = res["results"][0]
check("свежая запись в пакетах → отказ с причиной, папка цела",
      row["ok"] is False and "писали" in (row["reason"] or "") and os.path.isdir(os.path.join(PKGS, "checkouts")))
age_tree(PKGS, 3 * HOUR)

# держит живой процесс → отказ
rep = dc.space_options()
ids = {it["kind"]: it["id"] for it in rep["items"]}
world.opened = {os.path.join(INST, "in_progress/Docker.app/Contents/Info.plist"): {77}}
world.procs = [(77, 1, 60, "/usr/bin/some-tool")]
res = dc.space_apply([ids["docker_installer"]])
check("остатки установщика заняты процессом → отказ, папка цела",
      res["results"][0]["ok"] is False and os.path.isdir(INST))
world.opened, world.procs = {}, []

# объект подменён после показа → отказ
os.rename(OLD_02, OLD_02 + ".bak")
touch(OLD_02, 3 * 86400)
res = dc.space_apply([ids["release"]])
check("файл выпуска подменён после показа → отказ, ничего не удалено",
      res["results"][0]["ok"] is False and "заменён" in res["results"][0]["reason"] and os.path.exists(OLD_10))
os.unlink(OLD_02 + ".bak")

# --- согласие: всё отмеченное, отчёт по пункту ---------------------------------------------------
rep = dc.space_options()
ids = {it["kind"]: it["id"] for it in rep["items"]}
docker_calls.clear()
free_now[0] = 3 * GB
res = dc.space_apply([ids["docker"], ids["docker_installer"], ids["release"], ids["tmp_pkgs"], "nope"])
by = {r["id"]: r for r in res["results"]}
print("\n".join(dc.space_apply_lines(res)))
check("отчёт по каждому пункту: id, название, сделано, освобождено, причина",
      len(res["results"]) == 5 and all({"id", "title", "ok", "freed", "reason"} <= set(r) for r in res["results"]))
check("Docker: prune вызван ровно так, без --volumes",
      [c for c in docker_calls if c[:2] == ["system", "prune"]] == [["system", "prune", "-a", "-f"]]
      and not any("--volumes" in c for c in docker_calls))
check("Docker: освобождено по df (2,7 ГБ)", by[ids["docker"]]["ok"] and by[ids["docker"]]["freed"] == int(2.7 * GB))
check("остатки установщика удалены, сама папка Docker осталась",
      by[ids["docker_installer"]]["ok"] and os.listdir(INST) == [])
check("старые сборки удалены, опубликованная на месте",
      by[ids["release"]]["ok"] and not os.path.exists(OLD_02) and not os.path.exists(OLD_10) and os.path.exists(NEW_10))
check("общие пакеты удалены", by[ids["tmp_pkgs"]]["ok"] and not os.path.exists(PKGS))
check("неизвестный id → отказ", by["nope"]["ok"] is False and "нет в списке" in by["nope"]["reason"])
check("итог: было/стало по df", res["free_before"] == 3 * GB and res["freed"] == int(2.7 * GB))
with open(dc.REMOVED_LOG, encoding="utf-8") as fh:
    log = [json.loads(line) for line in fh if '"space"' in line]
check("журнал удалённого: строки «подтверждено человеком»",
      any(r["sweep"] == "space_release" and r["approved"] and not r["kept"] for r in log))

# --- устаревший список не исполняется ----------------------------------------------------------
REL2 = touch(os.path.join(WA, "dist/release/App-0.9.0.dmg"), 3 * 86400)
rep = dc.space_options()
rid = next(it["id"] for it in rep["items"] if it["kind"] == "release")
res = dc.space_apply([rid], now=time.time() + dc.SPACE_TTL + 60)
check("список старше 10 мин → отказ, файл цел", res["results"][0]["ok"] is False
      and "устарел" in res["results"][0]["reason"] and os.path.exists(REL2))

new_rep = dc.space_options()
check("новый список может содержать ту же строку",
      any(item["id"] == rid for item in new_rep["items"]))
res = dc.space_apply([rid], plan_id=rep["plan_id"])
check("выбор из заменённого списка → отказ, файл цел", not res["results"][0]["ok"]
      and "устарел" in res["results"][0]["reason"] and os.path.exists(REL2))

# --- вопросы decisions.json — в том же окне, «да» тем же путём ------------------------------------
dc.update_decisions(lambda d: d["pending"].append(
    {"id": "dq1", "sweep": "derived_ask", "path": os.path.join(HOME, "x"), "short": "~/x", "bytes": 2 * GB,
     "idle_s": 99999, "title": "Удалить сборку Xcode?", "explain": "Сборка проекта «X» занимает 2,0 ГБ.",
     "safe": "Xcode пересоберёт.", "identity": [1, 2, 3], "expires": time.time() + 3600}))
rep = dc.space_options()
dq = [it for it in rep["items"] if it["kind"] == "decision"]
check("открытый вопрос — строкой окна", len(dq) == 1 and dq[0]["title"] == "Сборка Xcode «x»" and dq[0]["bytes"] == 2 * GB)
answered = []
dc.answer_decision = lambda i, approve, by=None, wait=90: answered.append((i, approve, by)) or {"ok": True, "freed": 2 * GB}
res = dc.space_apply([dq[0]["id"]])
check("галочка на вопросе → decide --approve того же вопроса", answered == [("dq1", True, "human")] and res["results"][0]["ok"])

# --- пауза сборки --------------------------------------------------------------------------------
XB = "/Applications/Xcode.app/Contents/Developer/usr/bin/xcodebuild"
procs = [{"pid": 300, "ppid": 1, "uid": os.getuid(), "stopped": False, "etime": 600,
          "cmd": f"{XB} -workspace Beta.xcworkspace -scheme Beta build"}]
dc.throttle_procs = lambda: procs
dc.proc_start = lambda pid: "1000.000000" if pid == 300 else None
sent = []
dc._throttle_signal = lambda pid, sig: sent.append((pid, sig)) or True
rep = dc.space_options()
pz = [it for it in rep["items"] if it["kind"] == "pause"]
check("идущая сборка → строка «Пауза сборки», 0 байт, в конце списка",
      len(pz) == 1 and pz[0]["bytes"] == 0 and rep["items"][-1]["kind"] == "pause" and "SIGSTOP" in pz[0]["lost"])
dc.proc_start = lambda pid: "42.000000"   # pid занят другим процессом
res = dc.space_apply([pz[0]["id"]])
check("pid сменился → отказ, сигналов нет", res["results"][0]["ok"] is False and not sent)
dc.proc_start = lambda pid: "1000.000000"
res = dc.space_apply([pz[0]["id"]])
check("пауза → SIGSTOP той же сборке, ничего не завершено",
      res["results"][0]["ok"] and sent == [(300, signal.SIGSTOP)])
check("на паузе сборка ждёт 8 ГБ — заголовок говорит, для кого",
      "Для сборки xcodebuild Beta (на паузе) нужно освободить" in dc.space_options()["header"])
dc.throttle_procs = lambda: []
dc._write_atomic(dc.THROTTLE_FILE, json.dumps({"paused": []}))

# --- кризис: в сводке сказано про список, флаг для DiskPulse -------------------------------------
sec = dc.crisis_explain_tick(150 * MB, -8 * GB / 600, procs=[], jobs={}, cwds={}, mem={}, state={}, pressure={})
check("сводка кризиса: флаг space_checklist и строка про список",
      sec["space_checklist"] is True and any("список с галочками" in line for line in sec["lines"]))

# --- off: окно пустое, ничего не ищется -------------------------------------------------------
with open(dc.CONFIG, "w") as fh:
    json.dump({"heuristics": {"space_checklist": "off"}}, fh)
docker_calls.clear()
rep = dc.space_options()
check("off — строк нет, docker не зовётся", rep["items"] == [] and not docker_calls and rep["mode"] == "off")
sec = dc.crisis_explain_tick(150 * MB, -8 * GB / 600, procs=[], jobs={}, cwds={}, mem={}, state={}, pressure={})
check("off — в сводке кризиса флаг выключен", sec["space_checklist"] is False)
os.unlink(dc.CONFIG)

shutil.rmtree(BOX, ignore_errors=True)
sys.exit(check.done())
