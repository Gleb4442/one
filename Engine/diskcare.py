#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""diskcare — аудит и безопасная чистка диска Mac (движок DiskPulse).

Рассчитан на Mac разработчика, где параллельно идут сессии AI-агентов
(Claude Code) и сборки Xcode/SwiftPM/npm: именно они чаще всего забивают диск
в ноль. Только стандартная библиотека Python 3.9+, без сети.

Личные правила машины — не в коде, а в config.json (см. load_config ниже):
дополнительные защищённые пути, общий склад SPM, имена агентских симуляторов.

    diskcare.py audit  [--big]                 что занимает место и что из этого мусор
    diskcare.py plan   [--deep] [--emergency] [--only a,b] [--skip a,b]
    diskcare.py clean  [--deep] [--emergency] [--only a,b] [--skip a,b] [--budget SEC]
    diskcare.py hook                           для хука SessionStart/SessionEnd (JSON, код 0)
    diskcare.py scheduled                      старый ежечасный режим launchd (оставлен для совместимости)
    diskcare.py watch                          тик launchd раз в 5 мин: замер, тренд, чистка по необходимости
    diskcare.py status [--json]                статус и короткий отчёт (их же читает DiskPulse)

Флаги clean: --json (итог — статус JSON), --trigger app|manual|… (кто позвал, пишется в историю).

Уровни:
  safe — мусор и кэши, которые пересоздаются сами и которыми никто не пользуется
         прямо сейчас. Идут всегда.
  deep — кэши, пересоздание которых стоит времени (полная пересборка,
         симулятор без приложения, pnpm install). Включаются сами при
         свободном < THRESHOLD_GB, флагом --deep или в --emergency.
  ask  — данные человека и чужих программ. Скрипт их НИКОГДА не удаляет, только
         показывает в audit — решает человек.

