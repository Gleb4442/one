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
         симулятор без приложения, pnpm install). --deep, разрешение auto_deep
         при свободном < THRESHOLD_GB или авария (< EMERGENCY_GB), если
         emergency_deep не выключен: при нуле байт пересборка дешевле, чем
         упавшие сборки и сессии. Данных человека deep не трогает никогда.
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
import functools
import glob
import hashlib
import uuid
import json
import os
import plistlib
import re
import shutil
import stat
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
NOTIFY_QUEUE = os.path.join(STATE_DIR, "notify-queue.json")
NOTIFY_LOCK = os.path.join(STATE_DIR, "notify-queue.lock")   # тот же файл блокирует и DiskPulse
HEARTBEAT = os.path.join(STATE_DIR, "app-heartbeat")         # DiskPulse трогает его при каждом разборе очереди
HEARTBEAT_FRESH = 30   # с: дольше — приложение не разбирает очередь, уведомлять через osascript


GUARD_GB = 5           # guard: тяжёлые команды ниже этого не запускаются


def load_config():
    """config.json — необязательные личные правила этой машины:

      notify                  bool  уведомления macOS о нехватке места (true)
      protect                 [str] ещё пути, которые не трогать никогда (с подпапками)
      spm_store               str   общий склад SPM-чекаутов: он под защитой, ни одна
                                    уборка его не трогает (дубли не пересвязываются)
      agent_sim_prefix        str   имена симуляторов, которые создают агенты
                                    (например "myapp-"); без него удаляются только
                                    симуляторы с id завершённой задачи Claude в имени
      auto_deep               bool  глубокая автоочистка при <20 ГБ (false)
      emergency_deep          bool  глубокая очистка при аварии <3 ГБ (true)
      guard_gb                число Bash-хук guard не пускает тяжёлые команды ниже (5)
      erase_idle_simulators   bool  стирать крупные простаивающие общие симуляторы (false)
      hotspots                [[подпись, путь]] ещё места для отчёта audit
      orphan_patterns         [str] ещё куски команд долгоживущих dev-процессов,
                                    которые показывать как сирот (например "run-ui.sh")
    """
    cfg = {"notify": True, "auto_deep": False, "emergency_deep": True, "guard_gb": GUARD_GB}
    try:
        with open(CONFIG, encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            raise ValueError("config must be an object")
        for key in ("notify", "auto_deep", "emergency_deep", "erase_idle_simulators"):
            if key in data and not isinstance(data[key], bool):
                raise ValueError("invalid boolean")
        for key in ("protect", "orphan_patterns"):
            if key in data and (not isinstance(data[key], list) or
                                not all(isinstance(p, str) and p.strip() for p in data[key])):
                raise ValueError("invalid list")
        for p in data.get("protect", []) + ([data["spm_store"]] if "spm_store" in data else []):
            if not isinstance(p, str) or not os.path.isabs(os.path.expanduser(p)):
                raise ValueError("protection needs absolute paths")
        if "agent_sim_prefix" in data and not isinstance(data["agent_sim_prefix"], str):
            raise ValueError("invalid prefix")
        if "guard_gb" in data and (isinstance(data["guard_gb"], bool) or
                                   not isinstance(data["guard_gb"], (int, float)) or data["guard_gb"] < 0):
            raise ValueError("invalid guard_gb")
        if "hotspots" in data and not isinstance(data["hotspots"], list):
            raise ValueError("invalid hotspots")
        cfg.update(data)
    except FileNotFoundError:
        pass  # optional config; an unreadable or malformed existing one is different
    except (OSError, ValueError, TypeError):
        cfg["invalid"] = True
    return cfg


def _config_sig():
    """Cheap fingerprint of config.json: lets assert_config skip a reparse per file."""
    try:
        st = os.stat(CONFIG)
        return (st.st_mtime_ns, st.st_size, st.st_ino)
    except OSError:
        return None


CFG_SIG = _config_sig()   # before the read: a change in between is caught by the full compare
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

THRESHOLD_GB = 20      # ниже — deep, если разрешён auto_deep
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


def path_state(path):
    """'present' | 'missing' | 'unknown'. Отсутствующим путь считается, только если
    система так ответила (ENOENT) и его родитель при этом доступен. Отказ TCC у
    launchd-агента, ошибка ввода-вывода, неподключённый внешний том — «неизвестно»:
    по ним ничего не удаляем."""
    if not isinstance(path, str) or not path:
        return "unknown"
    m = re.match(r"^/Volumes/([^/]+)(?:/|$)", path)
    if m and not os.path.isdir("/Volumes/" + m.group(1)):
        return "unknown"
    try:
        os.stat(path)
        return "present"
    except (FileNotFoundError, NotADirectoryError):
        pass
    except OSError:
        return "unknown"
    ancestor = os.path.dirname(path)
    while ancestor and ancestor != "/" and not os.path.lexists(ancestor):
        ancestor = os.path.dirname(ancestor)
    if ancestor and os.path.lexists(ancestor) and not os.access(ancestor, os.R_OK | os.X_OK):
        return "unknown"
    return "missing"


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
MEASURED_IDENTITIES = {}
APPROVED_IDENTITIES = None
MEASURE_DEADLINE = None

# Reviewed disposable subdirectories only. App data, whole browser profiles,
# generic Library/Caches folders and installed Playwright browsers are excluded.
CACHE_RULES = [
    ("Chrome", H("Library/Caches/Google/Chrome/Default/Cache"), r"Google Chrome|Chrome Helper"),
    ("Chrome", H("Library/Caches/Google/Chrome/Profile */Cache"), r"Google Chrome|Chrome Helper"),
    ("Brave", H("Library/Caches/BraveSoftware/Brave-Browser/Default/Cache"), r"Brave"),
    ("Brave", H("Library/Caches/BraveSoftware/Brave-Browser/Profile */Cache"), r"Brave"),
    ("Firefox", H("Library/Caches/Firefox/Profiles/*/cache2"), r"firefox|Firefox"),
    ("Go build", H("Library/Caches/go-build"), r"(^|/)(go|compile|link)(\s|$)"),
]
for _label, _pattern, _process in CACHE_RULES:
    ALLOWED.extend([_glob_re(_pattern), _glob_re(_pattern + "/**")])


def cache_rule(path):
    if not isinstance(path, str) or not os.path.isabs(path):
        return None
    path = os.path.normpath(path)
    if os.path.realpath(path) != path or not permitted(path) or not second_key(path):
        return None
    return next((r for r in CACHE_RULES if _glob_re(r[1]).match(path)), None)


def cache_items(ctx, paths=None):
    if not ctx.live.ps_ok or not ctx.live.lsof_ok:
        ctx.failed.append(ctx.live.unchecked_reason())
        return
    candidates = paths if paths is not None else [p for _, pattern, _ in CACHE_RULES for p in glob.glob(pattern)]
    for path in sorted(set(candidates)):
        rule = cache_rule(path)
        if rule is None:
            if paths is not None:
                ctx.skipped.append("Неподдерживаемый или защищённый кэш")
            continue
        if not os.path.isdir(path):
            continue
        if ctx.live.cmd_matches(rule[2]) or ctx.live.busy(path):
            ctx.skipped.append(rule[0] + ": используется — сначала закройте приложение")
            continue
        recent = recently_written(path, seconds=_scan_seconds(RECENT_SCAN_SECONDS))
        if recent is not False:
            ctx.skipped.append(rule[0] + ": свежие записи или неполная проверка")
            continue
        size = du(path, timeout=10)
        if size <= 0:
            continue

        def clean_cache(p=path, pattern=rule[2]):
            if guard_live().cmd_matches(pattern):
                raise Skipped("Приложение снова запущено")
            remove(p)
        yield Item("app_caches", "safe", rule[0] + ": пересоздаваемый кэш " + short(path), size, clean_cache,
                   key=path)


def identity(st):
    return (st.st_dev, st.st_ino, stat.S_IFMT(st.st_mode))


def assert_config():
    if not CFG.get("invalid") and _config_sig() == CFG_SIG:
        return   # same file as when this run started: nothing to compare
    current = load_config()
    if current.get("invalid") or current != CFG:
        raise Refused("Настройки повреждены или изменились — обновите план")


def _open_directory(path):
    """Anchor every path component; never follow a parent symlink."""
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.strip("/").split("/"):
            nxt = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = nxt
        return fd
    except BaseException:
        os.close(fd)
        raise


def _remove_at(parent, name, expected, device, empty_only=False):
    current = os.stat(name, dir_fd=parent, follow_symlinks=False)
    if identity(current) != expected or current.st_dev != device:
        raise Skipped("Объект заменён или находится на другом томе")
    if current.st_uid != os.getuid() or current.st_mtime > time.time() - RECENT_WRITE:
        raise Skipped("Владелец изменился или появилась свежая запись")
    if stat.S_ISDIR(current.st_mode):
        if empty_only:
            os.rmdir(name, dir_fd=parent)
            return
        fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        try:
            if identity(os.fstat(fd)) != expected:
                raise Skipped("Каталог заменён")
            children = os.listdir(fd)
            if ".git" in children:
                raise Skipped("Внутри найден репозиторий")
            for child in children:
                st = os.stat(child, dir_fd=fd, follow_symlinks=False)
                if st.st_uid != os.getuid():
                    raise Skipped("Объект принадлежит другому пользователю")
                # A writer resumed after last_look; retain the remaining tree.
                if st.st_mtime > time.time() - RECENT_WRITE:
                    raise Skipped("Во время удаления появилась свежая запись")
                _remove_at(fd, child, identity(st), device)
        finally:
            os.close(fd)
        if identity(os.stat(name, dir_fd=parent, follow_symlinks=False)) != expected:
            raise Skipped("Каталог заменён перед удалением")
        os.rmdir(name, dir_fd=parent)
    else:
        # unlink does not dereference a final symlink.
        os.unlink(name, dir_fd=parent)


def remove(path, empty_only=False):
    """Единственная функция удаления файлов. Всё мимо белого списка — отказ."""
    if not isinstance(path, str) or not path.startswith("/"):
        raise Refused(str(path))
    if not permitted(path) or not second_key(path):
        raise Refused(path)
    if DRY_RUN:
        return
    assert_config()
    path = canonical(path)
    before = os.lstat(path)
    if before.st_uid != os.getuid():
        raise Skipped("Объект принадлежит другому пользователю")
    if APPROVED_IDENTITIES is not None and path not in APPROVED_IDENTITIES:
        raise Skipped("Объект отсутствует в подтверждённом плане")
    planned = MEASURED_IDENTITIES.get(path)
    if planned is not None and planned != identity(before):
        raise Skipped("Объект изменился после планирования")
    last_look(path)
    if not permitted(path) or not second_key(path):
        raise Refused(path)
    fd = _open_directory(os.path.dirname(path))
    try:
        if os.fstat(fd).st_dev != before.st_dev:
            raise Skipped("Точка монтирования — удаление запрещено")
        _remove_at(fd, os.path.basename(path), identity(before), before.st_dev, empty_only=empty_only)
    finally:
        os.close(fd)


# --- Второй ключ и последний взгляд ------------------------------------------
# permitted() — первый ключ: белый список по пути. Ниже — независимые от него
# проверки. План собирается минутами (du по десяткам гигабайт), и за это время
# задачу могут продолжить, а сборку или симулятор — запустить. Поэтому прямо
# перед удалением путь проверяется заново по свежему снимку процессов.

GUARD_MAX_AGE = 30            # с: снимок lsof/ps старше — переснять
RECENT_WRITE = 15 * 60        # внутри что-то менялось за 15 мин — значит, живое
RECENT_SCAN_LIMIT = 300_000   # записей на проверку: у DerivedData/кэшей их десятки тысяч
RECENT_SCAN_SECONDS = 12      # время на одну проверку; не уложились — «неизвестно», файлы остаются
PKG_SCAN_LIMIT = 3_000_000    # склады brew/pnpm/uv огромны; их чистят только вручную и редко
PKG_SCAN_SECONDS = 60


class Skipped(Exception):
    """Путь разрешён, но прямо сейчас занят — пропустить до следующего запуска."""


_GUARD = None   # [Live, когда снят]


def guard_live(fresh=False):
    global _GUARD
    if fresh or _GUARD is None or time.time() - _GUARD[1] > GUARD_MAX_AGE:
        _GUARD = [Live(), time.time()]
    return _GUARD[0]


NEVER_ROOTS = None
_PROTECTED_REAL = (None, [])   # (снимок PROTECTED, их realpath)


def second_key(path):
    """Независимо от белого списка: по полностью раскрытому пути (кроме самой
    конечной ссылки — её удаляют как ссылку) не корень, не защищённое, не
    содержит защищённого и не git."""
    global NEVER_ROOTS, _PROTECTED_REAL
    if _PROTECTED_REAL[0] != tuple(PROTECTED):
        _PROTECTED_REAL = (tuple(PROTECTED), [os.path.realpath(p) for p in PROTECTED])
    if NEVER_ROOTS is None:
        NEVER_ROOTS = {os.path.realpath(p) for p in
                       ("/", HOME, CLAUDE, JOBS, DERIVED, SIM_DEVICES, TMPDIR,
                        H("Library"), H("Library/Caches"), H("Developer"))}
    real = canonical(path) if os.path.islink(path) else os.path.realpath(path)
    if real in NEVER_ROOTS:
        return False
    if not (real.startswith(HOME + "/") or real.startswith(TMPDIR + "/")):
        return False
    for rp in _PROTECTED_REAL[1]:
        if real == rp or real.startswith(rp + "/") or rp.startswith(real + "/"):
            return False
    if "/.git/" in real + "/":
        return False
    if not os.path.islink(path) and os.path.isdir(path) \
            and os.path.lexists(os.path.join(path, ".git")):
        return False   # корень репозитория или воркtree
    return True


def recently_written(path, window=RECENT_WRITE, limit=RECENT_SCAN_LIMIT, seconds=RECENT_SCAN_SECONDS):
    """True = fresh, False = fully checked, None = unknown. Unknown stays."""
    cutoff = time.time() - window
    try:
        st = os.lstat(path)
    except OSError:
        return None
    if st.st_mtime >= cutoff:
        return True
    if os.path.islink(path) or not os.path.isdir(path):
        return False
    stack, seen = [path], 0
    deadline = time.monotonic() + seconds
    device = st.st_dev
    while stack:
        try:
            with os.scandir(stack.pop()) as it:
                for e in it:
                    if seen >= limit or time.monotonic() >= deadline:
                        return None
                    seen += 1
                    try:
                        est = e.stat(follow_symlinks=False)
                    except OSError:
                        return None
                    if est.st_dev != device or e.name == ".git":
                        return None
                    if est.st_mtime >= cutoff:
                        return True
                    if e.is_dir(follow_symlinks=False):
                        stack.append(e.path)
        except OSError:
            return None
    return False


def _scan_seconds(default):
    """Проверка свежести не должна выходить за бюджет времени всего запуска."""
    if MEASURE_DEADLINE is None:
        return default
    return max(1.0, min(default, MEASURE_DEADLINE - time.time()))


def last_look(path, scan_limit=None, scan_seconds=None):
    """Прямо перед удалением: никто не держит, не упоминает, не пишет."""
    key = canonical(path)
    if APPROVED_IDENTITIES is not None and key not in APPROVED_IDENTITIES:
        raise Skipped("Объект отсутствует в подтверждённом плане")
    planned = MEASURED_IDENTITIES.get(key)
    if planned is not None:
        try:
            if identity(os.lstat(path)) != planned:
                raise Skipped("Объект заменён после планирования")
        except OSError as exc:
            raise Skipped("Не удалось проверить объект") from exc
    live = guard_live()
    if live.busy(path):
        raise Skipped("открыт живым процессом")
    if os.path.isdir(path) and not os.path.islink(path) \
            and live.cmd_mentions(os.path.realpath(path)):
        raise Skipped("упомянут в команде живого процесса")
    recent = recently_written(path, limit=scan_limit or RECENT_SCAN_LIMIT,
                              seconds=_scan_seconds(scan_seconds or RECENT_SCAN_SECONDS))
    if recent is None:
        raise Skipped("Не удалось полностью проверить свежие записи")
    if path.startswith(H(".npm") + "/") and live.cmd_matches(r"(^|/)(npm|npx)(\s|$)|npm-cli\.js"):
        raise Skipped("npm или npx сейчас работает")
    if recent:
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
        MEASURED_IDENTITIES[canonical(path)] = identity(os.lstat(path))
        if os.path.islink(path):
            return 0
        if not os.path.isdir(path):
            return os.lstat(path).st_blocks * 512
    except OSError:
        return 0
    if MEASURE_DEADLINE is not None:
        remaining = MEASURE_DEADLINE - time.time()
        if remaining <= 0: return 0
        timeout = min(timeout, max(0.1, remaining))
    out = run(["du", "-skx", path], timeout=timeout)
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

LSOF_ATTEMPTS = (30, 60, 90)   # таймауты попыток: под тяжёлым вводом-выводом lsof медленнее


def lsof_verdict(returncode, stdout, stderr):
    """(годится ли снимок, причина отказа). Только полный снимок даёт право удалять."""
    if not stdout:
        return False, f"lsof: пустой вывод (код {returncode})"
    if returncode != 0:
        return False, f"lsof: код {returncode}: {(stderr or '').strip()[:160]}"
    if (stderr or "").strip():
        return False, f"lsof: {(stderr or '').strip()[:160]}"
    return True, None


def snapshot_open_files(attempts=LSOF_ATTEMPTS, runner=None):
    """(stdout, ok, причина). Неудачная попытка повторяется: при аварийно
    малом месте и нескольких сборках одна попытка lsof срывается часто, а без
    снимка аварийная чистка не удаляет ничего (авария 2026-10: 0 из 1,2 ГБ)."""
    runner = runner or (lambda t: subprocess.run(
        ["lsof", "-n", "-Fpn", "-u", str(os.getuid())],
        capture_output=True, text=True, timeout=t))
    error = None
    for timeout in attempts:
        try:
            result = runner(timeout)
        except subprocess.TimeoutExpired:
            error = f"lsof: не ответил за {timeout} с"
            continue
        except (OSError, subprocess.SubprocessError) as exc:
            error = f"lsof: {exc}"[:160]
            continue
        ok, error = lsof_verdict(result.returncode, result.stdout, result.stderr)
        if ok:
            return result.stdout, True, None
    return "", False, error

@functools.lru_cache(maxsize=128)
def _compiled(pattern):
    return re.compile(pattern)


class Live:
    """Снимок процессов и открытых файлов — один на запуск."""

    def __init__(self):
        procs = ps_procs()   # [(pid, ppid, etime_s, command)]
        if procs is None:
            procs = ps_procs()   # один повтор: под нагрузкой ps изредка не успевает
        self.ps_ok = procs is not None
        self.procs = procs or []
        self.by_pid = {p[0]: p for p in self.procs}

        # Все открытые файлы и cwd процессов этого пользователя. lsof выходит
        # с кодом 1, если до какого-то процесса не достучался, — вывод при
        # этом полный, поэтому any_code. Наблюдатели (fsmonitor, Spotlight)
        # держат корень каждого воркtree сутками и работой не являются.
        watchers = {p[0] for p in self.procs if WATCHER_RX.search(p[3])}
        out, self.lsof_ok, self.lsof_error = snapshot_open_files()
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

    def unchecked_reason(self):
        why = [] if self.ps_ok else ["ps не ответил"]
        if not self.lsof_ok:
            why.append(self.lsof_error or "lsof не ответил")
        return "Не удалось полностью проверить процессы и открытые файлы" + (f" ({'; '.join(why)})" if why else "")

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
        rx = _compiled(pattern)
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

def deep_allowed(requested, emergency, free, cfg):
    """deep: по запросу; при < THRESHOLD_GB — если разрешён auto_deep; в
    аварийном режиме (места < EMERGENCY_GB или до этого минуты) — если не
    выключен emergency_deep."""
    if requested:
        return True
    if free is None:
        return False
    if cfg.get("auto_deep") is True and free < THRESHOLD_GB * GB:
        return True
    return bool(emergency and cfg.get("emergency_deep", True) is True)


class Ctx:
    def __init__(self, mode, deep=False, emergency=False, budget=None):
        self.mode = mode
        self.now = time.time()
        self.free_before = free_bytes()
        self.emergency = emergency
        self.deep = deep_allowed(deep, emergency, self.free_before, CFG)
        self.skipped = []
        self.failed = []
        self.live = Live()
        self.jobs = load_jobs()
        # «Отстойка»: сколько после завершения задачи ждать, прежде чем брать её tmp.
        # Два часа, а не десять минут, как у старого сторожа: к завершённой задаче
        # часто возвращаются тем же разговором, и её скрипты нужны снова.
        self.job_settle = 10 * 60 if emergency else 2 * HOUR
        self.noplist_age = HOUR if emergency else 6 * HOUR
        self.sim_job_settle = 10 * 60 if emergency else HOUR
        self.deadline = self.now + budget if budget else None
        global MEASURE_DEADLINE
        MEASURE_DEADLINE = self.deadline

    def out_of_time(self):
        return self.deadline is not None and time.time() > self.deadline


class Item:
    """key — стабильный идентификатор пункта (путь, udid, команда): описание содержит
    счётчики и возраст и меняется между показом плана и подтверждением."""
    __slots__ = ("sweep", "tier", "desc", "size", "action", "approx", "key")

    def __init__(self, sweep, tier, desc, size, action, approx=False, key=None):
        self.sweep, self.tier, self.desc = sweep, tier, desc
        self.size, self.action, self.approx = size, action, approx
        self.key = key if key is not None else desc


class GroupResult:
    """Итог пункта из многих объектов: что удалено, что оставлено и почему."""
    __slots__ = ("removed_bytes", "skipped", "failed", "removed")

    def __init__(self, removed_bytes=0, skipped=None, failed=None, removed=0):
        self.removed_bytes, self.removed = removed_bytes, removed
        self.skipped, self.failed = list(skipped or []), list(failed or [])

    @property
    def completed(self):
        return bool(self.removed or self.removed_bytes) or not (self.skipped or self.failed)


def remove_group(members, empty_only=False):
    """Каждый объект проверяется и удаляется отдельно: занятый или новый не срывает
    остальных. members — [(путь, байты)]. Единственный писатель остаётся remove()."""
    result = GroupResult()
    for path, size in members:
        try:
            remove(path, empty_only=empty_only)
        except Skipped as exc:
            result.skipped.append(f"{short(path)}: {exc}")
        except Refused:
            result.skipped.append(f"{short(path)}: отказ правил безопасности")
        except OSError as exc:
            result.failed.append(f"{short(path)}: {exc}")
        else:
            result.removed += 1
            result.removed_bytes += size
    return result


def order_items(items, emergency=False):
    """Обычно safe раньше deep. В аварии — самое крупное и точное первым: бюджет
    времени короткий, а место нужно сейчас; оценки (≈) в конце."""
    if emergency:
        return sorted(items, key=lambda i: (i.approx, -i.size))
    return sorted(items, key=lambda i: (i.tier != "safe", i.approx, -i.size))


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
                   size, lambda j=jid, p=tmp: drop_job_tmp(ctx, j, p), key=tmp)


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
        ws_state = path_state(d["ws"]) if d["ws"] else None
        if ws_state in ("present", "unknown"):
            continue   # «неизвестно» (нет доступа, том не подключён) — не повод удалять сборку
        if ws_state == "missing":
            reason = f"проекта нет: {short(d['ws'])}"
        else:
            idle = ctx.now - newest_mtime(path)
            if idle < ctx.noplist_age:
                continue   # сборка могла только начаться и ещё не записала info.plist
            reason = f"без info.plist, не трогали {age(idle)}"
        if ctx.live.busy(path) or ctx.live.cmd_mentions(path):
            continue
        yield Item("derived_orphans", "safe", f"DerivedData {d['name']} — {reason}",
                   du(path), lambda p=path: remove(p), key=path)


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
        files, size = [], 0   # files: [(путь, байты на диске)]
        for root, _dirs, names in os.walk(pif):
            for name in names:
                fp = os.path.join(root, name)
                try:
                    st = os.lstat(fp)
                except OSError:
                    continue
                if st.st_mtime < cutoff:
                    MEASURED_IDENTITIES[canonical(fp)] = identity(st)
                    files.append((fp, st.st_blocks * 512))
                    size += st.st_blocks * 512
        if files:
            yield Item("pif", "safe",
                       f"PIFCache старше суток: {len(files)} файлов в {short(pif)}",
                       size, lambda fs=files: remove_group(fs), key=pif)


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
        sizes = [du(p) for p in old]
        yield Item("module_cache", "safe",
                   f"ModuleCache.noindex: {len(old)} записей старше 2 дн.",
                   sum(sizes), lambda ms=list(zip(old, sizes)): remove_group(ms), key=MODULE_CACHE)


