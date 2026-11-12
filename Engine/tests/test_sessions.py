# -*- coding: utf-8 -*-
"""Сессии агентов: инвентарь, неактивность, сужение защиты ~/.codex, бэкап,
удаление по согласию (с повторной проверкой) и восстановление.

Песочница: HOME и /private/tmp подменены на папки во $TMPDIR до загрузки
движка, git-репозитории и воркtree настоящие (с локальным «remote»). Часы
сдвинуты вперёд на 3 дня (patch time.time): так файлы фикстур выглядят
нетронутыми трое суток, а их mtime «2036» остаётся будущим. Процессы и
открытые файлы — настоящие (lsof), «живой» процесс — `sleep` с cwd в воркtree.
"""
import json
import re
import os
import shutil
import sqlite3
import stat
import subprocess as sp
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _engine
from _engine import Checks

check = Checks()
probe = _engine.load()
box = os.path.realpath(tempfile.mkdtemp(prefix="diskcare-sessions-", dir=probe.TMPDIR))
HOME = os.path.join(box, "home")
SHARED = os.path.join(box, "tmp")
os.makedirs(HOME)
os.makedirs(SHARED)
_saved = {k: os.environ.get(k) for k in ("HOME", "DISKCARE_SHARED_TMP", "DISKCARE_REMOVED_LOG")}
os.environ.update(HOME=HOME, DISKCARE_SHARED_TMP=SHARED, DISKCARE_REMOVED_LOG=os.path.join(box, "removed.jsonl"))
for k, v in (("GIT_AUTHOR_NAME", "t"), ("GIT_AUTHOR_EMAIL", "t@example.com"),
             ("GIT_COMMITTER_NAME", "t"), ("GIT_COMMITTER_EMAIL", "t@example.com")):
    os.environ[k] = v
try:
    dc = _engine.load()
finally:
    for k, v in _saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
assert dc.HOME == HOME and dc.SHARED_TMP == SHARED, (dc.HOME, dc.SHARED_TMP)
dc.notify = lambda *a, **k: None
dc.SESSION_SHOW_MIN = 0
dc.TMP_SESSION_MIN = 0
MB, DAY, HOUR = dc.MB, dc.DAY, dc.HOUR
BASE = time.time()
LATER = BASE + 3 * DAY
FUTURE = time.mktime((2036, 1, 1, 0, 0, 0, 0, 0, -1))
procs = []


def sh(*args, cwd=None):
    r = sp.run(list(args), cwd=cwd, capture_output=True, text=True)
    assert r.returncode == 0, (args, r.stderr)
    return r.stdout


def write(path, data="x", when=None, size=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"\0" * size if size else data.encode())
    if when:
        os.utime(path, (when, when))


def later():
    return patch("time.time", lambda: LATER)


def by_name(sessions, name):
    return next((s for s in sessions if s["name"] == name), None)


def by_thread(sessions, tid):
    return next((s for s in sessions if s["kind"] == "codex_artifacts" and s.get("thread") == tid), None)


def scan():
    with later():
        dc.reset_probes()
        sessions, sc = dc.scan_sessions(budget=300)
        data = dc.write_sessions(sessions, sc, [])
    return sessions, data


# --- Фикстуры ------------------------------------------------------------------
remote = os.path.join(box, "remote.git")
sh("git", "init", "-q", "--bare", "-b", "main", remote)
repo = os.path.join(HOME, "Developer", "app")
sh("git", "clone", "-q", remote, repo)
sh("git", "-C", repo, "checkout", "-q", "-b", "main")
write(os.path.join(repo, "README.md"), "hello\n")
write(os.path.join(repo, ".gitignore"), "node_modules/\n.env\n")
sh("git", "-C", repo, "add", "-A")
sh("git", "-C", repo, "commit", "-qm", "init")
sh("git", "-C", repo, "push", "-q", "origin", "main")