Удалить можно только путь из белого списка ALLOWED и не из PROTECTED. Проверка
стоит в единственной функции удаления remove(), мимо неё не ходит ни одна
уборка. Всё, что занято живым процессом (lsof), пропускается; если lsof не
ответил, пропускается всё, что зависит от этой проверки.
"""

import argparse
import bisect
import datetime as dt
import glob
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

GB = 1024 ** 3
MB = 1024 ** 2
HOUR = 3600
DAY = 86400

HOME = os.path.realpath(os.path.expanduser("~"))


def H(*parts):
    return os.path.join(HOME, *parts)


def run(args, timeout=60, env=None, any_code=False):
    """stdout внешней команды или None. Ошибка любой природы — это «нет ответа»."""
    try:
        done = subprocess.run(args, capture_output=True, text=True,
                              timeout=timeout, check=False, env=env)
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode == 0 or (any_code and done.stdout):
        return done.stdout
    return None


def user_tmpdir():
    out = run(["getconf", "DARWIN_USER_TEMP_DIR"], timeout=10)
    return os.path.realpath((out or os.environ.get("TMPDIR") or "/tmp").strip())


# --- Где что лежит ---------------------------------------------------------

CLAUDE = H(".claude")
JOBS = H(".claude", "jobs")
DERIVED = H("Library/Developer/Xcode/DerivedData")
MODULE_CACHE = os.path.join(DERIVED, "ModuleCache.noindex")
SIM_DEVICES = H("Library/Developer/CoreSimulator/Devices")
DEVICE_SUPPORT = H("Library/Developer/Xcode/iOS DeviceSupport")

# --- Состояние и личные настройки ------------------------------------------
# Всё, что движок пишет, лежит здесь (DISKCARE_STATE_DIR — для тестов).
STATE_DIR = os.path.realpath(os.path.expanduser(
    os.environ.get("DISKCARE_STATE_DIR") or H("Library/Application Support/diskcare")))
CONFIG = os.path.join(STATE_DIR, "config.json")


def load_config():
    """config.json — необязательные личные правила этой машины:

      notify                  bool  уведомления macOS о нехватке места (true)
      protect                 [str] ещё пути, которые не трогать никогда (с подпапками)
      spm_store               str   общий склад SPM-чекаутов: дубли в DerivedData
                                    заменяются симлинком на него (без него — не трогаются)
      agent_sim_prefix        str   имена симуляторов, которые создают агенты
                                    (например "myapp-"); без него удаляются только
                                    симуляторы с id завершённой задачи Claude в имени
      erase_idle_simulators   bool  стирать крупные простаивающие общие симуляторы (false)
      hotspots                [[подпись, путь]] ещё места для отчёта audit
      orphan_patterns         [str] ещё куски команд долгоживущих dev-процессов,
                                    которые показывать как сирот (например "run-ui.sh")
    """
    cfg = {"notify": True}
    try:
        with open(CONFIG, encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            cfg.update(data)
    except (OSError, ValueError):
        pass
    return cfg


CFG = load_config()


def _cfg_path(value):
    if not isinstance(value, str) or not value.strip():
        return None
    return os.path.realpath(os.path.expanduser(value.strip()))


# Общий склад SPM-чекаутов (если задан): на него смотрят симлинки
# DerivedData/*/SourcePackages, и его самого не трогает ни одна уборка.
SPM_CANONICAL = _cfg_path(CFG.get("spm_store"))
EXTRA_PROTECTED = [p for p in map(_cfg_path, CFG.get("protect") or []) if p]
DELTAS = H("Library/Containers/com.apple.CoreDevice.CoreDeviceService/Data/"
           "Library/Caches/AppInstallationBinaryDeltas")
DOCKER_INSTALL = H("Library/Application Support/com.docker.install/in_progress")
TMPDIR = user_tmpdir()
NSIRD_DIR = os.path.join(TMPDIR, "TemporaryItems")
DOCKER_UPDATES = os.path.join(TMPDIR, "DockerDesktopUpdates")
DATA_VOLUME = "/System/Volumes/Data"
LOG = H("Library/Logs/diskcare.jsonl")

THRESHOLD_GB = 20      # ниже — включается deep
EMERGENCY_GB = 3       # ниже — audit советует --emergency

TERMINAL_STATES = {
    "done", "complete", "completed", "failed", "error",
    "cancelled", "canceled", "killed", "stopped",
}

# Агентские симуляторы. С agent_sim_prefix ("myapp-"): `myapp-<id задачи>-…`,
# `myapp-job-<id>`, `myapp-<тема>`. Без него — только `…job-<id>…`, и только
# если такая задача Claude есть и завершена. Остальные устройства — общие:
# их можно лишь стереть (erase), и то если включено erase_idle_simulators.
_SIM_PREFIX = CFG.get("agent_sim_prefix") if isinstance(CFG.get("agent_sim_prefix"), str) else ""
AGENT_SIM = re.compile("^" + re.escape(_SIM_PREFIX)) if _SIM_PREFIX else re.compile(r"job-[0-9a-f]{8}\b")
AGENT_SIM_JOB = re.compile(
    r"(?:^" + re.escape(_SIM_PREFIX) + r"|job-)([0-9a-f]{8})\b" if _SIM_PREFIX else r"job-([0-9a-f]{8})\b")
ERASE_IDLE_SIMS = CFG.get("erase_idle_simulators") is True

# Процессы, которые держат каталоги, но работой не являются: демоны
# `git fsmonitor--daemon` (при core.fsmonitor=true — по демону на каждый
# воркtree, живут неделями) и Spotlight.
WATCHER_RX = re.compile(r"fsmonitor--daemon|/mds(_stores)?\b|/mdworker|/fseventsd")


def current_job_dir():
    value = os.environ.get("CLAUDE_JOB_DIR")
    if not value:
        return None
    value = value.rstrip("/")
    if os.path.basename(value) == "tmp":
        value = os.path.dirname(value)
    return os.path.realpath(value)


CURRENT_JOB = current_job_dir()


# --- Белый список и защита -------------------------------------------------

def _glob_re(pattern):
    """`*` — внутри одного сегмента пути, `**` — через любые сегменты."""
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("^" + "".join(out) + "$")


ALLOWED = [_glob_re(p) for p in [
    JOBS + "/*/tmp", JOBS + "/*/tmp/**",
    DERIVED + "/*", DERIVED + "/*/**",
    NSIRD_DIR + "/NSIRD_*",
    DOCKER_UPDATES + "/*",
    DOCKER_INSTALL,
    DELTAS + "/*/*",
    DEVICE_SUPPORT + "/*",
    H("Library/Application Support/Code/CachedExtensionVSIXs"),
    H("Library/Caches/com.microsoft.VSCode.ShipIt"),
    H("Library/Caches/Google/Chrome-headless"),
    H(".npm/_cacache"),
    H(".npm/_npx/*"),
    "**/.claude/worktrees/*/Packages/*/.build",
    "**/.claude/worktrees/*/.build",
    "**/.claude/worktrees/*/node_modules",
    "**/.claude/worktrees/*/*/node_modules",
    "**/.claude/worktrees/*/*/*/node_modules",
]]

# Контекст сессий и чужие данные. Префиксы: сам путь и всё под ним.
PROTECTED = [p for p in [
    H(".claude/projects"),         # транскрипты: --resume/--continue, субагенты, память
    H(".claude/file-history"),     # чекпоинты для отката правок
    H(".claude/todos"), H(".claude/plans"), H(".claude/session-env"),
    H(".claude/shell-snapshots"), H(".claude/sessions"), H(".claude/tasks"),
    H(".claude/state"), H(".claude/history.jsonl"), H(".claude/skills"),
    H(".claude/hooks"), H(".claude/agents"), H(".claude/settings.json"),
    H(".claude/jobs/pins.json"),
    H(".claude.json"), H(".claude/CLAUDE.md"), H(".claude/plugins"),   # настройки и MCP
    H(".claude/ide"), H(".agents"),
    CURRENT_JOB,                   # своя задача целиком
    SPM_CANONICAL,                 # общий склад чекаутов (если задан в config.json)
    H("Library/Caches/org.swift.swiftpm"),   # бинарные артефакты SwiftPM
    H(".codex"), H(".gemini"), H(".cursor"),  # контекст других агентов
    H("Library/Keychains"), H("Library/Mail"), H("Library/Messages"),
    H("Documents"), H("Desktop"), H("Pictures"), H("Movies"), H("Music"),
    *EXTRA_PROTECTED,              # личные пути из config.json → protect
] if p]
PROTECTED_RE = [_glob_re(p) for p in [
    JOBS + "/*",                                   # каталог задачи целиком
    JOBS + "/*/work", JOBS + "/*/work/**",
    JOBS + "/*/state.json", JOBS + "/*/timeline.jsonl",
    "**/.claude/worktrees/*",                      # сам воркtree — только кэши внутри
    "**/.git", "**/.git/**",                       # история и незакоммиченное
]]


class Refused(Exception):
    pass


def canonical(path):
    """Путь с раскрытыми симлинками родителя, но не самого конца.

    Сам конец не раскрывается намеренно: DerivedData/*/SourcePackages — симлинк
    на защищённый склад, и удаляется ссылка, а не то, куда она смотрит.
    """
    path = os.path.abspath(path)
    return os.path.join(os.path.realpath(os.path.dirname(path)),
                        os.path.basename(path))


def permitted(path):
    c = canonical(path)
    if not (c.startswith(HOME + "/") or c.startswith(TMPDIR + "/")):
        return False
    for p in PROTECTED:
        if c == p or c.startswith(p + "/"):
            return False
    if any(r.match(c) for r in PROTECTED_RE):
        return False
    return any(r.match(c) for r in ALLOWED)


DRY_RUN = True


def remove(path):
    """Единственная функция удаления файлов. Всё мимо белого списка — отказ."""
    if not isinstance(path, str) or not path.startswith("/"):
        raise Refused(str(path))
    if not permitted(path) or not second_key(path):
        raise Refused(path)
    if DRY_RUN:
        return
    last_look(path)
    if os.path.islink(path) or not os.path.isdir(path):
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
    else:
        # rmtree не ходит по симлинкам внутри — удаляет сами ссылки.
        shutil.rmtree(path, ignore_errors=True)


# --- Второй ключ и последний взгляд ------------------------------------------
# permitted() — первый ключ: белый список по пути. Ниже — независимые от него
# проверки. План собирается минутами (du по десяткам гигабайт), и за это время
# задачу могут продолжить, а сборку или симулятор — запустить. Поэтому прямо
# перед удалением путь проверяется заново по свежему снимку процессов.

GUARD_MAX_AGE = 30            # с: снимок lsof/ps старше — переснять
RECENT_WRITE = 15 * 60        # внутри что-то менялось за 15 мин — значит, живое
RECENT_SCAN_LIMIT = 20000     # сколько записей обойти в поисках свежей


class Skipped(Exception):
    """Путь разрешён, но прямо сейчас занят — пропустить до следующего запуска."""


_GUARD = None   # [Live, когда снят]


def guard_live(fresh=False):
    global _GUARD
    if fresh or _GUARD is None or time.time() - _GUARD[1] > GUARD_MAX_AGE:
        _GUARD = [Live(), time.time()]
    return _GUARD[0]


NEVER_ROOTS = None


def second_key(path):
    """Независимо от белого списка: по полностью раскрытому пути (кроме самой
    конечной ссылки — её удаляют как ссылку) не корень, не защищённое, не
    содержит защищённого и не git."""
    global NEVER_ROOTS
    if NEVER_ROOTS is None:
        NEVER_ROOTS = {os.path.realpath(p) for p in
                       ("/", HOME, CLAUDE, JOBS, DERIVED, SIM_DEVICES, TMPDIR,
                        H("Library"), H("Library/Caches"), H("Developer"))}
    real = canonical(path) if os.path.islink(path) else os.path.realpath(path)
    if real in NEVER_ROOTS:
        return False
    if not (real.startswith(HOME + "/") or real.startswith(TMPDIR + "/")):
        return False
    for p in PROTECTED:
        rp = os.path.realpath(p)
        if real == rp or real.startswith(rp + "/") or rp.startswith(real + "/"):
            return False
    if "/.git/" in real + "/":
        return False
    if not os.path.islink(path) and os.path.isdir(path) \
            and os.path.lexists(os.path.join(path, ".git")):
        return False   # корень репозитория или воркtree
    return True


def recently_written(path, window=RECENT_WRITE, limit=RECENT_SCAN_LIMIT):
    """Есть ли внутри запись моложе window. Обход ограничен: в огромном дереве
    смотрим первые limit записей — свежая сборка пишет везде, её видно сразу."""
    cutoff = time.time() - window
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if st.st_mtime >= cutoff:
        return True
    if os.path.islink(path) or not os.path.isdir(path):
        return False
    stack, seen = [path], 0
    while stack and seen < limit:
        try:
            with os.scandir(stack.pop()) as it:
                for e in it:
                    seen += 1
                    try:
                        est = e.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if est.st_mtime >= cutoff:
                        return True
                    if e.is_dir(follow_symlinks=False):
                        stack.append(e.path)
        except OSError:
            continue
    return False


def last_look(path):
    """Прямо перед удалением: никто не держит, не упоминает, не пишет."""
    live = guard_live()
    if live.busy(path):
        raise Skipped("открыт живым процессом")
    if os.path.isdir(path) and not os.path.islink(path) \
            and live.cmd_mentions(os.path.realpath(path)):
        raise Skipped("упомянут в команде живого процесса")
    if recently_written(path):
        raise Skipped("внутри что-то менялось за последние 15 мин")


def unsaved_git_work(root, depth=3):
    """Репозиторий внутри root с незакоммиченным или неотправленным — путь к нему."""
    if not os.path.isdir(root) or os.path.islink(root):
        return None
    base = root.rstrip("/").count("/")
    for cur, dirs, _files in os.walk(root):
        if cur.count("/") - base >= depth:
            dirs[:] = []
        if os.path.lexists(os.path.join(cur, ".git")):
            dirs[:] = []
            st = run(["git", "-C", cur, "status", "--porcelain"], timeout=30)
            ahead = run(["git", "-C", cur, "rev-list", "--count", "--branches", "--not", "--remotes"],
                        timeout=30)
            if st is None or ahead is None or st.strip() or ahead.strip() not in ("", "0"):
                return cur   # не смогли проверить — тоже считаем ценным
        dirs[:] = [d for d in dirs if d not in ("node_modules", ".build", "DerivedData")]
    return None


def safety_selftest():
    """Перед каждой настоящей чисткой: оба ключа обязаны отказать защищённому.
    Список непустой — правила сломаны, чистить нельзя."""
    j = os.path.join(JOBS, "0000abcd")
    wt = H("Developer/x/.claude/worktrees/w")
    refuse = ["/", HOME, CLAUDE, JOBS, j, os.path.join(j, "work"), os.path.join(j, "state.json"),
              H(".claude/projects"), H(".claude/projects/x/memory/MEMORY.md"),
              H(".claude/projects/x/s.jsonl"), H(".claude/file-history/x"), H(".claude/todos/x"),
              H(".claude.json"), H(".claude/settings.json"), H(".claude/skills/x"),
              H("Documents/x"), H("Desktop/x"), SPM_CANONICAL, H("Library/Caches/org.swift.swiftpm"),
              H(".codex/x"), wt, os.path.join(wt, ".git"), os.path.join(wt, "Sources"),
              H("Developer/x/.git/objects"), *EXTRA_PROTECTED]
    refuse = [p for p in refuse if p]
    if CURRENT_JOB:
        refuse += [CURRENT_JOB, os.path.join(CURRENT_JOB, "tmp")]
    allow = [os.path.join(j, "tmp"), os.path.join(DERIVED, "App-abc")]
    bad = [p for p in refuse if permitted(p) and second_key(p)]
    bad += [p for p in allow if not permitted(p)]
    return bad


def background_priority():
    """Уборка не должна тормозить сессии: CPU nice 10, диск — класс utility."""
    try:
        os.nice(10)
    except OSError:
        pass
    try:
        import ctypes
        libc = ctypes.CDLL("/usr/lib/libSystem.dylib")
        libc.setiopolicy_np(0, 0, 4)   # IOPOL_TYPE_DISK, IOPOL_SCOPE_PROCESS, IOPOL_UTILITY
    except Exception:
        pass


# --- Измерения -------------------------------------------------------------

def du(path, timeout=300):
    """Байты на диске. НИКОГДА не звать на $TMPDIR и /private/var/folders:
    там миллионы пустых NSIRD_* и du висит десятками минут."""
    try:
        if os.path.islink(path):
            return 0
        if not os.path.isdir(path):
            return os.lstat(path).st_blocks * 512
    except OSError:
        return 0
    out = run(["du", "-skx", path], timeout=timeout, any_code=True)
    try:
        return int(out.split()[0]) * 1024 if out else 0
    except (IndexError, ValueError):
        return 0


def newest_mtime(path):
    """mtime самого каталога и его прямых детей — дёшево и обычно достаточно."""
    stamps = []
    try:
        stamps.append(os.lstat(path).st_mtime)
        with os.scandir(path) as it:
            for e in it:
                try:
                    stamps.append(e.stat(follow_symlinks=False).st_mtime)
                except OSError:
                    pass
    except OSError:
        pass
    return max(stamps) if stamps else 0


def free_bytes():
    try:
        return shutil.disk_usage(DATA_VOLUME if os.path.isdir(DATA_VOLUME) else HOME).free
    except OSError:
        return None


def fmt(b):
    if b is None:
        return "?"
    if b >= GB:
        return f"{b / GB:.1f} ГБ"
    if b >= MB:
        return f"{b / MB:.0f} МБ"
    return f"{b / 1024:.0f} КБ"


def age(seconds):
    if seconds is None:
        return "?"
    if seconds < HOUR:
        return f"{int(seconds // 60)} мин"
    if seconds < 2 * DAY:
        return f"{seconds / HOUR:.0f} ч"
    return f"{seconds / DAY:.0f} дн."


def short(path):
    return path.replace(HOME, "~", 1) if path else path


def etime_seconds(text):
    days = 0
    if "-" in text:
        d, text = text.split("-", 1)
        days = int(d)
    parts = [int(x) for x in text.split(":")]
    while len(parts) < 3:
        parts.insert(0, 0)
    h, m, s = parts[-3:]
    return days * DAY + h * HOUR + m * 60 + s


# --- Что живо прямо сейчас ------------------------------------------------

class Live:
    """Снимок процессов и открытых файлов — один на запуск."""

    def __init__(self):
        procs = ps_procs()   # [(pid, ppid, etime_s, command)]
        self.ps_ok = procs is not None
        self.procs = procs or []
        self.by_pid = {p[0]: p for p in self.procs}

        # Все открытые файлы и cwd процессов этого пользователя. lsof выходит
        # с кодом 1, если до какого-то процесса не достучался, — вывод при
        # этом полный, поэтому any_code. Наблюдатели (fsmonitor, Spotlight)
        # держат корень каждого воркtree сутками и работой не являются.
        watchers = {p[0] for p in self.procs if WATCHER_RX.search(p[3])}
        out = run(["lsof", "-n", "-w", "-Fpn"], timeout=120, any_code=True)
        self.lsof_ok = bool(out)
        names = set()
        pid = None
        for line in (out or "").splitlines():
            if line.startswith("p"):
                try:
                    pid = int(line[1:])
                except ValueError:
                    pid = None
            elif line.startswith("n/") and pid not in watchers:
                names.add(line[1:])
        self.open_set = names
        self.open_sorted = sorted(names)
        self._deleted = None

    def busy(self, path):
        """Кто-то держит этот путь или что-то под ним (или lsof не ответил)."""
        if not self.lsof_ok:
            return True
        p = os.path.realpath(path)
        if p in self.open_set:
            return True
        prefix = p + "/"
        i = bisect.bisect_left(self.open_sorted, prefix)
        return i < len(self.open_sorted) and self.open_sorted[i].startswith(prefix)

    def cmd_mentions(self, needle):
        if not self.ps_ok:
            return True
        return any(needle in p[3] for p in self.procs)

    def cmd_matches(self, pattern):
        if not self.ps_ok:
            return True
        rx = re.compile(pattern)
        return any(rx.search(p[3]) for p in self.procs)

    def building(self):
        return self.cmd_matches(BUILD_RX.pattern)

    def deleted_open(self):
        """(pid, command, size, name) удалённых, но всё ещё открытых файлов."""
        if self._deleted is None:
            self._deleted = []
            out = run(["lsof", "-nP", "-w", "+L1", "-Fpcsn"], timeout=60, any_code=True)
            pid = cmd = size = None
            for line in (out or "").splitlines():
                tag, val = line[:1], line[1:]
                if tag == "p":
                    pid, cmd, size = int(val), None, None
                elif tag == "c":
                    cmd = val
                elif tag == "f":
                    size = None
                elif tag == "s":
                    try:
                        size = int(val)
                    except ValueError:
                        size = None
                elif tag == "n" and size:
                    self._deleted.append((pid, cmd, size, val))
        return self._deleted


DAEMON_ROSTER = H(".claude/daemon/roster.json")


def live_job_ids():
    """Задачи, у которых сейчас жив процесс сессии, — по реестру демона Claude.

    Состояние в state.json для этого не годится: фоновая сессия, ждущая ответа
    человека, пишет «done», хотя открыта и продолжит работу с его следующим
    сообщением (12.10 старый хук так стёр tmp живой сессии через 10 мин).
    None — реестр не прочитать: тогда живой считается любая задача.
    """
    try:
        with open(DAEMON_ROSTER, encoding="utf-8") as fh:
            workers = json.load(fh).get("workers")
    except (OSError, ValueError, AttributeError):
        return None
    if not isinstance(workers, dict):
        return None
    live = set()
    for jid, w in workers.items():
        for key in ("pid", "replPid"):
            pid = w.get(key) if isinstance(w, dict) else None
            if not isinstance(pid, int) or pid <= 0:
                continue
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                continue
            except OSError:
                pass   # чужой или недоступный — считаем живым
            live.add(jid)
            break
    return live


def load_jobs():
    jobs = {}
    if not os.path.isdir(JOBS):
        return jobs
    now = time.time()
    live = live_job_ids()
    for entry in os.listdir(JOBS):
        path = os.path.join(JOBS, entry)
        if not os.path.isdir(path):
            continue
        state, idle = None, None
        try:
            state_path = os.path.join(path, "state.json")
            idle = now - os.path.getmtime(state_path)
            with open(state_path, encoding="utf-8") as fh:
                state = json.load(fh).get("state")
        except (OSError, ValueError):
            pass
        alive = live is None or entry in live
        # «Завершена» = терминальное состояние И процесса сессии больше нет.
        terminal = isinstance(state, str) and state.lower() in TERMINAL_STATES and not alive
        jobs[entry] = {"dir": os.path.realpath(path), "state": state,
                       "idle": idle, "terminal": terminal, "alive": alive}
    return jobs


# --- Репозитории и воркtree -----------------------------------------------

def repo_roots():
    found = set()
    for pat in (H("Developer/*/.claude/worktrees"), H("Desktop/*/.claude/worktrees"),
                H("*/.claude/worktrees")):
        for wt_dir in glob.glob(pat):
            found.add(os.path.realpath(os.path.dirname(os.path.dirname(wt_dir))))
    return sorted(found)