def _nsird_scan(cutoff, deadline=None, delete=False, skips=None):
    """Bounded batch of empty directories; the shared remover is the only writer.
    delete + skips: отказ по одному каталогу записывается в skips, остальные удаляются."""
    old = total = 0
    try:
        with os.scandir(NSIRD_DIR) as it:
            for e in it:
                total += 1
                if old >= 2000 or (deadline and time.time() > deadline):
                    return old, total, False
                if not e.name.startswith("NSIRD_"):
                    continue
                try:
                    st = e.stat(follow_symlinks=False)
                    if not stat.S_ISDIR(st.st_mode) or st.st_mtime >= cutoff:
                        continue
                    with os.scandir(e.path) as children:
                        if next(children, None) is not None: continue
                    if not delete:
                        MEASURED_IDENTITIES[canonical(e.path)] = identity(st)
                    elif not DRY_RUN:
                        remove(e.path, empty_only=True)
                    old += 1
                except Skipped as exc:
                    if delete and skips is not None:
                        skips.append(f"{short(e.path)}: {exc}")
                        continue
                    if delete:
                        raise
                    return old, total, False
                except OSError:
                    if delete:
                        raise
                    return old, total, False
    except OSError:
        if delete: raise
        return old, total, False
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
    def purge():
        skips = []
        done, _total, _complete = _nsird_scan(cutoff, deadline=ctx.deadline, delete=True, skips=skips)
        return GroupResult(done * 4096, skips, [], removed=done)

    yield Item("nsird", "safe",
               f"{'≥' if not complete else ''}{old} пустых NSIRD_* старше суток{note}",
               old * 4096, purge, approx=True, key="nsird:" + NSIRD_DIR)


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
            sizes = [du(x) for x in stale]
            yield Item("coredevice_deltas", "safe",
                       f"дельты установки {bundle} на iPhone: {len(stale)} старых (2 свежие оставлены)",
                       sum(sizes), lambda ms=list(zip(stale, sizes)): remove_group(ms), key=bdir)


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
            live = guard_live()
            if live.cmd_matches(r"Docker|com\.docker"):
                raise Skipped("Docker работает — образ остаётся")
            current = next((img for img in attached_images() if img.get("dev") == dev), None)
            if current is None or current.get("image") != image or os.path.exists(image) == gone:
                raise Skipped("Образ изменился после планирования")
            if not gone and (not permitted(image) or not second_key(image)):
                raise Refused("Защищённый образ")
            if run(["hdiutil", "detach", dev], timeout=60) is None:
                raise RuntimeError(f"hdiutil detach {dev} не прошёл — образ чем-то занят")
            if not gone:
                remove(image)
        yield Item("docker", "safe",
                   f"отключить образ обновления Docker {os.path.basename(img['image'])}"
                   f" (подключён {age(up)}{', файл уже удалён' if gone else ''})",
                   size, detach, key="detach:" + img["image"])
    if os.path.isdir(DOCKER_UPDATES):
        for name in os.listdir(DOCKER_UPDATES):
            p = os.path.join(DOCKER_UPDATES, name)
            if os.path.realpath(p) in attached:
                continue   # удалится следующим запуском, после отключения образа
            if ctx.now - newest_mtime(p) > DAY and not ctx.live.busy(p):
                yield Item("docker", "safe", f"скачанное обновление Docker {name}",
                           du(p), lambda p=p: remove(p), key=p)
    if os.path.isdir(DOCKER_INSTALL):
        if ctx.now - newest_mtime(DOCKER_INSTALL) > 6 * HOUR and not ctx.live.busy(DOCKER_INSTALL):
            yield Item("docker", "safe", "недокачанная копия Docker.app (com.docker.install/in_progress)",
                       du(DOCKER_INSTALL), lambda: remove(DOCKER_INSTALL), key=DOCKER_INSTALL)