CX = os.path.join(HOME, ".codex")
WT = {}
for name in ("clean-task", "dirty-task", "unpushed-task", "busy-task"):
    wt = os.path.join(CX, "worktrees", name, "app")
    os.makedirs(os.path.dirname(wt))
    write(os.path.join(os.path.dirname(wt), ".codex-worktree-name"), name)
    sh("git", "-C", repo, "worktree", "add", "-q", "-b", "codex/" + name, wt, "origin/main")
    WT[name] = os.path.realpath(wt)
write(os.path.join(WT["clean-task"], "node_modules", "pkg", "index.js"), "module.exports=1\n", size=64 * 1024)
write(os.path.join(WT["clean-task"], ".env"), "TOKEN=local-only\n")
write(os.path.join(WT["dirty-task"], "README.md"), "changed\n")
write(os.path.join(WT["dirty-task"], "new.txt"), "new\n")
write(os.path.join(WT["unpushed-task"], "feature.txt"), "feature\n")
sh("git", "-C", WT["unpushed-task"], "add", "feature.txt")
sh("git", "-C", WT["unpushed-task"], "commit", "-qm", "local only")
write(os.path.join(SHARED, "app-clean-task.log"), "build log\n")        # привязан к clean-task по имени

# Codex: артефакты треда с mtime в 2036 г., треды в state_5.sqlite, сессии и история
THREAD = "01a16107-8278-75a1-a17b-af13bd654254"
VIS = os.path.join(CX, "visualizations", "2026", "10", "22", THREAD)
write(os.path.join(VIS, "performance-series-1", "take.wav"), size=256 * 1024, when=FUTURE)
write(os.path.join(VIS, "performance-series-1", "summary.json"), '{"ok": true}', when=FUTURE)
os.utime(os.path.join(VIS, "performance-series-1"), (FUTURE, FUTURE))
os.utime(VIS, (FUTURE, FUTURE))
# Codex собирает прямо в артефакты треда: swift build --scratch-path, xcodebuild -derivedDataPath
BUILD_THREAD = "01a176f2-600a-7b40-b40f-101d63b20bbe"
BVIS = os.path.join(CX, "visualizations", "2026", "10", "23", BUILD_THREAD)
write(os.path.join(BVIS, "evidence", "spm-build", "arm64-apple-macosx", "debug", "App.o"), size=96 * 1024, when=FUTURE)
write(os.path.join(BVIS, "evidence", "xcode-build", "info.plist"), "plist", when=FUTURE)
write(os.path.join(BVIS, "evidence", "xcode-build", "Build", "Products", "App"), size=96 * 1024, when=FUTURE)
write(os.path.join(BVIS, "evidence", "dd", "info.plist"), "plist", when=FUTURE)    # dd == DD на APFS
write(os.path.join(BVIS, "evidence", "dd", "Build", "x.o"), size=32 * 1024, when=FUTURE)
write(os.path.join(BVIS, "evidence", "report.md"), "# итог\n", when=FUTURE)
write(os.path.join(CX, "sessions", "2026", "10", "22", "rollout-2026-10-22-" + THREAD + ".jsonl"),
      json.dumps({"type": "session_meta", "payload": {"cwd": "/nowhere"}}) + "\n", when=BASE - 5 * DAY)
write(os.path.join(CX, "thread_history_1.sqlite"), "db")
write(os.path.join(CX, "auth.json"), "{}")
con = sqlite3.connect(os.path.join(CX, "state_5.sqlite"))
con.execute("create table threads (id text primary key, title text, cwd text, updated_at integer, name text)")
con.execute("insert into threads values (?,?,?,?,?)",
            (THREAD, "# Files mentioned by the user:\n\n## My request:\nПроверь звук теста производительности\nи ещё",
             repo, int(BASE - 5 * DAY), ""))
con.execute("insert into threads values (?,?,?,?,?)",
            ("t-clean", "Почистить клиент", WT["clean-task"], int(BASE - 4 * DAY), ""))