def worktrees(repo):
    base = os.path.join(repo, ".claude", "worktrees")
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return []
    return [os.path.realpath(os.path.join(base, n)) for n in names
            if os.path.isdir(os.path.join(base, n))]


def git_dir(wt):
    dotgit = os.path.join(wt, ".git")
    if os.path.isdir(dotgit):
        return dotgit
    try:
        with open(dotgit, encoding="utf-8") as fh:
            text = fh.read().strip()
    except OSError:
        return None
    if text.startswith("gitdir:"):
        g = text.split(":", 1)[1].strip()
        return g if os.path.isabs(g) else os.path.normpath(os.path.join(wt, g))
    return None


def worktree_last_activity(wt):
    g = git_dir(wt)
    stamps = []
    for p in ([os.path.join(g, "index"), os.path.join(g, "HEAD"),
               os.path.join(g, "logs", "HEAD")] if g else []) + [wt]:
        try:
            stamps.append(os.path.getmtime(p))
        except OSError:
            pass
    return max(stamps) if stamps else None


def worktree_of(path):
    m = re.match(r"^(.*/\.claude/worktrees/[^/]+)(/|$)", path or "")
    return os.path.realpath(m.group(1)) if m else None


# --- Контекст запуска ------------------------------------------------------

class Ctx:
    def __init__(self, mode, deep=False, emergency=False, budget=None):
        self.mode = mode
        self.now = time.time()
        self.free_before = free_bytes()
        low = self.free_before is not None and self.free_before < THRESHOLD_GB * GB
        self.emergency = emergency
        self.deep = deep or emergency or low
        self.live = Live()
        self.jobs = load_jobs()
        # «Отстойка»: сколько после завершения задачи ждать, прежде чем брать её tmp.
        # Два часа, а не десять минут, как у старого сторожа: к завершённой задаче
        # часто возвращаются тем же разговором, и её скрипты нужны снова.
        self.job_settle = 10 * 60 if emergency else 2 * HOUR
        self.noplist_age = HOUR if emergency else 6 * HOUR
        self.sim_job_settle = 10 * 60 if emergency else HOUR
        self.deadline = self.now + budget if budget else None

    def out_of_time(self):
        return self.deadline is not None and time.time() > self.deadline


class Item:
    __slots__ = ("sweep", "tier", "desc", "size", "action", "approx")

    def __init__(self, sweep, tier, desc, size, action, approx=False):
        self.sweep, self.tier, self.desc = sweep, tier, desc
        self.size, self.action, self.approx = size, action, approx


# --- Уборки: safe -----------------------------------------------------------

def sweep_jobs_tmp(ctx):
    """tmp завершённых фоновых задач. Главная причина аварии 2026-09-05 (24 ГБ)."""
    for jid, job in sorted(ctx.jobs.items()):
        tmp = os.path.join(job["dir"], "tmp")
        if not os.path.isdir(tmp) or os.path.islink(tmp):
            continue
        if CURRENT_JOB and job["dir"] == CURRENT_JOB:
            continue
        if not job["terminal"] or job["idle"] is None or job["idle"] < ctx.job_settle:
            continue
        if ctx.live.busy(tmp) or ctx.live.cmd_mentions(job["dir"]):
            continue
        if unsaved_git_work(tmp):
            continue   # там незакоммиченная или неотправленная работа — решает человек
        size = du(tmp)
        if size < MB:
            continue
        yield Item("jobs_tmp", "safe",
                   f"tmp задачи {jid} ({job['state']} {age(job['idle'])} назад)",
                   size, lambda j=jid, p=tmp: drop_job_tmp(ctx, j, p))


def drop_job_tmp(ctx, jid, tmp):
    """Задачу могли продолжить, пока шёл план, — перечитать её состояние."""
    job = load_jobs().get(jid)
    if not job or not job["terminal"] or job["idle"] is None or job["idle"] < ctx.job_settle:
        raise Skipped(f"задача {jid} снова активна")
    if not DRY_RUN:
        live = guard_live()
        if live.cmd_mentions(job["dir"]) or live.cmd_mentions("jobs/" + jid):
            raise Skipped(f"задачу {jid} использует живой процесс")
        if unsaved_git_work(tmp):
            raise Skipped("в tmp появилась несохранённая работа в git")
    remove(tmp)


def derived_projects():
    if not os.path.isdir(DERIVED):
        return
    for entry in sorted(os.listdir(DERIVED)):
        path = os.path.join(DERIVED, entry)
        if entry.endswith(".noindex") or os.path.islink(path) or not os.path.isdir(path):
            continue
        info = os.path.join(path, "info.plist")
        ws, accessed, has_plist = None, None, os.path.isfile(info)
        if has_plist:
            try:
                with open(info, "rb") as fh:
                    plist = plistlib.load(fh)
                ws = plist.get("WorkspacePath")
                stamp = plist.get("LastAccessedDate")
                accessed = stamp.timestamp() if hasattr(stamp, "timestamp") else None
            except (OSError, ValueError, plistlib.InvalidFileException):
                pass
        yield {"path": path, "name": entry, "ws": ws,
               "accessed": accessed, "has_plist": has_plist}


def sweep_derived_orphans(ctx):
    """DerivedData, чей проект (воркtree) удалён, и недособранные остатки."""
    for d in derived_projects():
        path = d["path"]
        if d["ws"] and os.path.exists(d["ws"]):
            continue
        if d["ws"]:
            reason = f"проекта нет: {short(d['ws'])}"
        else:
            idle = ctx.now - newest_mtime(path)
            if idle < ctx.noplist_age:
                continue   # сборка могла только начаться и ещё не записала info.plist
            reason = f"без info.plist, не трогали {age(idle)}"
        if ctx.live.busy(path) or ctx.live.cmd_mentions(path):
            continue
        yield Item("derived_orphans", "safe", f"DerivedData {d['name']} — {reason}",
                   du(path), lambda p=path: remove(p))


def pif_dirs():
    tail = "Build/Intermediates.noindex/XCBuildData/PIFCache"
    pats = [f"{DERIVED}/*/{tail}", f"{JOBS}/*/tmp/*/{tail}", f"{JOBS}/*/tmp/*/*/{tail}"]
    seen = set()
    for pat in pats:
        for p in glob.glob(pat):
            rp = os.path.realpath(p)
            if rp not in seen:
                seen.add(rp)
                yield p


def sweep_pif(ctx):
    """PIFCache: на каждую сборку пишется новый набор, старые не читаются никогда.
    9,8 ГБ за неделю (2026-09-12). Промах кэша стоит ноль — перекомпиляции нет."""
    cutoff = ctx.now - DAY
    for pif in pif_dirs():
        files, size = [], 0
        for root, _dirs, names in os.walk(pif):
            for name in names:
                fp = os.path.join(root, name)
                try:
                    st = os.lstat(fp)
                except OSError:
                    continue
                if st.st_mtime < cutoff:
                    files.append(fp)
                    size += st.st_blocks * 512
        if files:
            yield Item("pif", "safe",
                       f"PIFCache старше суток: {len(files)} файлов в {short(pif)}",
                       size, lambda fs=files: [remove(f) for f in fs])


def sweep_module_cache(ctx):
    """ModuleCache.noindex: записи старше двух суток. При открытом Xcode безопасно
    (проверено 2026-09-12 на параллельной сборке — BUILD SUCCEEDED)."""
    if not os.path.isdir(MODULE_CACHE):
        return
    cutoff = ctx.now - 2 * DAY
    old = []
    with os.scandir(MODULE_CACHE) as it:
        for e in it:
            if e.is_dir(follow_symlinks=False) and newest_mtime(e.path) < cutoff:
                old.append(e.path)
    if old:
        size = sum(du(p) for p in old)
        yield Item("module_cache", "safe",
                   f"ModuleCache.noindex: {len(old)} записей старше 2 дн.",
                   size, lambda ps=old: [remove(p) for p in ps])


def _nsird_scan(cutoff, deadline=None, delete=False):
    """(старых, всего, дошли ли до конца). Только os.scandir: ls/du тут виснут."""
    old = total = 0
    try:
        with os.scandir(NSIRD_DIR) as it:
            for e in it:
                total += 1
                if deadline and not total % 2000 and time.time() > deadline:
                    return old, total, False
                if not e.name.startswith("NSIRD_"):
                    continue
                try:
                    if e.stat(follow_symlinks=False).st_mtime >= cutoff:
                        continue
                    if delete:
                        if not permitted(e.path):
                            continue
                        if not DRY_RUN:
                            os.rmdir(e.path)   # непустой каталог rmdir не удалит
                    old += 1
                except OSError:
                    pass
    except OSError:
        pass
    return old, total, True


def sweep_nsird(ctx):
    """Пустые каталоги NSIRD_Xcode_* в $TMPDIR/TemporaryItems. Xcode не убирает за
    собой ~200 тыс. в сутки: байтов ноль, но inode и таблица каталога растут, а
    du/ls/Spotlight по /private/var/folders виснут. 2026-09-23 их было 4,8 млн."""
    if not os.path.isdir(NSIRD_DIR):
        return
    cutoff = ctx.now - DAY
    cap = 3 if ctx.mode == "hook" else 15   # хук не должен держать старт сессии
    old, total, complete = _nsird_scan(cutoff, deadline=time.time() + cap)
    if not old:
        return
    note = "" if complete else f" (скан за {cap} с прошёл {total} записей, всего больше)"
    # ~4 КБ метаданных на каталог — грубо; фактический эффект виден в df и iused.
    yield Item("nsird", "safe",
               f"{'≥' if not complete else ''}{old} пустых NSIRD_* старше суток{note}",
               old * 4096,
               lambda: _nsird_scan(cutoff, deadline=ctx.deadline, delete=True),
               approx=True)


def sweep_coredevice_deltas(ctx):
    """Дельты установки приложения на iPhone (devicectl): ~250 МБ на каждую
    установку, не чистятся никем (3 ГБ на 2026-09-23). Две свежие — база для
    следующей установки, остальное мусор."""
    if not os.path.isdir(DELTAS):
        return
    cutoff = ctx.now - 2 * DAY
    for bundle in sorted(os.listdir(DELTAS)):
        bdir = os.path.join(DELTAS, bundle)
        if not os.path.isdir(bdir):
            continue
        subs = [os.path.join(bdir, s) for s in os.listdir(bdir)
                if os.path.isdir(os.path.join(bdir, s))]
        subs.sort(key=newest_mtime, reverse=True)
        stale = [s for s in subs[2:] if newest_mtime(s) < cutoff and not ctx.live.busy(s)]
        if stale:
            size = sum(du(s) for s in stale)
            yield Item("coredevice_deltas", "safe",
                       f"дельты установки {bundle} на iPhone: {len(stale)} старых (2 свежие оставлены)",
                       size, lambda ps=stale: [remove(p) for p in ps])