def sweep_tool_caches(ctx):
    """Быстрые кэши инструментов — удаление каталогов, без внешних команд."""
    npm_cache = H(".npm/_cacache")
    if os.path.isdir(npm_cache) and not ctx.live.cmd_matches(r"(^|/)(npm|npx)(\s|$)|npm-cli\.js"):
        size = du(npm_cache)
        if size > 100 * MB:
            yield Item("tool_caches", "safe", "кэш npm (~/.npm/_cacache)", size,
                       lambda: remove(npm_cache), key=npm_cache)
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
                               size, lambda p=p: remove(p), key=p)
    for label, p, min_age in [
        ("VS Code: кэш VSIX расширений", H("Library/Application Support/Code/CachedExtensionVSIXs"), DAY),
        ("VS Code: остатки автообновления (ShipIt)", H("Library/Caches/com.microsoft.VSCode.ShipIt"), DAY),
        ("кэш headless Chrome (прогоны Mini App)", H("Library/Caches/Google/Chrome-headless"), HOUR),
    ]:
        if os.path.isdir(p) and ctx.now - newest_mtime(p) > min_age and not ctx.live.busy(p):
            size = du(p)
            if size > 50 * MB:
                yield Item("tool_caches", "safe", label, size, lambda p=p: remove(p), key=p)
    if os.path.isdir(DEVICE_SUPPORT):
        vers = sorted((os.path.join(DEVICE_SUPPORT, v) for v in os.listdir(DEVICE_SUPPORT)),
                      key=newest_mtime, reverse=True)
        for v in vers[2:]:
            yield Item("tool_caches", "safe", f"символы старой iOS {os.path.basename(v)}",
                       du(v), lambda p=v: remove(p), key=v)
    yield from sweep_unavailable_sims(ctx)