con.commit()
con.close()

# Claude: задача blocked с DerivedData в tmp; реестр демона — без живых задач
JOB = os.path.join(HOME, ".claude", "jobs", "abcd1234")
write(os.path.join(JOB, "state.json"), json.dumps({"state": "blocked", "name": "Почини онбординг", "cwd": repo}))
write(os.path.join(JOB, "tmp", "DD", "info.plist"), "plist")
write(os.path.join(JOB, "tmp", "DD", "Build", "Products", "App"), size=128 * 1024)
write(os.path.join(JOB, "tmp", "notes.md"), "заметки\n")
write(os.path.join(HOME, ".claude", "daemon", "roster.json"), json.dumps({"workers": {}}))

# Ничья сборка в /private/tmp
write(os.path.join(SHARED, "orphan-build", "info.plist"), "plist")
write(os.path.join(SHARED, "orphan-build", "Build", "x.o"), size=64 * 1024)

# Живой процесс с cwd в воркtree
procs.append(sp.Popen(["sleep", "600"], cwd=WT["busy-task"]))
time.sleep(0.3)

try:
    # --- Защита ~/.codex ---------------------------------------------------------
    check("selftest: rules pass with the narrowed ~/.codex", dc.safety_selftest() == [])
    for rel in (".codex", ".codex/sessions/2026/10/22/x.jsonl", ".codex/thread_history_1.sqlite",
                ".codex/archived_sessions/x", ".codex/auth.json", ".codex/config.toml", ".codex/logs_2.sqlite",
                ".codex/plugins/x", ".codex/packages/x", ".codex/hooks.json", ".codex/worktrees/clean-task",
                ".codex/worktrees/clean-task/app", ".codex/worktrees/clean-task/app/README.md",
                ".codex/visualizations/2026/10"):
        check(f"never deletable: ~/{rel}", not (dc.permitted(dc.H(rel)) and dc.second_key(dc.H(rel))))
    check("deletable: thread artifacts dir", dc.permitted(VIS) and dc.second_key(VIS))
    check("deletable: node_modules in a Codex worktree",
          dc.permitted(os.path.join(WT["clean-task"], "node_modules")))
    check("worktree_of knows Codex worktrees",
          dc.worktree_of(os.path.join(WT["clean-task"], "node_modules")) == WT["clean-task"])

    # --- mtime из будущего (регрессия: папка была «вечно свежей») -------------------
    fake = SimpleNamespace(st_mtime=FUTURE, st_ctime=BASE - 2 * DAY, st_birthtime=BASE - 2 * DAY)
    check("write_time ignores mtime in 2036, uses ctime", dc.write_time(fake, now=BASE) == BASE - 2 * DAY)
    check("activity_time ignores the future", dc.activity_time(fake, now=BASE) == BASE - 2 * DAY)
    check("nothing sane -> now (keep)", dc.write_time(SimpleNamespace(st_mtime=FUTURE, st_ctime=FUTURE), now=BASE) == BASE)
    act = dc.tree_activity(VIS, now=LATER)
    check("tree_activity of 2036 files is their real write time", act is not None and abs(act - BASE) < 600)
    with later():
        check("recently_written: 2036 mtime is not 'fresh'", dc.recently_written(VIS) is False)
        newest = dc.newest_tree_mtime(VIS)
        check("newest_tree_mtime: not 2036", newest is not None and newest < BASE + 600)

    # --- Инвентарь ---------------------------------------------------------------
    sessions, data = scan()
    names = {s["name"] for s in sessions}
    clean, dirty, unp, busy = (by_name(sessions, n) for n in ("clean-task", "dirty-task", "unpushed-task", "busy-task"))
    art = by_thread(sessions, THREAD)
    bart = by_thread(sessions, BUILD_THREAD)
    job = next((s for s in sessions if s["kind"] == "claude_job"), None)
    orphan = by_name(sessions, "orphan-build")
    check("all fixtures found", None not in (clean, dirty, unp, busy, art, bart, job, orphan))
    paths = [p["path"] for s in sessions for p in s["parts"]] + [q for s in sessions for q in s["paths"]]
    check("~/.codex/sessions and thread_history are never candidates",
          not any(x.startswith(os.path.join(CX, "sessions")) or "thread_history" in x or x.endswith("auth.json")
                  for x in paths))
    check("clean worktree: inactive, all checks green, may go whole",
          clean["inactive"] and clean["can_whole"] and clean["checks"] == {"procs": "ok", "clean": "ok", "pushed": "ok"})
    check("clean worktree: node_modules is a rebuildable cache part",
          any(p["cat"] == "cache" and p["path"].endswith("/node_modules") for p in clean["parts"]) and clean["can_cache"])
    check("clean worktree: title from the Codex thread (read-only sqlite)", clean["title"] == "Почистить клиент")
    check("/tmp file tied to the session by name",
          os.path.join(SHARED, "app-clean-task.log") in clean["paths"])
    check("dirty worktree: cache only, reason '2 незакоммиченных файла'",
          dirty["inactive"] and not dirty["can_whole"] and dirty["checks"]["clean"] == "bad"
          and any(b["code"] == "dirty" and b["n"] == 2 for b in dirty["blockers"])
          and "2 незакоммиченных файла" in (dirty["whole_reason"] or ""))
    check("unpushed HEAD: whole refused, 'коммит не выгружен'",
          not unp["can_whole"] and unp["checks"]["pushed"] == "bad"
          and any(b["code"] == "unpushed" for b in unp["blockers"]))
    check("live process with cwd in worktree: not inactive, not offered",
          busy["checks"]["procs"] == "bad" and not busy["inactive"] and not busy["offered"])
    check("artifacts with 2036 mtime: inactive, data part, title from thread",
          art["inactive"] and art["can_whole"] and art["name"] == "Проверь звук теста производительности")
    check("artifacts: wav has no copy, json does -> 'partial'", art["parts"][0]["copy"] == "partial")
    bcache = sorted(os.path.basename(p["path"]) for p in bart["parts"] if p["cat"] == "cache")
    check("visualizations: spm-build, xcode-build and dd are rebuildable cache parts",
          bcache == ["dd", "spm-build", "xcode-build"] and bart["can_cache"] and bart["inactive"])
    bdata = [p for p in bart["parts"] if p["cat"] == "data"]
    check("visualizations: data part excludes the build caches, report.md copied",
          len(bdata) == 1 and bdata[0]["bytes"] < 64 * 1024 and bdata[0]["copy"] == "full"
          and bart["cache_bytes"] >= 200 * 1024)
    check("blocked Claude job: cache (DD) yes, whole no",
          job["inactive"] and job["can_cache"] and not job["can_whole"]
          and any(b["code"] == "job_open" for b in job["blockers"]) and job["name"] == "Почини онбординг")
    check("job cache part is tmp/DD", [p["path"] for p in job["parts"] if p["cat"] == "cache"]
          == [os.path.join(os.path.realpath(JOB), "tmp", "DD")])
    check("orphan /tmp build: own session, Build is cache",
          orphan["kind"] == "tmp" and orphan["agent"] == ""
          and any(p["cat"] == "cache" and p["path"].endswith("/Build") for p in orphan["parts"]))
    check("real clock: the same artifacts are active (written seconds ago)",
          not dc.scan_sessions(only_ids={art["id"]})[0][0]["inactive"])
    ev = dc.session_event(art)
    check("EVENT line format", ev.startswith("EVENT SESSION: Проверь звук") and f"(id {art['id']})" in ev
          and ("неактивна 72 ч" in ev or "неактивна 71 ч" in ev))
    with later():
        events = dc.announce_sessions(sessions, quiet=True)
        again = dc.announce_sessions(sessions, quiet=True)
    check("events are announced once per fingerprint", events and not again)
    lines = "\n".join(dc.sessions_lines(data))
    check("text report: 'только кэш … целиком нельзя' with the reason",
          "целиком нельзя: 2 незакоммиченных файла" in lines and "коммит не выгружен" in lines)

    # --- Без согласия ничего не удаляется --------------------------------------
    r = dc.session_action(art["id"], "whole", art["fingerprint"], approve=False)
    check("no --approve -> dry run, nothing removed", r.get("dry_run") and os.path.isdir(VIS))
    try:
        dc.session_action(art["id"], "whole", "stale", approve=True)
        check("wrong token refused", False)
    except dc.Refused:
        check("wrong token refused", True)
    with later():
        r = dc.session_action(dirty["id"], "whole", dirty["fingerprint"], approve=True)
    check("dirty worktree 'whole' refused, worktree intact",
          not r["ok"] and "целиком нельзя" in r.get("reason", "") and os.path.isdir(WT["dirty-task"]))

    # --- Неудачный бэкап отменяет удаление -------------------------------------
    ro = os.path.join(box, "ro")
    os.makedirs(ro)
    os.chmod(ro, 0o500)
    saved_root = dc.BACKUP_ROOT
    dc.BACKUP_ROOT = os.path.join(ro, "backups")
    with later():
        r = dc.session_action(art["id"], "whole", art["fingerprint"], approve=True)
    dc.BACKUP_ROOT = saved_root
    os.chmod(ro, 0o700)
    check("backup failure -> nothing deleted", not r["ok"] and "бэкап не удался" in r.get("reason", "")
          and os.path.isfile(os.path.join(VIS, "performance-series-1", "take.wav")))

    # --- TOCTOU: изменилось после показа ---------------------------------------
    sessions, data = scan()
    clean = by_name(sessions, "clean-task")
    write(os.path.join(WT["clean-task"], "late.txt"), "появилось после показа\n")
    with later():
        r = dc.session_action(clean["id"], "whole", clean["fingerprint"], approve=True)
    check("worktree changed after showing -> refused, intact",
          not r["ok"] and any(w in r.get("reason", "") for w in ("git", "изменил", "активност"))
          and os.path.isdir(WT["clean-task"]))
    os.unlink(os.path.join(WT["clean-task"], "late.txt"))
    sessions, data = scan()
    art = by_thread(sessions, THREAD)
    holder = sp.Popen(["sleep", "600"], cwd=os.path.join(VIS, "performance-series-1"))
    procs.append(holder)
    time.sleep(0.3)
    with later():
        r = dc.session_action(art["id"], "whole", art["fingerprint"], approve=True)
    check("process appeared after showing -> refused", not r["ok"] and os.path.isdir(VIS))
    holder.kill()
    holder.wait()
    time.sleep(0.3)

    # --- Кэш задачи: без копии, остальное на месте -----------------------------
    sessions, data = scan()
    job = next(s for s in sessions if s["kind"] == "claude_job")
    with later():
        r = dc.session_action(job["id"], "cache", job["fingerprint"], approve=True)
    check("job cache removed, notes kept", r["ok"] and not os.path.exists(os.path.join(JOB, "tmp", "DD"))
          and os.path.isfile(os.path.join(JOB, "tmp", "notes.md")) and os.path.isfile(os.path.join(JOB, "state.json")))
    found = dc.find_backup(job["id"])
    check("cache backup = manifest only", found and found[1]["action"] == "cache"
          and all(p["copy"] == "none" for p in found[1]["parts"]))

    # --- Сборки Codex в артефактах: кэш без копии, отчёт на месте --------------
    bart = by_thread(data["sessions"], BUILD_THREAD)
    with later():
        r = dc.session_action(bart["id"], "cache", bart["fingerprint"], approve=True)
    check("visualizations cache removed, report kept",
          r["ok"] and not any(os.path.exists(os.path.join(BVIS, "evidence", n)) for n in ("spm-build", "xcode-build", "dd"))
          and os.path.isfile(os.path.join(BVIS, "evidence", "report.md")))
    found = dc.find_backup(bart["id"])
    check("visualizations cache backup = manifest only", found and found[1]["action"] == "cache"
          and all(p["copy"] == "none" for p in found[1]["parts"]))

    # --- Артефакты целиком: текст в бэкап, медиа без копии; restore -------------
    art = by_thread(data["sessions"], THREAD)
    with later():
        r = dc.session_action(art["id"], "whole", art["fingerprint"], approve=True)
    check("artifacts removed after backup", r["ok"] and not os.path.exists(VIS) and r["backups"])
    d, m = dc.find_backup(art["id"])
    files = {f["rel"]: f for f in m["parts"][0]["files"]}
    check("manifest: sha256 for small files, json archived, wav listed without copy",
          files["performance-series-1/summary.json"].get("archived")
          and "sha256" in files["performance-series-1/summary.json"]
          and not files["performance-series-1/take.wav"].get("archived"))
    out = dc.restore_session(art["id"], dry_run=True)
    check("restore --dry-run changes nothing", out["dry_run"] and not os.path.exists(VIS))
    out = dc.restore_session(art["id"])
    check("restore brings back the text artifacts",
          open(os.path.join(VIS, "performance-series-1", "summary.json")).read() == '{"ok": true}')
    check("restore reports the wav as 'no copy'", any(x.endswith("take.wav") for x in out["no_copy"]))
    check("journal records removals (paths, no commands)", os.path.exists(os.path.join(box, "removed.jsonl"))
          and "session_act" in open(os.path.join(box, "removed.jsonl")).read())

    # --- Воркtree целиком: git worktree remove, .env в бэкап; restore ----------
    sessions, data = scan()
    clean = by_name(sessions, "clean-task")
    check("clean worktree offered whole again", clean["can_whole"])
    with later():
        r = dc.session_action(clean["id"], "whole", clean["fingerprint"], approve=True)
    check("worktree removed via git (no --force), /tmp part too", r["ok"] and not os.path.exists(WT["clean-task"])
          and not os.path.exists(os.path.join(SHARED, "app-clean-task.log")))
    check("branch kept in the repo", "codex/clean-task" in sh("git", "-C", repo, "branch", "--list", "codex/clean-task"))
    d, m = dc.find_backup(clean["id"])
    check("worktree backup: manifest + untracked tar with .env", m["git"]["head"] and m["git"]["untracked"] >= 1
          and os.path.exists(os.path.join(d, "untracked.tar.gz")))
    out = dc.restore_session(clean["id"])
    check("restore: worktree is back with .env", os.path.isfile(os.path.join(WT["clean-task"], "README.md"))
          and open(os.path.join(WT["clean-task"], ".env")).read() == "TOKEN=local-only\n")

    # --- Все сессии агента целиком: только чистые и выгруженные -----------------
    sessions, data = scan()
    clean = by_name(sessions, "clean-task")
    who = clean.get("agent_id")
    with later():
        would = dc.session_action("all", "whole", data["scan_id"], dry_run=True, agent=who)
    paths = [w["path"] for w in would.get("would", [])]
    check("all whole --agent (dry): clean worktree in, dirty/unpushed out",
          bool(who) and dc.short(WT["clean-task"]) in paths
          and not any(dc.short(WT[n]) in paths for n in ("dirty-task", "unpushed-task")))
    with later():
        r = dc.session_action("all", "whole", data["scan_id"], approve=True, agent=who)
    check("all whole --agent: clean worktree removed, dirty and unpushed kept",
          r["ok"] and r.get("removed", 0) >= 1 and not os.path.exists(WT["clean-task"])
          and os.path.exists(WT["dirty-task"]) and os.path.exists(WT["unpushed-task"]))
    check("all whole --agent: backup made", dc.find_backup(clean["id"])[1].get("git", {}).get("head"))
    dc.restore_session(clean["id"])
    check("all whole: restore brings the worktree back", os.path.isfile(os.path.join(WT["clean-task"], "README.md")))

    # --- Кэш у всех, оставить, закрепить ----------------------------------------
    sessions, data = scan()
    try:
        dc.session_action("all", "cache", "old-scan", approve=True)
        check("all: stale scan id refused", False)
    except dc.Refused:
        check("all: stale scan id refused", True)
    orphan = by_name(sessions, "orphan-build")
    with later():
        r = dc.session_action("all", "cache", data["scan_id"], approve=True)
    check("all: orphan /tmp build parts removed", r["ok"] and not os.path.exists(os.path.join(SHARED, "orphan-build", "Build")))
    sessions, data = scan()
    unp = by_name(sessions, "unpushed-task")
    r = dc.session_action(unp["id"], "keep", unp["fingerprint"], approve=True)
    sessions, data = scan()
    check("keep: not offered until it changes", not by_name(sessions, "unpushed-task")["offered"])
    dirty = by_name(sessions, "dirty-task")
    r = dc.session_action(dirty["id"], "pin", dirty["fingerprint"], approve=True)
    cfg = json.load(open(dc.CONFIG))
    check("pin: path goes to config.json pin", WT["dirty-task"] in cfg.get("pin", []))
    dc2 = None
    os.environ.update(HOME=HOME, DISKCARE_SHARED_TMP=SHARED, DISKCARE_STATE_DIR=dc.STATE_DIR)
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("diskcare_pin", _engine.ENGINE)
        dc2 = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(dc2)
    finally:
        for k, v in _saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    check("pinned worktree is protected", not dc2.permitted(os.path.join(WT["dirty-task"], "node_modules")))

    # --- Контекст: что это была за работа ----------------------------------------
    check("context: paths dropped, secrets masked, tags removed",
          dc.context_text("/Users/me/Desktop/app <command-name>x</command-name> Почини вход, ключ " + "sk-" + "abcdefghijklmnop1234 и /Users/me/a/b.swift")
          == "Почини вход, ключ ••• и b.swift")
    check("context: slug title humanized", dc.humanize_slug("notch-panel-resize") == "Notch panel resize"
          and dc.humanize_slug("Уже фраза") == "Уже фраза")
    CP = os.path.join(HOME, ".claude", "projects")
    own_wt = os.path.join(HOME, "Developer", "app", ".claude", "worktrees", "wt-own")
    lines = [
        {"type": "user", "isMeta": True, "message": {"role": "user", "content": "<local-command-caveat>x</local-command-caveat>"}},
        {"type": "user", "cwd": HOME, "message": {"role": "user", "content": HOME + "/Developer/app Сделай поиск по истории, token: hunter2"}},
        {"type": "user", "cwd": HOME, "toolUseResult": {}, "message": {"role": "user", "content": [{"type": "tool_result"}]}},
        {"type": "ai-title", "aiTitle": "history-search"},
        {"type": "last-prompt", "lastPrompt": "Сделай поле поиска поменьше"},
        {"type": "last-prompt", "lastPrompt": "! git status"},
    ]
    own_file = os.path.join(CP, re.sub(r"[^A-Za-z0-9]", "-", HOME), "11111111-aaaa.jsonl")
    write(own_file, "\n".join(json.dumps(x, ensure_ascii=False) for x in lines) + "\n")
    got = dc.transcript_context(own_file)
    check("transcript: first real prompt, ai title, last non-shell prompt",
          got.get("ai") == "history-search" and got.get("last") == "Сделай поле поиска поменьше"
          and got.get("first", "").endswith("token: hunter2"))
    # Общая сессия ходила по трём воркtree, своя (субагент) — только по одному
    hub = os.path.join(CP, "-hub", "22222222-bbbb.jsonl")
    write(hub, "\n".join(json.dumps({"type": "user", "cwd": os.path.join(HOME, "Developer", "app", ".claude", "worktrees", n),
                                     "message": {"role": "user", "content": "Интеграция всего"}})
                         for n in ("wt-own", "wt-b", "wt-c")) + "\n" + json.dumps({"type": "ai-title", "aiTitle": "Integrate all"}) + "\n")
    sub = os.path.join(CP, "-hub", "22222222-bbbb", "subagents", "agent-1.jsonl")
    write(sub, json.dumps({"type": "user", "cwd": own_wt, "message": {"role": "user", "content": "Добавь кнопку экспорта в настройки"}}) + "\n")
    with later():
        sc = dc.SessionScan(budget=60)
        own, shared = sc.worktree_transcripts(own_wt)
        check("index: subagent transcript is own, hub transcript is shared", own == [sub] and shared == [hub])
        fake = {"agent": "Claude", "kind": "claude_worktree", "name": "wt-own"}
        dc.session_context(sc, fake, folder=own_wt)
        check("worktree context from its own (subagent) session",
              fake["context"]["title"] == "Добавь кнопку экспорта в настройки" and not fake["context"].get("parent"))
        lonely = {"agent": "Claude", "kind": "claude_worktree", "name": "wt-b"}
        dc.session_context(sc, lonely, folder=os.path.join(HOME, "Developer", "app", ".claude", "worktrees", "wt-b"))
        check("worktree led only by a shared session: no task, only parent",
              lonely["context"]["title"] == "" and lonely["context"]["task"] == ""
              and lonely["context"].get("parent") == "Integrate all")
    check("index cache written and reused", os.path.isfile(dc.TRANSCRIPT_CWDS)
          and own_file in json.load(open(dc.TRANSCRIPT_CWDS))["files"])
    sessions_c, _ = scan()
    cx = by_name(sessions_c, "clean-task")
    up = by_name(sessions_c, "unpushed-task")
    check("codex worktree: thread title, no own commits", cx and cx["context"]["title"] == "Почистить клиент"
          and cx["context"]["own_commits"] == 0)
    check("unpushed worktree lists its own commit", up and up["context"]["commits"] == ["local only"])

    # --- Бэкапы: хранение и учёт ------------------------------------------------
    old = os.path.join(dc.BACKUP_ROOT, "2000-01-01", "xa-old")
    write(os.path.join(old, "manifest.json"), "{}")
    removed = dc.prune_backups()
    check("old backups pruned, fresh kept", removed == ["2000-01-01"] and dc.find_backup(art["id"]))
    manual = os.path.join(dc.BACKUP_ROOT, "2000-01-01-manual", "manual-backup")
    write(os.path.join(manual, "manifest.json"), "{}")
    check("manual backups are outside automatic pruning", not dc.prune_backups() and os.path.isdir(manual))
    summary = dc.backups_summary()
    check("manual backup size is reported", summary["manual_count"] == 1 and summary["manual_bytes"] > 0)
    check("backups counted in used space", summary["bytes"] > 0 and summary["count"] >= 3)

    # --- Настройки ---------------------------------------------------------------
    for bad in ({"session_idle_hours": 0}, {"session_idle_hours": "24"}, {"backup_days": True},
                {"backup_untracked_mb": -1}):
        with open(dc.CONFIG, "w") as fh:
            json.dump(bad, fh)
        check(f"invalid config {bad} -> config invalid", dc.load_config().get("invalid"))
    with open(dc.CONFIG, "w") as fh:
        json.dump({"session_idle_hours": 48, "backup_days": 7}, fh)
    check("valid session settings accepted", not dc.load_config().get("invalid"))
finally:
    for pr in procs:
        try:
            pr.kill()
            pr.wait()
        except Exception:
            pass
    shutil.rmtree(box, ignore_errors=True)

sys.exit(check.done())