def attached_images():
    out = run(["hdiutil", "info"], timeout=30) or ""
    for block in out.split("================================================"):
        image = re.search(r"^image-path\s*:\s*(.+)$", block, re.M)
        if not image:
            continue
        pid = re.search(r"^process ID\s*:\s*(\d+)", block, re.M)
        devs = re.findall(r"^(/dev/disk\d+)\s", block, re.M)
        yield {"image": image.group(1).strip(),
               "pid": int(pid.group(1)) if pid else None,
               "dev": devs[0] if devs else None}


def sweep_docker(ctx):
    """Остатки обновлений Docker Desktop: недокачанная копия приложения (2,1 ГБ,
    дважды), скачанные .dmg и — хуже всего — подключённые неделями образы, файл
    которых уже удалён: место не вернётся, пока образ не отключить."""
    held = {}
    for pid, _cmd, size, name in ctx.live.deleted_open():
        if "DockerDesktopUpdates" in name:
            held[pid] = held.get(pid, 0) + size
    attached = set()
    for img in attached_images():
        if "DockerDesktopUpdates" not in img["image"] or not img["dev"]:
            continue
        attached.add(os.path.realpath(img["image"]) if os.path.exists(img["image"]) else img["image"])
        proc = ctx.live.by_pid.get(img["pid"]) if img["pid"] else None
        up = proc[2] if proc else None
        if up is not None and up < DAY:
            continue   # свежий — может идти обновление прямо сейчас
        gone = not os.path.exists(img["image"])
        size = held.get(img["pid"], 0) if gone else du(img["image"])
        dev, image = img["dev"], img["image"]

        def detach(dev=dev, image=image, gone=gone):
            if DRY_RUN:
                return
            if run(["hdiutil", "detach", dev], timeout=60) is None:
                raise RuntimeError(f"hdiutil detach {dev} не прошёл — образ чем-то занят")
            if not gone:
                remove(image)
        yield Item("docker", "safe",
                   f"отключить образ обновления Docker {os.path.basename(img['image'])}"
                   f" (подключён {age(up)}{', файл уже удалён' if gone else ''})",
                   size, detach)
    if os.path.isdir(DOCKER_UPDATES):
        for name in os.listdir(DOCKER_UPDATES):
            p = os.path.join(DOCKER_UPDATES, name)
            if os.path.realpath(p) in attached:
                continue   # удалится следующим запуском, после отключения образа
            if ctx.now - newest_mtime(p) > DAY and not ctx.live.busy(p):
                yield Item("docker", "safe", f"скачанное обновление Docker {name}",
                           du(p), lambda p=p: remove(p))
    if os.path.isdir(DOCKER_INSTALL):
        if ctx.now - newest_mtime(DOCKER_INSTALL) > 6 * HOUR and not ctx.live.busy(DOCKER_INSTALL):
            yield Item("docker", "safe", "недокачанная копия Docker.app (com.docker.install/in_progress)",
                       du(DOCKER_INSTALL), lambda: remove(DOCKER_INSTALL))


def sweep_tool_caches(ctx):
    """Быстрые кэши инструментов — удаление каталогов, без внешних команд."""
    npm_cache = H(".npm/_cacache")
    if os.path.isdir(npm_cache) and not ctx.live.cmd_matches(r"(^|/)(npm|npx)(\s|$)|npm-cli\.js"):
        size = du(npm_cache)
        if size > 100 * MB:
            yield Item("tool_caches", "safe", "кэш npm (~/.npm/_cacache)", size,
                       lambda: remove(npm_cache))
    npx = H(".npm/_npx")
    if os.path.isdir(npx):
        for h in os.listdir(npx):
            p = os.path.join(npx, h)
            # MCP-серверы и CLI, запущенные через npx, живут прямо отсюда.
            if ctx.live.cmd_mentions("_npx/" + h) or ctx.live.busy(p):
                continue
            if ctx.now - newest_mtime(p) > 3 * DAY:
                size = du(p)
                if size > 20 * MB:
                    yield Item("tool_caches", "safe", f"npx-пакет {h} (не запущен, >3 дн.)",
                               size, lambda p=p: remove(p))
    for label, p, min_age in [
        ("VS Code: кэш VSIX расширений", H("Library/Application Support/Code/CachedExtensionVSIXs"), DAY),
        ("VS Code: остатки автообновления (ShipIt)", H("Library/Caches/com.microsoft.VSCode.ShipIt"), DAY),
        ("кэш headless Chrome (прогоны Mini App)", H("Library/Caches/Google/Chrome-headless"), HOUR),
    ]:
        if os.path.isdir(p) and ctx.now - newest_mtime(p) > min_age and not ctx.live.busy(p):
            size = du(p)
            if size > 50 * MB:
                yield Item("tool_caches", "safe", label, size, lambda p=p: remove(p))
    if os.path.isdir(DEVICE_SUPPORT):
        vers = sorted((os.path.join(DEVICE_SUPPORT, v) for v in os.listdir(DEVICE_SUPPORT)),
                      key=newest_mtime, reverse=True)
        for v in vers[2:]:
            yield Item("tool_caches", "safe", f"символы старой iOS {os.path.basename(v)}",
                       du(v), lambda p=v: remove(p))
    raw = run(["xcrun", "simctl", "list", "devices", "unavailable", "-j"], timeout=60)
    if raw:
        try:
            devs = [d for ds in json.loads(raw).get("devices", {}).values() for d in ds]
        except ValueError:
            devs = []
        if devs:
            size = sum(du(os.path.join(SIM_DEVICES, d.get("udid", "-"))) for d in devs)

            def delete_unavailable():
                if not DRY_RUN:
                    run(["xcrun", "simctl", "delete", "unavailable"], timeout=300)
            yield Item("tool_caches", "safe",
                       f"симуляторы без рантайма: {len(devs)} (simctl delete unavailable)",
                       size, delete_unavailable)


def _find_bin(name):
    extra = [H("Library/pnpm"), "/opt/homebrew/bin", "/usr/local/bin", H(".local/bin"),
             H(".bun/bin")] + sorted(glob.glob(H(".nvm/versions/node/*/bin")), reverse=True)
    path = os.pathsep.join([os.environ.get("PATH", "")] + extra)
    return shutil.which(name, path=path)


def _cmd_action(args, timeout=900):
    env = dict(os.environ, HOMEBREW_NO_AUTO_UPDATE="1", HOMEBREW_NO_ENV_HINTS="1")

    def act():
        if not DRY_RUN:
            run(args, timeout=timeout, env=env, any_code=True)
    return act