def sweep_unavailable_sims(ctx):
    """Симуляторы без рантайма — только в deep, и simctl зовётся только тогда."""
    if not ctx.deep:
        return
    raw = run(["xcrun", "simctl", "list", "devices", "unavailable", "-j"], timeout=60)
    if not raw:
        return
    try:
        devs = [d for ds in json.loads(raw).get("devices", {}).values() for d in ds]
    except ValueError:
        return
    if not devs:
        return
    sizes = [du(os.path.join(SIM_DEVICES, d.get("udid", "-"))) for d in devs]

    def delete_unavailable():
        result = GroupResult()
        if DRY_RUN:
            return result
        for d, size in zip(devs, sizes):
            udid = d.get("udid", "")
            try:
                sim_still_idle(udid, os.path.join(SIM_DEVICES, udid))
                checked_run(["xcrun", "simctl", "delete", udid], timeout=120)
            except (Skipped, Refused) as exc:
                result.skipped.append(f"{udid}: {exc}")
            except RuntimeError as exc:
                result.failed.append(f"{udid}: {exc}")
            else:
                result.removed += 1
                result.removed_bytes += size
        return result

    yield Item("tool_caches", "deep",
               f"симуляторы без рантайма: {len(devs)} (simctl delete unavailable)",
               sum(sizes), delete_unavailable, key="simctl:unavailable")


def _find_bin(name):
    extra = [H("Library/pnpm"), "/opt/homebrew/bin", "/usr/local/bin", H(".local/bin"),
             H(".bun/bin")] + sorted(glob.glob(H(".nvm/versions/node/*/bin")), reverse=True)
    path = os.pathsep.join([os.environ.get("PATH", "")] + extra)
    return shutil.which(name, path=path)


def checked_run(args, timeout=120, env=None):
    assert_config()
    if run(args, timeout=timeout, env=env) is None:
        raise RuntimeError("Команда не завершилась успешно: " + os.path.basename(args[0]))


def _cmd_action(args, timeout=900, targets=()):
    env = dict(os.environ, HOMEBREW_NO_AUTO_UPDATE="1", HOMEBREW_NO_ENV_HINTS="1")

    def act():
        if not DRY_RUN:
            live = guard_live()
            if live.cmd_matches(r"(^|/)" + re.escape(os.path.basename(args[0])) + r"(\s|$)"):
                raise Skipped("Пакетный менеджер сейчас работает")
            for target in targets:
                if not second_key(target): raise Refused("Защищённый кэш пакетного менеджера")
                last_look(target, scan_limit=PKG_SCAN_LIMIT, scan_seconds=PKG_SCAN_SECONDS)
            checked_run(args, timeout=timeout, env=env)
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
                           size // 3, _cmd_action([pnpm, "store", "prune"], targets=[store]), approx=True,
                           key="pnpm store prune")
    uv = _find_bin("uv")
    uv_cache = H(".cache/uv")
    if uv and os.path.isdir(uv_cache) and not ctx.live.cmd_matches(r"(^|/)uvx?(\s|$)"):
        size = du(uv_cache)
        if size > 300 * MB:
            yield Item("pkg_prune", "safe", f"uv cache prune (кэш {fmt(size)})",
                       size // 3, _cmd_action([uv, "cache", "prune"], targets=[uv_cache]), approx=True,
                       key="uv cache prune")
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
                       int(size), _cmd_action([brew, "cleanup", "--prune=14"], targets=[H("Library/Caches/Homebrew")]),
                       key="brew cleanup " + brew)


# --- Уборки: deep ----------------------------------------------------------

def sweep_derived_idle(ctx):
    """Живой DerivedData, которым давно не пользуются. Пересоберётся (~5 мин с
    общим складом SPM), но место — 3–5 ГБ на каждый воркtree."""
    for d in derived_projects():
        ws, path = d["ws"], d["path"]
        if not ws or path_state(ws) != "present":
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
                   du(path), lambda p=path: remove(p), key=path)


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
                        checked_run(["xcrun", "simctl", "delete", udid], timeout=120)
                yield Item("sims", "deep", f"удалить симулятор «{name}» — {why}", size, delete,
                           key="delete:" + udid)
            else:
                if not ERASE_IDLE_SIMS or idle < HOUR:
                    continue
                size = du(path)
                if size < GB:
                    continue

                def erase(udid=udid, path=path):
                    if not DRY_RUN:
                        sim_still_idle(udid, path)
                        checked_run(["xcrun", "simctl", "erase", udid], timeout=120)
                yield Item("sims", "deep",
                           f"стереть общий симулятор «{name}» (устройство остаётся, приложение ставить заново)",
                           size, erase, key="erase:" + udid)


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
    assert_config()
    if not second_key(path):
        raise Refused("Защищённый симулятор")
    last_look(path)
    live = guard_live()
    if live.busy(path) or live.cmd_mentions(udid):
        raise Skipped("симулятор использует живой процесс")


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
                           size, lambda p=c: remove(p), key=c)


# Порядок = порядок исполнения. В --emergency сначала самое крупное и быстрое.
SWEEPS = [
    ("app_caches",        "safe", cache_items,             set()),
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
    ("worktree_caches",   "deep", sweep_worktree_caches,   set()),
    ("nsird",             "safe", sweep_nsird,             {"long"}),
]
EMERGENCY_ORDER = ["jobs_tmp", "derived_orphans", "sims", "derived_idle", "pif",
                   "docker", "coredevice_deltas", "worktree_caches", "module_cache",
                   "tool_caches", "nsird"]


def collect(ctx, only=None, skip=None, quiet=False):
    if not ctx.live.ps_ok or not ctx.live.lsof_ok:
        ctx.failed.append(ctx.live.unchecked_reason())
        return []
    items = []
    order = SWEEPS
    if ctx.emergency:
        rank = {n: i for i, n in enumerate(EMERGENCY_ORDER)}
        order = sorted(SWEEPS, key=lambda s: rank.get(s[0], 99))
    for name, tier, func, flags in order:
        if ctx.out_of_time():
            ctx.skipped.append("План неполный: исчерпан бюджет времени")
            break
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
            ctx.failed.append(f"{name}: не удалось построить план")
            if not quiet:
                print(f"  ! уборка {name} упала при планировании: {exc}", file=sys.stderr)
    return order_items(items, ctx.emergency)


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
          f" (deep {'включён' if ctx.deep else 'выключен; включается отдельно'})")
    print("Оценка по du: клоны APFS (cp -c) считаются дважды — фактический итог смотреть по df.")


def plan_summary(ctx, items):
    return {
        "updated_epoch": time.time(), "deep": ctx.deep,
        "safe_bytes": sum(i.size for i in items if i.tier == "safe"),
        "deep_bytes": sum(i.size for i in items if i.tier == "deep"),
        "items": [{"sweep": i.sweep, "tier": i.tier, "description": i.desc, "key": i.key,
                   "bytes": i.size, "approximate": i.approx,
                   "rebuild": "Полная пересборка или повторная установка" if i.tier == "deep" else "Кэш пересоздаётся"}
                  for i in items],
        "skipped": ctx.skipped, "failed": ctx.failed,
    }


def consume_plan(plan_id, request):
    plan = _read_json(os.path.join(STATE_DIR, "pending-plan.json"), {})
    if plan.get("id") != plan_id or plan.get("config") != CFG or plan.get("request") != request or \
            not 0 <= time.time() - plan.get("updated_epoch", 0) <= 120:
        raise Refused("План устарел или изменился — выполните проверку снова")
    os.unlink(os.path.join(STATE_DIR, "pending-plan.json"))
    return plan


