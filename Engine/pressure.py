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
WEAK_HOLDER = ("sourcekit-lsp", "SourceKitService", "sourcekitd")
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


def busy_reason(dc, live, cand, free, builds):
    """Занят ли кандидат. Процесс сборки, cwd, аргументы, открытые файлы — занято всегда.
    Только sourcekit-lsp и его родня при малом месте — не занято (запись уже проверена отдельно)."""
    if not live.ps_ok or not live.lsof_ok:
        return "не удалось проверить процессы"
    by_pid = getattr(live, "by_pid", None) or {p[0]: p for p in live.procs}

    def strong(pids):
        if free >= WEAK_HOLD_GB * GB:
            return bool(pids)
        return any(not any(w in (by_pid.get(pid) or (0, 0, 0, ""))[3] for w in WEAK_HOLDER) for pid in pids)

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
        by_pid = getattr(live, "by_pid", None) or {p[0]: p for p in live.procs}

        def strong(pids):
            if free >= WEAK_HOLD_GB * GB:
                return bool(pids)
            return any(not any(w in (by_pid.get(p) or (0, 0, 0, ""))[3] for w in WEAK_HOLDER) for p in pids)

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
            elif self.mode() == "on" and meta.get("identity") and \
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

    def evict(self, cand, need, free, size, idle):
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
                ident = dc.quarantine(path, entry)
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
            if idle < need:
                report["waiting"] += 1
                if idle < 15 * 60:
                    report["writers"].append(f"{dc.short(cand.root)} (запись {dc.age(idle)} назад)")
                continue
            ready.append((cand, scan.newest, idle))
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
                if not why and recheck.newest is not None and self.clock() - recheck.newest < need:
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
                dc.notify("Диск: нужна ваша помощь", text)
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

    def write_status(self, free, rate, eta_s, now):
        dc = self.dc
        rep = self.last_report or {}
        data = {"mode": self.mode(), "updated_epoch": int(now), "free_bytes": free,
                "rate_bytes_per_s": int(rate) if rate is not None else None,
                "eta_seconds": int(eta_s) if eta_s is not None else None,
                "need_idle_s": required_idle(free, eta_s, ladder_from(dc.load_config())) if free is not None else None,
                "engine_freed_bytes": self.engine_freed, "returned_itself_bytes": self.returned,
                "last_pass": {k: rep.get(k) for k in ("ts", "removed", "would", "exhausted", "failed", "skipped_unchecked")},
                "writers": rep.get("writers") or [], "blockers": (rep.get("blockers") or [])[:10],
                "escalation": self.escalated}
        dc._write_atomic(os.path.join(dc.STATE_DIR, "pressure.json"), json.dumps(data, ensure_ascii=False))


def _build_label(cmd, cwd, dc):
    name = cmd.split(" ", 1)[0].rsplit("/", 1)[-1]
    return f"{name} в {dc.short(cwd)}" if cwd else name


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
        if self.throttle and mode != "off" and not os.environ.get("DISKCARE_NO_THROTTLE"):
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
            self.evictor.write_status(free, rate, eta_s, now)
        return {"free": free, "rate": rate, "eta": eta_s, "throttle": action}

    def running_stale(self, sig, engine_mtime):
        """Настройки или сам движок сменились: защиты считаются при импорте — перезапуск."""
        dc = self.dc
        return dc._config_sig() != sig or _file_mtime(dc.__file__) != engine_mtime


def _file_mtime(path):
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return None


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