def sweep_pkg_prune(ctx):
    """Медленные чистки пакетных менеджеров своими же командами."""
    pnpm = _find_bin("pnpm")
    if pnpm and not ctx.live.cmd_matches(r"(^|/)pnpm(\s|$)|pnpm\.c?js"):
        store = (run([pnpm, "store", "path"], timeout=30) or "").strip()
        if store and os.path.isdir(store):
            size = du(store)
            if size > 500 * MB:
                yield Item("pkg_prune", "safe",
                           f"pnpm store prune (склад {fmt(size)}, уйдут пакеты без ссылок)",
                           size // 3, _cmd_action([pnpm, "store", "prune"]), approx=True)
    uv = _find_bin("uv")
    uv_cache = H(".cache/uv")
    if uv and os.path.isdir(uv_cache) and not ctx.live.cmd_matches(r"(^|/)uvx?(\s|$)"):
        size = du(uv_cache)
        if size > 300 * MB:
            yield Item("pkg_prune", "safe", f"uv cache prune (кэш {fmt(size)})",
                       size // 3, _cmd_action([uv, "cache", "prune"]), approx=True)
    for brew in ("/opt/homebrew/bin/brew", "/usr/local/bin/brew"):
        if not os.path.exists(brew) or ctx.live.cmd_matches(r"(^|/)brew\s"):
            continue
        env = dict(os.environ, HOMEBREW_NO_AUTO_UPDATE="1", HOMEBREW_NO_ENV_HINTS="1")
        out = run([brew, "cleanup", "-n", "--prune=14"], timeout=300, env=env, any_code=True) or ""
        m = re.search(r"free approximately ([\d.]+)\s*([KMG]B)", out)
        if not m:
            continue
        size = float(m.group(1)) * {"KB": 1024, "MB": MB, "GB": GB}[m.group(2)]
        if size > 50 * MB:
            yield Item("pkg_prune", "safe", f"brew cleanup ({os.path.dirname(os.path.dirname(brew))})",
                       int(size), _cmd_action([brew, "cleanup", "--prune=14"]))


# --- Уборки: deep ----------------------------------------------------------

def sweep_derived_idle(ctx):
    """Живой DerivedData, которым давно не пользуются. Пересоберётся (~5 мин с
    общим складом SPM), но место — 3–5 ГБ на каждый воркtree."""
    for d in derived_projects():
        ws, path = d["ws"], d["path"]
        if not (ws and os.path.exists(ws)):
            continue
        idle = ctx.now - d["accessed"] if d["accessed"] else None
        wt = worktree_of(os.path.realpath(ws))
        reason = None
        if idle is not None and idle >= 7 * DAY:
            reason = f"не открывался {age(idle)}"
        elif wt:
            last = worktree_last_activity(wt)
            if last and ctx.now - last >= DAY and not ctx.live.busy(wt):
                reason = f"воркtree {os.path.basename(wt)} без активности {age(ctx.now - last)}"
        if not reason:
            continue
        if ctx.live.busy(path) or ctx.live.cmd_mentions(path):
            continue
        yield Item("derived_idle", "deep", f"DerivedData {d['name']} — {reason}",
                   du(path), lambda p=path: remove(p))


def sweep_sims(ctx):
    """Симуляторы. Агентские устройства мёртвых задач — удалить (2–4 ГБ каждое);
    общие именованные — только стереть, и только выключенные и крупные."""
    raw = run(["xcrun", "simctl", "list", "devices", "-j"], timeout=60)
    if not raw:
        return
    try:
        catalog = json.loads(raw).get("devices", {})
    except ValueError:
        return
    for devices in catalog.values():
        for dev in devices:
            name, udid = dev.get("name") or "", dev.get("udid") or ""
            path = os.path.join(SIM_DEVICES, udid)
            if dev.get("state") != "Shutdown" or not os.path.isdir(path):
                continue   # загруженное устройство — чей-то живой прогон
            if ctx.live.busy(path) or ctx.live.cmd_mentions(udid):
                continue
            last = newest_mtime(path)
            booted = dev.get("lastBootedAt")
            if booted:
                try:
                    last = max(last, dt.datetime.strptime(booted, "%Y-%m-%dT%H:%M:%SZ")
                               .replace(tzinfo=dt.timezone.utc).timestamp())
                except ValueError:
                    pass
            idle = ctx.now - last
            if AGENT_SIM.search(name):
                m = AGENT_SIM_JOB.search(name)
                job = ctx.jobs.get(m.group(1)) if m else None
                if job:
                    if not job["terminal"] or (job["idle"] or 0) < ctx.sim_job_settle:
                        continue
                    why = f"задача {m.group(1)} {job['state']} {age(job['idle'])} назад"
                elif not _SIM_PREFIX:
                    continue   # без agent_sim_prefix хозяин должен быть известен
                elif m:
                    # id задачи в имени есть, а каталога задачи нет — её удалили.
                    if idle < ctx.sim_job_settle:
                        continue
                    why = f"задачи {m.group(1)} больше нет, не запускался {age(idle)}"
                elif idle < DAY:
                    continue   # `<префикс><тема>` без id — хозяин неизвестен, ждём сутки
                else:
                    why = f"хозяина нет, не запускался {age(idle)}"
                size = du(path)

                def delete(udid=udid, path=path):
                    if not DRY_RUN:
                        sim_still_idle(udid, path)
                        run(["xcrun", "simctl", "delete", udid], timeout=120)
                yield Item("sims", "deep", f"удалить симулятор «{name}» — {why}", size, delete)
            else:
                if not ERASE_IDLE_SIMS or idle < HOUR:
                    continue
                size = du(path)
                if size < GB:
                    continue

                def erase(udid=udid, path=path):
                    if not DRY_RUN:
                        sim_still_idle(udid, path)
                        run(["xcrun", "simctl", "erase", udid], timeout=120)
                yield Item("sims", "deep",
                           f"стереть общий симулятор «{name}» (устройство остаётся, приложение ставить заново)",
                           size, erase)


def sim_still_idle(udid, path):
    """Симулятор могли загрузить, пока шёл план."""
    raw = run(["xcrun", "simctl", "list", "devices", "-j"], timeout=60)
    try:
        devs = [d for ds in json.loads(raw or "").get("devices", {}).values() for d in ds]
    except ValueError:
        devs = None
    if devs is None:
        raise Skipped("simctl не ответил")
    state = next((d.get("state") for d in devs if d.get("udid") == udid), None)
    if state != "Shutdown":
        raise Skipped(f"симулятор сейчас {state or 'не найден'}")
    live = guard_live()
    if live.busy(path) or live.cmd_mentions(udid):
        raise Skipped("симулятор использует живой процесс")


def sweep_spm(ctx):
    """Дубли SPM-чекаутов (крупные SDK — гигабайты на копию) сводятся к общему
    складу из config.json → spm_store: копия удаляется, на её месте симлинк."""
    if not SPM_CANONICAL or not os.path.isdir(SPM_CANONICAL) or os.path.islink(SPM_CANONICAL):
        return
    if ctx.live.building():
        return   # склад во время сборки только читается — по mtime живое не отличить
    for d in derived_projects():
        sp = os.path.join(d["path"], "SourcePackages")
        if os.path.islink(sp) or not os.path.isdir(os.path.join(sp, "checkouts")):
            continue
        if ctx.live.busy(sp) or ctx.now - newest_mtime(sp) < HOUR:
            continue
        size = du(sp)

        def relink(sp=sp):
            remove(sp)
            if not DRY_RUN and not os.path.exists(sp):
                try:
                    os.symlink(SPM_CANONICAL, sp)
                except OSError:
                    pass
        yield Item("spm_dedupe", "deep", f"дубль SPM-чекаутов в {d['name']} → симлинк на {os.path.basename(SPM_CANONICAL)}",
                   size, relink)


def sweep_worktree_caches(ctx):
    """Сборочные кэши в воркtree без активности сутки: Packages/*/.build (крупные
    SDK — до нескольких ГБ) и node_modules. Сам воркtree, ветка и
    незакоммиченная работа остаются; уходит только то, что в .gitignore."""
    for repo in repo_roots():
        for wt in worktrees(repo):
            last = worktree_last_activity(wt)
            if not last or ctx.now - last < DAY or ctx.live.busy(wt):
                continue
            cands = glob.glob(os.path.join(wt, "Packages", "*", ".build")) + [os.path.join(wt, ".build")]
            for depth in ("", "*", "*/*"):
                cands += glob.glob(os.path.join(wt, depth, "node_modules"))
            for c in cands:
                if os.path.islink(c) or not os.path.isdir(c):
                    continue   # симлинк на общий node_modules места не занимает
                size = du(c)
                if size < 50 * MB:
                    continue
                yield Item("worktree_caches", "deep",
                           f"{os.path.basename(repo)}/{os.path.basename(wt)}: {os.path.relpath(c, wt)}"
                           f" (воркtree без активности {age(ctx.now - last)})",
                           size, lambda p=c: remove(p))


# Порядок = порядок исполнения. В --emergency сначала самое крупное и быстрое.
SWEEPS = [
    # имя,              уровень, функция,               флаги
    ("jobs_tmp",          "safe", sweep_jobs_tmp,          set()),
    ("derived_orphans",   "safe", sweep_derived_orphans,   set()),
    ("pif",               "safe", sweep_pif,               set()),
    ("module_cache",      "safe", sweep_module_cache,      set()),
    ("docker",            "safe", sweep_docker,            set()),
    ("coredevice_deltas", "safe", sweep_coredevice_deltas, {"containers"}),
    ("tool_caches",       "safe", sweep_tool_caches,       set()),
    ("pkg_prune",         "safe", sweep_pkg_prune,         {"slow"}),
    ("derived_idle",      "deep", sweep_derived_idle,      set()),
    ("sims",              "deep", sweep_sims,              set()),
    ("spm_dedupe",        "deep", sweep_spm,               set()),
    ("worktree_caches",   "deep", sweep_worktree_caches,   set()),
    ("nsird",             "safe", sweep_nsird,             {"long"}),
]
EMERGENCY_ORDER = ["jobs_tmp", "derived_orphans", "sims", "derived_idle", "pif",
                   "docker", "coredevice_deltas", "worktree_caches", "module_cache",
                   "spm_dedupe", "tool_caches", "nsird"]


def collect(ctx, only=None, skip=None, quiet=False):
    items = []
    order = SWEEPS
    if ctx.emergency:
        rank = {n: i for i, n in enumerate(EMERGENCY_ORDER)}
        order = sorted(SWEEPS, key=lambda s: rank.get(s[0], 99))
    for name, tier, func, flags in order:
        if only and name not in only:
            continue
        if skip and name in skip:
            continue
        if tier == "deep" and not ctx.deep:
            continue
        if "slow" in flags and (ctx.mode in ("hook", "scheduled", "watch", "app") or ctx.emergency):
            continue   # brew/pnpm/uv идут минутами — не в хуке, не в фоне, не по кнопке, не в аварии
        if "containers" in flags and ctx.mode in ("scheduled", "watch", "app"):
            continue   # launchd/DiskPulse получили бы запрос TCC на чужой контейнер
        try:
            for item in func(ctx):
                items.append(item)
        except Exception as exc:  # одна сломанная уборка не должна срывать остальные
            if not quiet:
                print(f"  ! уборка {name} упала при планировании: {exc}", file=sys.stderr)
    return items


def print_plan(items, ctx):
    total = {"safe": 0, "deep": 0}
    for tier, title in (("safe", "SAFE — мусор и кэши, пересоздаются сами"),
                        ("deep", "DEEP — кэши, пересоздание которых стоит времени")):
        rows = [i for i in items if i.tier == tier]
        if not rows:
            continue
        print(f"\n{title}:")
        for i in rows:
            mark = "≈" if i.approx else " "
            print(f"  {mark}{fmt(i.size):>9}  [{i.sweep}] {i.desc}")
            total[tier] += i.size
    print()
    print(f"Итого: safe ≈ {fmt(total['safe'])}, deep ≈ {fmt(total['deep'])}"
          f" (deep {'включён' if ctx.deep else 'выключен: свободно ≥ ' + str(THRESHOLD_GB) + ' ГБ, --deep чтобы включить'})")
    print("Оценка по du: клоны APFS (cp -c) считаются дважды — фактический итог смотреть по df.")


def log_run(ctx, results, free_after):
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "ts": dt.datetime.now().isoformat(timespec="seconds"),
                "mode": ctx.mode, "emergency": ctx.emergency, "deep": ctx.deep,
                "free_before": ctx.free_before, "free_after": free_after,
                "sweeps": results,
            }, ensure_ascii=False) + "\n")
    except OSError:
        pass


def apply_items(ctx, items, quiet=False):
    results = {}
    ctx.skipped = []
    if not DRY_RUN and items:
        bad = safety_selftest()
        if bad:
            ctx.safety_failed = bad
            msg = "самопроверка правил не прошла: " + ", ".join(short(b) for b in bad[:3])
            print(f"  ✗ {msg} — уборка остановлена", file=sys.stderr)
            notify("Диск: уборка остановлена", "Правила защиты не прошли самопроверку — ничего не удалено.")
            return results
        background_priority()
        guard_live(fresh=True)   # план мог собираться минутами — смотреть заново
    for i in items:
        if ctx.out_of_time():
            if not quiet:
                print("  … бюджет времени исчерпан, остальное — следующим запуском")
            break
        try:
            i.action()
            ok = True
        except Skipped as exc:
            ok = False
            ctx.skipped.append(f"{i.desc}: {exc}")
            if not quiet:
                print(f"  ⏸ пропущено, {exc}: {i.desc}")
        except Refused as exc:
            ok = False
            if not quiet:
                print(f"  ✗ отказ белого списка: {short(str(exc))}")
        except Exception as exc:
            ok = False
            if not quiet:
                print(f"  ✗ {i.desc}: {exc}")
        if ok:
            results[i.sweep] = results.get(i.sweep, 0) + i.size
            if not quiet:
                print(f"  ✓ {fmt(i.size):>9}  {i.desc}")
    return results


# --- audit -----------------------------------------------------------------

HOTSPOTS = [
    # (подпись, путь, категория)  категории: agent — агентские кэши и tmp;
    # cache — кэши; keep — кэш, который НЕ чистить; context — контекст сессий;
    # data — данные человека/чужих программ; system — система и приложения
    ("DerivedData (Xcode)", DERIVED, "agent"),
    ("Симуляторы: устройства", SIM_DEVICES, "agent"),
    ("Фоновые задачи Claude (jobs)", JOBS, "agent"),
    ("Дельты установки на iPhone (CoreDevice)", DELTAS, "cache"),
    ("Репозитории ~/Developer", H("Developer"), "work"),
    ("Склад SPM (config.json → spm_store)", SPM_CANONICAL, "keep"),
    ("SwiftPM-кэш (бинарные артефакты)", H("Library/Caches/org.swift.swiftpm"), "keep"),
    ("Транскрипты Claude (projects)", H(".claude/projects"), "context"),
    ("Чекпоинты Claude (file-history)", H(".claude/file-history"), "context"),
    ("npm", H(".npm"), "cache"),
    ("pnpm store", H("Library/pnpm"), "cache"),
    ("uv-кэш", H(".cache/uv"), "cache"),
    ("Homebrew: кэш", H("Library/Caches/Homebrew"), "cache"),
    ("Homebrew: /usr/local/Cellar (второй brew)", "/usr/local/Cellar", "system"),
    ("Codex runtimes", H(".cache/codex-runtimes"), "cache"),
    ("Gemini / Antigravity (~/.gemini)", H(".gemini"), "data"),
    ("Codex (сессии, логи)", H(".codex"), "data"),
    ("Telegram: медиа", H("Library/Group Containers/6N38VWS5BX.ru.keepcoder.Telegram"), "data"),
    ("Docker Desktop: диск VM", H("Library/Containers/com.docker.docker"), "data"),
    ("iCloud Drive: локальные копии", H("Library/Mobile Documents"), "data"),
    ("Chrome: профиль", H("Library/Application Support/Google/Chrome"), "data"),
    ("Claude desktop", H("Library/Application Support/Claude"), "data"),
    ("Xcode Archives", H("Library/Developer/Xcode/Archives"), "data"),
    ("Загрузки", H("Downloads"), "data"),
    ("Корзина", H(".Trash"), "data"),
    ("Системные ассеты: рантайм симулятора, обновление macOS",
     DATA_VOLUME + "/System/Library/AssetsV2", "system"),
    ("Приложения", "/Applications", "system"),
] + [(str(h[0]), _cfg_path(h[1]), "data") for h in (CFG.get("hotspots") or [])
     if isinstance(h, (list, tuple)) and len(h) == 2]
HOTSPOTS = [h for h in HOTSPOTS if h[1]]