def filter_approved(ctx, items, approved_plan):
    """Только показанные пользователю пункты — по ключу (описание дрейфует). Планы
    без ключей (старые) сверяются по описанию."""
    approved = set()
    for entry in approved_plan["items"]:
        if entry.get("key"):
            approved.add((entry["sweep"], "key", entry["key"]))
        else:
            approved.add((entry["sweep"], "desc", entry["description"]))
    fresh = []
    for item in items:
        if (item.sweep, "key", item.key) in approved or (item.sweep, "desc", item.desc) in approved:
            fresh.append(item)
        else:
            ctx.skipped.append(item.desc + ": отсутствует в подтверждённом плане")
    return fresh


def _summarize(kind, messages):
    return f"{kind} {len(messages)}: {messages[0]}" + (" …" if len(messages) > 1 else "")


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
    ctx.completed_items = 0
    if not DRY_RUN and items:
        bad = safety_selftest()
        if bad:
            ctx.safety_failed = bad
            ctx.failed.append("Самопроверка правил не прошла")
            msg = "самопроверка правил не прошла: " + ", ".join(short(b) for b in bad[:3])
            print(f"  ✗ {msg} — уборка остановлена", file=sys.stderr)
            notify("Диск: уборка остановлена", "Правила защиты не прошли самопроверку — ничего не удалено.")
            return results
        background_priority()
        guard_live(fresh=True)   # план мог собираться минутами — смотреть заново
    for i in items:
        if not DRY_RUN:
            try:
                assert_config()
            except Refused:
                ctx.failed.append("Настройки изменились или повреждены — уборка остановлена")
                break
        if ctx.out_of_time():
            ctx.skipped.append("Бюджет времени исчерпан; оставшиеся пункты сохранены")
            if not quiet:
                print("  … бюджет времени исчерпан, остальное — следующим запуском")
            break
        credited = i.size
        try:
            outcome = i.action()
            ok = True
            if isinstance(outcome, GroupResult):
                credited = outcome.removed_bytes
                if outcome.skipped:
                    ctx.skipped.append(f"{i.desc}: " + _summarize("пропущено", outcome.skipped))
                if outcome.failed:
                    ctx.failed.append(f"{i.desc}: " + _summarize("ошибок", outcome.failed))
                ok = outcome.completed
        except Skipped as exc:
            ok = False
            ctx.skipped.append(f"{i.desc}: {exc}")
            if not quiet:
                print(f"  ⏸ пропущено, {exc}: {i.desc}")
        except Refused as exc:
            ok = False
            ctx.skipped.append(i.desc + ": отказ правил безопасности")
            if not quiet:
                print(f"  ✗ отказ белого списка: {short(str(exc))}")
        except Exception as exc:
            ok = False
            ctx.failed.append(i.desc + ": " + str(exc))
            if not quiet:
                print(f"  ✗ {i.desc}: {exc}")
        if ok:
            ctx.completed_items += 1
            results[i.sweep] = results.get(i.sweep, 0) + credited
            if not quiet:
                print(f"  ✓ {fmt(credited):>9}  {i.desc}")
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
PREEMPT_H = 0.25              # до аварии меньше 15 мин — аварийная чистка, не дожидаясь < 3 ГБ
FAILED_RETRY = 2 * 60         # чистка не смогла проверить процессы — повтор скоро, без отката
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
        if m and path_state(m.group(1)) == "missing":
            found.append((pid, et, cmd))
    return found


def process_token(pid):
    """Kernel start time (microseconds), uid and full command; no PID-only signals."""
    if pid <= 1 or pid == os.getpid():
        return None
    try:
        import ctypes
        class BsdInfo(ctypes.Structure):
            _fields_ = [(n, ctypes.c_uint32) for n in
                        ("flags", "status", "xstatus", "pid", "ppid", "uid", "gid",
                         "ruid", "rgid", "svuid", "svgid", "reserved")] + [
                        ("comm", ctypes.c_char * 16), ("name", ctypes.c_char * 32)] + [
                        (n, ctypes.c_uint32) for n in ("nfiles", "pgid", "pjobc", "tdev", "tpgid")] + [
                        ("nice", ctypes.c_int32), ("start_sec", ctypes.c_uint64), ("start_usec", ctypes.c_uint64)]
        info = BsdInfo()
        libc = ctypes.CDLL("/usr/lib/libSystem.dylib")
        fn = libc.proc_pidinfo
        fn.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
        fn.restype = ctypes.c_int
        if fn(pid, 3, 0, ctypes.byref(info), ctypes.sizeof(info)) != ctypes.sizeof(info):
            return None
        if info.pid != pid or info.uid != os.getuid() or info.ppid != 1:
            return None
        cmd = run(["ps", "-o", "command=", "-p", str(pid)], timeout=5)
        if cmd is None:
            return None
        return hashlib.sha256(f"{info.uid}:{info.start_sec}:{info.start_usec}:{cmd.strip()}".encode()).hexdigest()
    except (OSError, AttributeError, ValueError):
        return None


def terminate_orphan(pid, expected):
    assert_config()
    if not expected or process_token(pid) != expected:
        raise Refused("Процесс изменился, принадлежит другому пользователю или больше не сирота")
    os.kill(pid, 15)


def _parse_swap(out):
    """{"total","used","free"} в байтах из вывода `sysctl vm.swapusage` или None."""
    units = {"K": 1024, "M": MB, "G": GB}
    vals = {}
    for key, num, unit in re.findall(r"(total|used|free) = ([\d.,]+)([KMG])", out or ""):
        try:
            vals[key] = int(float(num.replace(",", ".")) * units[unit])
        except ValueError:
            return None
    return vals if {"total", "used", "free"} <= set(vals) else None


def swap_info():
    return _parse_swap(run(["sysctl", "-n", "vm.swapusage"], timeout=10))


def swap_used():
    info = swap_info()
    return info["used"] if info else None


# --- память: только чтение -------------------------------------------------
#
# Окно macOS «закройте приложения» появляется, когда кончились ОЗУ и своп, а
# своп живёт на том же диске. Поэтому смотрим на давление памяти, рост свопа и
# запас, до которого он может вырасти (свободное место за вычетом аварийного
# резерва). Этот блок ничего не удаляет и не завершает: он только советует и
# уведомляет. Неизвестное значение (sysctl не ответил) — «нет сигнала», а не тревога.

SWAP_WINDOW = 45 * 60          # с: окно для тренда роста свопа
SWAP_GROWTH_MIN = 256 * MB     # байт/ч: медленнее — шум, прогноз не строим
MEM_CRITICAL_HEADROOM = 1 * GB # запас свопа меньше — аварийно
MEM_WARN_HEADROOM = 4 * GB
MEM_WARN_SWAP = 4 * GB         # при давлении «warn» своп от этого размера уже тревога
MEM_WARN_ETA_H = 1.0           # запас кончится быстрее — предупреждение
MEM_LEVELS = ["ok", "warn", "critical"]
PRESSURE_NAMES = {1: "normal", 2: "warn", 4: "critical"}


def pressure_level():
    """1 normal, 2 warn, 4 critical (kern.memorystatus_vm_pressure_level) или None."""
    out = run(["sysctl", "-n", "kern.memorystatus_vm_pressure_level"], timeout=10)
    try:
        value = int((out or "").strip())
    except ValueError:
        return None
    return value if value in PRESSURE_NAMES else None


def add_swap_sample(state, now, used):
    samples = [s for s in state.get("swap_samples", []) if now - s[0] <= SAMPLE_KEEP]
    if used is not None:
        samples.append([int(now), int(used)])
    state["swap_samples"] = samples[-120:]   # новый список: копия состояния в watch не портится


def swap_rate(state, now):
    """Байт/с роста свопа по последним 45 минутам; плюс — растёт. Мало замеров — None."""
    pts = [s for s in state.get("swap_samples", []) if s[0] >= now - SWAP_WINDOW]
    if len(pts) < 3 or pts[-1][0] - pts[0][0] < 10 * 60:
        return None
    n = len(pts)
    mt = sum(p[0] for p in pts) / n
    mu = sum(p[1] for p in pts) / n
    den = sum((p[0] - mt) ** 2 for p in pts)
    if den <= 0:
        return None
    return sum((p[0] - mt) * (p[1] - mu) for p in pts) / den


def memory_assess(pressure, swap, rate, disk_free):
    """(уровень ok/warn/critical, запас байт или None, часов до конца запаса или None).

    Запас = свободный своп + то, на сколько своп ещё может вырасти по диску
    (свободное место минус аварийный резерв). Диск неизвестен — запас неизвестен."""
    headroom = None
    if swap is not None and disk_free is not None:
        headroom = swap["free"] + max(0, disk_free - EMERGENCY_GB * GB)
    eta = None
    if headroom is not None and rate is not None and rate * HOUR > SWAP_GROWTH_MIN:
        eta = headroom / rate / HOUR
    swap_used_bytes = swap["used"] if swap is not None else 0
    if (pressure is not None and pressure >= 4) or (headroom is not None and headroom < MEM_CRITICAL_HEADROOM):
        level = "critical"
    elif ((pressure is not None and pressure >= 2 and swap_used_bytes >= MEM_WARN_SWAP)
          or (headroom is not None and headroom < MEM_WARN_HEADROOM)
          or (eta is not None and eta < MEM_WARN_ETA_H)):
        level = "warn"
    else:
        level = "ok"
    return level, headroom, eta


