#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Вытеснение пересобираемого по давлению на диск: постоянный лёгкий процесс.

Зачем. Тик launchd раз в 5 минут (Background QoS) и пороги в часах не успевают за
сборками агентов: 31.10 место упало с 9,8 до 2,2 ГБ за 6 минут, аварийная чистка
пришла через 7 минут после 3 ГБ и не удалила ничего. Здесь:

  * statvfs раз в TICK секунд и скорость падения за последние минуты (Trend);
  * реестр всего пересобираемого с последней РЕАЛЬНОЙ записью в содержимое (registry);
  * лесенка: чем меньше места, тем короче нужная тишина (required_idle);
  * самое давно не тронутое уходит первым, пока не достигнута цель (run_pass);
  * удаление в два шага: rename в корзину, проверка снаружи, потом удаление (evict);
  * очередь сборок раньше и по прогнозу (diskcare.throttle_tick, eta_s);
  * одно уведомление человеку, когда автоматика исчерпана (escalate).

Режимы — config.json → heuristics.pressure_evict: off / shadow (по умолчанию) / on.
В shadow решения пишутся в журнал, не удаляется и не приостанавливается ничего.

Что никогда не берём: реестр не умеет перечислять исходники, данные, сессии агентов,
node_modules, Docker, загрузки. И сверх того каждый путь проходит permitted() и
second_key() движка: его защиты здесь не ослабляются, а только используются.
Сеть не используется. Только стандартная библиотека.
"""
import errno
import json
import os
import re
import signal
import stat
import sys
import threading
import time
from collections import namedtuple

GB = 1024 ** 3
MB = 1024 ** 2

TICK = 12                       # с между замерами statvfs
TREND_WINDOW = 180              # с: окно скорости падения
TREND_MIN_SPAN = 30             # с: короче — скорости ещё нет
WAKE_GAP = 90                   # с: разрыв между замерами больше — был сон, тренд заново
JUMP_UP = 256 * MB              # скачок вверх — не тренд
MIN_FALL = 1 * MB               # байт/с: медленнее — считаем, что не падает
ETA_URGENT = 15 * 60            # с до нуля: аварийная ступень
ETA_IDLE = 20 * 60              # тишина на аварийной ступени
TARGET_GB = 15                  # цель обычной ступени
STALE_GOAL_GB = 20              # очень старое (6+ ч) уходит и до этого уровня
STALE_IDLE = 6 * 3600
MIN_FREE_GB = 10                # ниже этого при исчерпанной автоматике — эскалация
PAUSED_JOB_GB = 5               # сборки задач на паузе — только ниже этого
WEAK_HOLD_GB = 8                # sourcekit-lsp без записи не мешает ниже этого
# (ГБ свободного, тишина в секундах). Начальный вариант из ТЗ; по кривой 8 дней:
# ниже 12 ГБ машина была 38% времени, ниже 8 — 14%, ниже 5 — 5%, поэтому 6 ч/1 ч
# дают тихую фоновую работу, а частая уборка начинается только ниже 8 ГБ.
LADDER = ((5, 10 * 60), (8, 20 * 60), (12, 3600), (20, 6 * 3600))
SCAN_LIMIT = 500_000            # записей на кандидата
SCAN_SECONDS = 8.0              # с на кандидата
PASS_BUDGET = 120.0             # с на весь проход
PURGE_BUDGET = 60.0             # с на удаление одного кандидата; остаток — следующим проходом
SETTLE = 1.0                    # с между rename и повторной проверкой
TRASH_WRITE_SLACK = 2           # с: mtime новее rename минус это — кто-то пишет в корзину
TASK_END_IDLE = 120             # с: хук конца задачи берёт сборку, молчащую столько
SHADOW_LIMIT_ITEMS = 40
RESERVE_BYTES = 256 * 1024      # запас на описание корзины у самого нуля
MIN_EVICT = 50 * MB             # меньше не берём: не поможет, а пересобирать придётся
# Файлы, которые трогают и без сборки: открытие проекта, индексатор, проверка кэша модулей.
NOISE_NAMES = {"info.plist", "CACHEDIR.TAG", "Session.modulevalidation", ".DS_Store", ".lock", "modules.timestamp"}
# Метки сборки: дешёвый сигнал, когда полный обход не укладывается в бюджет.
MARKER_GLOBS = ("build.db", "*/build.db", "*/*/build.db", "*/description.json", "workspace-state.json",
                "Logs/Build", "Build/Intermediates.noindex/XCBuildData/build.db")
# Редактор: держит файлы индекса, сборкой не является. Смотрим только имя исполняемого файла:
# «swift-build --path …/sourcekit-lsp» — сборка, а не редактор. 31.10 папку держал процесс с
# именем просто SourceKit, без sourcekit-lsp.
EDITOR_EXE_RX = re.compile(r"^(sourcekit[-\w.]*|clangd)$", re.I)
SILENCE_LIVE = 30 * 60          # живой, тёплый или неизвестный владелец: меньше — не брать ни в каком режиме
SILENCE_UNOWNED = 20 * 60       # владельца не видно: ручная практика 8 дней
SILENCE_FINISHED = 10 * 60      # задача закончена и её процесса нет
SIGNAL_WINDOW = 24 * 3600       # следов дольше этого нет — сессия мёртвая
SIGNAL_SCAN_SECONDS = 2.0
SIGNAL_SCAN_FILES = 4000
# Минут до пересборки — только чтобы при равной тишине брать то, что дешевле вернуть.
REBUILD_MINUTES = {"remotion": 1, "ktrace": 0, "tmp_build": 3, "job_build": 3, "tmp_pkgs": 2, "job_pkgs": 2,
                   "worktree_build": 4, "checkout_build": 5, "codex_artifact": 4, "derived": 8}

Candidate = namedtuple("Candidate", "kind root paths checkout tier job")
Scan = namedtuple("Scan", "newest complete by_markers")


# --- Когда и сколько ---------------------------------------------------------------

def ladder_from(cfg):
    """Лесенка из config.json или по умолчанию; кривая запись — по умолчанию."""
    raw = cfg.get("pressure_ladder")
    try:
        steps = sorted((float(g), int(float(m) * 60)) for g, m in raw)
        if steps and all(g > 0 and m >= 60 for g, m in steps):
            return tuple(steps)
    except (TypeError, ValueError):
        pass
    return LADDER


def target_from(cfg):
    v = cfg.get("pressure_target_gb")
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and 5 <= v <= 100 else float(TARGET_GB)


def required_idle(free, eta_s, ladder=LADDER):
    """Сколько секунд тишины достаточно сейчас; None — давления нет."""
    need = next((idle for gb, idle in ladder if free < gb * GB), None)
    if eta_s is not None and eta_s < ETA_URGENT:
        need = ETA_IDLE if need is None else min(need, ETA_IDLE)
    return need


def heavy_interval(free, eta_s):
    """Как часто можно делать тяжёлый проход (ps, lsof, обход)."""
    if free < 8 * GB or (eta_s is not None and eta_s < ETA_URGENT):
        return 20
    return 120 if free < 12 * GB else 600


class Trend:
    """Скорость по замерам statvfs. Время — монотонное: сон и переводы часов не считаются."""

    def __init__(self):
        self.samples = []

    def add(self, mono, free):
        if self.samples and (mono - self.samples[-1][0] > WAKE_GAP or free - self.samples[-1][1] >= JUMP_UP):
            self.samples = []
        self.samples.append((mono, free))
        self.samples = [s for s in self.samples if mono - s[0] <= TREND_WINDOW]

    def rate(self):
        """Байт/с (минус — падает) или None."""
        pts = self.samples
        if len(pts) < 3 or pts[-1][0] - pts[0][0] < TREND_MIN_SPAN:
            return None
        n = len(pts)
        mt = sum(p[0] for p in pts) / n
        mf = sum(p[1] for p in pts) / n
        den = sum((p[0] - mt) ** 2 for p in pts)
        return sum((p[0] - mt) * (p[1] - mf) for p in pts) / den if den > 0 else None

    def eta(self, free):
        """Секунд до нуля или None."""
        r = self.rate()
        return free / -r if r is not None and r < -MIN_FALL else None


# --- Активность: только реальные записи в содержимое ----------------------------------

def content_time(dc, st, now):
    """mtime с защитой от будущего и время создания файла (копия со старым mtime — свежая)."""
    t = dc.write_time(st, now)
    birth = getattr(st, "st_birthtime", None)
    if birth is not None and t < birth <= now + dc.FUTURE_SLACK:
        t = birth
    return t


def scan_activity(dc, paths, now, seconds=SCAN_SECONDS, limit=SCAN_LIMIT):
    """Новейшая запись в файлы под paths. Каталоги и NOISE_NAMES не в счёт: каталог меняется
    и от удаления, а метаданные (info.plist, CACHEDIR.TAG, Session.modulevalidation) трогают
    без всякой сборки. Не уложились в бюджет — complete=False, смотрим ещё метки сборки."""
    newest, seen = None, 0
    deadline = time.monotonic() + seconds
    stack = list(paths)
    complete = True
    by_root = []
    for root in paths:
        try:
            st = os.lstat(root)
        except OSError:
            continue
        by_root.append(content_time(dc, st, now))
        if not os.path.isdir(root) or os.path.islink(root):
            stack.remove(root)
            newest = max(newest or 0, by_root[-1])
    while stack and complete:
        cur = stack.pop()
        try:
            it = os.scandir(cur)
        except OSError:
            continue   # исчез во время обхода или нет прав на служебный подкаталог
        with it:
            for e in it:
                seen += 1
                if seen >= limit or time.monotonic() >= deadline:
                    complete = False
                    break
                try:
                    st = e.stat(follow_symlinks=False)
                except OSError:
                    continue
                if stat.S_ISDIR(st.st_mode):
                    stack.append(e.path)
                elif e.name not in NOISE_NAMES:
                    t = content_time(dc, st, now)
                    newest = t if newest is None or t > newest else newest
    if newest is None and complete:
        newest = max(by_root) if by_root else None
    if complete:
        return Scan(newest, True, False)
    import glob
    marks = []
    for root in paths:
        for rel in MARKER_GLOBS:
            for p in glob.glob(os.path.join(glob.escape(root), rel)):
                try:
                    marks.append(content_time(dc, os.lstat(p), now))
                except OSError:
                    pass
    if not marks:
        return Scan(newest, False, False)
    return Scan(max(marks + ([newest] if newest else [])), False, True)


# --- Реестр ---------------------------------------------------------------------------

def _names(path):
    try:
        return set(os.listdir(path))
    except OSError:
        return None


def _is_pkg_store(dc, names):
    return bool(names) and {"checkouts", "repositories"} <= names \
        and not any(m in names for m in dc.SOURCE_MARKERS)


def _is_job_build(dc, names):
    if not names or any(m in names for m in dc.SOURCE_MARKERS):
        return False
    return bool(dc._build_root_kind(names)) or bool(names & {"arm64-apple-macosx", "x86_64-apple-macosx", "debug", "release"})


def _job_tier(dc, job):
    """1 — задача закончена (кэш сборки пересоберётся, даже если сессия открыта и ждёт);
    2 — working/blocked/неизвестно."""
    state = job.get("state")
    return 1 if isinstance(state, str) and state.lower() in dc.TERMINAL_STATES else 2


def _inside(path, root):
    return path == root or path.startswith(root.rstrip("/") + "/")


def registry(dc, jobs=None):
    """Все пересобираемые объекты, какие движок умеет называть, без обхода содержимого.
    Сюда не попадёт ничего вне этого перечня; прежде чем вернуть, путь проверен двумя ключами."""
    import glob
    jobs = jobs if jobs is not None else dc.load_jobs()
    paused_roots = []
    for jid, job in jobs.items():
        if _job_tier(dc, job) == 2:
            for key in ("worktree", "cwd"):
                if job.get(key):
                    paused_roots.append((os.path.realpath(job[key]), jid))
    out = []

    def ok(*paths):
        return bool(paths) and all(dc.permitted(p) and dc.second_key(p) for p in paths)

    # .build воркtree и чекаутов
    checkouts = list(dc.spm_checkouts())
    for wt in glob.glob(os.path.join(glob.escape(dc.CODEX_WT), "*", "*")):
        checkouts.append((os.path.realpath(wt), os.path.basename(wt)))
    seen = set()
    for root, _label in checkouts:
        if root in seen:
            continue
        seen.add(root)
        # Задача на паузе работает в этом чекауте (воркtree внутри него — отдельные чекауты).
        owner = next((jid for r, jid in paused_roots
                      if _inside(r, root) and "/.claude/worktrees/" not in r[len(root):]), None)
        tier = 2 if owner else 1
        for scratch in dc.spm_scratch_dirs(root):
            if ok(scratch):      # воркtree: .build целиком
                out.append(Candidate("worktree_build", scratch, [scratch], root, tier, owner))
                continue
            parts = [p for p in dc.tmp_build_parts(scratch)
                     if not os.path.islink(p) and dc.permitted(p) and dc.second_key(p)]
            if parts:            # основной чекаут: только пересобираемые части
                out.append(Candidate("checkout_build", scratch, parts, root, tier, owner))
    # сборки в tmp задач
    for jid, job in jobs.items():
        if jid in dc.PIN_JOBS or job.get("dir") == dc.CURRENT_JOB:
            continue
        tmp = os.path.join(job["dir"], "tmp")
        for name in sorted(_names(tmp) or ()):
            path = os.path.join(tmp, name)
            if os.path.islink(path) or not os.path.isdir(path):
                continue
            names = _names(path)
            kind = "job_pkgs" if _is_pkg_store(dc, names) else "job_build" if _is_job_build(dc, names) else None
            if kind and ok(path):
                out.append(Candidate(kind, path, [path], None, _job_tier(dc, job), jid))
    # /private/tmp
    for top in dc._own_tmp_dirs(dc.SHARED_TMP):
        names = _names(top)
        if _is_pkg_store(dc, names) and ok(top):
            out.append(Candidate("tmp_pkgs", top, [top], None, 1, None))
            continue
        roots = [top] if dc.is_tmp_build_root(top) else [s for s in dc._own_tmp_dirs(top) if dc.is_tmp_build_root(s)]
        for root in roots:
            parts = [p for p in dc.tmp_build_parts(root) if not os.path.islink(p) and dc.permitted(p) and dc.second_key(p)]
            if parts:
                out.append(Candidate("tmp_build", root, parts, None, 1, None))
    # Сборки в артефактах тредов Codex (сами файлы треда не берём, node_modules — тоже)
    for thread in glob.glob(os.path.join(glob.escape(dc.CODEX_VIS), "*", "*", "*", "*")):
        for path in dc.artifact_caches(thread):
            if os.path.basename(path).lower() != "node_modules" and ok(path):
                out.append(Candidate("codex_artifact", path, [path], None, 1, None))
    # DerivedData
    for d in dc.derived_projects():
        if ok(d["path"]):
            ws = d.get("ws")
            out.append(Candidate("derived", d["path"], [d["path"]], os.path.dirname(ws) if ws else None, 1, None))
    # $TMPDIR: рендеры Remotion (самый свежий остаётся) и трассы Instruments
    bundles = glob.glob(os.path.join(glob.escape(dc.TMPDIR), "remotion-webpack-bundle-*")) \
        + glob.glob(os.path.join(glob.escape(dc.TMPDIR), "remotion-v*-assets*"))
    def mtime(p):
        try:
            return dc.write_time(os.lstat(p))
        except OSError:
            return 0
    for family in ("remotion-webpack-bundle-", "remotion-v"):
        group = sorted((p for p in bundles if os.path.basename(p).startswith(family)), key=mtime)
        for p in group[:-1]:
            if ok(p):
                out.append(Candidate("remotion", p, [p], None, 1, None))
    for p in glob.glob(os.path.join(glob.escape(dc.TMPDIR), "instruments*.ktrace")):
        if ok(p):
            out.append(Candidate("ktrace", p, [p], None, 1, None))
    return out


def declined_reason(dc, cand, declined, now):
    """Действующий отказ на этот объект: тот же путь (или часть его) и тот же inode."""
    for path, entry in (declined or {}).items():
        if not isinstance(entry, dict) or not dc.decline_active(entry, now):
            continue
        if path == cand.root or path in cand.paths or _inside(cand.root, path):
            try:
                ident = list(dc.identity(os.lstat(path)))
            except OSError:
                continue
            if entry.get("identity") and list(entry["identity"]) != ident:
                continue   # на этом месте уже другой объект
            who = "человек" if entry.get("by") == "human" else "агент" if entry.get("by") == "agent" else "неизвестно кто"
            return f"отказ ({who}) действует"
    return None


def is_editor_cmd(cmd):
    exe = (cmd or "").split(" ", 1)[0].rsplit("/", 1)[-1]
    return bool(EDITOR_EXE_RX.match(exe))


def _strong(live, pids, weak_ok):
    """Есть ли среди держащих настоящий владелец. Неизвестный процесс — настоящий."""
    if not weak_ok:
        return bool(pids)
    by_pid = getattr(live, "by_pid", None) or {p[0]: p for p in live.procs}
    return any(not (pid in by_pid and is_editor_cmd(by_pid[pid][3])) for pid in pids)


def editor_only(live, cand):
    """Держат только редактор (и держат вообще)."""
    pids = set()
    for path in cand.paths + [cand.root]:
        pids |= live.holders(path)
    return bool(pids) and not _strong(live, pids, True)


def busy_reason(dc, live, cand, free, builds, force_weak=False):
    """Занят ли кандидат. Процесс сборки, cwd, аргументы, открытые файлы — занято всегда.
    Только редактор при малом месте или в кризисе — не занято (запись проверена отдельно)."""
    if not live.ps_ok or not live.lsof_ok:
        return "не удалось проверить процессы"
    weak_ok = force_weak or free < WEAK_HOLD_GB * GB

    def strong(pids):
        return _strong(live, pids, weak_ok)

    for path in cand.paths + [cand.root]:
        if dc.arm_busy(live, path):
            return "папка живой задачи ARM"
        if strong(live.holders(path)):
            return "открыт живым процессом"
        real = os.path.realpath(path)
        if strong(live.mentioning(real)) or strong(live.mentioning(path)):
            return "упомянут в команде живого процесса"
    if cand.checkout and dc.build_in_checkout(builds, cand.checkout):
        return "в каталоге идёт сборка"
    if cand.kind == "tmp_build" and os.path.dirname(cand.root) != dc.SHARED_TMP \
            and dc._build_runs_in(builds, os.path.dirname(cand.root)):
        return "в папке сборки идёт сборка"
    return None


# --- Владелец ------------------------------------------------------------------------------

def session_signals(dc, now, live):
    """Следы сессий снимком, один раз: {"cwds": {папка: время}, "complete", "agents": {cwd}, "n": живых}.
    Сюда входят транскрипты субагентов: индекс тёплых сессий их не видит, а субагент в своём
    воркtree — это ровно тот случай, когда сборка шла 10 минут назад (31.10, 17:49)."""
    idx = dc.warm_sessions()
    cwds = dict((idx or {}).get("cwds") or {})
    complete = bool((idx or {}).get("complete"))
    deadline = time.monotonic() + SIGNAL_SCAN_SECONDS
    seen = 0
    try:
        for cur, dirs, files in os.walk(dc.CLAUDE_PROJECTS):
            if cur.count("/") - dc.CLAUDE_PROJECTS.count("/") > 3:
                dirs[:] = []
            if os.path.basename(cur) != "subagents":
                continue
            for name in files:
                seen += 1
                if seen > SIGNAL_SCAN_FILES or time.monotonic() > deadline:
                    complete = False
                    raise StopIteration
                if not name.endswith(".jsonl"):
                    continue
                p = os.path.join(cur, name)
                try:
                    ts = os.stat(p).st_mtime
                except OSError:
                    continue
                if now - ts > SIGNAL_WINDOW:
                    continue
                cwd = dc._session_cwd(p, codex=False)
                if cwd:
                    cwds[cwd] = max(ts, cwds.get(cwd, 0))
    except StopIteration:
        pass
    except OSError:
        complete = False
    agents = {p[0]: p[3] for p in live.procs if p[0] not in getattr(live, "own", ()) and AGENT_RX.search(p[3])}
    cwd_map = dc.process_cwds(list(agents)) if agents else {}
    live_cwds = {os.path.realpath(c) for c in cwd_map.values() if c}
    return {"cwds": {os.path.realpath(k): v for k, v in cwds.items()}, "complete": complete, "agents": live_cwds, "n": len(agents)}


AGENT_RX = re.compile(r"(^|/)(claude|codex)(\s|$)")


def _nested_worktree(root, path):
    return "/.claude/worktrees/" in path[len(root):]


def owner_of(dc, cand, signals, jobs, now):
    """(finished | dead | warm | paused | live | unknown, почему). Неизвестное — не мёртвое."""
    if cand.job:
        job = jobs.get(cand.job) or {}
        if cand.tier == 2:
            return "paused", f"задача {job.get('state') or 'без статуса'}"
        if job.get("alive"):
            return "warm", "задача done, сессия открыта"
        return "finished", "задача закончена"
    if cand.kind in ("remotion", "ktrace"):
        return "dead", "остаток рендера или трассы"
    home = cand.checkout
    # /tmp: своего чекаута нет, владелец — тот, кто там работал.
    root = home or cand.root
    if any(a == root or (_inside(a, root) and not _nested_worktree(root, a)) for a in signals["agents"]):
        return "live", "агент работает в этой папке"
    newest = None
    for cwd, ts in signals["cwds"].items():
        if (cwd == root or _inside(cwd, root)) and not _nested_worktree(root, cwd):
            newest = max(newest or 0, ts)
    if home and os.path.isdir(home):
        # Только git: mtime самой папки меняется и от нашего же переноса .build.
        g = dc.git_dir(home)
        for rel in ("index", "HEAD", os.path.join("logs", "HEAD")):
            try:
                newest = max(newest or 0, os.path.getmtime(os.path.join(g, rel))) if g else newest
            except OSError:
                pass
    if newest is not None and now - newest < SILENCE_LIVE:
        return "live", f"следы работы {dc.age(now - newest)} назад"
    if not home and cand.kind != "derived":
        return ("warm", "следы сессии") if newest else ("unknown", "чья папка, не видно")
    if not signals["complete"]:
        return "unknown", "следы сессий прочитаны не все"
    if newest is not None and now - newest < SIGNAL_WINDOW:
        return "warm", f"следы работы {dc.age(now - newest)} назад"
    return ("dead", "следов больше суток") if home else ("unknown", "проект неизвестен")


def silence_floor(owner):
    if owner == "finished":
        return SILENCE_FINISHED
    return SILENCE_UNOWNED if owner == "dead" else SILENCE_LIVE


# --- Вопрос человеку о сборках живых владельцев ---------------------------------------------
# 02.11 место трижды падало до 2,7 ГБ: всё крупное принадлежало живым задачам, и движок молча
# их пропускал (blockers), а спрашивал человека руками дежурный. Здесь движок спрашивает сам:
# пересобираемое (.build воркtree, кэш сборки в tmp задачи, DerivedData, общие папки сборок в
# /tmp), без записи час, без открытых файлов кроме редактора, без процесса, который его называет.
# Владелец назван явно: задача Claude (id, название, состояние), процесс claude в этой папке,
# ветка с невыгруженными коммитами. Удаляет только «да» человека — через decide и все проверки
# движка заново. Режим — heuristics.ask_live_builds: off / shadow / on (по умолчанию: спрашивать
# не значит удалять).

ASK_LIVE_IDLE = 60 * 60         # с без записи
ASK_LIVE_FREE_GB = 8            # спрашивать ниже этого (или в кризисе)
ASK_EVERY = 5 * 60              # с между поисками из постоянного процесса
ASK_REF_TAIL = 256 * 1024       # байт хвоста state.json и транскрипта задачи: ссылка на общую папку
ASK_LIVE_KINDS = {"worktree_build", "checkout_build", "job_build", "job_pkgs", "derived", "tmp_pkgs", "tmp_build"}
ASK_KIND_TEXT = {"worktree_build": "Сборка SwiftPM (.build) воркtree", "checkout_build": "Части сборки .build",
                 "job_build": "Кэш сборки в tmp задачи", "job_pkgs": "Пакеты SwiftPM в tmp задачи",
                 "derived": "Сборка Xcode (DerivedData)", "tmp_pkgs": "Общие пакеты SwiftPM во временной папке",
                 "tmp_build": "Сборка во временной папке"}


def ask_mode(dc):
    return dc.heuristic_mode("ask_live_builds", dc.load_config())


def crisis_now(dc, now=None):
    """Идёт ли кризисный эпизод по статусу постоянного процесса (свежему, не старше 2 мин)."""
    data = dc._read_json(os.path.join(dc.STATE_DIR, "pressure.json"), {})
    if not isinstance(data, dict):
        return False
    c = data.get("crisis")
    now = now if now is not None else time.time()
    return bool(isinstance(c, dict) and c.get("active") and now - (data.get("updated_epoch") or 0) <= 120)


def ask_due(dc, free, crisis=False):
    return bool(crisis or (free is not None and free < ASK_LIVE_FREE_GB * GB) or crisis_now(dc))


def _needles(path):
    out = [path]
    for real, alias in (("/private/tmp/", "/tmp/"), ("/private/var/", "/var/")):
        if path.startswith(real):
            out.append(alias + path[len(real):])
    return [re.compile(re.escape(n) + r"(?![\w.-])") for n in out]


def _tail(path, limit=ASK_REF_TAIL):
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - limit))
            return fh.read().decode("utf-8", "replace")
    except OSError:
        return ""


def job_mentions(dc, job, path):
    """Задача ссылается на папку: в своём state.json или хвосте транскрипта своей сессии."""
    import glob
    rx = _needles(path)
    files = [os.path.join(job.get("dir") or "", "state.json")]
    for sid in sorted(job.get("sessions") or ()):
        files += glob.glob(os.path.join(glob.escape(dc.CLAUDE_PROJECTS), "*", glob.escape(sid) + ".jsonl"))
    return any(any(r.search(text) for r in rx) for text in (_tail(f) for f in files) if text)


def proc_label(cmd):
    words = (cmd or "").split()
    if not words:
        return "?"
    exe = words[0].rsplit("/", 1)[-1]
    sub = next((w for w in words[1:2] if not w.startswith("-") and "/" not in w), None)
    return exe + (" " + sub if sub else "")


def agent_cwds(dc, live):
    """[(pid, команда, cwd)] живых claude/codex, включая `claude bg-spare`."""
    own = getattr(live, "own", ())
    agents = {p[0]: p[3] for p in live.procs if p[0] not in own and AGENT_RX.search(p[3])}
    cwds = dc.process_cwds(list(agents)) if agents else {}
    return [(pid, agents[pid], os.path.realpath(c)) for pid, c in sorted(cwds.items()) if c and pid in agents]


def live_owners(dc, cand, jobs, agents):
    """Кто держит сборку живой: {"jobs": [...], "procs": [...], "git": {...} | None, "shared": bool}.
    Законченная задача без процесса владельцем не считается: её сборки уходят по обычным правилам."""
    out = {"jobs": [], "procs": [], "git": None, "shared": cand.kind in ("tmp_pkgs", "tmp_build")}

    def add_job(jid):
        job = jobs.get(jid) or {}
        if job.get("terminal") or any(j["id"] == jid for j in out["jobs"]):
            return
        out["jobs"].append({"id": jid, "title": job.get("name") or job.get("intent") or "",
                            "state": job.get("state") or "без статуса", "alive": bool(job.get("alive"))})

    homes = []
    if cand.job:
        add_job(cand.job)
        job = jobs.get(cand.job) or {}
        homes = [job.get("dir"), job.get("worktree")]
    elif cand.checkout:
        homes = [cand.checkout]
        for jid, job in sorted(jobs.items()):
            for w in (job.get("worktree"), job.get("cwd")):
                r = os.path.realpath(w) if w else None
                if r and _inside(r, cand.checkout) and not _nested_worktree(cand.checkout, r):
                    add_job(jid)
                    break
    else:
        # Общая папка в /tmp (anySourcePackages, anyDerivedData): её берут несколько сессий.
        # Чья она — по ссылкам живых задач; ни одной — не наш случай (обычные правила /tmp).
        for jid, job in sorted(jobs.items()):
            if not job.get("terminal") and job_mentions(dc, job, cand.root):
                add_job(jid)
    homes = [os.path.realpath(h) for h in homes if h]
    for pid, cmd, cwd in agents:
        if any(_inside(cwd, h) and not _nested_worktree(h, cwd) for h in homes):
            out["procs"].append({"pid": pid, "cmd": proc_label(cmd)})
    if cand.checkout and os.path.isdir(cand.checkout) and dc.git_dir(cand.checkout):
        facts = dc.worktree_git_facts(cand.checkout)
        out["git"] = {"branch": facts.get("branch"), "unpushed": facts.get("pushed") is False}
    return out


def owned(info):
    return bool(info["jobs"] or info["procs"] or (info["git"] and info["git"]["unpushed"]))


def ask_busy(dc, live, cand, builds):
    """Занятость для вопроса: открытые файлы — только редактор; называть путь не должен никто."""
    if not live.ps_ok or not live.lsof_ok:
        return "не удалось проверить процессы"
    why = busy_reason(dc, live, cand, 0, builds, force_weak=True)
    if why:
        return why
    for path in cand.paths + [cand.root]:
        if live.mentioning(os.path.realpath(path)) or live.mentioning(path):
            return "упомянут в команде живого процесса"
    return None


def ask_idle(dc, cand, now):
    """(тишина в секундах, None) или (None, почему нельзя)."""
    scan = scan_activity(dc, cand.paths, now)
    if not scan.complete and not scan.by_markers:
        return None, "не успели проверить запись"
    if scan.newest is None:
        return None, "пусто"
    idle = now - scan.newest
    if idle < ASK_LIVE_IDLE:
        return None, f"в сборку писали {dc.age(idle)} назад"
    return idle, None


def ask_candidates(dc, live, now, only=None):
    """[(cand, {"owner", "idle", "editor"} | None, почему нет | None)]. Только читает.
    only — канонические пути корней: проверка при «да» (почему нет — тоже в ответ)."""
    jobs = dc.load_jobs()
    builds = dc.spm_builds(live) if live.ps_ok else []
    agents = None
    out = []
    for cand in registry(dc, jobs):
        if cand.kind not in ASK_LIVE_KINDS:
            continue
        if only is not None and dc.canonical(cand.root) not in only:
            continue
        if cand.job and (jobs.get(cand.job) or {}).get("terminal"):
            out.append((cand, None, "задача закончена — её сборка уходит по обычным правилам"))
            continue
        why = ask_busy(dc, live, cand, builds)
        idle = None
        if not why:
            idle, why = ask_idle(dc, cand, now)
        if why:
            out.append((cand, None, why))
            continue
        if agents is None:
            agents = agent_cwds(dc, live)
        info = live_owners(dc, cand, jobs, agents)
        if not owned(info):
            out.append((cand, None, "живого владельца не видно — решают обычные правила"))
            continue
        out.append((cand, {"owner": info, "idle": int(idle), "editor": editor_only(live, cand)}, None))
    return out


def ask_recheck(dc, cand, now=None):
    """Прямо перед удалением по «да»: снова не занято и снова без записи час. None — можно."""
    live = dc.guard_live(fresh=True)
    why = ask_busy(dc, live, cand, dc.spm_builds(live) if live.ps_ok else [])
    if why:
        return why + " — не удалено"
    _idle, why = ask_idle(dc, cand, now if now is not None else time.time())
    return why and (why + " — не удалено")


def rebuild_minutes(cand, size):
    return min(30, REBUILD_MINUTES.get(cand.kind, 5) + int(size // (2 * GB)))


def owner_text(dc, info):
    parts = []
    for j in info["jobs"]:
        title = f" «{j['title']}»" if j["title"] else ""
        state = str(j["state"])
        if j["alive"] and state.lower() in dc.TERMINAL_STATES:
            state += ", сессия открыта"
        parts.append(f"задача Claude {j['id']}{title} — {state}")
    for p in info["procs"]:
        parts.append(f"процесс {p['cmd']} (pid {p['pid']}) работает в этой папке")
    g = info["git"]
    if g and (g["branch"] or g["unpushed"]):
        branch = f"ветка {g['branch']}" if g["branch"] else "отсоединённый HEAD"
        parts.append(branch + (": есть невыгруженные коммиты — они в .git, а не в сборке, и не пропадут"
                               if g["unpushed"] else ""))
    text = "; ".join(parts) or "не видно"
    return ("общая папка, на неё ссылается " + text) if info["shared"] else text


def ask_text(dc, cand, data, size):
    """(заголовок, что это и чьё, что пропадёт) — по-русски, для панели решений."""
    what = ASK_KIND_TEXT.get(cand.kind, "Сборка")
    held = "; открыта только редактором (sourcekit-lsp)" if data.get("editor") else ""
    explain = (f"{what} {dc.short(cand.root)} — {dc.fmt(size).replace('.', ',')}. Владелец: {owner_text(dc, data['owner'])}."
               f" Записи нет {dc.age(data['idle'])}{held}.")
    keep = "исходники, коммиты"
    if cand.job:
        keep += ", логи и скрипты задачи"
    safe = (f"Пропадёт только кэш сборки; {keep} остаются. Если сессия продолжит, пересоберёт"
            f" за ≈{rebuild_minutes(cand, size)} мин. Перед удалением движок проверит ещё раз и не удалит,"
            f" если в сборку снова пишут.")
    return "Удалить сборку живой сессии?", explain, safe


# --- Вытеснитель ------------------------------------------------------------------------

class Evictor:
    def __init__(self, dc, sleep=time.sleep, clock=time.time):
        self.dc = dc
        self.sleep = sleep
        self.clock = clock
        self.lock = threading.Lock()
        self.engine_freed = 0
        self.returned = 0
        self.last_report = {}
        self.escalated = None
        self.scan_cache = {}   # root → (когда смотрели, Scan): порядок, не решение об удалении
        self.size_cache = {}   # root → (когда, байты): shadow не гоняет du каждые 20 с
        self.force_weak = False   # сценарий кризиса: редактор не мешает и выше 8 ГБ
        self.events = []

    # режим перечитывается на каждый проход: тумблер меняет файл на лету
    def mode(self):
        return self.dc.heuristic_mode("pressure_evict", self.dc.load_config())

    # --- корзина ----------------------------------------------------------------------

    def _reserve_path(self):
        return os.path.join(self.dc.STATE_DIR, "pressure-reserve")

    def keep_reserve(self):
        """Запасной файл: у самого нуля описание корзины записать негде, а без него нельзя
        удалять. Отдаём запас и пишем. Заполнен нулями на диске, не разреженный."""
        path = self._reserve_path()
        try:
            if os.path.getsize(path) >= RESERVE_BYTES:
                return
        except OSError:
            pass
        try:
            with open(path, "wb") as fh:
                fh.write(b"\0" * RESERVE_BYTES)
        except OSError:
            try:
                os.unlink(path)
            except OSError:
                pass

    def _write_meta(self, entry, meta):
        tmp = os.path.join(entry, "meta.json.tmp")
        text = json.dumps(meta, ensure_ascii=False)
        try:
            self._put(tmp, text)
        except OSError as exc:
            if exc.errno != errno.ENOSPC:
                raise
            os.unlink(self._reserve_path())   # нет запаса — ошибка уйдёт наверх: без описания не переносим
            self._put(tmp, text)
        os.replace(tmp, os.path.join(entry, "meta.json"))

    @staticmethod
    def _put(path, text):
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)

    def _read_meta(self, entry):
        try:
            with open(os.path.join(entry, "meta.json"), encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else None
        except (OSError, ValueError):
            return None

    def _new_entry(self):
        import uuid
        entry = os.path.join(self.dc.TRASH_DIR, uuid.uuid4().hex[:16])
        try:
            os.makedirs(entry, mode=0o700)
        except OSError as exc:
            if exc.errno != errno.ENOSPC:
                raise
            os.unlink(self._reserve_path())
            os.makedirs(entry, mode=0o700)
        return entry

    def _drop_entry(self, entry):
        for name in ("meta.json", "meta.json.tmp"):
            try:
                os.unlink(os.path.join(entry, name))
            except OSError:
                pass
        try:
            os.rmdir(entry)
        except OSError:
            pass

    def _opened_after_rename(self, entry, meta, free):
        """Кто-то держит объект в корзине, пишет в него или называет его прежний путь."""
        dc = self.dc
        live = dc.guard_live(fresh=True)
        if not live.ps_ok or not live.lsof_ok:
            return "не удалось проверить процессы"
        item = os.path.join(entry, "item")
        weak_ok = self.force_weak or free < WEAK_HOLD_GB * GB

        def strong(pids):
            return _strong(live, pids, weak_ok)

        if strong(live.holders(item)):
            return "открыт после переноса"
        if strong(live.holders(meta["orig"])) or strong(live.mentioning(meta["orig"])):
            return "прежний путь снова занят"
        if meta.get("checkout") and dc.build_in_checkout(dc.spm_builds(live), meta["checkout"]):
            return "в каталоге началась сборка"
        scan = scan_activity(dc, [item], self.clock(), seconds=min(SCAN_SECONDS, 3.0))
        if scan.newest is not None and scan.newest > meta["renamed"] - TRASH_WRITE_SLACK:
            return "запись после переноса"
        return None

    def recover(self):
        """После падения или перезапуска: недоудалённое доудалить, а перенесённое, но не
        проверенное — вернуть на место (следующий проход решит заново)."""
        dc = self.dc
        try:
            entries = sorted(os.listdir(dc.TRASH_DIR))
        except OSError:
            return
        for name in entries:
            entry = os.path.join(dc.TRASH_DIR, name)
            meta = self._read_meta(entry)
            if meta is None:
                if not os.path.lexists(os.path.join(entry, "item")):
                    self._drop_entry(entry)
                continue   # без описания не знаем, что это: не трогаем
            item = os.path.join(entry, "item")
            if not os.path.lexists(item):
                self._drop_entry(entry)
                continue
            if meta.get("state") == "deleting":
                self._purge(entry, meta, retry=True)
            elif meta.get("state") in ("renaming", "renamed") and meta.get("orig") \
                    and dc.restore_quarantined(entry, meta["orig"]):
                self._log("restored", meta, "восстановлено после перезапуска")
                self._drop_entry(entry)
            elif (self.mode() == "on" or crisis_mode(dc) == "on") and meta.get("identity") and \
                    self._opened_after_rename(entry, meta, dc.free_bytes() or 0) is None:
                # На прежнем месте уже новая сборка, эта копия никому не нужна.
                meta["state"] = "deleting"
                self._write_meta(entry, meta)
                self._purge(entry, meta, retry=True)

    def _purge(self, entry, meta, retry=False):
        dc = self.dc
        try:
            dc.purge_quarantined(entry, meta["identity"], recent=False if retry else 60,
                                 deadline=time.monotonic() + PURGE_BUDGET)
        except dc.Skipped as exc:
            self._log("purge_later", meta, str(exc))
            return False
        except (dc.Refused, OSError) as exc:
            self._log("purge_failed", meta, str(exc)[:200])
            return False
        self._drop_entry(entry)
        self.engine_freed += int(meta.get("bytes") or 0)
        return True

    def _log(self, event, meta, why):
        self.events.append((event, meta.get("orig"), why))
        self.events = self.events[-200:]
        dc = self.dc
        try:
            dc.journal_pressure(event, meta, why)
        except OSError:
            pass

    # --- один объект -----------------------------------------------------------------

    def evict(self, cand, need, free, size, idle, queue_cleanup=False):
        """rename → проверка → удаление. True — удалено целиком."""
        dc = self.dc
        os.makedirs(dc.TRASH_DIR, mode=0o700, exist_ok=True)
        done = True
        for path in cand.paths:
            meta = {"orig": path, "kind": cand.kind, "root": cand.root, "checkout": cand.checkout,
                    "state": "renaming", "renamed": self.clock(), "bytes": size // max(1, len(cand.paths)),
                    "idle_s": int(idle), "tier": cand.tier, "job": cand.job, "free_before": free}
            try:
                entry = self._new_entry()
                self._write_meta(entry, meta)
            except OSError as exc:
                self._log("skip", meta, f"нет места даже на описание: {exc}"[:200])
                done = False
                continue
            try:
                ident = dc.quarantine(path, entry, queue_cleanup=True) if queue_cleanup else dc.quarantine(path, entry)
            except (dc.Skipped, dc.Refused, OSError) as exc:
                self._drop_entry(entry)
                self._log("skip", meta, str(exc)[:200])
                done = False
                continue
            meta.update(state="renamed", identity=list(ident), renamed=self.clock())
            self._write_meta(entry, meta)
            self.sleep(SETTLE)
            why = self._opened_after_rename(entry, meta, free)
            if why:
                back = dc.restore_quarantined(entry, path)
                self._log("restored" if back else "held", meta, why)
                if back:
                    self._drop_entry(entry)
                done = False
                continue
            meta["state"] = "deleting"
            self._write_meta(entry, meta)
            if self._purge(entry, meta):
                self._log("removed", meta, f"тишина {dc.age(idle)}, нужно было {dc.age(need)}")
            else:
                done = False
        return done

    # --- проход -----------------------------------------------------------------------

    def run_pass(self, free, eta_s, rate=None, scope=None, need=None, now=None):
        """Один проход решений. scope — только внутри этих каталогов (хук конца задачи)."""
        dc = self.dc
        now = now if now is not None else self.clock()
        cfg = dc.load_config()
        mode = self.mode()
        report = {"mode": mode, "free_before": free, "eta_s": eta_s, "removed": [], "would": [], "blockers": [],
                  "writers": [], "exhausted": False, "skipped_unchecked": 0, "waiting": 0, "ts": int(now)}
        if mode == "off" or free is None or cfg.get("invalid"):
            report["off"] = True
            self.last_report = report
            return report
        ladder = ladder_from(cfg)
        need = need if need is not None else required_idle(free, eta_s, ladder)
        if need is None:
            self.last_report = report
            return report
        report["need_s"] = need
        target = target_from(cfg)
        # Пока падает, цель выше на то, что уйдёт за следующие 3 минуты (до 5 ГБ).
        margin = min(5 * GB, -rate * 180) if rate is not None and rate < 0 else 0
        started = time.monotonic()
        if mode == "on":
            self.recover()
            self.keep_reserve()
        live = dc.guard_live(fresh=True)
        if not live.ps_ok or not live.lsof_ok:
            report["failed"] = live.unchecked_reason()
            self.last_report = report
            return report
        builds = dc.spm_builds(live)
        report["writers"] = [_build_label(c, cwd, dc) for c, cwd in builds][:5]
        jobs = dc.load_jobs()
        declined = dc.load_decisions().get("declined")
        pressured = free < WEAK_HOLD_GB * GB or (eta_s is not None and eta_s < ETA_URGENT)
        allow_paused = cfg.get("evict_paused_job_builds") is True and free < PAUSED_JOB_GB * GB
        signals = session_signals(dc, now, live) if not scope else None
        floor_of = {}
        ready = []
        for cand in registry(dc, jobs):
            if scope and not any(_inside(cand.root, s) for s in scope):
                continue
            if time.monotonic() - started > PASS_BUDGET:
                report["skipped_unchecked"] += 1
                report["blockers"].append({"path": cand.root, "reason": "не хватило бюджета прохода"})
                continue
            why = declined_reason(dc, cand, declined, now)
            if why:
                report["blockers"].append({"path": cand.root, "reason": why})
                continue
            if cand.tier == 2 and not allow_paused:
                report["blockers"].append({"path": cand.root, "reason": "сборка задачи на паузе: настройка выключена или выше 5 ГБ",
                                           "paused_job": True})
                continue
            why = busy_reason(dc, live, cand, free, builds)
            if why:
                report["blockers"].append({"path": cand.root, "reason": why})
                continue
            cached = self.scan_cache.get(cand.root)
            if cached and now - cached[0] < 120 and cached[1].complete and now - cached[1].newest > 2 * need:
                scan = cached[1]   # молчит с большим запасом; перед переносом проверим заново
            else:
                scan = scan_activity(dc, cand.paths, now)
                if scan.newest is not None:
                    self.scan_cache[cand.root] = (now, scan)
            if not scan.complete and not (scan.by_markers and pressured):
                report["skipped_unchecked"] += 1
                report["blockers"].append({"path": cand.root, "reason": "не успели проверить запись: взят другой кандидат"})
                continue
            if scan.newest is None:
                continue
            idle = now - scan.newest
            # Тишина сама по себе не доказательство: нужен ещё владелец (при конце задачи он ушёл сам).
            floor = silence_floor(owner_of(dc, cand, signals, jobs, now)[0]) if signals is not None else 0
            if idle < max(need, floor):
                report["waiting"] += 1
                if idle < 15 * 60:
                    report["writers"].append(f"{dc.short(cand.root)} (запись {dc.age(idle)} назад)")
                continue
            ready.append((cand, scan.newest, idle))
            floor_of[cand.root] = floor
        # Самое давно не тронутое первым; при равной тишине — что дешевле вернуть. Сборки задач
        # на паузе — только после всего остального.
        ready.sort(key=lambda r: (r[0].tier, r[1], REBUILD_MINUTES.get(r[0].kind, 5)))
        sim_free = free
        out_of_time = False
        for cand, newest, idle in ready:
            goal = (max(STALE_GOAL_GB * GB, target * GB) if idle >= STALE_IDLE else target * GB) + margin
            if scope:
                goal = float("inf")   # конец задачи: своя сборка уходит при любом запасе
            current = sim_free if mode != "on" else (dc.free_bytes() or sim_free)
            if current >= goal:
                continue
            if time.monotonic() - started > PASS_BUDGET:
                out_of_time = True
                break
            size = self._size(cand, now, mode)
            if size < MIN_EVICT and not scope:
                continue   # мелочь не решает давление, а пересборка стоит времени
            if mode == "on":
                # Прямо перед переносом: сборка могла начаться за время прохода.
                live = dc.guard_live(fresh=True)
                builds = dc.spm_builds(live)
                why = busy_reason(dc, live, cand, current, builds)
                recheck = scan_activity(dc, cand.paths, self.clock()) if not why else None
                if not why and recheck.newest is not None and self.clock() - recheck.newest < max(need, floor_of.get(cand.root, 0)):
                    why = "появилась свежая запись"
                if why:
                    report["blockers"].append({"path": cand.root, "reason": why})
                    continue
                if self.evict(cand, need, current, size, idle):
                    report["removed"].append({"path": cand.root, "kind": cand.kind, "bytes": size, "idle_s": int(idle)})
                else:
                    report["blockers"].append({"path": cand.root, "reason": "отложено при проверке после переноса"})
            else:
                sim_free += size
                entry = {"path": cand.root, "kind": cand.kind, "bytes": size, "idle_s": int(idle), "tier": cand.tier}
                report["would"].append(entry)
                if len(report["would"]) <= SHADOW_LIMIT_ITEMS:
                    self._shadow(entry, free, eta_s, need, now)
        after = sim_free if mode != "on" else (dc.free_bytes() or sim_free)
        report["free_after"] = after
        # Исчерпано: всё, что можно, уже взято. Ждущие тишины — ещё не исчерпание, пока не критично.
        report["exhausted"] = after < target * GB and not out_of_time \
            and (report["waiting"] == 0 or after < PAUSED_JOB_GB * GB)
        self.last_report = report
        return report

    def _size(self, cand, now, mode):
        cached = self.size_cache.get(cand.root)
        if mode != "on" and cached and now - cached[0] < 600:
            return cached[1]
        size = sum(self.dc.du(p, timeout=15) for p in cand.paths)
        self.size_cache[cand.root] = (now, size)
        return size

    def _shadow(self, entry, free, eta_s, need, now):
        import hashlib
        key = hashlib.sha1(entry["path"].encode()).hexdigest()[:10]
        self.dc.shadow_log("pressure_evict:" + key, now, would="remove", actual="kept", path=entry["path"],
                           kind=entry["kind"], bytes=entry["bytes"], idle_s=entry["idle_s"], tier=entry["tier"],
                           free_bytes=free, eta_s=int(eta_s) if eta_s is not None else None, need_s=need)

    # --- человек ------------------------------------------------------------------------

    def escalate(self, report, free, now):
        """Ровно одно уведомление на эпизод, когда запас не достигнут и средства исчерпаны."""
        dc = self.dc
        dc.reset_space_notice(free)
        if free is not None and free >= target_from(dc.load_config()) * GB:
            self.escalated = None
            return None
        if self.escalated is not None:
            return self.escalated
        if free is None or free >= MIN_FREE_GB * GB or not report.get("exhausted") or report.get("failed"):
            return None
        short_of = MIN_FREE_GB * GB - free
        text = f"Свободно {dc.fmt(free)}, не хватает {dc.fmt(short_of)} до {MIN_FREE_GB} ГБ. " + self._one_step(report)
        self.escalated = {"ts": int(now), "text": text}
        if self.mode() == "on":
            if dc.config().get("notify", True):
                dc.notify_space(free, MIN_FREE_GB * GB)
        else:
            dc.shadow_log("pressure_escalate", now, would="notify", actual="silent", text=text)
        return self.escalated

    def _one_step(self, report):
        dc = self.dc
        sized = []
        for b in report.get("blockers", [])[:12]:
            size = dc.du(b["path"], timeout=5)
            if size:
                sized.append((size, b))
        if sized:
            size, b = max(sized, key=lambda x: x[0])
            if b.get("paused_job"):
                return (f"Шаг: завершите задачу, которой принадлежит {dc.short(b['path'])} ({dc.fmt(size)}), или включите "
                        f"настройку evict_paused_job_builds.")
            return f"Шаг: разберитесь с {dc.short(b['path'])} ({dc.fmt(size)}): {b['reason']}."
        return "Шаг: пересобираемого больше нет. Откройте DiskPulse → «Глубже…»: там крупные данные, их решаете только вы."

    # --- статус -----------------------------------------------------------------------

    def write_status(self, free, rate, eta_s, now, crisis=None):
        dc = self.dc
        rep = self.last_report or {}
        data = {"mode": self.mode(), "updated_epoch": int(now), "free_bytes": free,
                "rate_bytes_per_s": int(rate) if rate is not None else None,
                "eta_seconds": int(eta_s) if eta_s is not None else None,
                "need_idle_s": required_idle(free, eta_s, ladder_from(dc.load_config())) if free is not None else None,
                "engine_freed_bytes": self.engine_freed, "returned_itself_bytes": self.returned,
                "last_pass": {k: rep.get(k) for k in ("ts", "removed", "would", "exhausted", "failed", "skipped_unchecked")},
                "writers": rep.get("writers") or [], "blockers": (rep.get("blockers") or [])[:10],
                "escalation": self.escalated, "crisis": crisis}
        dc._write_atomic(os.path.join(dc.STATE_DIR, "pressure.json"), json.dumps(data, ensure_ascii=False))


def _build_label(cmd, cwd, dc):
    name = cmd.split(" ", 1)[0].rsplit("/", 1)[-1]
    return f"{name} в {dc.short(cwd)}" if cwd else name


# --- Режим по сочетанию факторов ------------------------------------------------------------
# Калибровка по журналу за 8 дней (15 481 минута), доля времени / эпизодов:
#   < 2 ГБ 0,7% / 26; < 3 ГБ 1,4% / 40; < 5 ГБ 5,2% / 84; < 6 ГБ 7,7% / 98; < 8 ГБ 14,4% / 125.
#   ETA < 3 мин 0,4% / 35; ETA < 10 мин и < 12 ГБ 2,5% / 176 — это 22 раза в день, поэтому ETA
#   считается кризисом только ниже 8 ГБ. Порог кризиса поднимается со словами «больше сессий —
#   раньше», но не выше 7 ГБ: 8 ГБ при 10+ сессиях (обычная картина здесь) держали бы машину
#   в кризисе седьмую часть времени.
NORMAL, PRESSURE, CRISIS, EXTREME = "норма", "давление", "кризис", "крайний"
LOOK_GB = 12                    # выше этого и без падения даже ps не нужен
CRISIS_EXIT_GB = 10             # этап 5: стоящие сборки продолжаются отсюда
CLEAR_EMPTY_EVERY = 180         # retry an unchanged empty search after three minutes
CLEAR_EVERY = 60                # с между расчистками заранее
CALM_ETA = 30 * 60              # с: эпизод закрывается, только когда до нуля дальше этого
SCENARIO_EVERY = 20             # с между проходами сценария
SCENARIO_EVERY_SHADOW = 60      # в shadow он только считает и не должен мешать обычному проходу
EXPLAIN_EVERY = 20              # с между обновлениями объяснения человеку (ps + lsof)


def crisis_mode(dc):
    return dc.heuristic_mode("pressure_crisis", dc.load_config())


def crisis_free_gb(sessions, swap=0):
    bump = min(1.5, 0.25 * max(0, sessions - 4)) + (0.5 if swap > 6 * GB else 0)
    return 5 + bump


def classify(free, eta_s, builds=0, sessions=0, swap=0):
    if free < 2 * GB or (free < 3 * GB and sessions >= 10) \
            or (eta_s is not None and eta_s < 3 * 60 and builds >= 3 and free < 12 * GB):
        return EXTREME
    if free < crisis_free_gb(sessions, swap) * GB or (eta_s is not None and eta_s < 10 * 60 and free < 8 * GB):
        return CRISIS
    if free < 20 * GB or (eta_s is not None and eta_s < ETA_URGENT):
        return PRESSURE
    return NORMAL


RANK_NAMES = ("брошенное, мёртвые сессии и законченные задачи", "старые нерабочие сессии", "держит только редактор",
              "задачи на паузе", "живой владелец, без записи от 30 мин")


def rank_of(owner, editor):
    """Чем меньше, тем раньше. Сначала наименее важное."""
    if owner == "live":
        return 4
    if owner == "paused":
        return 3
    if editor:
        return 2
    return 0 if owner in ("finished", "dead") else 1


CACHE_SWEEPS = {"app_caches", "app_support_caches", "updater_leftovers"}
WHOLE_KINDS = {"claude_worktree", "codex_worktree"}


class Scenario:
    """Кризисный сценарий: один эпизод от входа в кризис до восстановления. Журнал этапов —
    diskcare-crisis.jsonl. В shadow решает и пишет, ничего не трогает. Защиты уровня 3 здесь
    не обсуждаются: реестр их не называет, а перенос проверяют оба ключа движка."""

    def __init__(self, dc, evictor):
        self.dc = dc
        self.ev = evictor
        self.active = False
        self.level = None
        self.episode = None
        self.proactive = False
        self.finished_only = False

    def _journal(self, stage, **data):
        dc = self.dc
        rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "stage": stage, "level": self.level,
               "mode": crisis_mode(dc), **data}
        if self.episode is not None:
            self.episode["stages"].append(rec)
            self.episode["stages"] = self.episode["stages"][-40:]
        path = dc.CRISIS_LOG
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            if os.path.exists(path) and os.path.getsize(path) > MB:
                os.replace(path, path + ".1")
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def summary(self):
        if self.episode is None:
            return None
        e = self.episode
        return {"active": self.active, "level": self.level, "since": e["since"], "removed": e["removed"],
                "would": e["would"], "paused": sorted(e["paused"]), "exhausted": e["exhausted"], "step": e.get("step")}

    def begin(self, level, free, eta_s, builds, sessions, swap):
        self.active, self.level = True, level
        self.episode = {"since": int(time.time()), "free_start": free, "free_min": free, "removed": [], "would": [],
                        "paused": set(), "exhausted": False, "stages": [], "notified": False, "done_once": False}
        self._journal("вход", free=free, eta_s=int(eta_s) if eta_s is not None else None, builds=builds,
                      sessions=sessions, swap=swap)

    def raise_to(self, level, free, eta_s):
        self.level = level
        self._journal("усиление", free=free, eta_s=int(eta_s) if eta_s is not None else None)

    def note_throttle(self, rep, cmode):
        e = self.episode
        if rep.get("action") == "pause":
            pids = rep.get("targets") or [rep["target"]["pid"]]
            new = [p for p in pids if p not in e["paused"]]
            e["paused"].update(pids)
            if new:
                self._journal("0: пауза", pids=new, acted=cmode == "on")
        elif rep.get("action") == "resume":
            e["paused"].discard(rep["target"]["pid"])
            self._journal("5: продолжение", pid=rep["target"]["pid"], acted=cmode == "on", free=rep.get("free_bytes"))

    # --- этапы 1–2 ------------------------------------------------------------------------

    def snapshot(self, now, free):
        """Снимок и ранжирование. (строки, отчёт о мешающих) или (None, причина)."""
        dc = self.dc
        cfg = dc.load_config()
        live = dc.guard_live(fresh=True)
        if not live.ps_ok or not live.lsof_ok:
            return None, live.unchecked_reason()
        builds = dc.spm_builds(live)
        jobs = dc.load_jobs()
        declined = dc.load_decisions().get("declined")
        signals = session_signals(dc, now, live)
        cmode = crisis_mode(dc)
        # Заранее, без аварии, чужие задачи на паузе не трогаем ни при какой настройке.
        allow_paused = not self.proactive and ((cmode == "on" and self.level == EXTREME) or
                                               (self.level == CRISIS and cfg.get("evict_paused_job_builds") is True))
        rows, blocked = [], []
        deadline = time.monotonic() + PASS_BUDGET
        for cand in registry(dc, jobs):
            if time.monotonic() > deadline:
                blocked.append({"path": cand.root, "reason": "не хватило бюджета снимка"})
                continue
            why = declined_reason(dc, cand, declined, now) or busy_reason(dc, live, cand, 0, builds, force_weak=True)
            if why:
                blocked.append({"path": cand.root, "reason": why})
                continue
            owner, because = owner_of(dc, cand, signals, jobs, now)
            editor = editor_only(live, cand)
            scan = scan_activity(dc, cand.paths, now)
            if not scan.complete and not scan.by_markers:
                blocked.append({"path": cand.root, "reason": "не успели проверить запись"})
                continue
            if scan.newest is None:
                continue
            idle = now - scan.newest
            floor = silence_floor(owner)
            if editor and owner in ("finished", "dead"):
                floor = SILENCE_UNOWNED
            if idle < floor:
                blocked.append({"path": cand.root, "reason": f"владелец {owner}: тишина {dc.age(idle)} — мало", "waiting": True})
                continue
            if self.finished_only and owner not in ("finished", "dead"):
                continue
            if self.proactive and (editor or owner in ("paused", "live")):
                blocked.append({"path": cand.root, "reason": "расчистка очереди сохраняет кэш активного владельца"})
                continue
            if owner == "paused" and not allow_paused:
                blocked.append({"path": cand.root, "reason": "задача на паузе: сейчас не разрешено", "paused_job": True})
                continue
            size = sum(dc.du(p, timeout=5) for p in cand.paths)
            if size < MIN_EVICT:
                continue
            rows.append({"cand": cand, "owner": owner, "why": because, "editor": editor, "idle": idle, "bytes": size,
                         "floor": floor, "rank": rank_of(owner, editor)})
        # Внутри ранга — крупное и дешёвое в пересборке первым.
        rows.sort(key=lambda r: (r["rank"], -r["bytes"] / max(1, REBUILD_MINUTES.get(r["cand"].kind, 5))))
        return rows, blocked

    # --- весь проход ----------------------------------------------------------------------

    def run(self, free, eta_s, now=None, target=None, proactive=False, refresh_target=None, queue_cleanup=False):
        """proactive: заранее, по просьбе очереди ARM. Цель — её, этапа 4 нет, человека не зовём;
        действует, если включено pressure_crisis или pressure_evict."""
        dc = self.dc
        now = now if now is not None else time.time()
        cmode = crisis_mode(dc)
        cfg = dc.load_config()
        target = target if target is not None else target_from(cfg) * GB
        self.proactive = proactive
        act = cmode == "on" or (proactive and self.ev.mode() == "on")
        self.finished_only = proactive and queue_cleanup and not act
        act = act or self.finished_only
        self.ev.force_weak = not proactive or free < WEAK_HOLD_GB * GB
        try:
            if act and not self.finished_only:
                self.ev.recover()
                self.ev.keep_reserve()
            rows, blocked = self.snapshot(now, free)
            if rows is None:
                self._journal("1: снимок", failed=blocked)
                return {"failed": blocked}
            self._journal("1–2: снимок и порядок", candidates=len(rows), blocked=len(blocked),
                          by_rank={RANK_NAMES[i]: sum(r["bytes"] for r in rows if r["rank"] == i)
                                   for i in range(len(RANK_NAMES)) if any(r["rank"] == i for r in rows)})
            current = free
            taken = []
            while rows:
                measured = dc.free_bytes() if act else None
                current = measured if measured is not None else current
                if refresh_target is not None and act:
                    target = refresh_target(current)
                if target is None or current >= target:
                    break
                r = rows.pop(0)
                if proactive:
                    # Same coldness rank: prefer the smallest cache that reaches
                    # the goal in one eviction. Leave hotter candidates alone.
                    fitting = [row for row in [r, *rows]
                               if row["rank"] == r["rank"] and row["bytes"] >= target - current]
                    if fitting:
                        chosen = min(fitting, key=lambda row: row["bytes"])
                        if chosen is not r:
                            rows.remove(chosen)
                            rows.insert(0, r)
                            r = chosen
                cand = r["cand"]
                if act:
                    if self._recheck(cand, r, now):
                        blocked.append({"path": cand.root, "reason": "ожила перед переносом"})
                        continue
                    if refresh_target is not None:
                        latest = dc.free_bytes()
                        current = latest if latest is not None else current
                        target = refresh_target(current)
                        if target is None or current >= target:
                            break
                    options = {"queue_cleanup": True} if self.finished_only else {}
                    if not self.ev.evict(cand, r["floor"], current, r["bytes"], r["idle"], **options):
                        blocked.append({"path": cand.root, "reason": "отложено при проверке после переноса"})
                        continue
                    self.episode["removed"].append({"path": cand.root, "bytes": r["bytes"], "rank": r["rank"]})
                    self.ev.size_cache.pop(cand.root, None)
                else:
                    current += r["bytes"]
                    if not any(w["path"] == cand.root for w in self.episode["would"]):
                        self.episode["would"].append({"path": cand.root, "bytes": r["bytes"], "rank": r["rank"], "owner": r["owner"]})
                taken.append({"path": dc.short(cand.root), "bytes": r["bytes"], "rank": r["rank"], "owner": r["owner"],
                              "idle_s": int(r["idle"])})
            if taken:
                self._journal("3: удаление" if act else "3: удалил бы", items=taken, free=current)
            extra = []
            if not proactive and current < target:
                current, extra = self.stage4(current, target, act, now, cfg)
                if extra:
                    self._journal("4: сверх сборок" if act else "4: сделал бы сверх сборок", items=extra, free=current)
            self.episode["free_min"] = min(self.episode["free_min"], free)
            waiting = any(b.get("waiting") for b in blocked)
            self.episode["exhausted"] = current < CRISIS_EXIT_GB * GB and not waiting
            self.episode["blocked"] = blocked
            if self.episode["exhausted"] and not proactive:
                self.episode["step"] = self.ev._one_step({"blockers": blocked})
                self.notify(current, exhausted=True)
            return {"free": current, "taken": taken, "extra": extra, "blocked": blocked}
        finally:
            self.ev.force_weak = False

    def _recheck(self, cand, r, now):
        dc = self.dc
        live = dc.guard_live(fresh=True)
        if busy_reason(dc, live, cand, 0, dc.spm_builds(live), force_weak=True):
            return True
        scan = scan_activity(dc, cand.paths, time.time(), seconds=3.0)
        return scan.newest is not None and time.time() - scan.newest < r["floor"]

    # --- этап 4 ---------------------------------------------------------------------------

    def stage4(self, current, target, act, now, cfg):
        """Симуляторы (стереть, не удалить), кэши закрытых программ, мёртвые воркtree с бэкапом."""
        dc = self.dc
        done = []
        for size, item in self._sim_items():
            if current >= target:
                return current, done
            if act:
                try:
                    dc.DRY_RUN = False
                    item.action()
                except (dc.Skipped, dc.Refused, OSError) as exc:
                    done.append({"what": "симулятор пропущен", "why": str(exc)[:120]})
                    continue
                current = dc.free_bytes() or current
            else:
                current += size
            done.append({"what": "стереть симулятор", "name": item.meta.get("name"), "bytes": size})
        for size, sweep in self._cache_items(act):
            if current >= target:
                return current, done
            current = (dc.free_bytes() or current) if act else current + size
            done.append({"what": "кэши закрытых программ", "bytes": size})
        for s in self._dead_worktrees():
            if current >= target:
                break
            if act:
                try:
                    res = dc.session_action(s["id"], "whole", s["fingerprint"], approve=True, wait=5)
                except dc.Refused as exc:
                    done.append({"what": "воркtree пропущен", "why": str(exc)[:120]})
                    continue
                if not res.get("ok"):
                    done.append({"what": "воркtree пропущен", "why": str(res.get("reason"))[:120]})
                    continue
                current = dc.free_bytes() or current
            else:
                current += s.get("whole_bytes") or 0
            done.append({"what": "мёртвый воркtree (бэкап и restore)", "name": s.get("name"), "bytes": s.get("whole_bytes")})
        return current, done

    def _sim_items(self):
        """Выключенные симуляторы от 1 ГБ, час без запуска. Только если настройка
        erase_idle_simulators включена: иначе человек такого не разрешал."""
        dc = self.dc
        if not dc.ERASE_IDLE_SIMS:
            return []
        import types
        ctx = types.SimpleNamespace(live=dc.guard_live(fresh=True), now=time.time())
        try:
            items = [i for i in dc.sweep_sims_ask(ctx)]
        except OSError:
            return []
        return sorted(((i.size, i) for i in items), key=lambda x: -x[0])

    def _cache_items(self, act):
        """Кэши по белому списку движка; обычная уборка со своей блокировкой и журналом."""
        dc = self.dc
        lock = dc.Lock()
        if not lock.acquire():
            return []
        try:
            if act:
                _, results, _, _ = dc.run_clean(dc.load_state(), "crisis", "clean", emergency=True, only=CACHE_SWEEPS, budget=60)
                return [(sum(results.values()), "caches")] if results else []
            ctx = dc.Ctx("plan", emergency=True, budget=30)
            return [(sum(i.size for i in dc.collect(ctx, only=CACHE_SWEEPS, quiet=True)), "caches")]
        finally:
            lock.release()

    def _dead_worktrees(self):
        """Мёртвые чистые и запушенные воркtree из инвентаря: только то, что и так можно целиком."""
        dc = self.dc
        data = dc._read_json(dc.SESSIONS_FILE, {})
        rows = []
        for s in data.get("sessions") or []:
            checks = s.get("checks") or {}
            if isinstance(s, dict) and s.get("kind") in WHOLE_KINDS and s.get("can_whole") and s.get("offered") \
                    and s.get("inactive") and not s.get("pinned") and not s.get("kept") \
                    and checks.get("clean") == "ok" and checks.get("pushed") == "ok" and checks.get("procs") == "ok":
                rows.append(s)
        return sorted(rows, key=lambda s: -(s.get("whole_bytes") or 0))

    # --- этап 6 ---------------------------------------------------------------------------

    def notify(self, free, exhausted=False):
        """Ровно одно уведомление на эпизод."""
        dc = self.dc
        e = self.episode
        if e["notified"]:
            return
        e["notified"] = True
        removed = sum(r["bytes"] for r in e["removed"]) if crisis_mode(dc) == "on" else sum(w["bytes"] for w in e["would"])
        verb = "Удалено" if crisis_mode(dc) == "on" else "Удалил бы"
        text = f"Свободно {dc.fmt(free)}. {verb} {dc.fmt(removed)}. Сборок на паузе: {len(e['paused'])}."
        if exhausted:
            text += f" Автоматика исчерпана, не хватает {dc.fmt(max(0, CRISIS_EXIT_GB * GB - free))}. {e.get('step') or ''}"
        self._journal("6: уведомление", text=text)
        if crisis_mode(dc) == "on":
            if exhausted and dc.config().get("notify", True):
                dc.notify_space(free, CRISIS_EXIT_GB * GB)
        else:
            dc.shadow_log("pressure_crisis_notify", time.time(), would="notify", actual="silent", text=text)

    def finish(self, free):
        self.notify(free)
        self._journal("конец", free=free, free_min=self.episode["free_min"])
        self.active = False
        self.level = None


# --- Постоянный процесс --------------------------------------------------------------

def _pass_lock(dc):
    """Один проход на машину: постоянный процесс, --once и хук конца задачи."""
    import fcntl
    os.makedirs(dc.STATE_DIR, exist_ok=True)
    fh = open(os.path.join(dc.STATE_DIR, "pressure-pass.lock"), "a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fh
    except OSError:
        fh.close()
        return None


class Daemon:
    """Лёгкий цикл: statvfs, тренд, очередь сборок. Тяжёлое — в отдельном потоке, чтобы
    замер и очередь шли, даже пока обход или удаление занимают минуту."""

    def __init__(self, dc, evictor=None, free_fn=None, mono=time.monotonic, clock=time.time, throttle=True):
        self.dc = dc
        self.evictor = evictor or Evictor(dc, clock=clock)
        self.free_fn = free_fn or dc.free_bytes
        self.mono = mono
        self.clock = clock
        self.trend = Trend()
        self.last_heavy = None
        self.worker = None
        self.throttle = throttle
        self.prev_free = None
        self.freed_seen = 0
        self.last_status = 0
        self.scenario = Scenario(dc, self.evictor)
        self.last_scenario = None
        self.last_clear = None
        self.empty_clear = None
        self.last_ask = None
        self.asker = None
        self.last_explain = None
        self.explaining = False
        self.explainer = None

    def heavy_due(self, free, eta_s, ladder):
        if required_idle(free, eta_s, ladder) is None:
            return False
        return self.last_heavy is None or self.mono() - self.last_heavy >= heavy_interval(free, eta_s)

    def account(self, free):
        """Рост свободного сверх удалённого движком — «вернулось само», не наша заслуга."""
        ev = self.evictor
        if self.prev_free is not None and free is not None:
            mine = ev.engine_freed - self.freed_seen
            delta = free - self.prev_free
            if delta >= JUMP_UP and delta > mine:
                ev.returned += delta - mine
        self.freed_seen = ev.engine_freed
        self.prev_free = free

    def _heavy(self, free, eta_s, rate):
        lock = _pass_lock(self.dc)
        if lock is None:
            return
        try:
            report = self.evictor.run_pass(free, eta_s, rate)
            self.evictor.escalate(report, self.free_fn(), self.clock())
            removed = report.get("removed")
            if removed and sum(r["bytes"] for r in removed) >= GB:
                self.dc.record_pressure(report)
        except Exception as exc:   # проход не должен ронять слежение
            print(f"pressure pass: {exc!r}", file=sys.stderr, flush=True)
        finally:
            lock.close()

    def tick(self, inline=False):
        """Один замер. inline — проход здесь же (тесты и replay)."""
        dc = self.dc
        now = self.clock()
        free = self.free_fn()
        if free is None:
            return None
        self.trend.add(self.mono(), free)
        self.account(free)
        rate, eta_s = self.trend.rate(), self.trend.eta(free)
        cfg = dc.load_config()
        mode = self.evictor.mode()
        action = None
        level = self.crisis_tick(free, rate, eta_s, now, inline)
        self.clear_tick(free, level, now, inline)
        self.ask_tick(free, level, inline)
        self.explain_tick(free, rate, level, inline)
        if level in (CRISIS, EXTREME) and crisis_mode(dc) == "on":   # в shadow обычный проход идёт как шёл
            if inline or now - self.last_status >= 15:
                self.last_status = now
                self.evictor.write_status(free, rate, eta_s, now, self.scenario.summary())
            return {"free": free, "rate": rate, "eta": eta_s, "level": level, "throttle": None}
        if self.throttle and mode != "off" and not os.environ.get("DISKCARE_NO_THROTTLE") \
                and dc.heuristic_mode("arm_disk_queue", cfg) != "on":
            need_look = free < dc.THROTTLE_ETA_GB * GB or dc.load_throttle()
            if need_look:
                rep = dc.throttle_tick(act=mode == "on", free=free, eta_s=eta_s, now=now)
                action = rep.get("action")
                if action and mode != "on":
                    dc.shadow_log("pressure_throttle", now, would=action, actual="none", free_bytes=free,
                                  eta_s=int(eta_s) if eta_s is not None else None, target=(rep.get("target") or {}).get("name"))
        busy = self.worker is not None and self.worker.is_alive()
        if not busy and self.heavy_due(free, eta_s, ladder_from(cfg)):
            self.last_heavy = self.mono()
            if inline:
                self._heavy(free, eta_s, rate)
            else:
                self.worker = threading.Thread(target=self._heavy, args=(free, eta_s, rate), daemon=True)
                self.worker.start()
        if self.evictor.escalated and free >= target_from(cfg) * GB:
            self.evictor.escalated = None
        if inline or now - self.last_status >= 60 or (self.mono() - (self.last_heavy or 0)) < TICK * 2:
            self.last_status = now
            self.evictor.write_status(free, rate, eta_s, now, self.scenario.summary())
        return {"free": free, "rate": rate, "eta": eta_s, "level": level, "throttle": action}

    # --- кризисный сценарий -------------------------------------------------------------

    def facts(self):
        """Сборки, живые сессии, своп: один ps. Дёшево, но только когда места уже мало."""
        dc = self.dc
        procs = dc.throttle_procs() or []
        builds = len(dc.build_roots(procs))
        agents = sum(1 for p in procs if AGENT_RX.search(p["cmd"]) and p["pid"] != os.getpid())
        roster = dc.live_job_ids()
        try:
            swap = dc.swap_used() or 0
        except Exception:
            swap = 0
        return builds, max(agents, len(roster or ())), swap

    def crisis_tick(self, free, rate, eta_s, now, inline):
        """Этапы 0 и 5 — прямо в такте, без обхода диска; этапы 1–4 и 6 — в сценарии."""
        dc = self.dc
        scn = self.scenario
        cmode = crisis_mode(dc)
        if cmode == "off":
            return None
        if not scn.active and free >= LOOK_GB * GB and not (eta_s is not None and eta_s < ETA_URGENT):
            return NORMAL
        builds, sessions, swap = self.facts()
        level = classify(free, eta_s, builds, sessions, swap)
        if level in (CRISIS, EXTREME) and not scn.active:
            scn.begin(level, free, eta_s, builds, sessions, swap)
        if not scn.active:
            return level
        if level == EXTREME and scn.level != EXTREME:
            scn.raise_to(EXTREME, free, eta_s)
        # этап 0 / этап 5
        if not os.environ.get("DISKCARE_NO_THROTTLE") \
                and dc.heuristic_mode("arm_disk_queue", dc.config()) != "on":
            want = None
            if level == EXTREME:
                want = -1
            elif level == CRISIS:
                want = 1
            # Про паузы говорит итоговое уведомление этапа 6, а не каждая сборка отдельно.
            quiet = dict(dc.config(), notify=False)
            rep = dc.throttle_tick(act=cmode == "on", free=free, eta_s=eta_s, now=now, cfg=quiet,
                                   want_paused=want, resume_at_gb=CRISIS_EXIT_GB)
            scn.note_throttle(rep, cmode)
        busy = self.worker is not None and self.worker.is_alive()
        # Не закрывать эпизод, пока падает: запас снова съедят, а сборки только что продолжены.
        # Сразу после удаления тренд начат заново и скорости ещё нет: это не покой.
        calm = rate is not None and (eta_s is None or eta_s >= CALM_ETA)
        recovered = level not in (CRISIS, EXTREME) and free >= CRISIS_EXIT_GB * GB and calm
        if recovered:
            if not busy:
                scn.finish(free)
                return level
            return CRISIS
        every = SCENARIO_EVERY if cmode == "on" else SCENARIO_EVERY_SHADOW
        if not busy and (self.last_scenario is None or self.mono() - self.last_scenario >= every):
            self.last_scenario = self.mono()
            if inline:
                self._run_scenario(free, eta_s)
            else:
                self.worker = threading.Thread(target=self._run_scenario, args=(free, eta_s), daemon=True)
                self.worker.start()
        return CRISIS if level not in (CRISIS, EXTREME) else level

    # --- расчистка заранее по просьбе очереди ARM --------------------------------------------

    def clear_tick(self, free, level, now, inline=False):
        dc = self.dc
        if crisis_mode(dc) == "on" and (self.scenario.active or level in (CRISIS, EXTREME)):
            return None
        if self.last_clear is not None and self.mono() - self.last_clear < CLEAR_EVERY:
            return None
        if self.worker is not None and self.worker.is_alive():
            return None
        try:
            import arm
            cfg = arm.load_config()
            if arm.queue_mode() == "off":
                return None
            demand = arm.clear_demand(cfg, free)
        except Exception as exc:
            print(f"pressure clear: {exc!r}", file=sys.stderr, flush=True)
            return None
        if not demand or free >= demand["target"]:
            return None
        if self.empty_clear is not None:
            key, measured, started, leases_stamp = self.empty_clear
            try:
                current_stamp = os.stat(arm.LEASES).st_mtime_ns
            except OSError:
                current_stamp = None
            if (key == (demand["queue_id"], demand["target"]) and leases_stamp == current_stamp
                    and abs(measured - free) < 256 * MB and self.mono() - started < CLEAR_EMPTY_EVERY):
                return None
        self.last_clear = self.mono()
        if inline:
            return self._clear(now)
        self.worker = threading.Thread(target=self._clear, args=(now,), daemon=True)
        self.worker.start()
        return None

    def _clear(self, now):
        import arm
        lock = _pass_lock(self.dc)
        if lock is None:
            return None
        try:
            free = self.dc.free_bytes()
            if free is None or arm.queue_mode() == "off":
                return None
            cfg = arm.load_config()
            demand = arm.clear_demand(cfg, free)
            if not demand:
                return None
            scn = Scenario(self.dc, self.evictor)
            scn.begin(CRISIS, free, None, 0, 0, 0)
            def refresh_target(current):
                if arm.queue_mode() == "off":
                    return None
                fresh = arm.clear_demand(cfg, current)
                if fresh and fresh["queue_id"] == demand["queue_id"]:
                    return fresh["target"]

            queue_cleanup = arm.queue_mode() == "on" and arm.disk_cfg(cfg).get("cleanup") == "on"
            result = scn.run(free, None, now=now, target=demand["target"], proactive=True,
                             refresh_target=refresh_target, queue_cleanup=queue_cleanup)
            acted = queue_cleanup or crisis_mode(self.dc) == "on" or self.evictor.mode() == "on"
            self.empty_clear = None
            if not result.get("taken") and not result.get("blocked") and "failed" not in result:
                try:
                    leases_stamp = os.stat(arm.LEASES).st_mtime_ns
                except OSError:
                    leases_stamp = None
                self.empty_clear = ((demand["queue_id"], demand["target"]), free, self.mono(), leases_stamp)
            return arm.record_clear(demand, result, acted)
        except Exception as exc:
            print(f"pressure clear: {exc!r}", file=sys.stderr, flush=True)
            return None
        finally:
            lock.close()

    # --- вопрос человеку о сборках живых владельцев ----------------------------------------

    def ask_tick(self, free, level, inline=False):
        """Ниже ASK_LIVE_FREE_GB или в кризисе — не чаще ASK_EVERY найти простаивающие сборки
        живых владельцев и спросить человека (decisions.json). Ничего не удаляет."""
        crisis = level in (CRISIS, EXTREME)
        if not (crisis or free < ASK_LIVE_FREE_GB * GB):
            return None
        if self.last_ask is not None and self.mono() - self.last_ask < ASK_EVERY:
            return None
        if self.asker is not None and self.asker.is_alive():
            return None
        if ask_mode(self.dc) == "off":
            return None
        self.last_ask = self.mono()
        if inline:
            return self._ask(free, crisis)
        self.asker = threading.Thread(target=self._ask, args=(free, crisis), daemon=True)
        self.asker.start()
        return None

    def _ask(self, free, crisis):
        try:
            return self.dc.scan_live_build_decisions(free, crisis=crisis)
        except Exception as exc:   # вопрос не должен ронять слежение
            print(f"pressure ask: {exc!r}", file=sys.stderr, flush=True)
            return None

    # --- объяснение человеку и вопросы о паузе сборок (heuristics.crisis_explain) -------------

    def explain_tick(self, free, rate, level, inline=False):
        """Ниже CRISIS_EXPLAIN_GB (или в кризисе), пока место тает, и пока объяснение не снято —
        не чаще EXPLAIN_EVERY обновить сводку и вопросы. Ничего не удаляет и не останавливает."""
        dc = self.dc
        crisis = level in (CRISIS, EXTREME)
        if not (self.explaining or crisis or free < dc.CRISIS_EXPLAIN_GB * GB):
            return None
        if self.last_explain is not None and self.mono() - self.last_explain < EXPLAIN_EVERY:
            return None
        if self.explainer is not None and self.explainer.is_alive():
            return None
        self.last_explain = self.mono()
        if inline:
            return self._explain(free, rate, crisis)
        self.explainer = threading.Thread(target=self._explain, args=(free, rate, crisis), daemon=True)
        self.explainer.start()
        return None

    def _explain(self, free, rate, crisis):
        try:
            sec = self.dc.crisis_explain_tick(free, rate, crisis=crisis)
            self.explaining = sec is not None
            return sec
        except Exception as exc:   # объяснение не должно ронять слежение
            print(f"pressure explain: {exc!r}", file=sys.stderr, flush=True)
            return None

    def _run_scenario(self, free, eta_s):
        lock = _pass_lock(self.dc)
        if lock is None:
            return
        try:
            self.scenario.run(free, eta_s)
        except Exception as exc:
            print(f"pressure scenario: {exc!r}", file=sys.stderr, flush=True)
        finally:
            lock.close()

    def running_stale(self, sig, engine_mtime):
        """Настройки или сам движок сменились: защиты считаются при импорте — перезапуск."""
        dc = self.dc
        return dc._config_sig() != sig or _file_mtime(dc.__file__) != engine_mtime


def _file_mtime(path):
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return None


class DiskSentinel:
    """Sample and protect the system reserve independently of eviction and status scans."""

    def __init__(self, dc, clock=time.monotonic):
        self.dc = dc
        self.clock = clock
        self.previous = None

    def tick(self):
        import arm
        free = self.dc.free_bytes()
        now = self.clock()
        previous, self.previous = self.previous, (now, free)
        if free is None:
            return 2
        fall = 0
        if previous and previous[1] is not None and 0 < now - previous[0] <= WAKE_GAP:
            fall = max(0, (previous[1] - free) / (now - previous[0]))
        if arm.queue_mode() != "on" or os.environ.get("DISKCARE_NO_THROTTLE"):
            return TICK
        floor = arm.disk_cfg(arm.load_config())["floor_gb"]
        urgent = free <= (floor + 2) * GB or fall >= 64 * 1024**2
        pause = floor + 1
        if free < pause * GB + fall * TICK or self.dc.load_throttle():
            # A burst that could cross the margin before the next normal sample
            # gets an immediate pause and faster follow-up samples.
            cfg = dict(self.dc.config(), throttle_pause_gb=pause + fall * TICK / GB)
            self.dc.throttle_tick(act=True, free=free, cfg=cfg, managed=True,
                                  eta_s=free / fall if urgent and fall else None)
        return 2 if urgent else TICK

    def run(self, stop):
        while not stop.is_set():
            delay = 2
            try:
                delay = self.tick()
            except Exception as exc:
                print(f"disk sentinel: {exc!r}", file=sys.stderr, flush=True)
            stop.wait(delay)


def run_daemon(dc):
    import fcntl
    os.makedirs(dc.STATE_DIR, exist_ok=True)
    holder = open(os.path.join(dc.STATE_DIR, "pressure-daemon.lock"), "a+")
    try:
        fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("pressure: уже запущен", flush=True)
        return 0
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    daemon = Daemon(dc)
    threading.Thread(target=DiskSentinel(dc).run, args=(stop,), daemon=True).start()
    lock = _pass_lock(dc)
    try:   # в любом режиме: выключили посреди работы — перенесённое вернётся на место
        if lock is not None:
            daemon.evictor.recover()
    except Exception as exc:
        print(f"pressure recover: {exc!r}", file=sys.stderr, flush=True)
    finally:
        if lock is not None:
            lock.close()
    sig_cfg, mtime = dc._config_sig(), _file_mtime(dc.__file__)
    print(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} pressure: старт, режим {daemon.evictor.mode()}", flush=True)
    while not stop.is_set():
        try:
            daemon.tick()
            idle = daemon.worker is None or not daemon.worker.is_alive()
            if idle and daemon.running_stale(sig_cfg, mtime):
                print("pressure: настройки или движок сменились, перезапуск", flush=True)
                holder.close()
                os.execv(sys.executable, [sys.executable] + sys.argv)
        except Exception as exc:   # слежение переживает любую ошибку
            print(f"pressure tick: {exc!r}", file=sys.stderr, flush=True)
        stop.wait(TICK)
    return 0


# --- Хук конца задачи ------------------------------------------------------------------

def task_end(dc, stdin_text):
    """SessionEnd / SubagentStop: сборка этого воркtree больше не нужна — не ждать давления.
    Основной чекаут не трогает. tmp своей задачи тоже: своя задача под защитой движка
    (CURRENT_JOB), её сборки заберёт постоянный процесс, когда задача будет done.
    Никогда не мешает агенту: любая ошибка — тихий выход с кодом 0."""
    try:
        data = json.loads(stdin_text or "{}")
    except ValueError:
        return {"ok": False, "reason": "плохой JSON"}
    cwd = data.get("cwd") if isinstance(data.get("cwd"), str) else None
    scope = []
    if cwd:
        real = os.path.realpath(cwd)
        marker = "/.claude/worktrees/"
        if marker in real:
            head, tail = real.split(marker, 1)
            scope.append(head + marker + tail.split("/", 1)[0])
        elif real.startswith(dc.CODEX_WT + "/"):
            scope.append("/".join(real.split("/")[:len(dc.CODEX_WT.split("/")) + 2]))
    if not scope:
        return {"ok": True, "skipped": "вне воркtree"}
    lock = _pass_lock(dc)
    if lock is None:
        return {"ok": True, "skipped": "идёт проход постоянного процесса"}
    try:
        ev = Evictor(dc)
        rep = ev.run_pass(dc.free_bytes(), None, scope=scope, need=TASK_END_IDLE)
        return {"ok": True, "mode": rep["mode"], "removed": rep["removed"], "would": rep["would"]}
    finally:
        lock.close()


def task_end_snippet(engine_path):
    """Готовый фрагмент настроек: движок сам в настройки пользователя не пишет."""
    cmd = f"/usr/bin/python3 {engine_path} pressure --task-end"
    entry = [{"hooks": [{"type": "command", "command": cmd, "timeout": 90}]}]
    return {"hooks": {"SessionEnd": entry, "SubagentStop": entry}}


# --- Сводка shadow ---------------------------------------------------------------------

def shadow_report(dc, cutoff_s=14 * 86400):
    now = time.time()
    summary = {"would_remove": 0, "would_bytes": 0, "throttle": 0, "escalations": 0, "by_kind": {}, "items": []}
    try:
        lines = open(dc.SHADOW_LOG, encoding="utf-8").read().splitlines()
    except OSError:
        return summary
    for line in lines:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        ev = r.get("event") or ""
        if now - r.get("epoch", 0) > cutoff_s:
            continue
        if ev.startswith("pressure_evict:"):
            summary["would_remove"] += 1
            summary["would_bytes"] += r.get("bytes") or 0
            k = summary["by_kind"].setdefault(r.get("kind"), {"n": 0, "bytes": 0})
            k["n"] += 1
            k["bytes"] += r.get("bytes") or 0
            summary["items"].append({k2: r.get(k2) for k2 in ("ts", "path", "kind", "bytes", "idle_s", "free_bytes", "need_s")})
        elif ev == "pressure_throttle":
            summary["throttle"] += 1
        elif ev == "pressure_escalate":
            summary["escalations"] += 1
    return summary


def crisis_forecast(dc, args):
    """Только чтение: что сделал бы сценарий сейчас при заданном режиме. Никогда не действует."""
    if crisis_mode(dc) == "on":
        print(json.dumps({"refused": "pressure_crisis=on: прогноз только в shadow"}, ensure_ascii=False))
        return 1
    ev = Evictor(dc)
    scn = Scenario(dc, ev)
    free = dc.free_bytes()
    scn.begin(EXTREME, free, None, 0, 0, 0)
    scn.level = EXTREME
    ev.force_weak = True
    rows, blocked = scn.snapshot(time.time(), free)
    if rows is None:
        print(json.dumps({"failed": blocked}, ensure_ascii=False))
        return 1
    by = {}
    for r in rows:
        by.setdefault(RANK_NAMES[r["rank"]], []).append({"path": dc.short(r["cand"].root), "bytes": r["bytes"], "owner": r["owner"],
                                                         "idle_min": int(r["idle"] // 60), "editor": r["editor"]})
    sims = [(s, i.meta.get("name")) for s, i in scn._sim_items()]
    worktrees = [(s.get("whole_bytes") or 0, s.get("name")) for s in scn._dead_worktrees()]
    out = {"free_bytes": free, "by_rank": {k: {"bytes": sum(x["bytes"] for x in v), "items": v} for k, v in by.items()},
           "total_builds": sum(r["bytes"] for r in rows), "paused_allowed": crisis_mode(dc) == "on",
           "sims_bytes": sum(s for s, _ in sims), "sims": sims[:10], "dead_worktrees_bytes": sum(s for s, _ in worktrees),
           "dead_worktrees_n": len(worktrees), "blocked": blocked}
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


# --- CLI ------------------------------------------------------------------------------

def cli(dc, args):
    if args.daemon:
        return run_daemon(dc)
    if args.task_end:
        try:
            result = task_end(dc, sys.stdin.read())
        except Exception as exc:   # хук не должен ломать агента
            result = {"ok": False, "reason": repr(exc)[:200]}
        print(json.dumps(result, ensure_ascii=False))
        return 0
    if args.snippet:
        print(json.dumps(task_end_snippet(os.path.realpath(dc.__file__)), ensure_ascii=False, indent=2))
        return 0
    if args.shadow_report:
        rep = shadow_report(dc)
        print(json.dumps(rep, ensure_ascii=False, indent=1) if args.json else
              f"решений «удалил бы»: {rep['would_remove']}, {dc.fmt(rep['would_bytes'])}; "
              f"очередь сборок: {rep['throttle']}; уведомлений: {rep['escalations']}")
        return 0
    if args.crisis_forecast:
        return crisis_forecast(dc, args)
    if args.once:
        lock = _pass_lock(dc)
        if lock is None:
            print(json.dumps({"busy": True}))
            return 0
        try:
            ev = Evictor(dc)
            rep = ev.run_pass(dc.free_bytes(), None)
        finally:
            lock.close()
        print(json.dumps(rep, ensure_ascii=False, indent=1) if args.json else
              f"режим {rep['mode']}: удалил {len(rep['removed'])}, удалил бы {len(rep['would'])}, "
              f"мешает {len(rep['blockers'])}")
        return 0
    print(json.dumps(dc.pressure_section() or {"installed": False}, ensure_ascii=False, indent=1))
    return 0