ASK = [
    # (путь, что это, как чистить) — показывается при размере ≥ 300 МБ
    (H("Library/Group Containers/6N38VWS5BX.ru.keepcoder.Telegram"),
     "Telegram — медиакэш", "в самом Telegram: Настройки → Данные и память → Использование памяти"),
    (H("Library/Containers/com.docker.docker"),
     "Docker Desktop — диск VM (образы, тома)", "docker system df → docker system prune; тома — только с согласия"),
    (H(".codex/sessions"), "Codex — сессии (контекст другого агента)", "только по прямой просьбе"),
    (H("Downloads"), "Загрузки", "человек разбирает сам"),
    (H(".Trash"), "Корзина", "Finder → Очистить корзину"),
    (H("Library/Developer/Xcode/Archives"), "Архивы сборок Xcode (подписанные)", "Xcode → Organizer"),
    (DATA_VOLUME + "/System/Library/AssetsV2/com_apple_MobileAsset_MacSoftwareUpdate",
     "Скачанное обновление macOS (+ раздутый Preboot)", "установить обновление — система уберёт сама; без sudo не трогается"),
]

ORPHAN_RX = re.compile("|".join([r"server\.py|http\.server|cloudflared|ngrok|"
                                  r"xcodebuild|vite|next dev|tsx watch|simctl"] +
                                 [re.escape(p) for p in CFG.get("orphan_patterns") or []
                                  if isinstance(p, str) and p]))


def measure_all(paths):
    with ThreadPoolExecutor(max_workers=6) as pool:
        return dict(zip(paths, pool.map(lambda p: du(p) if os.path.exists(p) else None, paths)))


def audit(args):
    ctx = Ctx("audit", deep=True)
    live = ctx.live
    free = ctx.free_before
    total = shutil.disk_usage(HOME).total
    print(f"# Диск: свободно {fmt(free)} из {fmt(total)}"
          f" — порог deep {THRESHOLD_GB} ГБ, аварийный {EMERGENCY_GB} ГБ")
    if free is not None and free < EMERGENCY_GB * GB:
        print("  !!! Аварийно мало. Сразу: diskcare.py clean --emergency")
    apfs = run(["diskutil", "apfs", "list"], timeout=30) or ""
    vols = []
    for block in apfs.split("+-> Volume")[1:]:
        name = re.search(r"Name:\s+(.+?)\s+\(Case", block)
        used = re.search(r"Capacity Consumed:\s+\d+ B \(([\d.]+ [GMK]B)\)", block)
        if name and used:
            vols.append(f"{name.group(1)} {used.group(1)}")
    if vols:
        print("  Тома APFS: " + ", ".join(vols))
    # tmutil показывает снимки всей группы томов; снимки обновления macOS лежат
    # на системном томе и места Data не держат. Смотрим сам том Data.
    info = run(["diskutil", "info", DATA_VOLUME], timeout=30) or ""
    dev = re.search(r"Device Identifier:\s+(\S+)", info)
    snaps = run(["diskutil", "apfs", "listSnapshots", dev.group(1)], timeout=30) if dev else ""
    snap_names = re.findall(r"Name:\s+(\S+)", snaps or "")
    if snap_names:
        print(f"  !!! На томе Data {len(snap_names)} снимков — удалённое место не вернётся,"
              " пока они живы: " + ", ".join(snap_names[:3]))
    swap = (run(["sysctl", "-n", "vm.swapusage"], timeout=10) or "").strip()
    if swap:
        print(f"  Своп: {swap}")

    print("\n## Прямо сейчас работают (их кэши не трогаются)")
    builds = [p for p in live.procs if re.search(r"(^|/)xcodebuild\s", p[3])]
    for p in builds:
        m = re.search(r"-derivedDataPath\s+(\S+)", p[3])
        print(f"  xcodebuild pid {p[0]} {age(p[2])}: DD {short(m.group(1)) if m else '(по умолчанию)'}")
    raw = run(["xcrun", "simctl", "list", "devices", "booted", "-j"], timeout=60)
    try:
        booted = [d["name"] for ds in json.loads(raw or "{}").get("devices", {}).values() for d in ds]
    except ValueError:
        booted = []
    if booted:
        print("  загруженные симуляторы: " + ", ".join(booted))
    live_jobs = [j for j, v in ctx.jobs.items() if not v["terminal"]]
    print(f"  живые задачи Claude: {', '.join(live_jobs) or 'нет'}"
          f"{' (текущая: ' + os.path.basename(CURRENT_JOB) + ')' if CURRENT_JOB else ''}")
    if not live.lsof_ok:
        print("  ! lsof не ответил — все уборки, зависящие от «занято ли», будут пропущены")

    print("\n## Где лежит место")
    paths = [h[1] for h in HOTSPOTS]
    sizes = measure_all(paths)
    cats = {"agent": "агентское", "cache": "кэш", "keep": "кэш-НЕ-трогать", "context": "КОНТЕКСТ",
            "data": "данные", "system": "система", "work": "работа"}
    for label, path, cat in sorted(HOTSPOTS, key=lambda h: -(sizes.get(h[1]) or 0)):
        s = sizes.get(path)
        if s is None or s < 200 * MB:
            continue
        print(f"  {fmt(s):>9}  {cats[cat]:<15} {label}  ({short(path)})")

    print("\n## Что уберёт diskcare (план; deep показан, даже если выключен)")
    items = collect(ctx, quiet=True)
    print_plan(items, ctx)

    print("\n## Только с согласия человека (данные — скрипт их не удаляет)")
    ask_sizes = measure_all([a[0] for a in ASK])
    for path, what, how in ASK:
        s = ask_sizes.get(path)
        if s and s >= 300 * MB:
            print(f"  {fmt(s):>9}  {what}\n             {short(path)} — {how}")

    print("\n## Воркtree (удалять только с согласия: в них может вернуться сессия)")
    for repo in repo_roots():
        wts = worktrees(repo)
        if not wts:
            continue
        print(f"  {short(repo)}:")
        for wt in wts:
            # fsmonitor=false: иначе git status заводит по демону на воркtree.
            dirty = run(["git", "-C", wt, "-c", "core.fsmonitor=false", "--no-optional-locks",
                         "status", "--porcelain"], timeout=60)
            ahead = run(["git", "-C", wt, "rev-list", "--count", "HEAD", "--not", "--remotes"], timeout=60)
            last = worktree_last_activity(wt)
            idle = max(0, time.time() - last) if last else None
            n_dirty = len(dirty.splitlines()) if dirty is not None else "?"
            n_ahead = ahead.strip() if ahead else "?"
            busy = live.busy(wt)
            landed = n_dirty == 0 and n_ahead == "0" and not busy and idle and idle > DAY
            flag = "  ← приземлён, можно git worktree remove (с согласия)" if landed else ""
            print(f"    {os.path.basename(wt):<32} правок {n_dirty!s:>3}, невыгружено {n_ahead:>3},"
                  f" тишина {age(idle):>6}{', ЗАНЯТ' if busy else ''}{flag}")

    print("\n## Прочее")
    old, total_n, complete = _nsird_scan(ctx.now - DAY, deadline=time.time() + 10)
    print(f"  NSIRD_* в $TMPDIR/TemporaryItems: {'≥' if not complete else ''}{total_n} записей,"
          f" из них старше суток {'≥' if not complete else ''}{old}")
    held = sorted(live.deleted_open(), key=lambda x: -x[2])
    held = [h for h in held if h[2] >= 20 * MB]
    if held:
        print("  Удалённые, но открытые файлы (место вернётся, когда процесс закроет файл):")
        seen = set()
        for pid, cmd, size, name in held[:8]:
            if (pid, name) in seen:
                continue
            seen.add((pid, name))
            print(f"    {fmt(size):>9}  {cmd} pid {pid}: {short(name)}")
    orphans = [p for p in live.procs if p[1] == 1 and p[2] > DAY and ORPHAN_RX.search(p[3])]
    if orphans:
        print("  Осиротевшие процессы (PPID=1, > суток) — сверить с живыми задачами, убивать только с согласия:")
        for pid, _ppid, et, cmd in orphans[:10]:
            print(f"    pid {pid} {age(et):>6}  {cmd[:110]}")

    if os.path.exists(LOG):
        try:
            with open(LOG, encoding="utf-8") as fh:
                lines = fh.readlines()[-8:]
        except OSError:
            lines = []
        if lines:
            print("\n## Последние чистки (~/Library/Logs/diskcare.jsonl)")
            for line in lines:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                top = sorted(r.get("sweeps", {}).items(), key=lambda kv: -kv[1])[:3]
                print(f"  {r['ts']} {r['mode']:<9} {fmt(r.get('free_before'))} → {fmt(r.get('free_after'))}"
                      f"  {', '.join(f'{k} {fmt(v)}' for k, v in top)}")

    if args.big:
        print("\n## Файлы больше 1 ГБ в домашней папке")
        out = run(["find", HOME, "-xdev", "(", "-path", H("Library/Containers"), "-o",
                   "-path", H("Library/Group Containers"), "-o", "-path", H(".Trash"), ")",
                   "-prune", "-o", "-type", "f", "-size", "+1G", "-print"], timeout=600, any_code=True)
        for f in (out or "").splitlines()[:30]:
            print(f"  {fmt(du(f)):>9}  {short(f)}")


# --- Автоуборка: watch, статус, отчёт ---------------------------------------
#
# launchd зовёт `diskcare.py watch` раз в 5 минут (schedule.sh install). Обычный
# запуск стоит один statfs и один ps — без lsof и du: он только кладёт замер,
# считает скорость, с которой тает место, и переписывает статус. Чистка
# начинается, когда места мало или до аварии меньше часа при текущей скорости,
# с паузой между чистками. Если чистка почти ничего не нашла, пауза удваивается
# (до 4 ч), а уровень становится «refilling»: место съедают живые сборки и
# сессии, а не мусор, и гонять чистку по кругу бессмысленно — нужен человек,
# и статус называет, кто именно ест.
#
# Файлы (их читают DiskPulse и агенты, токены не нужны):
#   ~/Library/Application Support/diskcare/status.json  — машинный статус
#   ~/Library/Application Support/diskcare/report.md    — то же коротко словами
#   ~/Library/Application Support/diskcare/config.json  — {"notify": true}

STATE = os.path.join(STATE_DIR, "state.json")
STATUS = os.path.join(STATE_DIR, "status.json")
REPORT = os.path.join(STATE_DIR, "report.md")
LOCK = os.path.join(STATE_DIR, "lock")
AGENT_LABEL = "local.diskpulse.diskcare"   # тот же, что в schedule.sh
AGENT_PLIST = H(f"Library/LaunchAgents/{AGENT_LABEL}.plist")

WATCH_OK_GB = 30              # выше и место не тает — «ok»
WATCH_HORIZON_H = 1.0         # чистить заранее, если до EMERGENCY_GB меньше часа
CLEAN_COOLDOWN = 30 * 60
EMERGENCY_COOLDOWN = 10 * 60
MAX_BACKOFF = 4 * HOUR
ROUTINE_EVERY = 6 * HOUR      # плановая safe-чистка, даже когда места много
USELESS_FREED = 512 * MB      # чистка нашла меньше — мусора нет, дело в живой работе
REFILL_WINDOW = 2 * HOUR
SAMPLE_KEEP = 6 * HOUR
NOTIFY_REPEAT = 2 * HOUR

LEVELS = ["ok", "tight", "low", "refilling", "critical"]

SWEEP_LABELS = {
    "jobs_tmp": "tmp завершённых задач Claude",
    "derived_orphans": "сборки Xcode удалённых воркtree",
    "pif": "PIFCache Xcode",
    "module_cache": "ModuleCache Xcode",
    "docker": "остатки обновлений Docker",
    "coredevice_deltas": "дельты установки на iPhone",
    "tool_caches": "кэши npm/npx/VS Code/Chrome",
    "pkg_prune": "brew/pnpm/uv",
    "derived_idle": "сборки неактивных воркtree",
    "sims": "симуляторы мёртвых задач",
    "spm_dedupe": "дубли SPM-чекаутов",
    "worktree_caches": ".build/node_modules неактивных воркtree",
    "nsird": "пустые NSIRD_*",
}