def top_memory(procs, n=3):
    """Самые тяжёлые программы по RSS (≈: общая память считается дважды). Только имена,
    без путей. active_work — сессия Claude или сборка: это не кандидат на закрытие."""
    out = run(["ps", "-Ao", "pid=,rss=,comm="], timeout=20)
    if out is None:
        return []
    cmd_of = {p[0]: p[3] for p in procs or []}
    groups = {}
    for line in out.splitlines():
        parts = line.split(None, 2)
        if len(parts) < 3:
            continue
        try:
            pid, rss = int(parts[0]), int(parts[1]) * 1024
        except ValueError:
            continue
        name = re.sub(r"\s+Helper.*$", "", os.path.basename(parts[2].strip())) or "?"
        cmd = cmd_of.get(pid, "")
        busy = bool(cmd) and (is_claude_session(cmd) or bool(BUILD_RX.search(cmd)))
        g = groups.setdefault(name, {"name": name, "rss_bytes": 0, "active_work": False})
        g["rss_bytes"] += rss
        g["active_work"] = g["active_work"] or busy
    return sorted(groups.values(), key=lambda g: -g["rss_bytes"])[:n]


def memory_snapshot(state, now, disk_free, procs=None):
    pressure = pressure_level()
    swap = swap_info()
    if swap is not None:
        add_swap_sample(state, now, swap["used"])
    rate = swap_rate(state, now)
    level, headroom, eta = memory_assess(pressure, swap, rate, disk_free)
    return {
        "level": level,
        "pressure": PRESSURE_NAMES.get(pressure),
        "swap_used_bytes": swap["used"] if swap else None,
        "swap_total_bytes": swap["total"] if swap else None,
        "swap_rate_bytes_per_hour": int(rate * HOUR) if rate is not None else None,
        "headroom_bytes": headroom,
        "eta_hours_to_swap_full": round(eta, 2) if eta is not None else None,
        "top": top_memory(procs) if level != "ok" else [],
    }


def memory_headline(mem):
    bits = []
    if mem.get("pressure"):
        bits.append(f"давление {mem['pressure']}")
    if mem.get("swap_used_bytes") is not None:
        bits.append(f"своп {fmt(mem['swap_used_bytes'])}")
    rate = mem.get("swap_rate_bytes_per_hour")
    if rate and rate * 1.0 > SWAP_GROWTH_MIN:
        bits.append(f"растёт {fmt(rate)}/ч")
    if mem.get("eta_hours_to_swap_full") is not None:
        bits.append(f"запас кончится через ~{mem['eta_hours_to_swap_full']:.1f} ч")
    return ", ".join(bits) or "память под давлением"


def memory_tips(mem):
    """Советы по памяти. Кандидаты на закрытие — только не рабочие процессы;
    сессии Claude и сборки названы отдельно как «не закрывать»."""
    if not mem or mem.get("level") in (None, "ok"):
        return []
    top = mem.get("top") or []
    tips = []
    free_to_close = [t for t in top if not t.get("active_work")]
    keep = [t for t in top if t.get("active_work")]
    if free_to_close:
        tips.append("Память: " + memory_headline(mem) + ". Тяжелее всего (≈): "
                    + ", ".join(f"{t['name']} {fmt(t['rss_bytes'])}" for t in free_to_close)
                    + " — закрыть то, что не нужно.")
    else:
        tips.append("Память: " + memory_headline(mem) + ".")
    if keep:
        tips.append("Не закрывать — идёт работа: " + ", ".join(t["name"] for t in keep) + ".")
    return tips


def activity_snapshot(procs, jobs):
    """Кто сейчас ест диск — по процессам, без lsof и du."""
    procs = procs or []
    live_jobs = sorted(jid for jid, j in jobs.items()
                       if not j["terminal"] and j["idle"] is not None and j["idle"] < 6 * HOUR)
    orphans = [{"pid": p[0], "age_s": int(p[2]), "cmd": p[3][:160],
                "identity": process_token(p[0])}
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
    """Private unique temporary file, then atomic replacement. Report failures."""
    tmp = None
    try:
        import tempfile
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".diskcare-", dir=os.path.dirname(path))
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
        os.replace(tmp, path)
        return True
    except OSError:
        return False
    finally:
        if tmp and os.path.lexists(tmp):
            try: os.unlink(tmp)
            except OSError: pass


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
        self.error = None

    def acquire(self):
        import errno
        import fcntl
        try:
            os.makedirs(STATE_DIR, exist_ok=True)
            self.fh = open(LOCK, "a+")
        except OSError:
            self.error = "Не удалось открыть блокировку — очистка запрещена"
            return False
        try:
            fcntl.flock(self.fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError as exc:
            if exc.errno in (errno.EWOULDBLOCK, errno.EAGAIN):
                self.fh.close()
                self.fh = None
                return False
            self.error = "Не удалось получить блокировку — очистка запрещена"
            self.fh.close()
            self.fh = None
            return False

    def release(self):
        if self.fh is not None:
            self.fh.close()   # закрытие снимает flock
            self.fh = None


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


def decide(state, level, free, eta_h, now, mem=None):
    """(режим чистки или None, причина)."""
    last = state.get("last_clean") or {}
    since = now - last.get("ts_epoch", 0)
    cooldown = state.get("cooldown", CLEAN_COOLDOWN)
    # Прошлая чистка не смогла проверить процессы и ничего не сделала — это
    # сбой, а не «мусора нет»: повторить скоро, не дожидаясь паузы.
    urgent_wait = FAILED_RETRY if (last.get("failed") and not last.get("freed_estimate")) else EMERGENCY_COOLDOWN
    falling = eta_h is not None and eta_h < WATCH_HORIZON_H
    if level == "critical":
        if since >= urgent_wait:
            return "emergency", f"свободно {fmt(free)} — меньше {EMERGENCY_GB} ГБ"
        return None, f"аварийно мало, прошлая чистка {age(since)} назад"
    if falling and eta_h < PREEMPT_H:
        if since >= urgent_wait:
            return "emergency", f"до {EMERGENCY_GB} ГБ ~{max(1, round(eta_h * 60))} мин — аварийная чистка заранее"
        return None, f"обвал, до аварии ~{max(1, round(eta_h * 60))} мин; прошлая чистка {age(since)} назад"
    if level in ("low", "refilling"):
        why = (f"до {EMERGENCY_GB} ГБ осталось ~{eta_h:.1f} ч" if falling
               else f"свободно {fmt(free)} — меньше {THRESHOLD_GB} ГБ")
        if falling:
            # Откат паузы нужен против пустых кругов при стоячем месте; при
            # обвале он молча ждал до аварии (2026-10: −27 ГБ/ч под паузой).
            cooldown = min(cooldown, CLEAN_COOLDOWN)
        if since >= cooldown:
            return "clean", why
        return None, f"{why}; следующая чистка через {age(cooldown - since)}"
    # Память под давлением, а диск ещё «tight»: своп растёт на том же диске, так
    # что обычная (safe) чистка освобождает ему место заранее. Права чистки те же.
    if level == "tight" and mem and mem.get("level") == "critical":
        why = f"память под давлением ({memory_headline(mem)}), свободно {fmt(free)}"
        if since >= cooldown:
            return "clean", why
        return None, f"{why}; следующая чистка через {age(cooldown - since)}"
    if since >= ROUTINE_EVERY:
        return "routine", "плановая safe-уборка"
    return None, None


def advice(level, act, rate, mem=None):
    mem_tips = memory_tips(mem)
    disk_tips = _disk_advice(level, act, rate, skip_swap=bool(mem_tips))
    # Критическая память важнее диска; предупреждение идёт после дисковых советов.
    if mem and mem.get("level") == "critical":
        return mem_tips + disk_tips
    return disk_tips + mem_tips


def _disk_advice(level, act, rate, skip_swap=False):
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
    if not skip_swap and act["swap_used_bytes"] and act["swap_used_bytes"] > 6 * GB:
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


def is_diskpulse_running():
    """Приложение запущено И разбирает очередь: по свежести heartbeat, а не по pgrep
    (зависшее приложение или без права на уведомления очередь не опустошит)."""
    try:
        return abs(time.time() - os.stat(HEARTBEAT).st_mtime) < HEARTBEAT_FRESH
    except OSError:
        return False


def _enqueue_notification(title, text):
    """Чтение-изменение-запись очереди под flock: engine, watch и приложение не теряют записей."""
    import fcntl
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(NOTIFY_LOCK, "a+") as lock_file:
        deadline = time.monotonic() + 2
        while True:
            try:
                fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() > deadline:
                    return False
                time.sleep(0.02)
        queue = _read_json(NOTIFY_QUEUE, [])
        queue.append({"id": uuid.uuid4().hex, "title": title, "text": text, "ts": time.time()})
        return _write_atomic(NOTIFY_QUEUE, json.dumps(queue[-10:], ensure_ascii=False))


def notify(title, text):
    if is_diskpulse_running():
        try:
            if _enqueue_notification(title, text):
                return
        except Exception:
            pass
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


def maybe_notify_memory(state, mem, now):
    """Памяти — своё уведомление и своя запись в state: стало хуже или плохое держится
    дольше NOTIFY_REPEAT. Обычное давление «warn» без роста свопа до этого не доходит."""
    level = (mem or {}).get("level", "ok")
    prev = state.get("mem_level", "ok")
    last = state.get("mem_notified", {})
    stale = now - last.get("ts", 0) >= NOTIFY_REPEAT
    worse = level in MEM_LEVELS and prev in MEM_LEVELS and MEM_LEVELS.index(level) > MEM_LEVELS.index(prev)
    worse = worse and (last.get("level") != level or stale)
    repeat = level == "critical" and stale
    if level != "ok" and (worse or repeat) and config().get("notify", True):
        tips = memory_tips(mem)
        notify("Память: " + {"warn": "давление растёт", "critical": "почти кончилась"}[level],
               tips[0][len("Память: "):] if tips else memory_headline(mem))
        state["mem_notified"] = {"ts": int(now), "level": level}


def write_status(state, free, rate, level, eta_h, act, note=None, running=None, persist=True, mem=None):
    now = time.time()
    cfg = config()
    try:
        total = shutil.disk_usage(DATA_VOLUME if os.path.isdir(DATA_VOLUME) else HOME).total
    except OSError:
        total = None
    agent = os.path.exists(AGENT_PLIST)
    head = headline(level, free, rate, act, auto=agent)
    tips = advice(level, act, rate, mem)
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
        "memory": mem,
        "advice": tips,
        "note": "Настройки повреждены — очистка запрещена" if cfg.get("invalid") else note,
        "running": running,
        "last_clean": last,
        "history": state.get("history", [])[-10:],
        "cooldown_s": state.get("cooldown", CLEAN_COOLDOWN),
        "auto": {"installed": agent, "interval_s": 300, "notify": cfg.get("notify", True),
                 "deep": cfg.get("auto_deep", False),
                 "emergency_deep": cfg.get("emergency_deep", True)},
        "files": {"status": short(STATUS), "report": short(REPORT), "log": short(LOG)},
    }
    if persist:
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
    m = s.get("memory")
    if m:
        lines.append(f"- память: {m.get('level')}, {memory_headline(m)}")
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
    failed = bool(getattr(ctx, "failed", [])) and not est
    useless = est < USELESS_FREED and not killed and not failed
    still_low = free_after is not None and free_after < THRESHOLD_GB * GB
    prev = state.get("cooldown", CLEAN_COOLDOWN)
    if failed:
        state["cooldown"] = prev          # сбой проверки ничего не говорит о мусоре
    elif useless and still_low:
        # Откат копит только автоуборка: хук на старте каждой сессии чистит
        # safe-уровнем и не должен удлинять паузу watch.
        scheduled = trigger.startswith("watch") or trigger == "routine"
        state["cooldown"] = min(prev * 2, MAX_BACKOFF) if scheduled else prev
    else:
        state["cooldown"] = CLEAN_COOLDOWN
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
        "completed_items": getattr(ctx, "completed_items", 0),
        "skipped": getattr(ctx, "skipped", []),
        "failed": getattr(ctx, "failed", []),
    }
    state["last_clean"] = rec
    hist = state.get("history", [])
    hist.append({k: rec[k] for k in ("ts", "trigger", "tier", "free_before", "free_after", "freed_estimate", "freed_df", "completed_items", "skipped", "failed")})
    state["history"] = hist[-30:]
    return rec