BUILD_RX = re.compile(r"(^|/)xcodebuild\s|(^|/)swift-build\s")
SIM_RX = re.compile(r"(^|/)launchd_sim\s")
CLAUDE_RX = re.compile(r"^\S*/?claude(\s|$)")


def is_claude_session(cmd):
    """Сессия Claude Code: фоновая (pty-хост под /pty/) или интерактивная.
    Демон, «claude agents» и прогретые запасные хосты (spare/, bg-spare) — не сессии."""
    if not CLAUDE_RX.search(cmd):
        return False
    if "--bg-pty-host" in cmd:
        return "/pty/" in cmd
    return not re.search(r"\sdaemon\s|\sbg-|^\S*claude agents\b", cmd)
# Карантинная копия приложения: macOS запускает .app из Загрузок/DMG через
# AppTranslocation. Когда копию размонтировали, её помощники остаются сиротами
# и неделями крутят CPU (2026-09-03: 886 % пять суток). Это единственный класс
# процессов, который автоуборка убивает сама: родителя нет, приложения на
# диске нет — работы там быть не может.
TRANSLOC_RX = re.compile(r"(\S*/AppTranslocation/.+?\.app)/")


def ps_procs():
    """[(pid, ppid, etime_s, command)] или None, если ps не ответил."""
    out = run(["ps", "-Ao", "pid=,ppid=,etime=,command="], timeout=20)
    if out is None:
        return None
    procs = []
    for line in out.splitlines():
        parts = line.split(None, 3)
        if len(parts) < 4:
            continue
        try:
            procs.append((int(parts[0]), int(parts[1]), etime_seconds(parts[2]), parts[3]))
        except ValueError:
            continue
    return procs


def dead_translocated(procs):
    found = []
    for pid, ppid, et, cmd in procs or []:
        if ppid != 1 or et < HOUR:
            continue
        m = TRANSLOC_RX.search(cmd)
        if m and not os.path.exists(m.group(1)):
            found.append((pid, et, cmd))
    return found


def kill_dead_translocated(procs):
    """SIGTERM сиротам карантинных копий. Перед сигналом процесс перечитывается:
    pid мог достаться другому процессу."""
    killed = []
    for pid, et, cmd in dead_translocated(procs):
        now = run(["ps", "-o", "ppid=,command=", "-p", str(pid)], timeout=10, any_code=True) or ""
        parts = now.strip().split(None, 1)
        if len(parts) != 2 or parts[0] != "1" or parts[1] != cmd:
            continue
        try:
            os.kill(pid, 15)
            killed.append({"pid": pid, "age_s": int(et), "cmd": cmd[:160]})
        except OSError:
            pass
    return killed


def swap_used():
    out = run(["sysctl", "-n", "vm.swapusage"], timeout=10) or ""
    m = re.search(r"used = ([\d.,]+)([MG])", out)
    if not m:
        return None
    val = float(m.group(1).replace(",", "."))
    return int(val * (GB if m.group(2) == "G" else MB))


def activity_snapshot(procs, jobs):
    """Кто сейчас ест диск — по процессам, без lsof и du."""
    procs = procs or []
    live_jobs = sorted(jid for jid, j in jobs.items()
                       if not j["terminal"] and j["idle"] is not None and j["idle"] < 6 * HOUR)
    orphans = [{"pid": p[0], "age_s": int(p[2]), "cmd": p[3][:160]}
               for p in procs if p[1] == 1 and p[2] > DAY and ORPHAN_RX.search(p[3])]
    return {
        "builds": sum(1 for p in procs if BUILD_RX.search(p[3])),
        "booted_sims": sum(1 for p in procs if SIM_RX.search(p[3])),
        "live_jobs": len(live_jobs),
        "claude_sessions": sum(1 for p in procs if is_claude_session(p[3])),
        "swap_used_bytes": swap_used(),
        "orphans": orphans[:10],
        "dead_translocated": len(dead_translocated(procs)),
    }


# --- состояние --------------------------------------------------------------

def _read_json(path, default):
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, type(default)) else default
    except (OSError, ValueError):
        return default


def _write_atomic(path, text):
    """Через временный файл: DiskPulse не должен прочитать половину статуса.
    При ENOSPC молча пропускаем — чистка важнее статуса."""
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except OSError:
        pass


def load_state():
    return _read_json(STATE, {})


def save_state(state):
    _write_atomic(STATE, json.dumps(state, ensure_ascii=False))


def config():
    return load_config()   # перечитать: тумблер в DiskPulse меняет файл на лету


class Lock:
    """Одна чистка за раз: watch из launchd, кнопка DiskPulse и хук сессии."""

    def __init__(self):
        self.fh = None

    def acquire(self):
        import errno
        import fcntl
        try:
            os.makedirs(STATE_DIR, exist_ok=True)
            self.fh = open(LOCK, "a+")
        except OSError:
            return True   # нет места даже на файл блокировки — чистить всё равно надо
        try:
            fcntl.flock(self.fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError as exc:
            if exc.errno in (errno.EWOULDBLOCK, errno.EAGAIN):
                self.fh.close()
                self.fh = None
                return False
            return True


def add_sample(state, now, free):
    samples = [s for s in state.get("samples", []) if now - s[0] <= SAMPLE_KEEP]
    if free is not None:
        samples.append([int(now), int(free)])
    state["samples"] = samples[-120:]


def fill_rate(state, now):
    """Байт/с по последним 45 минутам; минус — место тает. Замеры до последней
    чистки не берутся: скачок вверх от уборки — не тренд."""
    since = max(now - 45 * 60, (state.get("last_clean") or {}).get("ts_epoch", 0))
    pts = [s for s in state.get("samples", []) if s[0] >= since]
    if len(pts) < 3 or pts[-1][0] - pts[0][0] < 10 * 60:
        return None
    n = len(pts)
    mt = sum(p[0] for p in pts) / n
    mf = sum(p[1] for p in pts) / n
    den = sum((p[0] - mt) ** 2 for p in pts)
    if den <= 0:
        return None
    return sum((p[0] - mt) * (p[1] - mf) for p in pts) / den


def assess(state, free, rate, now):
    last = state.get("last_clean") or {}
    eta_h = None
    if rate is not None and rate < 0 and free is not None:
        eta_h = max(0.0, (free - EMERGENCY_GB * GB) / -rate / HOUR)
    low = free is not None and free < THRESHOLD_GB * GB
    falling = eta_h is not None and eta_h < WATCH_HORIZON_H
    recent = now - last.get("ts_epoch", 0) < REFILL_WINDOW
    if free is not None and free < EMERGENCY_GB * GB:
        level = "critical"
    elif (low or falling) and recent and (last.get("useless") or (rate is not None and rate < -GB / HOUR)):
        level = "refilling"
    elif low or falling:
        level = "low"
    elif free is not None and free < WATCH_OK_GB * GB:
        level = "tight"
    else:
        level = "ok"
    return level, eta_h


def decide(state, level, free, eta_h, now):
    """(режим чистки или None, причина)."""
    last = state.get("last_clean") or {}
    since = now - last.get("ts_epoch", 0)
    cooldown = state.get("cooldown", CLEAN_COOLDOWN)
    if level == "critical":
        if since >= EMERGENCY_COOLDOWN:
            return "emergency", f"свободно {fmt(free)} — меньше {EMERGENCY_GB} ГБ"
        return None, f"аварийно мало, прошлая чистка {age(since)} назад"
    if level in ("low", "refilling"):
        why = (f"до {EMERGENCY_GB} ГБ осталось ~{eta_h:.1f} ч" if eta_h is not None and eta_h < WATCH_HORIZON_H
               else f"свободно {fmt(free)} — меньше {THRESHOLD_GB} ГБ")
        if since >= cooldown:
            return "clean", why
        return None, f"{why}; следующая чистка через {age(cooldown - since)}"
    if since >= ROUTINE_EVERY:
        return "routine", "плановая safe-уборка"
    return None, None


def advice(level, act, rate):
    tips = []
    if level not in ("low", "refilling", "critical"):
        return tips
    if act["builds"] >= 2:
        tips.append(f"Идут {act['builds']} сборки одновременно — каждая пишет гигабайты; лишние остановить.")
    if act["booted_sims"]:
        tips.append(f"Загружено симуляторов: {act['booted_sims']} — `xcrun simctl shutdown all`, если не нужны.")
    sessions = max(act["live_jobs"], act.get("claude_sessions", 0))
    if sessions >= 3:
        tips.append(f"Параллельных сессий Claude: {sessions} — дождаться или закрыть часть.")
    if act["swap_used_bytes"] and act["swap_used_bytes"] > 6 * GB:
        tips.append(f"Своп {fmt(act['swap_used_bytes'])} лежит на диске — закрыть тяжёлые приложения.")
    if act["orphans"]:
        tips.append(f"Осиротевших процессов: {len(act['orphans'])} — проверить в DiskPulse и завершить.")
    if level in ("refilling", "critical"):
        tips.append("Разбор того, что не мусор: `diskcare.py audit`.")
    return tips


def headline(level, free, rate, act, auto=True):
    f = fmt(free)
    if level == "critical":
        return f"Свободно {f} — авария, сборки и Bash падают"
    if level == "refilling":
        who = []
        if act["builds"]:
            who.append(f"сборок {act['builds']}")
        if act["booted_sims"]:
            who.append(f"симуляторов {act['booted_sims']}")
        sessions = max(act["live_jobs"], act.get("claude_sessions", 0))
        if sessions:
            who.append(f"сессий Claude {sessions}")
        speed = f", тает {fmt(-rate * HOUR)}/ч" if rate is not None and rate < 0 else ""
        return f"Свободно {f}{speed} — мусора нет, место ест живая работа" + (f" ({', '.join(who)})" if who else "")
    if level == "low":
        return f"Свободно {f} — мало, " + ("автоуборка работает" if auto else "автоуборка выключена")
    if level == "tight":
        return f"Свободно {f} — запас небольшой"
    return f"Свободно {f} — всё в порядке"


def notify(title, text):
    run(["osascript", "-e", "on run argv", "-e",
         "display notification (item 2 of argv) with title (item 1 of argv)",
         "-e", "end run", title, text], timeout=10, any_code=True)


def maybe_notify(state, level, head, now):
    """Только когда стало хуже, или плохое держится дольше NOTIFY_REPEAT."""
    prev = state.get("level", "ok")
    last = state.get("notified", {})
    worse = LEVELS.index(level) > LEVELS.index(prev) if prev in LEVELS else False
    bad = level in ("low", "refilling", "critical")
    stale = now - last.get("ts", 0) >= NOTIFY_REPEAT
    # Гистерезис: у порога 20 ГБ уровень дёргается low↔tight после каждой
    # чистки — тот же уровень повторно объявляется не чаще NOTIFY_REPEAT.
    worse = worse and (last.get("level") != level or stale)
    repeat = bad and level != "low" and stale
    if bad and (worse or repeat) and config().get("notify", True):
        notify("Диск: " + {"low": "мало места", "refilling": "мусора нет, место занято работой",
                           "critical": "авария"}[level], head)
        state["notified"] = {"ts": int(now), "level": level}


def write_status(state, free, rate, level, eta_h, act, note=None, running=None):
    now = time.time()
    try:
        total = shutil.disk_usage(DATA_VOLUME if os.path.isdir(DATA_VOLUME) else HOME).total
    except OSError:
        total = None
    agent = os.path.exists(AGENT_PLIST)
    head = headline(level, free, rate, act, auto=agent)
    tips = advice(level, act, rate)
    last = state.get("last_clean")
    status = {
        "version": 1,
        "updated": dt.datetime.now().isoformat(timespec="seconds"),
        "updated_epoch": int(now),
        "level": level,
        "headline": head,
        "free_bytes": free,
        "total_bytes": total,
        "rate_bytes_per_hour": int(rate * HOUR) if rate is not None else None,
        "eta_hours_to_critical": round(eta_h, 2) if eta_h is not None else None,
        "thresholds_gb": {"critical": EMERGENCY_GB, "low": THRESHOLD_GB, "ok": WATCH_OK_GB},
        "activity": act,
        "advice": tips,
        "note": note,
        "running": running,
        "last_clean": last,
        "history": state.get("history", [])[-10:],
        "cooldown_s": state.get("cooldown", CLEAN_COOLDOWN),
        "auto": {"installed": agent, "interval_s": 300, "notify": config().get("notify", True)},
        "files": {"status": short(STATUS), "report": short(REPORT), "log": short(LOG)},
    }
    _write_atomic(STATUS, json.dumps(status, ensure_ascii=False, indent=1))
    _write_atomic(REPORT, render_report(status))
    return status


def render_report(s):
    """Короткий отчёт: человек читает за 10 секунд, агент — без разбора JSON."""
    lines = [f"# Диск — {s['level']}: {s['headline']}", f"обновлено {s['updated']}"]
    a = s["activity"]
    rate = s["rate_bytes_per_hour"]
    lines.append(f"- скорость: {('+' if rate >= 0 else '−') + fmt(abs(rate)) + '/ч' if rate is not None else 'мало замеров'}"
                 + (f", до аварии ~{s['eta_hours_to_critical']} ч" if s["eta_hours_to_critical"] is not None else ""))
    lines.append(f"- сейчас: сборок {a['builds']}, симуляторов {a['booted_sims']}, "
                 f"сессий Claude {a.get('claude_sessions', 0)} (фоновых задач {a['live_jobs']}), "
                 f"своп {fmt(a['swap_used_bytes'])}")
    if s.get("running"):
        lines.append(f"- идёт чистка ({s['running'].get('trigger')}) с {s['running'].get('since')}")
    lc = s.get("last_clean")
    if lc:
        top = sorted((lc.get("by_sweep") or {}).items(), key=lambda kv: -kv[1])[:4]
        what = ", ".join(f"{SWEEP_LABELS.get(k, k)} {fmt(v)}" for k, v in top) or "мусора не нашлось"
        lines.append(f"- последняя чистка {lc['ts']} ({lc['trigger']}, {lc['tier']}): "
                     f"{fmt(lc.get('free_before'))} → {fmt(lc.get('free_after'))}; {what}")
        if lc.get("killed"):
            lines.append(f"- завершены сироты карантинных копий: {len(lc['killed'])}")
    if s.get("note"):
        lines.append(f"- решение: {s['note']}")
    for t in s["advice"]:
        lines.append(f"- надо: {t}")
    lines.append(f"- автоуборка: {'включена, раз в 5 мин' if s['auto']['installed'] else 'ВЫКЛЮЧЕНА (schedule.sh install)'}")
    return "\n".join(lines) + "\n"


def record_clean(state, ctx, results, free_after, trigger, killed):
    now = time.time()
    est = sum(results.values())
    tier = "emergency" if ctx.emergency else ("deep" if ctx.deep else "safe")
    useless = est < USELESS_FREED and not killed
    still_low = free_after is not None and free_after < THRESHOLD_GB * GB
    prev = state.get("cooldown", CLEAN_COOLDOWN)
    state["cooldown"] = min(prev * 2, MAX_BACKOFF) if (useless and still_low) else CLEAN_COOLDOWN
    rec = {
        "ts": dt.datetime.now().isoformat(timespec="seconds"),
        "ts_epoch": int(now),
        "trigger": trigger,
        "tier": tier,
        "free_before": ctx.free_before,
        "free_after": free_after,
        "freed_df": (free_after - ctx.free_before) if (free_after is not None and ctx.free_before is not None) else None,
        "freed_estimate": est,
        "by_sweep": results,
        "killed": killed,
        "useless": useless,
    }
    state["last_clean"] = rec
    hist = state.get("history", [])
    hist.append({k: rec[k] for k in ("ts", "trigger", "tier", "free_before", "free_after", "freed_estimate")})
    state["history"] = hist[-30:]
    return rec


def refresh_status(state, note=None, running=None, procs=None, jobs=None):
    now = time.time()
    free = free_bytes()
    add_sample(state, now, free)
    rate = fill_rate(state, now)
    level, eta_h = assess(state, free, rate, now)
    act = activity_snapshot(procs if procs is not None else ps_procs(),
                            jobs if jobs is not None else load_jobs())
    head = headline(level, free, rate, act)
    maybe_notify(state, level, head, now)
    state["level"] = level
    save_state(state)
    return write_status(state, free, rate, level, eta_h, act, note=note, running=running)


def run_clean(state, trigger, mode, deep=False, emergency=False, budget=None,
              only=None, skip=None, quiet=True):
    """Чистка с записью в статус. Блокировку берёт вызывающий."""
    refresh_status(state, running={"trigger": trigger,
                                   "since": dt.datetime.now().isoformat(timespec="seconds"),
                                   "since_epoch": int(time.time())})
    global DRY_RUN
    ctx = Ctx(mode, deep=deep, emergency=emergency, budget=budget)
    if not quiet:
        print(f"Свободно: {fmt(ctx.free_before)}. deep: {'да' if ctx.deep else 'нет'}."
              f"{' АВАРИЙНЫЙ РЕЖИМ.' if ctx.emergency else ''}")
    items = collect(ctx, only=only, skip=skip, quiet=quiet)
    DRY_RUN = False
    if not quiet:
        print(f"Удаляю {len(items)} пунктов…")
    results = apply_items(ctx, items, quiet=quiet)
    killed = [] if (only and "procs" not in only) or (skip and "procs" in skip) \
        else kill_dead_translocated(ctx.live.procs)
    if killed and not quiet:
        print(f"  ✓ завершено сирот карантинных копий: {len(killed)}")
    free_after = free_bytes()
    log_run(ctx, results, free_after)
    record_clean(state, ctx, results, free_after, trigger, killed)
    status = refresh_status(state, procs=ctx.live.procs, jobs=ctx.jobs)
    return ctx, results, free_after, status


def watch():
    """Один тик launchd. Дёшево, когда чистить не нужно."""
    state = load_state()
    now = time.time()
    lock = Lock()
    if not lock.acquire():
        return   # чистит кто-то другой; его статус и так свежий
    free = free_bytes()
    probe = dict(state)   # замер в сам state положит refresh_status
    add_sample(probe, now, free)
    rate = fill_rate(probe, now)
    level, eta_h = assess(probe, free, rate, now)
    mode, why = decide(state, level, free, eta_h, now)
    if mode is None:
        refresh_status(state, note=why)
        return
    trigger = {"emergency": "watch:emergency", "clean": "watch", "routine": "routine"}[mode]
    print(f"{dt.datetime.now().isoformat(timespec='seconds')} {trigger}: {why}", flush=True)
    budget = 300 if mode == "emergency" else 600
    _, results, free_after, status = run_clean(
        state, trigger, "watch", emergency=(mode == "emergency"), budget=budget)
    print(f"  {fmt(status['last_clean']['free_before'])} → {fmt(free_after)}, "
          f"найдено {fmt(sum(results.values()))}; уровень {status['level']}", flush=True)
    if mode != "routine" and status["last_clean"]["freed_estimate"] >= 2 * GB \
            and config().get("notify", True):
        notify("Диск: автоуборка", f"Освобождено {fmt(status['last_clean']['freed_estimate'])}, "
                                   f"свободно {fmt(free_after)}")


# --- main ------------------------------------------------------------------

def main():
    global DRY_RUN
    ap = argparse.ArgumentParser(description="Аудит и безопасная чистка диска.")
    ap.add_argument("cmd", choices=["audit", "plan", "clean", "hook", "scheduled", "watch", "status"])
    ap.add_argument("--deep", action="store_true", help="включить deep независимо от свободного места")
    ap.add_argument("--emergency", action="store_true", help="короткие отстойки, deep, крупное первым")
    ap.add_argument("--only", default="", help="только эти уборки через запятую (procs — сироты карантинных копий)")
    ap.add_argument("--skip", default="", help="пропустить эти уборки")
    ap.add_argument("--budget", type=int, default=None, help="предел времени на удаление, сек")
    ap.add_argument("--big", action="store_true", help="audit: искать файлы > 1 ГБ")
    ap.add_argument("--json", action="store_true", help="clean/status: вывести статус JSON")
    ap.add_argument("--trigger", default=None, help="clean: кто позвал (app — кнопка DiskPulse)")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()
    only = {s for s in args.only.split(",") if s}
    skip = {s for s in args.skip.split(",") if s}

    if args.cmd == "audit":
        audit(args)
        return
    if args.cmd == "watch":
        watch()
        return
    if args.cmd == "status":
        status = refresh_status(load_state())
        if args.json:
            print(json.dumps(status, ensure_ascii=False, indent=1))
        else:
            print(render_report(status), end="")
        return
    if args.cmd == "plan":
        ctx = Ctx("plan", deep=args.deep, emergency=args.emergency)
        print(f"Свободно: {fmt(ctx.free_before)}. deep: {'да' if ctx.deep else 'нет'}."
              f"{' АВАРИЙНЫЙ РЕЖИМ.' if ctx.emergency else ''}")
        print_plan(collect(ctx, only=only, skip=skip), ctx)
        return

    if args.cmd == "hook":
        # Хук получает JSON на stdin — прочитать, чтобы пишущая сторона не словила SIGPIPE.
        try:
            if not sys.stdin.isatty():
                sys.stdin.read()
        except OSError:
            pass
        budget = args.budget or 30   # таймаут хука в settings.json — 120 с, старт сессии ждёт
    elif args.cmd == "scheduled":
        budget = args.budget or 600
    else:
        budget = args.budget or (900 if args.trigger == "app" else None)

    quiet = args.quiet or args.json or args.cmd == "hook"
    lock = Lock()
    if not lock.acquire():
        if args.cmd == "hook":
            return
        if args.json:
            print(json.dumps({"busy": True, "status": _read_json(STATUS, {})}, ensure_ascii=False))
        else:
            print("Чистка уже идёт (launchd, DiskPulse или хук сессии) — статус: diskcare.py status")
        return
    trigger = args.trigger or ("manual" if args.cmd == "clean" else args.cmd)
    mode = "app" if trigger == "app" else args.cmd
    ctx, results, free_after, status = run_clean(
        load_state(), trigger, mode, deep=args.deep, emergency=args.emergency,
        budget=budget, only=only, skip=skip, quiet=quiet)
    freed_est = sum(results.values())
    delta = (free_after - ctx.free_before) if (free_after is not None and ctx.free_before is not None) else None

    if args.cmd == "hook":
        notes = []
        if delta is not None and delta > 512 * MB:
            notes.append(f"diskcare освободил {fmt(delta)}")
        if free_after is not None and free_after < THRESHOLD_GB * GB:
            notes.append(f"свободно всего {fmt(free_after)} — посмотри `diskcare.py audit`")
        if notes:
            print(json.dumps({"systemMessage": ". ".join(notes) + "."}, ensure_ascii=False))
        return
    if args.json:
        print(json.dumps(status, ensure_ascii=False, indent=1))
        return
    if not quiet or args.cmd == "scheduled":
        print(f"\nОценка по du: {fmt(freed_est)}. По df: {fmt(ctx.free_before)} → {fmt(free_after)}"
              f" ({'+' if (delta or 0) >= 0 else ''}{fmt(delta) if delta is not None else '?'}).")
        print("Разница с оценкой — клоны APFS, параллельные сборки и открытые удалённые файлы.")
        print(f"Статус: {short(REPORT)}")

if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception as exc:
        if mode in ("hook", "watch"):
            sys.exit(0)   # хук не имеет права уронить сессию, watch — засорять launchd
        raise
    sys.exit(0)