def refresh_status(state, note=None, running=None, procs=None, jobs=None, persist=True):
    now = time.time()
    free = free_bytes()
    add_sample(state, now, free)
    rate = fill_rate(state, now)
    level, eta_h = assess(state, free, rate, now)
    procs = procs if procs is not None else ps_procs()
    act = activity_snapshot(procs, jobs if jobs is not None else load_jobs())
    mem = memory_snapshot(state, now, free, procs)
    head = headline(level, free, rate, act)
    if persist:
        maybe_notify(state, level, head, now)
        state["level"] = level
        maybe_notify_memory(state, mem, now)
        state["mem_level"] = mem["level"]
        save_state(state)
    return write_status(state, free, rate, level, eta_h, act, note=note, running=running,
                        persist=persist, mem=mem)


def status_snapshot():
    """Свежий статус без гонки с чисткой. Пока кто-то чистит (держит блокировку), его
    статус — единственный источник правды: читаем файл и ничего не пишем, иначе
    `status` стирает «идёт чистка» и откатывает state.json старой копией."""
    lock = Lock()
    if lock.acquire():
        try:
            return refresh_status(load_state())
        finally:
            lock.release()
    cached = _read_json(STATUS, {})
    if cached.get("headline") and isinstance(cached.get("activity"), dict):
        return cached
    return refresh_status(load_state(), persist=False)


def run_clean(state, trigger, mode, deep=False, emergency=False, budget=None,
              only=None, skip=None, quiet=True, cache_paths=None, approved_plan=None):
    """Чистка с записью в статус. Блокировку берёт вызывающий."""
    assert_config()
    refresh_status(state, running={"trigger": trigger,
                                   "since": dt.datetime.now().isoformat(timespec="seconds"),
                                   "since_epoch": int(time.time())})
    global DRY_RUN, APPROVED_IDENTITIES
    APPROVED_IDENTITIES = None
    ctx = Ctx(mode, deep=deep, emergency=emergency, budget=budget)
    if not quiet:
        print(f"Свободно: {fmt(ctx.free_before)}. deep: {'да' if ctx.deep else 'нет'}."
              f"{' АВАРИЙНЫЙ РЕЖИМ.' if ctx.emergency else ''}")
    MEASURED_IDENTITIES.clear()
    items = list(cache_items(ctx, cache_paths)) if cache_paths is not None else collect(ctx, only=only, skip=skip, quiet=quiet)
    if approved_plan is not None:
        items = filter_approved(ctx, items, approved_plan)
        # Use identities from the displayed plan, not identities of replacement objects.
        APPROVED_IDENTITIES = {p: tuple(v) for p, v in approved_plan.get("identities", {}).items()}
        MEASURED_IDENTITIES.update(APPROVED_IDENTITIES)
    DRY_RUN = False
    if not quiet:
        print(f"Удаляю {len(items)} пунктов…")
    results = apply_items(ctx, items, quiet=quiet)
    killed = []  # cleanup never sends process signals; termination is an explicit action
    if killed and not quiet:
        print(f"  ✓ завершено сирот карантинных копий: {len(killed)}")
    free_after = free_bytes()
    log_run(ctx, results, free_after)
    record_clean(state, ctx, results, free_after, trigger, killed)
    status = refresh_status(state, procs=ctx.live.procs, jobs=ctx.jobs)
    return ctx, results, free_after, status


def watch():
    """Один тик launchd. Дёшево, когда чистить не нужно."""
    lock = Lock()
    if not lock.acquire():
        return   # чистит кто-то другой; его статус и так свежий
    state = load_state()   # только под блокировкой: иначе читаем состояние до чужой записи
    now = time.time()
    free = free_bytes()
    probe = dict(state)   # замер в сам state положит refresh_status
    add_sample(probe, now, free)
    rate = fill_rate(probe, now)
    level, eta_h = assess(probe, free, rate, now)
    mem = memory_snapshot(probe, now, free)
    if CFG.get("invalid"):
        refresh_status(state, note="Настройки повреждены — очистка запрещена")
        return
    mode, why = decide(state, level, free, eta_h, now, mem)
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
        notify("Диск: автоуборка", f"Удалено по оценке {fmt(status['last_clean']['freed_estimate'])}, "
                                   f"свободно {fmt(free_after)}")


# --- guard: не пускать тяжёлое, когда места нет ---------------------------
#
# PreToolUse-хук для Bash (`diskcare.py guard`): стоит один statfs. Чистка не
# спасает от живой работы — в аварии 2026-10 мусора было 1,2 ГБ, а сборки
# съели 18 ГБ за 40 минут. Поэтому ниже guard_gb новые сборки, установки
# зависимостей и симуляторы не запускаются: хук выходит с кодом 2, и агент
# получает объяснение вместо ENOSPC посреди сборки. Остальные команды идут.

_ASSIGN_RX = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_WRAPPERS = {"sudo", "env", "time", "nice", "nohup", "command", "exec", "builtin", "caffeinate",
             "arch", "stdbuf", "unbuffer"}
_FLAG_WITH_VALUE = {"-n", "-u", "-g", "-C"}
_SHELLS = {"bash", "sh", "zsh", "dash", "ksh"}
_LEADING = {"{", "!", "if", "then", "else", "elif", "do", "while", "until"}
_XCODEBUILD_LIGHT = {"-version", "-showsdks", "-list", "-help", "-usage", "-showBuildSettings",
                     "-showdestinations", "-showTestPlans"}
_JS_INSTALL = {"i", "install", "ci", "add"}
_JS_OTHER = {"run", "run-script", "exec", "help", "view", "info", "why", "explain", "ls", "list",
             "config", "cache", "test", "start", "dlx", "x"}


def _command_segments(command):
    """Простые команды строки: список argv без кавычек. Разделители внутри кавычек не
    делят; незакрытая кавычка и висящий `\\` не ломают разбор (guard не вправе падать)."""
    segments, words, buf = [], [], []
    state = {"in_word": False}
    quote = None

    def flush_word():
        if state["in_word"]:
            words.append("".join(buf))
            buf.clear()
            state["in_word"] = False

    def flush_segment():
        flush_word()
        if words:
            segments.append(list(words))
            words.clear()

    i, n = 0, len(command)
    while i < n:
        ch = command[i]
        if quote:
            if ch == quote:
                quote = None
            elif ch == "\\" and quote == '"' and i + 1 < n:
                i += 1
                buf.append(command[i])
            else:
                buf.append(ch)
        elif ch in "'\"":
            quote = ch
            state["in_word"] = True
        elif ch == "\\":
            if i + 1 < n:
                i += 1
                buf.append(command[i])
                state["in_word"] = True
        elif ch in " \t":
            flush_word()
        elif ch in ";&|()`\n":
            flush_segment()
        elif ch == "$" and command[i + 1:i + 2] == "(":
            flush_segment()
            i += 1
        elif ch == "#" and not state["in_word"]:
            break
        else:
            buf.append(ch)
            state["in_word"] = True
        i += 1
    flush_segment()
    return segments


def _heavy_argv(argv, depth=0):
    """Название тяжёлой команды или None. Смотрит на позицию команды, а не на любое упоминание."""
    i = 0
    while i < len(argv):
        word = argv[i]
        base = os.path.basename(word)
        if _ASSIGN_RX.match(word) or word in _LEADING:
            i += 1
        elif base in _WRAPPERS:
            i += 1
            while i < len(argv) and (argv[i].startswith("-") or _ASSIGN_RX.match(argv[i])):
                i += 2 if (argv[i] in _FLAG_WITH_VALUE and base in ("nice", "sudo")) else 1
        else:
            break
    argv = argv[i:]
    if not argv:
        return None
    name, rest = os.path.basename(argv[0]), argv[1:]
    sub = [a for a in rest if not a.startswith("-")]
    first = sub[0] if sub else None
    if name in _SHELLS and depth < 3:
        for j, arg in enumerate(rest):
            if arg.startswith("-") and not arg.startswith("--") and "c" in arg[1:] and j + 1 < len(rest):
                return heavy_command(rest[j + 1], depth + 1)
        return None
    if name == "eval" and depth < 3:
        return heavy_command(" ".join(rest), depth + 1)
    if name == "xcodebuild":
        return None if any(a in _XCODEBUILD_LIGHT for a in rest) else "xcodebuild"
    if name == "swift":
        if first in ("build", "test"):
            return f"swift {first}"
        if first == "package" and len(sub) > 1 and sub[1] in ("resolve", "update"):
            return f"swift package {sub[1]}"
        return None
    if name == "docker":
        if first in ("build", "pull"):
            return f"docker {first}"
        if first == "compose" and len(sub) > 1 and sub[1] in ("up", "build", "pull"):
            return f"docker compose {sub[1]}"
        return None
    if name == "docker-compose":
        return f"docker-compose {first}" if first in ("up", "build", "pull") else None
    if name in ("npm", "pnpm", "yarn", "bun"):
        if first in _JS_OTHER:
            return None
        for word in sub[:2]:
            if word in _JS_INSTALL:
                return f"{name} {word}"
        return None
    if name == "pod":
        return "pod install" if first == "install" else None
    if name == "cargo":
        return f"cargo {first}" if first in ("build", "test", "install") else None
    if name in ("gradlew", "gradle"):
        return name
    if name == "fastlane":
        return "fastlane"
    if name == "brew":
        return f"brew {first}" if first in ("install", "upgrade") else None
    if name == "simctl":
        return f"simctl {first}" if first in ("create", "clone", "boot", "install") else None
    if name == "xcrun" and depth < 3:
        return _heavy_argv(sub, depth + 1) if sub else None
    return None


def heavy_command(command, depth=0):
    for argv in _command_segments(command):
        found = _heavy_argv(argv, depth)
        if found:
            return found
    return None


def guard_verdict(command, free, cfg):
    """Текст отказа или None (пропустить)."""
    try:
        limit_gb = float(cfg.get("guard_gb", GUARD_GB))
    except (TypeError, ValueError):
        limit_gb = GUARD_GB
    if not command or free is None or limit_gb <= 0 or free >= limit_gb * GB:
        return None
    what = heavy_command(command)
    if not what:
        return None
    return (f"diskcare guard: свободно {fmt(free)} — меньше {limit_gb:g} ГБ. "
            f"«{what}» не запускаю: тяжёлая команда съест последнее место, и упадут "
            f"все сборки и сессии. Сначала `diskcare.py clean --emergency`, затем "
            f"`diskcare.py status` — там видно, кто ест место (сборки, симуляторы, "
            f"сессии). Лишние остановить; повторить, когда свободно ≥ {limit_gb:g} ГБ.")


def guard():
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except (OSError, ValueError):
        return
    tool_input = data.get("tool_input") if isinstance(data, dict) else None
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str):
        return
    msg = guard_verdict(command, free_bytes(), CFG)
    if msg:
        print(msg, file=sys.stderr)
        sys.exit(2)


# --- main ------------------------------------------------------------------

def main():
    global DRY_RUN
    ap = argparse.ArgumentParser(description="Аудит и безопасная чистка диска.")
    ap.add_argument("cmd", choices=["audit", "plan", "clean", "hook", "scheduled", "watch", "status", "configure", "terminate", "guard"])
    ap.add_argument("--deep", action="store_true", help="включить deep независимо от свободного места")
    ap.add_argument("--emergency", action="store_true", help="короткие отстойки, deep, крупное первым")
    ap.add_argument("--only", default="", help="только эти уборки через запятую (procs — сироты карантинных копий)")
    ap.add_argument("--skip", default="", help="пропустить эти уборки")
    ap.add_argument("--budget", type=int, default=None, help="предел времени на удаление, сек")
    ap.add_argument("--big", action="store_true", help="audit: искать файлы > 1 ГБ")
    ap.add_argument("--json", action="store_true", help="clean/status: вывести статус JSON")
    ap.add_argument("--trigger", default=None, help="clean: кто позвал (app — кнопка DiskPulse)")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--cache-path", action="append", default=None)
    ap.add_argument("--auto-deep", choices=["on", "off"])
    ap.add_argument("--notify", choices=["on", "off"])
    ap.add_argument("--pid", type=int)
    ap.add_argument("--identity")
    ap.add_argument("--plan-id")
    args = ap.parse_args()
    only = {s for s in args.only.split(",") if s}
    skip = {s for s in args.skip.split(",") if s}

    if args.cmd == "guard":
        guard()
        return
    if args.cmd == "audit":
        audit(args)
        return
    if args.cmd == "watch":
        watch()
        return
    if args.cmd == "status":
        status = status_snapshot()
        if args.json:
            print(json.dumps(status, ensure_ascii=False, indent=1))
        else:
            print(render_report(status), end="")
        return
    if args.cmd == "plan":
        assert_config()
        ctx = Ctx("app" if args.trigger == "app" else "plan", deep=args.deep, emergency=args.emergency,
                  budget=args.budget or 45)
        items = list(cache_items(ctx, args.cache_path)) if args.cache_path is not None else collect(ctx, only=only, skip=skip, quiet=args.json)
        if args.json:
            plan = plan_summary(ctx, items)
            plan["id"] = uuid.uuid4().hex
            # Stored only locally; the app echoes the opaque ID on execution.
            stored = dict(plan, identities=MEASURED_IDENTITIES, config=CFG,
                          request={"deep": bool(args.deep), "only": sorted(only), "skip": sorted(skip),
                                   "cache_paths": args.cache_path})
            lock = Lock()
            if not lock.acquire():
                raise Refused(lock.error or "Уже идёт уборка; повторите проверку позже")
            # One pending preview; another app instance invalidates the previous one.
            if not _write_atomic(os.path.join(STATE_DIR, "pending-plan.json"), json.dumps(stored, ensure_ascii=False)):
                raise Refused("Не удалось сохранить план — очистка запрещена")
            print(json.dumps(plan, ensure_ascii=False))
            return
        print(f"Свободно: {fmt(ctx.free_before)}. deep: {'да' if ctx.deep else 'нет'}."
              f"{' АВАРИЙНЫЙ РЕЖИМ.' if ctx.emergency else ''}")
        print_plan(items, ctx)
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
        if args.cmd in ("configure", "terminate"):
            raise Refused(lock.error or "Уже идёт уборка — повторите позже")
        if args.cmd == "hook":
            return
        if args.json:
            print(json.dumps({"busy": not bool(lock.error), "error": lock.error}, ensure_ascii=False))
        else:
            print("Чистка уже идёт (launchd, DiskPulse или хук сессии) — статус: diskcare.py status")
        return
    if args.cmd == "configure":
        assert_config()
        if args.auto_deep is None and args.notify is None:
            ap.error("configure needs --auto-deep or --notify")
        cfg = dict(CFG)
        if args.auto_deep is not None: cfg["auto_deep"] = args.auto_deep == "on"
        if args.notify is not None: cfg["notify"] = args.notify == "on"
        if not _write_atomic(CONFIG, json.dumps(cfg, ensure_ascii=False)):
            raise Refused("Не удалось сохранить настройки")
        print(json.dumps(refresh_status(load_state()), ensure_ascii=False))
        return
    if args.cmd == "terminate":
        if args.pid is None or not args.identity:
            ap.error("terminate needs --pid and --identity")
        terminate_orphan(args.pid, args.identity)
        print(json.dumps({"terminated": args.pid}))
        return
    if args.trigger == "app" and not args.plan_id:
        raise Refused("Для очистки из приложения нужен подтверждённый план")
    approved_plan = None
    if args.plan_id:
        expected = {"deep": bool(args.deep), "only": sorted(only), "skip": sorted(skip), "cache_paths": args.cache_path}
        approved_plan = consume_plan(args.plan_id, expected)
    trigger = args.trigger or ("manual" if args.cmd == "clean" else args.cmd)
    mode = "app" if trigger == "app" else args.cmd
    ctx, results, free_after, status = run_clean(
        load_state(), trigger, mode, deep=args.deep, emergency=args.emergency,
        budget=budget, only=only, skip=skip, quiet=quiet, cache_paths=args.cache_path, approved_plan=approved_plan)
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
        if mode in ("hook", "watch", "guard"):
            sys.exit(0)   # хук не имеет права уронить сессию, watch — засорять launchd
        raise
    sys.exit(0)
