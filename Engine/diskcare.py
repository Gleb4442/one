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
    diskcare.py pressure [--daemon|--once|--shadow-report|--task-end|--snippet] [--json]
                                               вытеснение по давлению (см. pressure.py): постоянный процесс,
                                               один проход, сводка shadow, хук конца задачи
    diskcare.py memory [--json] [--act]        оперативная память: уровень, прогноз, кто ест;
                                               --act — завершить строгих сирот и спросить о прочем
    diskcare.py sessions [--json] [--scan] [--dry-run] [--all]
                                               сессии агентов (Claude/Codex): какие неактивны,
                                               сколько освободится, почему целиком нельзя
    diskcare.py session --id ID|all --action cache|whole|keep|pin --token T [--approve|--dry-run]
                                               удалить кэш / сессию целиком (с бэкапом) по согласию
    diskcare.py restore --session ID [--dry-run]
                                               вернуть то, что есть в бэкапе сессии
    diskcare.py layers [--refresh] [--json]    «Куда ушло место»: пять слоёв занятого и сколько сборок влезет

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
from itertools import chain
import os
import plistlib
import re
import signal
import shutil
import stat
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

# The installed engine lives inside a signed app bundle.
sys.dont_write_bytecode = True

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
    if os.environ.get("DISKCARE_TMPDIR"):   # только для тестов
        return os.path.realpath(os.environ["DISKCARE_TMPDIR"])
    out = run(["getconf", "DARWIN_USER_TEMP_DIR"], timeout=10)
    return os.path.realpath((out or os.environ.get("TMPDIR") or "/tmp").strip())


# --- Где что лежит ---------------------------------------------------------

CLAUDE = H(".claude")
JOBS = H(".claude", "jobs")
# Codex: всё в ~/.codex — контекст агента (сессии, история тредов, логи, настройки)
# и под защитой целиком, КРОМЕ двух мест: воркtree завершённых задач
# (~/.codex/worktrees/<имя>/<репо>, удаляются только `git worktree remove` без
# --force) и артефактов тредов (~/.codex/visualizations/<гггг>/<мм>/<дд>/<тред>).
CODEX_HOME = H(".codex")
CODEX_WT = os.path.join(CODEX_HOME, "worktrees")
CODEX_VIS = os.path.join(CODEX_HOME, "visualizations")
# Codex собирает прямо в артефакты треда (swift build --scratch-path, xcodebuild
# -derivedDataPath): такие каталоги внутри <тред>/… — пересобираемый кэш. Имена
# DD-вида (dd, DD, DDdev, DDsim; том регистронезависим) — кэш, только если и по
# содержимому это DerivedData/SwiftPM (artifact_caches).
ARTIFACT_CACHE_RE = re.compile(r"^(spm-build|xcode-build|\.build|deriveddata|node_modules|modulecache(\.noindex)?"
                               r"|sourcepackages|\.swiftpm|dd[a-z0-9_-]*)$", re.I)
ARTIFACT_DD_RE = re.compile(r"^dd[a-z0-9_-]*$", re.I)
DERIVED = H("Library/Developer/Xcode/DerivedData")
MODULE_CACHE = os.path.join(DERIVED, "ModuleCache.noindex")
SIM_DEVICES = H("Library/Developer/CoreSimulator/Devices")
DEVICE_SUPPORT = H("Library/Developer/Xcode/iOS DeviceSupport")
PIP_CACHE = H("Library/Caches/pip")
UV_CACHE = H(".cache/uv")

# --- Состояние и личные настройки ------------------------------------------
# Всё, что движок пишет, лежит здесь (DISKCARE_STATE_DIR — для тестов).
STATE_DIR = os.path.realpath(os.path.expanduser(
    os.environ.get("DISKCARE_STATE_DIR") or H("Library/Application Support/diskcare")))
CONFIG = os.path.join(STATE_DIR, "config.json")
NOTIFY_QUEUE = os.path.join(STATE_DIR, "notify-queue.json")
NOTIFY_LOCK = os.path.join(STATE_DIR, "notify-queue.lock")   # тот же файл блокирует и DiskPulse
HEARTBEAT = os.path.join(STATE_DIR, "app-heartbeat")         # DiskPulse трогает его при каждом разборе очереди
HEARTBEAT_FRESH = 30   # с: дольше — приложение не разбирает очередь


GUARD_GB = 5           # guard: тяжёлые команды ниже этого не запускаются

# Эвристики с режимом off/shadow/on (config.json → heuristics). shadow — ничего не
# меняют, только пишут в diskcare-shadow.jsonl, что сделали бы. memory_link
# (память critical + диск tight → обычная safe-уборка раньше) по умолчанию on:
# так она и задокументирована в SAFETY.md.
# resume_guard — защитная (только удерживает): файлы сессий, к которым можно
# вернуться (--resume), не уходят молча. Режим shadow лишь пишет, что удержал бы.
# pressure_evict — вытеснение по давлению (pressure.py). По умолчанию shadow: решает,
# пишет в журнал, ничего не удаляет и не приостанавливает; "on" включает человек.
# pressure_crisis — кризисный сценарий (Scenario в pressure.py), включается отдельно от него.
# ask_live_builds — вопрос человеку о простаивающих сборках живых владельцев (pressure.py,
# live_build_ask). По умолчанию on: спрашивать не значит удалять, удаляет только «да».
# crisis_explain — сводка человеку при нехватке места, вопросы «поставить сборку на паузу» и
# уведомление о каждой паузе очереди. По умолчанию on: только говорит и спрашивает.
# space_checklist — одно окно «что удалить прямо сейчас» (space-options / space-apply). По умолчанию
# on: окно само показывается при кризисе, но только предлагает — удаляет лишь отмеченное человеком.
HEURISTICS = {"memory_link": "on", "resume_guard": "on", "pressure_evict": "shadow", "pressure_crisis": "shadow",
              "arm_disk_queue": "shadow", "ask_live_builds": "on", "crisis_explain": "on", "space_checklist": "on"}
PIN_ID_RX = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def pin_kind(value):
    """("path", абсолютный путь) | ("job", id) | (None, None) — для закрепления в config.json."""
    value = value.strip()
    if "/" in value or value.startswith("~"):
        full = os.path.expanduser(value)
        return ("path", os.path.realpath(full)) if os.path.isabs(full) else (None, None)
    return ("job", value) if PIN_ID_RX.match(value) else (None, None)


def load_config():
    """config.json — необязательные личные правила этой машины:

      notify                  bool  уведомления macOS о нехватке места (true)
      protect                 [str] ещё пути, которые не трогать никогда (с подпапками)
      spm_store               str   общий склад SPM-чекаутов: он под защитой, ни одна
                                    уборка его не трогает (дубли не пересвязываются)
      agent_sim_prefix        str   имена симуляторов, которые создают агенты
                                    (например "myapp-"); без него удаляются только
                                    симуляторы с id завершённой задачи Claude в имени
      auto_idle_build_cache   bool  разрешить последний этап очистки кэшей живых сборок (false)
      auto_deep               bool  глубокая автоочистка при <20 ГБ (false)
      emergency_deep          bool  глубокая очистка при аварии <3 ГБ (true)
      guard_gb                число Bash-хук guard не пускает тяжёлые команды ниже (5)
      erase_idle_simulators   bool  предлагать стереть крупные простаивающие общие симуляторы
                                    (false); стираются только с согласия человека
      hotspots                [[подпись, путь]] ещё места для отчёта audit
      orphan_patterns         [str] ещё куски команд долгоживущих dev-процессов,
                                    которые показывать как сирот (например "run-ui.sh")
      pin                     [str] закрепить: путь (абсолютный или ~/...) — как protect, плюс
                                    виден в статусе; голый id задачи Claude — задача считается
                                    живой всегда, её tmp и симуляторы не трогаются
      throttle                bool  очередь сборок: при нехватке места приостанавливать
                                    (SIGSTOP) лишние параллельные сборки (true)
      throttle_pause_gb       число приостанавливать ниже стольких ГБ свободного (4)
      throttle_resume_gb      число продолжать от стольких ГБ свободного (8)
      heuristics              {имя: "off"|"shadow"|"on"} режим эвристик (memory_link: on, resume_guard: on, crisis_explain: on,
                                    space_checklist: on);
                                    shadow — только пишет в diskcare-shadow.jsonl, что сделала бы
      evict_paused_job_builds bool  вытеснитель может брать сборки задач working/blocked без
                                    записи и процессов: только ниже 5 ГБ, самые старые первыми (false)
      pressure_target_gb      число до скольких ГБ свободного вытеснять (15)
      pressure_ladder         [[ГБ, минуты], …] лесенка: ниже стольких ГБ брать тишину от стольких минут
      session_idle_hours      число сессия агента неактивна после стольких часов без активности (24)
      session_scan_hours      число watch ищет неактивные сессии раз в столько часов (6)
      backup_days             число сколько дней хранить бэкапы перед удалением сессий (14)
      backup_untracked_mb     число неотслеживаемые файлы воркtree в бэкап до стольких МБ (50);
                                    больше — воркtree целиком не удаляется
      backup_artifacts_mb     число текстовые артефакты сессии в бэкап до стольких МБ (50)
    """
    cfg = {"notify": True, "auto_deep": False, "emergency_deep": True, "guard_gb": GUARD_GB}
    try:
        with open(CONFIG, encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            raise ValueError("config must be an object")
        for key in ("notify", "auto_deep", "emergency_deep", "erase_idle_simulators",
                    "evict_paused_job_builds", "auto_idle_build_cache", "notify_build_ready"):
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
        if "pin" in data:
            if not isinstance(data["pin"], list) or not all(isinstance(p, str) and p.strip() for p in data["pin"]):
                raise ValueError("invalid pin")
            if any(pin_kind(p)[0] is None for p in data["pin"]):
                raise ValueError("invalid pin entry")
        for key in ("session_idle_hours", "session_scan_hours", "backup_days"):
            if key in data and (isinstance(data[key], bool) or not isinstance(data[key], (int, float))
                                or data[key] < 1):
                raise ValueError("invalid " + key)
        for key in ("backup_untracked_mb", "backup_artifacts_mb"):
            if key in data and (isinstance(data[key], bool) or not isinstance(data[key], (int, float))
                                or data[key] < 0):
                raise ValueError("invalid " + key)
        if "heuristics" in data:
            h = data["heuristics"]
            if (not isinstance(h, dict) or set(h) - set(HEURISTICS)
                    or not all(v in ("off", "shadow", "on") for v in h.values())):
                raise ValueError("invalid heuristics")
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
_PINS = [pin_kind(p) for p in (CFG.get("pin") or []) if isinstance(p, str)]
PIN_PATHS = [v for k, v in _PINS if k == "path"]   # защищены как protect, с подпапками
PIN_JOBS = {v for k, v in _PINS if k == "job"}     # такая задача считается живой всегда
DELTAS = H("Library/Containers/com.apple.CoreDevice.CoreDeviceService/Data/"
           "Library/Caches/AppInstallationBinaryDeltas")
DOCKER_INSTALL = H("Library/Application Support/com.docker.install/in_progress")
TMPDIR = user_tmpdir()
NSIRD_DIR = os.path.join(TMPDIR, "TemporaryItems")
DOCKER_UPDATES = os.path.join(TMPDIR, "DockerDesktopUpdates")
DOCKER_APP = "/Applications/Docker.app"   # его CFBundleVersion — установленная сборка
DATA_VOLUME = "/System/Volumes/Data"
LOG = H("Library/Logs/diskcare.jsonl")
# Журнал удалений: что, откуда, почему, кем подтверждено — по строке на пункт.
REMOVED_LOG = os.environ.get("DISKCARE_REMOVED_LOG") or H("Library/Logs/diskcare-removed.jsonl")

# Временные папки вне дома. /private/tmp — общая (агенты кладут туда сборки
# с -derivedDataPath и --scratch-path); X рядом с $TMPDIR — копии приложений для
# проверки подписи (Chrome и другие Chromium-браузеры). Обе не видны ни du по
# дому, ни прежнему белому списку: авария 2026-10 — 14 ГБ мусора там, «мусора нет»
# в статусе. DISKCARE_SHARED_TMP / DISKCARE_SIGN_CLONES — только для тестов.
SHARED_TMP = os.path.realpath(os.environ.get("DISKCARE_SHARED_TMP") or "/private/tmp")
_USER_VAR = os.path.dirname(TMPDIR) if os.path.basename(TMPDIR) == "T" else None
SIGN_CLONES = os.environ.get("DISKCARE_SIGN_CLONES") or (os.path.join(_USER_VAR, "X") if _USER_VAR else None)
SIGN_CLONES = os.path.realpath(SIGN_CLONES) if SIGN_CLONES else None
# Кэш модулей clang/Swift для сборок вне Xcode (SwiftPM, swiftc): C рядом с $TMPDIR.
# 2026-10-19 — 2,4 ГБ, из них 1,9 ГБ не трогали больше двух суток.
CLANG_MODULE_CACHE = os.environ.get("DISKCARE_CLANG_MODULE_CACHE") or (
    os.path.join(_USER_VAR, "C", "clang", "ModuleCache") if _USER_VAR else None)
CLANG_MODULE_CACHE = os.path.realpath(CLANG_MODULE_CACHE) if CLANG_MODULE_CACHE else None
DELETE_ROOTS = [r for r in (HOME, TMPDIR, SHARED_TMP, SIGN_CLONES, CLANG_MODULE_CACHE) if r]
# Где лежат основные чекауты: их .build смотрит spm_builds_idle (DISKCARE_DEV_ROOTS —
# для тестов, через двоеточие). Сами папки не удаляются никогда — только части .build.
DEV_ROOTS = [os.path.realpath(os.path.expanduser(p)) for p in
             (os.environ.get("DISKCARE_DEV_ROOTS") or H("Developer")).split(os.pathsep) if p]

THRESHOLD_GB = 20      # ниже — deep, если разрешён auto_deep
IDLE_BUILD_START_GB = 8
EMERGENCY_GB = 3       # ниже — audit советует --emergency

TERMINAL_STATES = {
    "done", "complete", "completed", "failed", "error",
    "cancelled", "canceled", "killed", "stopped",
}

# Агентские симуляторы. С agent_sim_prefix ("myapp-"): `myapp-<id задачи>-…`,
# `myapp-job-<id>`, `myapp-<тема>`. Без него — только `…job-<id>…`, и только
# если такая задача Claude есть и завершена. Остальные устройства — общие:
# их можно лишь стереть (erase), и только с согласия человека (sims_ask), если
# включено erase_idle_simulators.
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


# Расширения файлов журналов и отчётов о сбоях (old_logs). Только файлы.
LOG_EXTS = ("log", "gz", "ips", "crash", "diag", "spin", "hang", "panic")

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
    PIP_CACHE + "/http", PIP_CACHE + "/http-v2",   # скачанные колёса; wheels (сборки) не трогаем
    UV_CACHE + "/*",                     # разделы кэша uv (archive-v0, wheels-v5, …); сам кэш остаётся
    "**/.claude/worktrees/*/Packages/*/.build",
    "**/.claude/worktrees/*/.build",
    "**/.claude/worktrees/*/node_modules",
    "**/.claude/worktrees/*/*/node_modules",
    "**/.claude/worktrees/*/*/*/node_modules",
    # Воркtree Codex: только пересобираемые кэши внутри (сам воркtree — git worktree remove)
    CODEX_WT + "/*/*/Packages/*/.build", CODEX_WT + "/*/*/.build",
    CODEX_WT + "/*/*/node_modules", CODEX_WT + "/*/*/*/node_modules", CODEX_WT + "/*/*/*/*/node_modules",
    CODEX_VIS + "/*/*/*/*",              # артефакты треда Codex (сессии агентов, с бэкапом)
    SHARED_TMP + "/*/*",                 # части сборок в /private/tmp (tmp_builds)
    SHARED_TMP + "/*",                   # временная папка целиком — только с согласия (tmp_ask)
    H("Library/Caches/*"),               # кэш приложения целиком — только с согласия (caches_ask)
    # Скрытые кэши (см. «Скрытые кэши» у SWEEPS): каждый путь ещё раз сверяется
    # с сигнатурой в самой уборке — шаблон здесь только верхняя граница.
    *[H("Library/Application Support") + "/*" + "/*" * d + "/" + n
      for n in ("Cache", "Code Cache", "GPUCache", "DawnCache", "DawnGraphiteCache", "DawnWebGPUCache",
                "GrShaderCache", "ShaderCache") for d in range(4)],
    *[H("Library/Logs/**." + ext) for ext in LOG_EXTS],                     # старые логи (old_logs)
    H("Library/Logs/**.log.*"),
    SIM_DEVICES + "/*/data/var/db/diagnostics/**.tracev3",              # журналы симуляторов (sim_logs)
    H("Library/iTunes/*Software Updates/*.ipsw"),                          # прошивки (firmware)
    H("Library/Developer/Xcode/*DeviceSupport/*"),                         # символы устройств
    H("Library/Application Support/MobileSync/Backup/*"),                  # бэкапы iPhone — с согласия
    *[H("Downloads/*." + ext) for ext in ("dmg", "pkg", "mpkg", "zip", "xip", "iso", "ipsw")],
    H(".cache/huggingface/hub/models--*"), H(".cache/huggingface/hub/datasets--*"),
    H(".lmstudio/models/*/*"), H(".cache/lm-studio/models/*/*"),          # модели — с согласия
    H(".cache/prisma/master/*"),                                           # движки prisma
    # Окно «что удалить» (space_checklist) — только по галочке человека: остатки установщика
    # Docker (сама папка остаётся) и старые файлы выпуска в dist/release* воркtree.
    H("Library/Application Support/com.docker.install/*"),
    "**/.claude/worktrees/*/dist/release*", "**/.claude/worktrees/*/dist/release*/*",
    CODEX_WT + "/*/*/dist/release*", CODEX_WT + "/*/*/dist/release*/*",
] +([SIGN_CLONES + "/*.code_sign_clone/code_sign_clone.*"] if SIGN_CLONES else [])
  + ([CLANG_MODULE_CACHE + "/*"] if CLANG_MODULE_CACHE else [])
  # Остатки рендеров Remotion и трассы Instruments в $TMPDIR: только эти имена,
  # только верхний уровень. Берёт их одно вытеснение по давлению (pressure.py).
  + [TMPDIR + "/remotion-webpack-bundle-*", TMPDIR + "/remotion-v*-assets*", TMPDIR + "/instruments*.ktrace"]]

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
    H(".cursor"),                  # контекст других агентов (~/.codex, ~/.gemini — *_closed ниже)
    H(".hermes"),                  # сессии, память и навыки Hermes Agent
    H("Library/Keychains"), H("Library/Mail"), H("Library/Messages"),
    H("Documents"), H("Desktop"), H("Pictures"), H("Movies"), H("Music"),
    *EXTRA_PROTECTED,              # личные пути из config.json → protect
    *PIN_PATHS,                    # закреплённое: config.json → pin
] if p]
PROTECTED_RE = [_glob_re(p) for p in [
    JOBS + "/*",                                   # каталог задачи целиком
    JOBS + "/*/work", JOBS + "/*/work/**",
    JOBS + "/*/state.json", JOBS + "/*/timeline.jsonl",
    "**/.claude/worktrees/*",                      # сам воркtree — только кэши внутри
    CODEX_WT + "/*", CODEX_WT + "/*/*",            # воркtree Codex — тоже (git worktree remove)
    "**/.git", "**/.git/**",                       # история и незакоммиченное
    # /private/tmp: черновики и выводы сессий Claude, сокеты tmux, служебное
    # macOS и скрытое — никогда, ни целиком, ни частями.
    SHARED_TMP + "/claude*", SHARED_TMP + "/claude*/**",
    SHARED_TMP + "/tmux-*", SHARED_TMP + "/tmux-*/**",
    SHARED_TMP + "/com.apple.*", SHARED_TMP + "/com.apple.*/**",
    SHARED_TMP + "/.*", SHARED_TMP + "/.*/**",
    SHARED_TMP + "/*/SourcePackages",              # SPM-чекауты с .git — не трогаем
    SHARED_TMP + "/*/*/SourcePackages",            # …и у вложенного корня сборки (/private/tmp/x/dd)
    H("Library/Caches/com.apple.*"), H("Library/Caches/com.apple.*/**"),   # системные кэши macOS
    # Свои журналы (что удалено, теневой журнал эвристик, лог фона) — никогда.
    H("Library/Logs/diskcare*"), H("Library/Logs/disk-sentinel*"),
    H("Library/Logs/DiskPulse*"), H("Library/Logs/DiskPulse*/**"),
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


_CODEX_OPEN = [_glob_re(CODEX_WT + "/*/*/**"), _glob_re(CODEX_VIS + "/*/*/*/*"),
               _glob_re(CODEX_VIS + "/*/*/*/*/**")]


GEMINI_HOME = H(".gemini")
# Временные файлы разговора Antigravity — единственное, что открыто в ~/.gemini:
# снимки DOM и кадры браузерного агента (.tempmediaStorage) и скриншоты кликов
# (.system_generated/click_feedback). Только сами эти каталоги, целиком.
ANTIGRAVITY_TEMP_PARTS = (".tempmediaStorage", ".system_generated/click_feedback")
_UUID_PAT = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_GEMINI_OPEN = re.compile("^" + re.escape(GEMINI_HOME + "/antigravity/brain/") + _UUID_PAT + "/(?:"
                          + "|".join(re.escape(p) for p in ANTIGRAVITY_TEMP_PARTS) + ")$")
ALLOWED.append(_GEMINI_OPEN)
# Разговор Antigravity целиком: файл разговора, его brain/<id> и аннотация — сами
# эти объекты, ничего вокруг. Открыты ТОЛЬКО по согласию человека на этот самый
# объект (APPROVED_IDENTITIES из «Сессий»), иначе закрыты, как весь ~/.gemini.
_GEMINI_WHOLE = re.compile("^" + re.escape(GEMINI_HOME + "/antigravity/") + "(?:conversations/" + _UUID_PAT
                           + r"\.(?:db|pb)|brain/" + _UUID_PAT + "|annotations/" + _UUID_PAT + r"\.pbtxt)$")
ALLOWED.append(_GEMINI_WHOLE)


def gemini_closed(real):
    """~/.gemini закрыт целиком (настройки, разговоры, brain, логи, …), кроме
    временных каталогов разговора Antigravity (_GEMINI_OPEN) и разговора целиком
    (_GEMINI_WHOLE), когда человек подтвердил удаление именно этого объекта."""
    if real != GEMINI_HOME and not real.startswith(GEMINI_HOME + "/"):
        return False
    if _GEMINI_WHOLE.match(real):
        return APPROVED_IDENTITIES is None or real not in APPROVED_IDENTITIES
    return not _GEMINI_OPEN.match(real)


def codex_closed(real):
    """~/.codex закрыт целиком (сам каталог, sessions, archived_sessions,
    thread_history, logs, auth, config, plugins, packages, hooks, …), кроме
    содержимого воркtree (~/.codex/worktrees/<имя>/<репо>/…) и артефактов тредов
    (~/.codex/visualizations/<гггг>/<мм>/<дд>/<тред>[/…])."""
    if real != CODEX_HOME and not real.startswith(CODEX_HOME + "/"):
        return False
    return not any(r.match(real) for r in _CODEX_OPEN)


def permitted(path):
    c = canonical(path)
    if not any(c.startswith(r + "/") for r in DELETE_ROOTS):
        return False
    if codex_closed(c) or gemini_closed(c):
        return False
    for p in PROTECTED:
        if c == p or c.startswith(p + "/"):
            return False
    m = GIT_PACK_TMP_RX.match(c)
    if m:
        # Единственное исключение из защиты .git: временный файл упаковки прямо в
        # objects/pack. Сам чекаут при этом не должен быть защищён (работа задачи …).
        return not any(r.match(m.group(1)) for r in PROTECTED_RE)
    if any(r.match(c) for r in PROTECTED_RE):
        return False
    return any(r.match(c) for r in ALLOWED)


DRY_RUN = True
MEASURED_IDENTITIES = {}
APPROVED_IDENTITIES = None
# clean --plan-id: ключи пунктов подтверждённого плана. Уборки пропускают всё,
# что не ведёт к ним, — не пересобирать весь план заново (минута на холодном диске).
APPROVED_KEYS = None


def wanted(path):
    """Нужен ли этот путь текущему запуску: без подтверждённого плана — всегда;
    с планом — только если сам путь или что-то внутри него есть в плане."""
    if APPROVED_KEYS is None:
        return True
    c = canonical(path)
    return any(k == c or k.startswith(c + "/") for k in APPROVED_KEYS)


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
            ctx.skipped.append(rule[0] + ": запущен — его кэш подождёт, пока программа закрыта")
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


FUTURE_SLACK = HOUR   # mtime дальше now + 1 ч — выставлен вручную, не запись


def write_time(st, now=None):
    """Время последней записи по stat. mtime из будущего — не «пишут прямо
    сейчас», а выставленное значение (у файлов Codex mtime в 2036 г., и папка
    из-за них была «вечно свежей»): вместо него ctime / время создания — их
    вручную не выставить. Разумного нет ни одного — «сейчас» (держать)."""
    now = time.time() if now is None else now
    if st.st_mtime <= now + FUTURE_SLACK:
        return st.st_mtime
    alts = [t for t in (st.st_ctime, getattr(st, "st_birthtime", None))
            if t is not None and t <= now + FUTURE_SLACK]
    return max(alts) if alts else now


def activity_time(st, now=None):
    """Последняя активность записи: max(mtime, ctime, birthtime) без времени из
    будущего (> now + 1 ч). Ничего разумного — «сейчас»."""
    now = time.time() if now is None else now
    vals = [t for t in (st.st_mtime, st.st_ctime, getattr(st, "st_birthtime", None))
            if t is not None and t <= now + FUTURE_SLACK]
    return max(vals) if vals else now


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


def _remove_at(parent, name, expected, device, empty_only=False, nested_git_ok=False, top=True,
               recent=None, deadline=None):
    """nested_git_ok — корень удаления сам пересоздаваемый кэш (disposable_cache):
    служебные git-чекауты ГЛУБЖЕ корня (SwiftPM .build/checkouts/*/.git) уходят
    вместе с ним. Прямо в корне .git не допускается никогда — это отсекает и
    second_key, и проверка ниже на первом уровне.
    recent — окно «свежей записи» (по умолчанию RECENT_WRITE; False — не проверять:
    докачка карантина, где каталоги свежи от самого удаления). deadline — time.monotonic:
    вышли за него — Skipped, остаток лежит до следующего раза."""
    window = RECENT_WRITE if recent is None else recent
    if deadline is not None and time.monotonic() > deadline:
        raise Skipped("Вышел бюджет времени удаления")
    current = os.stat(name, dir_fd=parent, follow_symlinks=False)
    if identity(current) != expected or current.st_dev != device:
        raise Skipped("Объект заменён или находится на другом томе")
    if current.st_uid != os.getuid() or (window is not False and write_time(current) > time.time() - window):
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
            if ".git" in children and (top or not nested_git_ok):
                raise Skipped("Внутри найден репозиторий")
            for child in children:
                st = os.stat(child, dir_fd=fd, follow_symlinks=False)
                if st.st_uid != os.getuid():
                    raise Skipped("Объект принадлежит другому пользователю")
                # A writer resumed after last_look; retain the remaining tree.
                if window is not False and write_time(st) > time.time() - window:
                    raise Skipped("Во время удаления появилась свежая запись")
                _remove_at(fd, child, identity(st), device, nested_git_ok=nested_git_ok, top=False,
                           recent=recent, deadline=deadline)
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
        _remove_at(fd, os.path.basename(path), identity(before), before.st_dev, empty_only=empty_only,
                   nested_git_ok=disposable_cache(path))
    finally:
        os.close(fd)
    REMOVED_NOW.append(path)


REMOVED_NOW = []   # пути, удалённые текущим пунктом плана, — для журнала


# --- Карантин вытеснителя (pressure.py) ----------------------------------------
# Второй и последний путь к удалению, кроме remove(). Те же два ключа, та же
# якорная работа с каталогами, но удаление в два шага: атомарный rename в корзину
# на том же томе, повторная проверка снаружи, и только потом удаление из корзины.
TRASH_DIR = os.path.join(STATE_DIR, "trash")
CRISIS_LOG = os.environ.get("DISKCARE_CRISIS_LOG") or H("Library/Logs/diskcare-crisis.jsonl")


def quarantine(path, entry_dir, name="item", queue_cleanup=False):
    """Move an allowed path into quarantine after checking the relevant cleanup mode."""
    if not isinstance(path, str) or not path.startswith("/"):
        raise Refused(str(path))
    if not permitted(path) or not second_key(path):
        raise Refused(path)
    cfg_now = load_config()
    if heuristic_mode("pressure_evict", cfg_now) != "on" and heuristic_mode("pressure_crisis", cfg_now) != "on":
        if not queue_cleanup:
            raise Refused("pressure_evict и pressure_crisis не включены")
        import arm
        arm_cfg = arm.load_config()
        if arm.queue_mode() != "on" or arm.disk_cfg(arm_cfg).get("cleanup") != "on":
            raise Refused("расчистка дисковой очереди не включена")
    assert_config()
    real_entry = os.path.realpath(entry_dir)
    if os.path.dirname(real_entry) != os.path.realpath(TRASH_DIR):
        raise Refused(entry_dir)
    path = canonical(path)
    before = os.lstat(path)
    if before.st_uid != os.getuid():
        raise Skipped("Объект принадлежит другому пользователю")
    src = _open_directory(os.path.dirname(path))
    try:
        dst = _open_directory(real_entry)
        try:
            device = os.fstat(src).st_dev
            if device != before.st_dev or os.fstat(dst).st_dev != before.st_dev:
                raise Skipped("Корзина на другом томе — не переносим")
            current = os.stat(os.path.basename(path), dir_fd=src, follow_symlinks=False)
            if identity(current) != identity(before):
                raise Skipped("Объект заменён")
            os.rename(os.path.basename(path), name, src_dir_fd=src, dst_dir_fd=dst)
        finally:
            os.close(dst)
    finally:
        os.close(src)
    return identity(before)


def restore_quarantined(entry_dir, original, name="item"):
    """Вернуть из корзины на прежнее место. False — там уже что-то есть: остаётся в корзине."""
    if os.path.lexists(original):
        return False
    os.rename(os.path.join(entry_dir, name), original)
    return True


def purge_quarantined(entry_dir, expected, name="item", recent=None, deadline=None):
    """Удалить из корзины. Только внутри TRASH_DIR, только объект с записанной identity."""
    real = os.path.realpath(entry_dir)
    if os.path.dirname(real) != os.path.realpath(TRASH_DIR):
        raise Refused(entry_dir)
    assert_config()
    fd = _open_directory(real)
    try:
        _remove_at(fd, name, tuple(expected), os.fstat(fd).st_dev, nested_git_ok=True,
                   recent=recent, deadline=deadline)
    finally:
        os.close(fd)


def remove_each(ctx, paths):
    """Удалить всё, что можно, из списка; занятое пропустить. Хотя бы одно
    удалено — пункт выполнен (остальное — в skipped); ни одного — Skipped."""
    done, why = 0, None
    for p in paths:
        try:
            remove(p)
            done += 1
        except Skipped as exc:
            why = why or str(exc)
    if paths and not done:
        raise Skipped(why or "ничего не удалось")
    if done < len(paths):
        ctx.skipped.append(f"{short(os.path.dirname(paths[0]))}: оставлено {len(paths) - done} из {len(paths)} ({why})")


def read_journal(days=7):
    cutoff = (dt.datetime.now() - dt.timedelta(days=days)).isoformat(timespec="seconds")
    out = []
    for path in (REMOVED_LOG + ".1", REMOVED_LOG):
        try:
            with open(path, encoding="utf-8") as fh:
                for line in fh:
                    try:
                        r = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(r, dict) and r.get("ts", "") >= cutoff:
                        out.append(r)
        except OSError:
            continue
    return out


def journal_line(r):
    who = ("человек ответил «оставить»" if r.get("kept") else
           "подтверждено человеком" if r.get("approved") else r.get("trigger", "?"))
    where = (r.get("paths") or ["(командой)"])[0] + (f" и ещё {r['n_paths'] - 1}" if r.get("n_paths", 0) > 1 else "")
    return f"{r.get('ts')} {('≈' if r.get('approximate') else '') + fmt(r.get('bytes'))} [{r.get('sweep')}, {who}] {r.get('why')} — {where}"


def journal(ctx, item, paths, approved):
    """Строка в REMOVED_LOG на выполненный пункт. Ротация — один старый файл."""
    rec = {"ts": dt.datetime.now().isoformat(timespec="seconds"),
           "trigger": getattr(ctx, "trigger", None) or getattr(ctx, "mode", "?"), "sweep": item.sweep, "tier": item.tier,
           "why": item.desc, "bytes": item.size, "approximate": item.approx,
           "approved": approved, "n_paths": len(paths), "paths": [short(p) for p in paths[:40]]}
    append_json_record(REMOVED_LOG, rec)


JSON_LOG_MAX = 1 * MB   # один активный файл + .1 = не больше ~2 МБ на журнал


def append_json_record(path, rec):
    """Serialize append and rotation across watch, pressure and user actions."""
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        lock = _flock(path + ".lock", blocking=True)
        if lock is None:
            return
        with lock:
            if os.path.exists(path) and os.path.getsize(path) > JSON_LOG_MAX:
                os.replace(path, path + ".1")
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass


# --- Второй ключ и последний взгляд ------------------------------------------
# permitted() — первый ключ: белый список по пути. Ниже — независимые от него
# проверки. План собирается минутами (du по десяткам гигабайт), и за это время
# задачу могут продолжить, а сборку или симулятор — запустить. Поэтому прямо
# перед удалением путь проверяется заново по свежему снимку процессов.

GUARD_MAX_AGE = 30            # с: снимок lsof/ps старше — переснять
RECENT_WRITE = 15 * 60        # внутри что-то менялось за 15 мин — значит, живое
RECENT_SCAN_LIMIT = 300_000   # записей на проверку (обычный путь): у DerivedData/кэшей их десятки тысяч
RECENT_SCAN_SECONDS = 12      # время на одну проверку; не уложились — «неизвестно», файлы остаются
PKG_SCAN_LIMIT = 3_000_000    # склады brew/pnpm/uv огромны; их чистят только вручную и редко
PKG_SCAN_SECONDS = 60
# Пересоздаваемый кэш сборки (.build, DerivedData, симулятор) — это десятки и
# сотни тысяч записей. Под свопом обход 40 тыс. записей шёл 7 с, и при прежних
# 20 тыс./3 с проверка всегда отвечала «неизвестно»: весь deep был мёртв ровно
# там, где место (2026-10: 24,6 ГБ в плане, 0 удалено). Для кэшей бюджет не
# меньше обычного, а если и его не хватило — решают маркеры (см. recently_written).
CACHE_SCAN = (RECENT_SCAN_LIMIT, float(RECENT_SCAN_SECONDS))   # safe
CACHE_SCAN_DEEP = (500_000, 30.0)     # deep и авария
SCAN_DEEP = False                     # ставит Ctx: идёт deep или аварийная уборка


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
                        H("Library"), H("Library/Caches"), H("Developer"),
                        "/private", "/private/var", "/private/var/folders",
                        *DELETE_ROOTS, *([_USER_VAR] if _USER_VAR else []))}
    real = canonical(path) if os.path.islink(path) else os.path.realpath(path)
    if real in NEVER_ROOTS:
        return False
    if not any(real.startswith(r + "/") for r in DELETE_ROOTS):
        return False
    # Внутри SIGN_CLONES — только сами копии, не папка приложения целиком.
    if SIGN_CLONES and real.startswith(SIGN_CLONES + "/") and \
            not re.match(re.escape(SIGN_CLONES) + r"/[^/]+\.code_sign_clone/code_sign_clone\.[^/]+$", real):
        return False
    for rp in _PROTECTED_REAL[1]:
        if real == rp or real.startswith(rp + "/") or rp.startswith(real + "/"):
            return False
    codex_real = os.path.realpath(CODEX_HOME)
    if codex_closed(real) or codex_real.startswith(real + "/") or \
            (real.startswith(codex_real + "/") and codex_closed(CODEX_HOME + real[len(codex_real):])):
        return False
    gemini_real = os.path.realpath(GEMINI_HOME)
    if gemini_closed(real) or gemini_real.startswith(real + "/") or real == gemini_real or \
            (real.startswith(gemini_real + "/") and gemini_closed(GEMINI_HOME + real[len(gemini_real):])):
        return False
    if GIT_PACK_TMP_RX.match(real):
        try:   # временный файл упаковки git — только обычным файлом, не каталог и не ссылка
            return stat.S_ISREG(os.lstat(path).st_mode) and os.path.realpath(path) == real
        except OSError:
            return False
    if "/.git/" in real + "/":
        return False
    if not os.path.islink(path) and os.path.isdir(path) and is_git_marker(os.path.join(path, ".git")):
        return False   # корень репозитория или воркtree
    return True


def is_git_marker(dotgit):
    """.git, по которому git узнаёт репозиторий: каталог, ссылка или непустой
    файл («gitdir: …»). uv кладёт в свои кэши ПУСТОЙ файл .git — только чтобы
    git не искал репозиторий выше; это не репозиторий. Не прочли — репозиторий."""
    try:
        st = os.lstat(dotgit)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return not stat.S_ISREG(st.st_mode) or st.st_size > 0


_CACHE_RX = None


def disposable_cache(path):
    """Пересоздаваемый кэш сборки целиком: .build и node_modules в воркtree,
    проект DerivedData, устройство симулятора, пересобираемая часть сборки в
    /private/tmp. Внутри таких кэшей git-чекауты — служебные (SwiftPM держит
    .build/checkouts/*/.git и .build/repositories/*), а не работа человека.
    Корень репозитория или воркtree сюда не попадает никогда."""
    global _CACHE_RX
    if _CACHE_RX is None:
        _CACHE_RX = [_glob_re(p) for p in (
            "**/.claude/worktrees/*/.build", "**/.claude/worktrees/*/Packages/*/.build",
            "**/.claude/worktrees/*/node_modules", "**/.claude/worktrees/*/*/node_modules",
            "**/.claude/worktrees/*/*/*/node_modules",
            CODEX_WT + "/*/*/.build", CODEX_WT + "/*/*/Packages/*/.build",
            CODEX_WT + "/*/*/node_modules", CODEX_WT + "/*/*/*/node_modules", CODEX_WT + "/*/*/*/*/node_modules",
            DERIVED + "/*", SIM_DEVICES + "/*")]
    if not isinstance(path, str) or not path.startswith("/"):
        return False
    c = canonical(path)
    if is_git_marker(os.path.join(c, ".git")) or "/.git/" in c + "/":
        return False   # корень репозитория или его история — никогда не кэш
    if any(r.match(c) for r in _CACHE_RX) or spm_scratch_part(c):
        return True
    parent, name = os.path.split(c)
    if os.path.basename(parent) == "tmp" and os.path.dirname(os.path.dirname(parent)) == canonical(JOBS) \
            and job_tmp_cache(c):
        return True
    if tmp_pkg_store(c):
        return True
    return tmp_build_part(c)


def tmp_pkg_store(c):
    """Склад пакетов SwiftPM прямо в /private/tmp (--cache-path, -clonedSourcePackagesDirPath):
    checkouts и repositories, исходников рядом нет. Его git-чекауты — служебные SwiftPM
    (как у pressure.registry kind tmp_pkgs); без этого «да» человека упиралось бы в их .git."""
    if os.path.dirname(c) != SHARED_TMP:
        return False
    try:
        names = set(os.listdir(c))
    except OSError:
        return False
    return {"checkouts", "repositories"} <= names and not any(m in names for m in SOURCE_MARKERS)


def tmp_build_slot(root):
    """Где в /private/tmp ищется корень сборки: /private/tmp/<x> и /private/tmp/<x>/<y>
    (агент кладёт DerivedData в подпапку своей рабочей папки: /private/tmp/x/dd)."""
    parent = os.path.dirname(root)
    return parent == SHARED_TMP or os.path.dirname(parent) == SHARED_TMP


def tmp_build_part(path):
    """Пересобираемая часть корня сборки в /private/tmp (глубина 1 или 2)."""
    parent, name = os.path.split(canonical(path))
    return name in (XCODE_DD_PARTS | SPM_SCRATCH_PARTS) and tmp_build_slot(parent) \
        and is_tmp_build_root(parent)


# Файлы, которые трогает любая сборка или запуск: build.db llbuild, описание
# сборки SwiftPM, info.plist и логи Xcode, device.plist и data/ симулятора,
# служебные файлы менеджеров пакетов. Дешёвый сигнал свежести сверху.
CACHE_MARKERS = ("info.plist", "workspace-state.json", "*.json", "build.db", "*/build.db",
                 "*/*/build.db", "*/*/description.json", "Logs/Build", "Build/Products",
                 "Build/Intermediates.noindex/XCBuildData/build.db", "Index.noindex",
                 "device.plist", "data", "data/Library", "data/Library/Preferences",
                 ".package-lock.json", ".modules.yaml", ".yarn-state.yml")


def cache_marker_stamps(path):
    """mtime маркеров кэша (и git-индекса воркtree, в котором он лежит)."""
    stamps = []
    for rel in CACHE_MARKERS:
        for p in glob.glob(os.path.join(glob.escape(path), rel)):
            try:
                stamps.append(write_time(os.lstat(p)))
            except OSError:
                pass
    wt = worktree_of(canonical(path))
    if wt:
        last = worktree_last_activity(wt)
        if last:
            stamps.append(last)
    return stamps


def scan_budget(cache):
    if not cache:
        return RECENT_SCAN_LIMIT, RECENT_SCAN_SECONDS
    return CACHE_SCAN_DEEP if SCAN_DEEP else CACHE_SCAN


def recently_written(path, window=RECENT_WRITE, limit=None, seconds=None):
    """True = fresh, False = fully checked, None = unknown. Unknown stays.

    Обход в ширину с выходом на первой свежей записи. Запись, исчезнувшая во
    время обхода (гонка с удалением или сборкой), — не повод для «неизвестно».
    Для пересоздаваемого кэша (disposable_cache): служебный .git внутри
    обходится как обычная папка, бюджет больше, а если и его не хватило —
    решают маркеры (build.db, info.plist, data/ …, git-индекс воркtree): все
    старые и в пройденной части свежего нет → False. «Неизвестно» остаётся
    только когда данных нет: обход не начался, нет прав, другой том, или у
    недообойдённого каталога нет ни одного маркера."""
    cutoff = time.time() - window
    try:
        st = os.lstat(path)
    except OSError:
        return None
    if write_time(st) >= cutoff:
        return True
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        return False
    cache = disposable_cache(path)
    dl, ds = scan_budget(cache)
    limit = dl if limit is None else limit
    seconds = ds if seconds is None else seconds
    stamps = cache_marker_stamps(path) if cache else []
    if any(s >= cutoff for s in stamps):
        return True
    from collections import deque
    queue, seen = deque([path]), 0
    deadline = time.monotonic() + seconds
    device = st.st_dev
    complete = True
    while queue and complete:
        current = queue.popleft()
        try:
            it = os.scandir(current)
        except (FileNotFoundError, NotADirectoryError):
            if current == path:
                return None
            continue   # подкаталог исчез во время обхода
        except OSError:
            return None
        with it:
            for e in it:
                if seen >= limit or time.monotonic() >= deadline:
                    complete = False
                    break
                seen += 1
                try:
                    est = e.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue   # удалили между readdir и stat
                except OSError:
                    return None
                if est.st_dev != device:
                    return None
                if e.name == ".git" and not cache:
                    return None
                if write_time(est) >= cutoff:
                    return True
                if stat.S_ISDIR(est.st_mode):
                    queue.append(e.path)
    if complete:
        return False
    if cache and stamps:
        return False   # пройденная часть и все маркеры старые
    if cache and tmp_build_part(path):
        # У частей сборки в /private/tmp маркеров часто нет (ModuleCache.noindex,
        # CompilationCache.noindex), а записей сотни тысяч: под свопом пофайловый
        # обход не укладывался в бюджет, и такие части не уходили никогда. Добор —
        # обход одних каталогов (сборка создаёт и переименовывает файлы — mtime
        # каталога меняется) без stat каждого файла; не уложился и он — «неизвестно».
        newest = newest_tree_mtime(path)
        return None if newest is None else newest >= cutoff
    return None


def fresh_by_find(path, window, timeout=30):
    """Есть ли под path запись (файл или каталог, не выходя на другой том) новее
    window: True / False / None — find не ответил. Обходит дерево целиком в C, без
    GIL: по кнопке уборки идут в потоках, и Python-обход сборки Xcode (60 тыс.
    записей) там растягивался с 0,3 до 3 с. Минуты в find округляются вверх, а
    порог берём на минуту шире — запись на границе считается свежей."""
    minutes = int(window // 60) + 2
    out = run(["find", "-x", path, "-mmin", f"-{minutes}", "-print", "-quit"], timeout=timeout)
    if out is None:
        return None
    return bool(out.strip())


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
    if scan_limit is None:   # бюджет по виду объекта: у пересоздаваемого кэша он больше
        scan_limit, default_seconds = scan_budget(disposable_cache(path))
        scan_seconds = scan_seconds or default_seconds
    recent = recently_written(path, limit=scan_limit,
                              seconds=_scan_seconds(scan_seconds or RECENT_SCAN_SECONDS))
    if recent is None:
        raise Skipped("Не удалось полностью проверить свежие записи")
    if path.startswith(H(".npm") + "/") and live.cmd_matches(r"(^|/)(npm|npx)(\s|$)|npm-cli\.js"):
        raise Skipped("npm или npx сейчас работает")
    if recent:
        raise Skipped("внутри что-то менялось за последние 15 мин")


def unsaved_git_work(root, depth=3, skip=()):
    """Репозиторий внутри root с незакоммиченным или неотправленным — путь к нему.
    skip — пересоздаваемые кэши внутри: их git-чекауты служебные."""
    if not os.path.isdir(root) or os.path.islink(root):
        return None
    base = root.rstrip("/").count("/")
    for cur, dirs, _files in os.walk(root):
        if cur.count("/") - base >= depth:
            dirs[:] = []
        if is_git_marker(os.path.join(cur, ".git")):
            dirs[:] = []
            # --no-optional-locks: иначе status обновляет индекс, .git получает
            # свежий mtime, и last_look того же запуска видит «запись за 15 мин».
            st = run(["git", "-C", cur, "-c", "core.fsmonitor=false", "--no-optional-locks",
                      "status", "--porcelain"], timeout=30)
            ahead = run(["git", "-C", cur, "rev-list", "--count", "--branches", "--not", "--remotes"],
                        timeout=30)
            if st is None or ahead is None or st.strip() or ahead.strip() not in ("", "0"):
                return cur   # не смогли проверить — тоже считаем ценным
        dirs[:] = [d for d in dirs if d not in ("node_modules", ".build", "DerivedData")
                   and os.path.join(cur, d) not in skip]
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
              GEMINI_HOME, H(".gemini/antigravity"), H(".gemini/antigravity/brain"),
              H(".gemini/antigravity/conversations/00000000-0000-4000-8000-000000000000.db"),
              H(".gemini/antigravity/brain/00000000-0000-4000-8000-000000000000"),
              H(".gemini/antigravity/brain/00000000-0000-4000-8000-000000000000/.system_generated"),
              H(".gemini/antigravity/brain/00000000-0000-4000-8000-000000000000/.system_generated/logs"),
              H(".gemini/antigravity/brain/00000000-0000-4000-8000-000000000000/.tempmediaStorage/x.png"),
              H(".gemini/antigravity/brain/x/.tempmediaStorage"),
              H("Developer/x/.git/objects"), *EXTRA_PROTECTED]
    refuse += [SHARED_TMP, os.path.join(SHARED_TMP, f"claude-{os.getuid()}"),
               os.path.join(SHARED_TMP, f"claude-{os.getuid()}", "x"), os.path.join(SHARED_TMP, "tmux-501"),
               os.path.join(SHARED_TMP, "com.apple.x"), os.path.join(SHARED_TMP, ".X11-unix"),
               os.path.join(SHARED_TMP, "b", "SourcePackages"), "/private/var/folders", _USER_VAR,
               # вложенный корень сборки: только части, не SourcePackages и не чужое служебное
               os.path.join(SHARED_TMP, "b", "dd", "SourcePackages"),
               os.path.join(SHARED_TMP, f"claude-{os.getuid()}", "x", "Build"),
               os.path.join(SHARED_TMP, "tmux-501", "x", "Build"), os.path.join(SHARED_TMP, ".x", "dd", "Build"),
               os.path.join(SHARED_TMP, "b", "dd", "x", "Build"),
               SIGN_CLONES, SIGN_CLONES and os.path.join(SIGN_CLONES, "com.x.code_sign_clone"),
               SIGN_CLONES and os.path.join(SIGN_CLONES, "com.x.Data"),
               H("Library/Caches"), H("Library/Caches/com.apple.Safari"), H("Library/Caches/com.apple.x/y"),
               # скрытые кэши: только сами кэши, не данные приложения и не свои журналы
               H("Library/Application Support"), H("Library/Application Support/x"),
               H("Library/Application Support/x/Local Storage"), H("Library/Application Support/x/IndexedDB"),
               H("Library/Logs"), H("Library/Logs/diskcare-removed.jsonl"), H("Library/Logs/diskcare-shadow.jsonl"),
               H("Downloads"), H("Downloads/x.pdf"), H("Downloads/x"),
               # симуляторы: только *.tracev3 в data/var/db/diagnostics, не само устройство
               os.path.join(SIM_DEVICES, "U"), os.path.join(os.path.join(SIM_DEVICES, "U"), "data"), os.path.join(os.path.join(SIM_DEVICES, "U"), "data/var/db/diagnostics"),
               os.path.join(os.path.join(SIM_DEVICES, "U"), "data/var/db/diagnostics/Persist"),
               os.path.join(os.path.join(SIM_DEVICES, "U"), "data/var/db/diagnostics/timesync/0.timesync"),
               os.path.join(os.path.join(SIM_DEVICES, "U"), "data/Library/Logs/x.tracev3"), os.path.join(os.path.join(SIM_DEVICES, "U"), "x.tracev3"),
               "/Library/Developer/CoreSimulator/Caches/x.tracev3",
               H("Library/Application Support/MobileSync"), H("Library/Application Support/MobileSync/Backup"),
               H(".cache/huggingface/hub"), H(".cache/huggingface/token"),
               # .git: только временный файл упаковки прямо в objects/pack — ни пакеты, ни ссылки
               H("Developer/x/.git/objects/pack/pack-abc.pack"), H("Developer/x/.git/objects/pack/pack-abc.idx"),
               H("Developer/x/.git/objects/pack/tmp_pack_abc/x"), H("Developer/x/.git/objects/ab/cdef"),
               H("Developer/x/.git/refs/codex/x"), H("Developer/x/.git/info/exclude"),
               H("Developer/x/.git/modules/m/objects/pack/tmp_pack_abc"),
               H("Developer/x/sub/objects/pack/tmp_pack_abc"),
               os.path.join(j, "work", ".git", "objects", "pack", "tmp_pack_abc"),
               H(".codex/r/.git/objects/pack/tmp_pack_abc"), H("Desktop/r/.git/objects/pack/tmp_pack_abc"),
               # ~/.codex: закрыт целиком, кроме содержимого воркtree и артефактов тредов
               CODEX_HOME, H(".codex/sessions"), H(".codex/sessions/2026/10/22/rollout-x.jsonl"),
               H(".codex/archived_sessions/x"), H(".codex/thread_history_1.sqlite"),
               H(".codex/state_5.sqlite"), H(".codex/logs_2.sqlite"), H(".codex/log/x.log"),
               H(".codex/auth.json"), H(".codex/config.toml"), H(".codex/plugins/x"),
               H(".codex/packages/x"), H(".codex/hooks.json"), H(".codex/memories/x"),
               CODEX_WT, os.path.join(CODEX_WT, "w"), os.path.join(CODEX_WT, "w", "r"),
               os.path.join(CODEX_WT, "w", ".codex-worktree-name"), os.path.join(CODEX_WT, "w", "r", "Sources"),
               os.path.join(CODEX_WT, "w", "r", ".git"), CODEX_VIS, os.path.join(CODEX_VIS, "2026"),
               os.path.join(CODEX_VIS, "2026", "10", "22"), os.path.join(CODEX_VIS, "2026", "10", "22", "t", "x.wav")]
    refuse = [p for p in refuse if p]
    if CURRENT_JOB:
        refuse += [CURRENT_JOB, os.path.join(CURRENT_JOB, "tmp")]
    allow = [os.path.join(j, "tmp"), os.path.join(DERIVED, "App-abc"),
             os.path.join(CODEX_VIS, "2026", "10", "22", "t"), os.path.join(CODEX_WT, "w", "r", "node_modules"),
             os.path.join(CODEX_WT, "w", "r", ".build"), os.path.join(CODEX_WT, "w", "r", "Packages", "P", ".build"),
             os.path.join(SHARED_TMP, "b", "Build"), os.path.join(SHARED_TMP, "b", "dd", "Build"),
             H("Developer/x/.git/objects/pack/tmp_pack_abc"),
             H("Developer/x/.git/objects/pack/.tmp-123-pack-abc.pack"),
             os.path.join(os.path.join(SIM_DEVICES, "U"), "data/var/db/diagnostics/Persist/0000000000000001.tracev3")]
    if SIGN_CLONES:
        allow.append(os.path.join(SIGN_CLONES, "com.x.code_sign_clone", "code_sign_clone.abc"))
    bad = [p for p in refuse if permitted(p) and second_key(p)]
    bad += [p for p in allow if not permitted(p)]
    return bad


IOPOL_TYPE_VFS_MATERIALIZE_DATALESS_FILES = 3
IOPOL_MATERIALIZE_DATALESS_FILES_OFF = 1


def no_cloud_downloads():
    """Не скачивать выгруженные файлы iCloud («Оптимизировать хранилище»): чтение
    такого файла иначе тянет его из облака. `git status` в воркtree на iCloud-
    Рабочем столе так висел по 30–80 с на воркtree (замер 2026-10: план 145 с,
    из них ~130 — git в двух таких воркtree) и вдобавок занимал место на диске.
    Политика процесса наследуется дочерними git/du: чтение получает EDEADLK, git
    выходит с ошибкой — ответ «неизвестно», а неизвестное движок оставляет."""
    try:
        import ctypes
        libc = ctypes.CDLL("/usr/lib/libSystem.dylib")
        return libc.setiopolicy_np(IOPOL_TYPE_VFS_MATERIALIZE_DATALESS_FILES, 0,
                                   IOPOL_MATERIALIZE_DATALESS_FILES_OFF) == 0
    except Exception:
        return False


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


_SIDE_POOL = None
_SIDE_LOCK = threading.Lock()


def _side_pool():
    """Потоки для du, который считает, пока уборка проверяет свежесть (только по кнопке)."""
    global _SIDE_POOL
    with _SIDE_LOCK:
        if _SIDE_POOL is None:
            _SIDE_POOL = ThreadPoolExecutor(max_workers=4)
        return _SIDE_POOL


def newest_mtime(path):
    """mtime самого каталога и его прямых детей — дёшево и обычно достаточно."""
    stamps = []
    try:
        stamps.append(write_time(os.lstat(path)))
        with os.scandir(path) as it:
            for e in it:
                try:
                    stamps.append(write_time(e.stat(follow_symlinks=False)))
                except OSError:
                    pass
    except OSError:
        pass
    return max(stamps) if stamps else 0


def newest_tree_mtime(path, limit=None, seconds=None):
    """Новейший mtime под path: все каталоги (каталог меняет mtime, когда в нём
    создают, переименовывают или удаляют запись — так пишет любая сборка и любой
    менеджер пакетов) и файлы двух верхних уровней (build.db, description.json,
    манифесты). Обход ограничен по записям и времени; не уложился, нет прав,
    другой том — None, и такую папку не трогают."""
    try:
        st = os.lstat(path)
    except OSError:
        return None
    newest = write_time(st)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        return newest
    dl, ds = scan_budget(True)
    limit = dl if limit is None else limit
    deadline = time.monotonic() + _scan_seconds(ds if seconds is None else seconds)
    stack, seen = [(path, 0)], 0
    while stack:
        current, depth = stack.pop()
        try:
            it = os.scandir(current)
        except (FileNotFoundError, NotADirectoryError):
            if current == path:
                return None
            continue   # подкаталог исчез во время обхода
        except OSError:
            return None
        with it:
            for e in it:
                seen += 1
                if seen > limit or time.monotonic() > deadline:
                    return None
                try:
                    is_dir = e.is_dir(follow_symlinks=False)
                    if not is_dir and depth >= 2:
                        continue
                    est = e.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                except OSError:
                    return None
                if est.st_dev != st.st_dev:
                    return None
                newest = max(newest, write_time(est))
                if is_dir:
                    stack.append((e.path, depth + 1))
    return newest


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


def arm_active_paths():
    """Папки живых задач ARM и зарегистрированных сессий (arm.py рядом с движком).
    Ошибка чтения — пустой список: ARM только добавляет «занято», не убирает."""
    try:
        import arm
        return arm.active_paths(state_dir=STATE_DIR)
    except Exception:
        return []


def arm_busy(live, path):
    """Путь внутри / над папкой живой задачи ARM (без lsof: для DerivedData проекта,
    который сейчас собирает задача ARM, даже если сборка на паузе)."""
    if not path:
        return False
    p = os.path.realpath(path)
    return any(p == r or p.startswith(r + "/") or r.startswith(p + "/") for r in getattr(live, "arm_roots", ()))


class Live:
    """Снимок процессов и открытых файлов — один на запуск."""

    def __init__(self):
        procs = ps_procs()   # [(pid, ppid, etime_s, command)]
        if procs is None:
            procs = ps_procs()   # один повтор: под нагрузкой ps изредка не успевает
        self.ps_ok = procs is not None
        self.procs = procs or []
        self.by_pid = {p[0]: p for p in self.procs}
        # Свой вызов не «упоминает» пути: `clean --ask-path <папка>` и оболочка,
        # которая его запустила, содержат эту папку в командной строке. Пропускаем
        # себя и родителей, пока в их команде есть diskcare — не дальше.
        self.own = {os.getpid()}
        pid = os.getppid()
        while pid > 1 and pid in self.by_pid and "diskcare" in self.by_pid[pid][3]:
            self.own.add(pid)
            pid = self.by_pid[pid][1]

        # Все открытые файлы и cwd процессов этого пользователя. lsof выходит
        # с кодом 1, если до какого-то процесса не достучался, — вывод при
        # этом полный, поэтому any_code. Наблюдатели (fsmonitor, Spotlight)
        # держат корень каждого воркtree сутками и работой не являются.
        watchers = {p[0] for p in self.procs if WATCHER_RX.search(p[3])}
        out, self.lsof_ok, self.lsof_error = snapshot_open_files()
        names = {}
        pid = None
        for line in (out or "").splitlines():
            if line.startswith("p"):
                try:
                    pid = int(line[1:])
                except ValueError:
                    pid = None
            elif line.startswith("n/") and pid not in watchers:
                names.setdefault(line[1:], set()).add(pid)
        self.open_pids = names
        self.open_set = set(names)
        self.open_sorted = sorted(names)
        self._deleted = None
        # Задачи ARM (arm run, хук сборки) и зарегистрированные сессии агентов:
        # их папки заняты, даже если сейчас никто не держит в них файл.
        self.arm_roots = arm_active_paths()

    def unchecked_reason(self):
        why = [] if self.ps_ok else ["ps не ответил"]
        if not self.lsof_ok:
            why.append(self.lsof_error or "lsof не ответил")
        return "Не удалось полностью проверить процессы и открытые файлы" + (f" ({'; '.join(why)})" if why else "")

    def busy(self, path):
        """Кто-то держит этот путь или что-то под ним (или lsof не ответил), или
        путь внутри / над папкой живой задачи ARM."""
        if not self.lsof_ok:
            return True
        p = os.path.realpath(path)
        if arm_busy(self, p):
            return True
        if p in self.open_set:
            return True
        prefix = p + "/"
        i = bisect.bisect_left(self.open_sorted, prefix)
        return i < len(self.open_sorted) and self.open_sorted[i].startswith(prefix)

    def holders(self, path):
        """pid тех, кто держит этот путь или что-то под ним (наблюдатели не в счёт)."""
        p = os.path.realpath(path)
        found = set(self.open_pids.get(p, ()))
        prefix = p + "/"
        i = bisect.bisect_left(self.open_sorted, prefix)
        while i < len(self.open_sorted) and self.open_sorted[i].startswith(prefix):
            found |= self.open_pids.get(self.open_sorted[i], set())
            i += 1
        return found

    def mentioning(self, needle):
        """pid процессов, в чьей команде есть этот путь (кроме своего вызова)."""
        # Команды пишут /tmp/… и /var/folders/…, а пути у нас раскрыты в /private/….
        needles = [needle] + [alias + needle[len(real):] for real, alias in
                              (("/private/tmp/", "/tmp/"), ("/private/var/", "/var/"))
                              if needle.startswith(real)]
        own = getattr(self, "own", ())
        return {p[0] for p in self.procs if p[0] not in own and any(n in p[3] for n in needles)}

    def cmd_mentions(self, needle):
        if not self.ps_ok:
            return True
        return bool(self.mentioning(needle))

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
        state, idle, sessions, cwd, name, extra = None, None, set(), None, None, {}
        try:
            state_path = os.path.join(path, "state.json")
            idle = now - os.path.getmtime(state_path)
            with open(state_path, encoding="utf-8") as fh:
                data = json.load(fh)
            state = data.get("state")
            # Через эти id задачу продолжают (--resume): по ним ищется транскрипт.
            sessions = {data.get(k) for k in ("sessionId", "resumeSessionId")
                        if isinstance(data.get(k), str) and data.get(k)}
            cwd = data.get("cwd") if isinstance(data.get("cwd"), str) else None
            name = data.get("name") if isinstance(data.get("name"), str) else None   # подпись для окна сессий
            # Контекст для раздела «Сессии»: с чем задача пришла и на чём остановилась.
            extra = {k: data.get(src) for k, src in (("intent", "intent"), ("detail", "detail"),
                                                     ("worktree", "worktreePath"))
                     if isinstance(data.get(src), str) and data.get(src)}
        except (OSError, ValueError, AttributeError):
            pass
        alive = live is None or entry in live or entry in PIN_JOBS   # pin: всегда живая
        # «Завершена» = терминальное состояние И процесса сессии больше нет.
        terminal = isinstance(state, str) and state.lower() in TERMINAL_STATES and not alive
        jobs[entry] = {"dir": os.path.realpath(path), "state": state,
                       "idle": idle, "terminal": terminal, "alive": alive,
                       "sessions": sessions, "cwd": cwd, "name": name, **extra}
    return jobs


# --- Сессии, к которым можно вернуться ---------------------------------------
#
# Контекст разговора агента — это его транскрипт (Claude Code:
# ~/.claude/projects/<проект>/<id>.jsonl, Codex: ~/.codex/sessions/…/rollout-*.jsonl).
# Их движок не трогает никогда (PROTECTED). Но сессия опирается и на файлы
# вокруг: tmp фоновой задачи (скриншоты, выводы, скрипты), воркtree. Если их
# убрать, а человек вернётся через день (--resume), разговор цел, а файлов, на
# которые он ссылается, нет. Индекс ниже говорит, какие сессии ещё «тёплые».

RESUME_WINDOW = 7 * DAY            # сессию трогали за это время — к ней могут вернуться
CLAUDE_PROJECTS = H(".claude/projects")
CODEX_SESSIONS = H(".codex/sessions")
SESSION_SCAN_FILES = 5000          # файлов на обход (у активного человека — сотни)
SESSION_SCAN_SECONDS = 3.0
SESSION_TAIL = 64 * 1024           # cwd ищется в последних строках транскрипта
_SESSIONS = None                   # (время снимка, индекс) — один на запуск
_SESSIONS_LOCK = threading.Lock()


def _json_lines(path, tail):
    """Строки JSON с конца (tail) или с начала файла; битые пропускаются."""
    try:
        with open(path, "rb") as fh:
            if tail:
                fh.seek(0, os.SEEK_END)
                size = fh.tell()
                fh.seek(max(0, size - SESSION_TAIL))
                lines = fh.read().splitlines()[::-1]
            else:
                lines = fh.read(SESSION_TAIL).splitlines()
    except OSError:
        return
    for raw in lines:
        try:
            d = json.loads(raw)
        except ValueError:
            continue
        if isinstance(d, dict):
            yield d


# Папки, доступ внутрь которых macOS спрашивает у пользователя (TCC). Индекс сессий
# не раскрывает пути внутри них: realpath/readlink там — лишний повод для запроса.
TCC_FOLDERS = [H(n) for n in ("Desktop", "Documents", "Downloads", "Pictures", "Movies", "Music",
                              "Library/Mobile Documents")]


def in_tcc_folder(path):
    p = os.path.normpath(path)
    return any(p.startswith(t + "/") for t in TCC_FOLDERS)


def _resolve_session_path(path):
    """Путь из транскрипта: без обращения к диску внутри TCC-папок."""
    return os.path.normpath(path) if in_tcc_folder(path) else os.path.realpath(path)


def _tcc_tail_match(cwd, folder):
    """cwd внутри TCC-папки не раскрыт (там может быть симлинк на folder): совпадение по
    хвосту пути — ~/Desktop/Repo/.claude/worktrees/x ↔ …/Repo/.claude/worktrees/x."""
    for t in TCC_FOLDERS:
        if cwd.startswith(t + "/"):
            tail = cwd[len(t) + 1:].split("/")
            break
    else:
        return False
    parts = folder.strip("/").split("/")
    if not tail or tail[0] not in parts:
        return False
    j = len(parts) - 1 - parts[::-1].index(tail[0])
    rest = parts[j:]
    return tail[:len(rest)] == rest


def _session_cwd(path, codex=False):
    for d in _json_lines(path, tail=not codex):
        cwd = d.get("cwd")
        if codex and not isinstance(cwd, str):
            payload = d.get("payload")
            cwd = payload.get("cwd") if isinstance(payload, dict) else None
        if isinstance(cwd, str) and cwd.startswith("/"):
            return _resolve_session_path(cwd)
    return None


def _raise(exc):
    raise exc


def session_index(now=None, window=RESUME_WINDOW, claude_dir=None, codex_dir=None):
    """{"ids": {id: ts}, "cwds": {папка: ts}, "complete": bool} — сессии, которых
    касались за window. complete=False (не дочитали, нет прав) — вызывающий
    считает «тёплым» всё: неизвестно значит держать."""
    now = now or time.time()
    cutoff = now - window
    ids, cwds, complete = {}, {}, True
    deadline = time.monotonic() + SESSION_SCAN_SECONDS
    seen = 0
    for root, codex in ((claude_dir or CLAUDE_PROJECTS, False), (codex_dir or CODEX_SESSIONS, True)):
        if not os.path.isdir(root):
            continue
        try:
            for cur, dirs, files in os.walk(root, onerror=_raise):
                # Claude: projects/<проект>/<id>.jsonl, субагенты глубже — не нужны.
                if not codex and cur != root:
                    dirs[:] = []
                for name in files:
                    if not name.endswith(".jsonl"):
                        continue
                    seen += 1
                    if seen > SESSION_SCAN_FILES or time.monotonic() > deadline:
                        return {"ids": ids, "cwds": cwds, "complete": False}
                    p = os.path.join(cur, name)
                    try:
                        ts = os.stat(p).st_mtime
                    except FileNotFoundError:
                        continue
                    if ts < cutoff:
                        continue
                    sid = name[:-6]
                    if codex:   # rollout-<дата>-<uuid>.jsonl
                        m = re.search(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$", sid)
                        sid = m.group(1) if m else sid
                    ids[sid] = max(ts, ids.get(sid, 0))
                    cwd = _session_cwd(p, codex=codex)
                    if cwd:
                        cwds[cwd] = max(ts, cwds.get(cwd, 0))
        except OSError:
            complete = False
    return {"ids": ids, "cwds": cwds, "complete": complete}


def warm_sessions(fresh=False):
    """Индекс сессий, один на запуск (обход стоит десятки миллисекунд)."""
    global _SESSIONS
    with _SESSIONS_LOCK:   # уборки по кнопке идут в потоках — индекс строится один раз
        if fresh or _SESSIONS is None or time.time() - _SESSIONS[0] > 60:
            _SESSIONS = (time.time(), session_index())
        return _SESSIONS[1]


def session_warm_in(sessions, folder):
    """Время последней тёплой сессии, работавшей в folder или внутри неё; None —
    такой нет. Неполный индекс → «тёплая» (сейчас)."""
    if not sessions or not sessions.get("complete", False):
        return time.time()
    folder = _resolve_session_path(folder)
    best = None
    for cwd, ts in sessions.get("cwds", {}).items():
        if cwd == folder or cwd.startswith(folder + "/") or _tcc_tail_match(cwd, folder):
            best = max(best or 0, ts)
    return best


def job_warm(job, sessions, now=None, window=RESUME_WINDOW):
    """Задача «тёплая»: сама менялась за window или её сессию (транскрипт)
    трогали за window, или в её папке работала тёплая сессия."""
    now = now or time.time()
    if job.get("idle") is None or job["idle"] < window:
        return True
    if callable(sessions):   # индекс строится, только когда он действительно нужен
        sessions = sessions()
    if not sessions or not sessions.get("complete", False):
        return True
    if any(s in sessions.get("ids", {}) for s in job.get("sessions") or ()):
        return True
    return session_warm_in(sessions, job["dir"]) is not None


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


def worktree_last_edit(wt, timeout=30, status=None):
    """mtime последней правки в рабочей копии: изменённые и новые (не
    игнорируемые) файлы по `git status`. 0 — правок нет; None — git не ответил.
    status — уже полученный вывод того же `git status -z --untracked-files=all`."""
    out = status if status is not None else _git_status_all(wt, timeout)
    if out is None:
        return None
    newest = 0
    for rec in out.split("\0"):
        if len(rec) < 4 or rec[2] != " ":
            continue
        p = os.path.join(wt, rec[3:])
        try:
            newest = max(newest, os.lstat(p).st_mtime)
        except OSError:
            newest = max(newest, time.time())   # удалён только что — это правка
    return newest


def _git_status_all(wt, timeout=30):
    return run(["git", "-C", wt, "-c", "core.fsmonitor=false", "--no-optional-locks",
                "status", "--porcelain", "-z", "--untracked-files=all"], timeout=timeout)


WORKTREE_ASK_MIN = 500 * MB


def worktree_landed(wt, status=None):
    """True — правок (включая новые файлы) и невыгруженных коммитов нет;
    False — есть; None — git не ответил (считать ценным).
    Для ответа «есть ли правки» хватает --untracked-files=normal: новая папка
    видна как `?? dir/`, git не обходит её до последнего файла. status — уже
    полученный вывод `git status` (любого режима) — второй раз не звать."""
    dirty = status if status is not None else run(
        ["git", "-C", wt, "-c", "core.fsmonitor=false", "--no-optional-locks",
         "status", "--porcelain", "--untracked-files=normal"], timeout=60)
    ahead = run(["git", "-C", wt, "rev-list", "--count", "HEAD", "--not", "--remotes"], timeout=60)
    if dirty is None or ahead is None:
        return None
    return not dirty.strip("\0 \n") and ahead.strip() == "0"


# --- Проверки воркtree для плана ---------------------------------------------
#
# План проходит десятки воркtree; на холодном диске `git status` каждого — секунды
# (замер 2026-10: две уборки воркtree по минуте, повтор — 2 с). Поэтому для
# ПЛАНА: один `git status` на воркtree за запуск (его делят worktree_caches и
# worktree_ask), результаты живут между запусками PROBE_TTL, пока не изменились
# отметки воркtree (папка, index, HEAD, logs/HEAD), а по кнопке — 4 потока.
# Удаление этим кэшем не пользуется: remove_worktree и remove_if_worktree_idle
# перепроверяют git заново, поэтому устаревший ответ может только показать
# лишний пункт (он будет пропущен) или скрыть пункт до следующего плана.

PROBE_CACHE = os.path.join(STATE_DIR, "probe-cache.json")
PROBE_TTL = 30 * 60
PROBE_THREADS = 4
_RUN_PROBES = {}          # воркtree → факты этого запуска
_DISK_PROBES = None       # содержимое PROBE_CACHE (лениво)
_PROBES_DIRTY = False
_PROBE_LOCK = threading.Lock()


def worktree_stamps(wt):
    g = git_dir(wt)
    out = []
    for p in [wt] + ([os.path.join(g, "index"), os.path.join(g, "HEAD"), os.path.join(g, "logs", "HEAD")]
                     if g else []):
        try:
            out.append(os.stat(p).st_mtime_ns)
        except OSError:
            out.append(None)
    return out


def _disk_probes():
    global _DISK_PROBES
    with _PROBE_LOCK:
        if _DISK_PROBES is None:
            data = _read_json(PROBE_CACHE, {})
            _DISK_PROBES = data if isinstance(data, dict) else {}
        return _DISK_PROBES


def reset_probes():
    global _DISK_PROBES, _PROBES_DIRTY
    with _PROBE_LOCK:
        _RUN_PROBES.clear()
        _DISK_PROBES = None
        _PROBES_DIRTY = False


def worktree_probe(wt, need_edit=False, need_landed=False, cached=True):
    """Факты о воркtree для плана: edit (как worktree_last_edit), landed (как
    worktree_landed). None — git не ответил; такие ответы не запоминаются."""
    global _PROBES_DIRTY
    stamps = worktree_stamps(wt)
    with _PROBE_LOCK:
        memo = _RUN_PROBES.get(wt)
        if memo is None or memo["stamps"] != stamps:
            memo = {"stamps": stamps}
            _RUN_PROBES[wt] = memo
            fresh_disk = True
        else:
            fresh_disk = False
    if fresh_disk and cached:
        disk = _disk_probes().get(wt)
        if isinstance(disk, dict) and disk.get("stamps") == stamps \
                and 0 <= time.time() - disk.get("ts", 0) < PROBE_TTL:
            for k in ("edit", "landed"):
                if disk.get(k) is not None:
                    memo[k] = disk[k]
    if need_edit and memo.get("edit") is None:
        status = _git_status_all(wt)
        if status is not None:
            memo["status"] = status
        memo["edit"] = worktree_last_edit(wt, status=status) if status is not None else None
    if need_landed and memo.get("landed") is None:
        memo["landed"] = worktree_landed(wt, status=memo.get("status"))
    if cached and (memo.get("edit") is not None or memo.get("landed") is not None):
        disk = _disk_probes()
        with _PROBE_LOCK:
            prev = disk.get(wt) if isinstance(disk.get(wt), dict) else {}
            same = prev.get("stamps") == stamps and 0 <= time.time() - prev.get("ts", 0) < PROBE_TTL
            entry = {"stamps": stamps, "ts": prev["ts"] if same else time.time()}
            for k in ("edit", "landed"):
                v = memo.get(k) if memo.get(k) is not None else (prev.get(k) if same else None)
                if v is not None:
                    entry[k] = v
            if entry != prev:
                disk[wt] = entry
                _PROBES_DIRTY = True
    return memo


def save_probes():
    """Записать кэш проверок, если он менялся. Старое и исчезнувшее — выбросить."""
    global _PROBES_DIRTY
    if not _PROBES_DIRTY or _DISK_PROBES is None:
        return
    now = time.time()
    with _PROBE_LOCK:
        keep = {k: v for k, v in _DISK_PROBES.items()
                if isinstance(v, dict) and 0 <= now - v.get("ts", 0) < 4 * PROBE_TTL and os.path.isdir(k)}
        _PROBES_DIRTY = False
    _write_atomic(PROBE_CACHE, json.dumps(keep, ensure_ascii=False))


def prefetch_worktrees(ctx, wts, need_edit=False, need_landed=False):
    """По кнопке человек ждёт: git для нескольких воркtree сразу. В фоне —
    по одному, чтобы не мешать работе."""
    if not getattr(ctx, "parallel", False) or len(wts) < 2:
        return
    _disk_probes()   # прочитать файл до потоков
    with ThreadPoolExecutor(max_workers=PROBE_THREADS) as pool:
        list(pool.map(lambda w: worktree_probe(w, need_edit=need_edit, need_landed=need_landed), wts))


def cache_idle_after(free):
    """Сколько тишины нужно воркtree, чтобы его кэши сборки ушли без вопросов.
    Чем меньше места, тем короче: сутки; < 20 ГБ — 6 ч; < 8 ГБ — 2 ч."""
    if free is not None and free < 8 * GB:
        return 2 * HOUR
    if free is not None and free < THRESHOLD_GB * GB:
        return 6 * HOUR
    return DAY


ASK_SOON_GB = 12
ASK_SOON_IDLE = 30 * 60


def ask_idle_after(free, normal):
    """Сколько тишины нужно, чтобы СПРОСИТЬ про пересобираемую сборку. Вопрос
    ничего не удаляет — решает человек, поэтому при < 12 ГБ спрашиваем уже через
    30 мин. 19.10 при 5–8 ГБ свободного дважды пришлось вручную удалять сборки,
    молчавшие по полчаса (12 и 3 ГБ): движок спросил бы о них только через 6 ч."""
    if free is not None and free < ASK_SOON_GB * GB:
        return ASK_SOON_IDLE
    return normal


def worktree_need(ctx, wt):
    """Сколько тишины нужно воркtree, чтобы его кэши ушли сами. Нехватка места
    сокращает порог до 6 ч / 2 ч, но не для воркtree, где работала тёплая
    сессия (resume_guard): к ней возвращаются через день-два — сутки. В аварии
    (меньше 3 ГБ) кэши сборки всё же уходят: они пересобираются."""
    need = getattr(ctx, "cache_idle", DAY)
    if need >= DAY or getattr(ctx, "emergency", False):
        return need
    mode = heuristic_mode("resume_guard")
    if mode == "off":
        return need
    warm = session_warm_in(ctx_sessions(ctx), wt)
    if warm is None or ctx.now - warm >= DAY:
        return need
    if mode == "shadow":
        shadow_log("resume_guard", ctx.now, would="keep", path=wt, need=DAY, actual=need)
        return need
    return DAY


def worktree_idle_for(ctx, wt, need=None):
    """Сколько воркtree простаивает, если он годится для уборки кэшей
    (никем не занят, не упомянут в командах, тишина ≥ need), иначе None.
    При пороге короче суток смотрим ещё и правки в рабочей копии."""
    need = getattr(ctx, "cache_idle", DAY) if need is None else need
    last = worktree_last_activity(wt)
    if not last or ctx.now - last < need:
        return None
    if ctx.live.busy(wt) or ctx.live.cmd_mentions(wt):
        return None
    if need < DAY:
        edit = worktree_probe(wt, need_edit=True).get("edit")
        if edit is None or ctx.now - edit < need:
            return None
        last = max(last, edit)
    return ctx.now - last


def worktree_of(path):
    m = re.match(r"^(.*/\.claude/worktrees/[^/]+)(/|$)", path or "")
    if not m and (path or "").startswith(CODEX_WT + "/"):
        m = re.match("^(" + re.escape(CODEX_WT) + r"/[^/]+/[^/]+)(/|$)", path)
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
    def __init__(self, mode, deep=False, emergency=False, budget=None, ask=False, live=None):
        self.mode = mode
        self.trigger = mode
        self.now = time.time()
        self.free_before = free_bytes()
        self.emergency = emergency
        self.deep = deep_allowed(deep, emergency, self.free_before, CFG)
        # ask — пункты, которые удаляются только по подтверждению человека
        # (план DiskPulse с plan_id или явный --ask). Фон и хук их не видят.
        self.ask = bool(ask) and mode not in ("watch", "hook", "scheduled")
        self.skipped = []
        self.failed = []
        self.live = live if live is not None else Live()
        self.jobs = load_jobs()
        # «Отстойка»: сколько после завершения задачи ждать, прежде чем брать её tmp.
        # Два часа, а не десять минут, как у старого сторожа: к завершённой задаче
        # часто возвращаются тем же разговором, и её скрипты нужны снова.
        self.job_settle = 10 * 60 if emergency else 2 * HOUR
        self.noplist_age = HOUR if emergency else 6 * HOUR
        self.sim_job_settle = 10 * 60 if emergency else HOUR
        # Тишина воркtree, после которой его .build/node_modules/DerivedData
        # уходят сами (deep): чем меньше места, тем короче.
        self.cache_idle = 2 * HOUR if emergency else cache_idle_after(self.free_before)
        self.deadline = self.now + budget if budget else None
        # По кнопке человек ждёт — git по воркtree в несколько потоков; фон — по одному.
        self.parallel = mode in ("app", "plan")
        self.sessions = None   # индекс тёплых сессий — лениво (ctx_sessions)
        reset_probes()
        global MEASURE_DEADLINE, SCAN_DEEP
        MEASURE_DEADLINE = self.deadline
        SCAN_DEEP = bool(self.deep or emergency)   # бюджет проверки свежести кэшей

    def out_of_time(self):
        return self.deadline is not None and time.time() > self.deadline


class Item:
    """key — стабильный идентификатор пункта (путь, udid, команда): описание содержит
    счётчики и возраст и меняется между показом плана и подтверждением.
    target — один путь пункта (для решений человека), meta — подписи для панели решений."""
    __slots__ = ("sweep", "tier", "desc", "size", "action", "approx", "key", "target", "meta")

    def __init__(self, sweep, tier, desc, size, action, approx=False, key=None, target=None, meta=None):
        self.sweep, self.tier, self.desc = sweep, tier, desc
        self.size, self.action, self.approx = size, action, approx
        self.key = key if key is not None else (target if target is not None else desc)
        self.target = target   # один путь пункта — для решений человека
        self.meta = meta or {}   # подписи для панели решений (имя устройства, воркtree)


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


TIER_RANK = {"ask": 0, "safe": 1, "deep": 2}


def order_items(items, emergency=False):
    """Обычно пункты «с согласия» первыми (окно подтверждения показывает верх
    списка), затем safe, затем deep. В аварии — самое крупное и точное первым:
    бюджет времени короткий, а место нужно сейчас; оценки (≈) в конце."""
    if emergency:
        return sorted(items, key=lambda i: (i.approx, -i.size))
    return sorted(items, key=lambda i: (TIER_RANK.get(i.tier, 3), i.approx, -i.size))


# --- Уборки: safe -----------------------------------------------------------

def sweep_jobs_tmp(ctx):
    """tmp завершённых фоновых задач. Главная причина аварии 2026-09-05 (24 ГБ)."""
    for jid, job in sorted(ctx.jobs.items()):
        tmp = os.path.join(job["dir"], "tmp")
        if not os.path.isdir(tmp) or os.path.islink(tmp):
            continue
        if CURRENT_JOB and job["dir"] == CURRENT_JOB:
            continue
        if not wanted(job["dir"]):
            continue
        if not job["terminal"] or job["idle"] is None or job["idle"] < ctx.job_settle:
            continue
        if ctx.live.busy(tmp) or ctx.live.cmd_mentions(job["dir"]):
            continue
        # Кэши сборок и моделей — отдельными пунктами: целиком tmp с DerivedData
        # на сотни тысяч файлов проверка свежести не успевает обойти, и 18.10
        # ~9 ГБ в tmp завершённых задач стояли с «не удалось проверить».
        caches = job_tmp_caches(tmp)
        if unsaved_git_work(tmp, skip=caches):
            continue   # там незакоммиченная или неотправленная работа — решает человек
        when = f"{job['state']} {age(job['idle'])} назад"
        cached = 0
        for c in caches:
            size = du(c)
            cached += size
            if size >= MB:
                yield Item("jobs_tmp", "safe",
                           f"кэш {os.path.basename(c)} в tmp задачи {jid} ({when})",
                           size, lambda j=jid, p=c: drop_job_tmp(ctx, j, p), key=c)
        size = du(tmp) - cached
        if size < MB:
            continue
        guard = heuristic_mode("resume_guard")
        if guard != "off" and job_warm(job, lambda: ctx_sessions(ctx), ctx.now):
            if guard == "on":
                continue   # к сессии могут вернуться: остаток tmp — только с согласия (jobs_tmp_ask)
            shadow_log("resume_guard", ctx.now, would="keep", path=tmp, job=jid, bytes=size)
        yield Item("jobs_tmp", "safe", f"tmp задачи {jid} ({when})",
                   size, lambda j=jid, p=tmp: drop_job_tmp(ctx, j, p), key=tmp)


def ctx_sessions(ctx):
    """Индекс тёплых сессий для запуска (лениво: нужен не каждой уборке)."""
    s = getattr(ctx, "sessions", None)
    if s is None:
        s = warm_sessions()
        try:
            ctx.sessions = s
        except AttributeError:
            pass
    return s


def sweep_jobs_tmp_ask(ctx):
    """Остаток tmp завершённой задачи, к сессии которой ещё могут вернуться
    (resume_guard): скриншоты, выводы, скрипты — то, на что ссылается разговор.
    Сам движок их не удаляет, пока сессия «тёплая» (RESUME_WINDOW); при нехватке
    места спрашивает. Кэши сборок из того же tmp уходят отдельно (jobs_tmp)."""
    if heuristic_mode("resume_guard") != "on":
        return
    sessions = lambda: ctx_sessions(ctx)
    for jid, job in sorted(ctx.jobs.items()):
        if not job["terminal"] or job["idle"] is None or job["idle"] < ctx.job_settle:
            continue
        if CURRENT_JOB and job["dir"] == CURRENT_JOB:
            continue
        tmp = os.path.join(job["dir"], "tmp")
        if not os.path.isdir(tmp) or os.path.islink(tmp):
            continue
        if ASK_PATHS is not None and os.path.realpath(tmp) not in ASK_PATHS:
            continue
        if not wanted(tmp) or not job_warm(job, sessions, ctx.now):
            continue   # остывшую задачу убирает jobs_tmp
        if ctx.live.busy(tmp) or ctx.live.cmd_mentions(job["dir"]) or ctx.live.cmd_mentions("jobs/" + jid):
            continue
        caches = job_tmp_caches(tmp)
        if unsaved_git_work(tmp, skip=caches):
            continue
        rest = [os.path.join(tmp, n) for n in _listdir(tmp) if os.path.join(tmp, n) not in caches]
        size = du(tmp) - sum(du(c) for c in caches)
        if size < ASK_MIN or not rest:
            continue
        yield Item("jobs_tmp_ask", "ask",
                   f"с вашего согласия: файлы задачи {jid} ({job['state']} {age(job['idle'])} назад,"
                   f" к её сессии можно вернуться) — скриншоты, выводы, скрипты",
                   size, lambda j=jid, p=tmp: drop_warm_job_tmp(j, p), target=tmp,
                   meta={"job": jid, "state": job["state"]}, key=tmp)


def _listdir(path):
    try:
        return sorted(os.listdir(path))
    except OSError:
        return []


def drop_warm_job_tmp(jid, path):
    """Человек согласился: tmp задачи целиком (тот же inode). Перед этим —
    задача всё ещё завершена, её папку никто не упоминает, git чист."""
    if not DRY_RUN:
        live = guard_live()
        job = load_jobs().get(jid)
        if not job or not job["terminal"]:
            raise Skipped(f"задача {jid} снова активна")
        if live.cmd_mentions(job["dir"]) or live.cmd_mentions("jobs/" + jid):
            raise Skipped(f"задачу {jid} использует живой процесс")
        if unsaved_git_work(path, skip=job_tmp_caches(path)):
            raise Skipped("в tmp появилась несохранённая работа в git")
    remove(path)


JOB_CACHE_ASK_IDLE = 3 * HOUR


def sweep_jobs_cache_ask(ctx):
    """Кэши сборок в tmp задач на паузе (blocked, упёрлась в лимит) — только с
    согласия. Задача может продолжиться и пересоберёт кэш за несколько минут,
    поэтому сам движок их не трогает. 19.10 восемь таких задач держали ~14 ГБ
    при 4,5 ГБ свободного. Условия: задача не завершена, сессия не упоминает
    её папку, кэш никем не открыт, 3 ч без записи, ≥ 500 МБ."""
    for jid, job in sorted(ctx.jobs.items()):
        if job["terminal"] or (CURRENT_JOB and job["dir"] == CURRENT_JOB):
            continue
        tmp = os.path.join(job["dir"], "tmp")
        if not os.path.isdir(tmp) or os.path.islink(tmp):
            continue
        if ctx.live.cmd_mentions(job["dir"]) or ctx.live.cmd_mentions("jobs/" + jid):
            continue
        for c in job_tmp_caches(tmp):
            if ASK_PATHS is not None and os.path.realpath(c) not in ASK_PATHS:
                continue
            if ctx.live.busy(c) or recently_written(c, window=JOB_CACHE_ASK_IDLE) is not False:
                continue
            size = du(c)
            if size < ASK_MIN:
                continue
            idle = ctx.now - newest_mtime(c)
            yield Item("jobs_cache_ask", "ask",
                       f"с вашего согласия: кэш {os.path.basename(c)} в tmp задачи {jid}"
                       f" на паузе ({job['state']}), не трогали {age(idle)}",
                       size, lambda j=jid, p=c: drop_paused_job_cache(j, p), target=c,
                       meta={"job": jid, "state": job["state"]}, key=c)


def drop_paused_job_cache(jid, path):
    """Между вопросом и «да» задачу могли продолжить — перепроверить."""
    if not DRY_RUN:
        live = guard_live()
        job = load_jobs().get(jid)
        if not job or live.cmd_mentions(job["dir"]) or live.cmd_mentions("jobs/" + jid):
            raise Skipped(f"задачу {jid} снова использует живой процесс")
        if recently_written(path, window=JOB_CACHE_ASK_IDLE) is not False:
            raise Skipped(f"задача {jid} снова пишет в этот кэш")
    remove(path)


def job_tmp_cache(path):
    """Пересоздаваемый кэш в tmp задачи: DerivedData (-derivedDataPath), SwiftPM
    (--scratch-path, -clonedSourcePackagesDirPath), каталог с CACHEDIR.TAG
    (uv, pip, cargo) или кэш HuggingFace (hub/models--*). Скриншоты, логи и
    исходники сюда не попадают."""
    try:
        names = set(os.listdir(path))
    except OSError:
        return False
    if _build_root_kind(names):
        return True
    if any(m in names for m in SOURCE_MARKERS):
        return False
    if {"checkouts", "repositories"} <= names:
        return True
    if "CACHEDIR.TAG" in names:
        try:
            with open(os.path.join(path, "CACHEDIR.TAG"), "rb") as fh:
                if fh.read(43) == b"Signature: 8a477f597d28d172789f06886806bc55":
                    return True
        except OSError:
            pass
    try:
        hub = os.listdir(os.path.join(path, "hub")) if "hub" in names else names
    except OSError:
        return False
    return any(n.startswith(("models--", "datasets--")) for n in hub)


def job_tmp_caches(tmp):
    try:
        entries = list(os.scandir(tmp))
    except OSError:
        return []
    return sorted(e.path for e in entries
                  if e.is_dir(follow_symlinks=False) and job_tmp_cache(e.path))


def drop_job_tmp(ctx, jid, path):
    """Задачу могли продолжить, пока шёл план, — перечитать её состояние."""
    job = load_jobs().get(jid)
    if not job or not job["terminal"] or job["idle"] is None or job["idle"] < ctx.job_settle:
        raise Skipped(f"задача {jid} снова активна")
    if os.path.basename(path) == "tmp" and heuristic_mode("resume_guard") == "on" \
            and job_warm(job, lambda: warm_sessions(fresh=True)):
        raise Skipped(f"к сессии задачи {jid} могут вернуться — её файлы только с согласия")
    if not DRY_RUN:
        live = guard_live()
        if live.cmd_mentions(job["dir"]) or live.cmd_mentions("jobs/" + jid):
            raise Skipped(f"задачу {jid} использует живой процесс")
        if not disposable_cache(path) and unsaved_git_work(path, skip=job_tmp_caches(path)):
            raise Skipped("в tmp появилась несохранённая работа в git")
    remove(path)


XCODE_SHARED_DIRS = {"SDKExplicitPrecompiledModules", "ModuleCache", "SymbolCache", "SDKStatCaches",
                     "CompilationCache", "Index", "SwiftExplicitPrecompiledModules"}


def derived_projects():
    if not os.path.isdir(DERIVED):
        return
    for entry in sorted(os.listdir(DERIVED)):
        path = os.path.join(DERIVED, entry)
        if entry.endswith(".noindex") or os.path.islink(path) or not os.path.isdir(path):
            continue
        # Сборка проекта — всегда «Имя-хеш». Общие кэши Xcode (SDKExplicitPrecompiledModules
        # и др.) без дефиса: 19.10 такой ушёл как «сирота без info.plist» при идущих сборках.
        if "-" not in entry or entry in XCODE_SHARED_DIRS:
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
    (проверено 2026-09-12 на параллельной сборке — BUILD SUCCEEDED). То же правило
    для кэша модулей SwiftPM (clang/ModuleCache): пропавший .pcm компилятор
    собирает заново, а открытые прямо сейчас записи не трогаем."""
    cutoff = ctx.now - 2 * DAY
    for root, label in ((MODULE_CACHE, "ModuleCache.noindex"),
                        (CLANG_MODULE_CACHE, "кэш модулей SwiftPM (clang/ModuleCache)")):
        if not root or not os.path.isdir(root) or os.path.islink(root):
            continue
        old = []
        with os.scandir(root) as it:
            for e in it:
                if e.is_symlink() or (root == MODULE_CACHE and not e.is_dir(follow_symlinks=False)):
                    continue
                if newest_mtime(e.path) < cutoff and not ctx.live.busy(e.path):
                    old.append(e.path)
        if old:
            sizes = [du(p) for p in old]
            yield Item("module_cache", "safe",
                       f"{label}: {len(old)} записей старше 2 дн.",
                       sum(sizes), lambda ms=list(zip(old, sizes)): remove_group(ms), key=root)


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
        mount = re.search(r"^/dev/disk\S+\t[^\t]*\t(/.*?)\s*$", block, re.M)
        yield {"image": image.group(1).strip(),
               "pid": int(pid.group(1)) if pid else None,
               "dev": devs[0] if devs else None,
               "mount": mount.group(1) if mount else None}


def docker_build(img):
    """Номер сборки образа обновления Docker: «Docker (244472).dmg» или
    точка монтирования «…/com.docker.install/DockerDesktop-244472»."""
    m = (re.search(r"\((\d+)\)\.dmg$", img["image"])
         or re.search(r"DockerDesktop-(\d+)$", img.get("mount") or ""))
    return int(m.group(1)) if m else None


def installed_docker_build():
    try:
        with open(os.path.join(DOCKER_APP, "Contents/Info.plist"), "rb") as fh:
            return int(plistlib.load(fh).get("CFBundleVersion"))
    except Exception:   # нет Docker, битый plist посреди его обновления — сборка неизвестна
        return None


def docker_superseded(img, images, installed):
    """Чем вытеснен образ обновления: более новым подключённым образом или уже
    установленной сборкой. None — образ может быть нужен апдейтеру. 2026-10-23
    их висело четыре по 0,6–0,8 ГБ при 1,5 ГБ свободных, Docker работал."""
    build = docker_build(img)
    if build is None:
        return None
    newest = max((b for b in map(docker_build, images) if b is not None), default=build)
    if build < newest:
        return f"вытеснен сборкой {newest}"
    if installed is not None and build <= installed:
        return f"сборка {installed} уже установлена"
    return None


def docker_mount_idle(live, mount):
    """Никто не держит файлы на точке монтирования и ничего не запущено из неё.
    Без снимка lsof/ps busy и cmd_mentions отвечают «занято»."""
    return bool(mount) and not live.busy(mount) and not live.cmd_mentions(mount)


def sweep_docker(ctx):
    """Остатки обновлений Docker Desktop: недокачанная копия приложения (2,1 ГБ,
    дважды), скачанные .dmg и — хуже всего — подключённые неделями образы, файл
    которых уже удалён: место не вернётся, пока образ не отключить."""
    held = {}
    for pid, _cmd, size, name in ctx.live.deleted_open():
        if "DockerDesktopUpdates" in name:
            held[pid] = held.get(pid, 0) + size
    attached = set()
    docker = [img for img in attached_images()
              if "DockerDesktopUpdates" in img["image"] and img["dev"]]
    installed = installed_docker_build()
    for img in docker:
        attached.add(os.path.realpath(img["image"]) if os.path.exists(img["image"]) else img["image"])
        proc = ctx.live.by_pid.get(img["pid"]) if img["pid"] else None
        up = proc[2] if proc else None
        why = docker_superseded(img, docker, installed)
        if up is not None and up < DAY and not (why and docker_mount_idle(ctx.live, img["mount"])):
            continue   # свежий — может идти обновление прямо сейчас (вытесненный и пустой — нет)
        gone = not os.path.exists(img["image"])
        size = held.get(img["pid"], 0) if gone else du(img["image"])
        dev, image = img["dev"], img["image"]

        def detach(dev=dev, image=image, gone=gone):
            if DRY_RUN:
                return
            live = guard_live()
            now = list(attached_images())
            current = next((img for img in now if img.get("dev") == dev), None)
            if current is None or current.get("image") != image or os.path.exists(image) == gone:
                raise Skipped("Образ изменился после планирования")
            if live.cmd_matches(r"Docker|com\.docker"):
                # Пока Docker работает — только вытесненный образ, самый новый
                # может ставить апдейтер. Решение заново, по свежему hdiutil info.
                docker = [img for img in now if "DockerDesktopUpdates" in img["image"] and img["dev"]]
                if not docker_superseded(current, docker, installed_docker_build()):
                    raise Skipped("Docker работает — образ остаётся")
                if not docker_mount_idle(live, current.get("mount")):
                    raise Skipped("Docker работает, а образ кем-то занят — остаётся")
            if not gone and (not permitted(image) or not second_key(image)):
                raise Refused("Защищённый образ")
            if run(["hdiutil", "detach", dev], timeout=60) is None:
                raise RuntimeError(f"hdiutil detach {dev} не прошёл — образ чем-то занят")
            if not gone:
                remove(image)
        yield Item("docker", "safe",
                   f"отключить образ обновления Docker {os.path.basename(img['image'])}"
                   f" (подключён {age(up)}{', файл уже удалён' if gone else ''}{', ' + why if why else ''})",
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
    # HTTP-кэш pip: только скачанные архивы, pip скачает их снова. Старый pip из
    # Xcode не знает про http-v2 и «pip cache purge» его не чистит.
    if not ctx.live.cmd_matches(r"(^|/)pip3?(\.\d+)?(\s|$)|-m\s+pip(\s|$)"):
        for p in (PIP_CACHE + "/http", PIP_CACHE + "/http-v2"):
            if os.path.isdir(p) and ctx.now - newest_mtime(p) > HOUR and not ctx.live.busy(p):
                size = du(p)
                if size > 50 * MB:
                    yield Item("tool_caches", "safe", f"кэш загрузок pip ({os.path.basename(p)})",
                               size, lambda p=p: remove(p), key=p)
    parts = uv_cache_idle_parts(ctx)
    size = sum(du(p) for p in parts)
    if size > 50 * MB:
        yield Item("tool_caches", "safe", f"кэш uv ({short(UV_CACHE)}: {len(parts)} разд., не писали больше часа)",
                   size, lambda ps=parts: remove_uv_parts(ctx, ps), key=UV_CACHE)
    if os.path.isdir(DEVICE_SUPPORT):
        vers = sorted((os.path.join(DEVICE_SUPPORT, v) for v in os.listdir(DEVICE_SUPPORT)),
                      key=newest_mtime, reverse=True)
        for v in vers[2:]:
            yield Item("tool_caches", "safe", f"символы старой iOS {os.path.basename(v)}",
                       du(v), lambda p=v: remove(p), key=v)
    yield from prisma_items(ctx)
    yield from sweep_unavailable_sims(ctx)


UV_RUN_RX = r"(^|/)uvx?(\s|$)"


def uv_cache_idle_parts(ctx):
    """Разделы кэша uv (archive-v0, wheels-v5, simple-v*, …), если uv и uvx не
    запущены, кэш никто не держит и в него не писали час. Это скачанные и
    собранные пакеты — uv скачает их снова; окружения `uv tool` живут в
    ~/.local/share/uv и не затрагиваются, служебные .lock и CACHEDIR.TAG
    остаются. 21.10 при аварии — 1,3 ГБ, а `uv cache prune` идёт только
    вручную (pkg_prune, медленно). Каталоги, а не `uv cache clean`: uv под
    launchd часто не в PATH, а удаление идёт через белый список и last_look."""
    if not os.path.isdir(UV_CACHE) or os.path.islink(UV_CACHE):
        return []
    live = ctx.live
    if live.cmd_matches(UV_RUN_RX) or live.busy(UV_CACHE) or live.cmd_mentions(UV_CACHE):
        return []   # uvx держит отсюда MCP-серверы и инструменты
    try:
        entries = sorted(os.scandir(UV_CACHE), key=lambda e: e.name)
    except OSError:
        return []
    parts = [e.path for e in entries if e.is_dir(follow_symlinks=False)]
    for p in parts:
        newest = newest_tree_mtime(p)
        if newest is None or ctx.now - newest < HOUR:
            return []
    return parts


def remove_uv_parts(ctx, parts):
    if not DRY_RUN and guard_live().cmd_matches(UV_RUN_RX):
        raise Skipped("uv или uvx снова запущен")
    remove_each(ctx, parts)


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
            idle_wt = worktree_idle_for(ctx, wt)
            if idle_wt is not None:
                reason = f"воркtree {os.path.basename(wt)} без активности {age(idle_wt)}"
        if not reason:
            continue
        if ctx.live.busy(path) or ctx.live.cmd_mentions(path) or arm_busy(ctx.live, ws):
            continue
        yield Item("derived_idle", "deep", f"DerivedData {d['name']} — {reason}",
                   du(path), lambda p=path, w=wt: remove_if_worktree_idle(p, w), target=path, key=path)


DERIVED_ASK_MIN = 2 * GB
DERIVED_ASK_IDLE = 6 * HOUR


def derived_label(ws):
    """«репо · воркtree» или имя проекта — чтобы человек узнал, чья сборка."""
    real = os.path.realpath(ws or "")
    wt = worktree_of(real)
    if wt:
        repo = os.path.basename(wt.split("/.claude/worktrees/")[0])
        return f"{repo} · {os.path.basename(wt)}"
    return os.path.splitext(os.path.basename(real))[0] or "?"


def sweep_derived_ask(ctx):
    """Сборка Xcode живого проекта, которой не пользуются несколько часов, — с
    согласия. Сама она уходит только после суток тишины и только при нехватке
    места (derived_idle); спросить можно раньше: это 3–11 ГБ, а Xcode
    пересоберёт их за несколько минут. Исходники не трогаются."""
    need = ask_idle_after(getattr(ctx, "free_before", None), DERIVED_ASK_IDLE)
    for d in derived_projects():
        ws, path = d["ws"], d["path"]
        if ASK_PATHS is not None and os.path.realpath(path) not in ASK_PATHS:
            continue
        if not (ws and os.path.exists(ws)):
            continue   # проекта нет — это derived_orphans, без вопросов
        wt = worktree_of(os.path.realpath(ws))
        # В сборке сотни тысяч файлов — полный обход не успевает. Xcode при каждой
        # сборке пишет в Logs/Build и Build/Products, при открытии — в info.plist.
        last = max([s for s in (d["accessed"], wt and worktree_last_activity(wt), newest_mtime(path),
                                newest_mtime(os.path.join(path, "Logs", "Build")),
                                newest_mtime(os.path.join(path, "Build", "Products"))) if s] or [0])
        if ctx.now - last < need:
            continue
        if ctx.live.busy(path) or ctx.live.cmd_mentions(path) or (wt and ctx.live.busy(wt)) \
                or arm_busy(ctx.live, ws):
            continue
        # du (отдельный процесс) считает, пока Python обходит сборку: по кнопке
        # это самая долгая уборка плана, а вместе выходит время большего из двух.
        sizing = _side_pool().submit(du, path, 30) if getattr(ctx, "parallel", False) else None
        fresh = fresh_by_find(path, need)   # C-обход всей сборки; Python-обход — если find не ответил
        if fresh is None:
            fresh = recently_written(path, window=need, limit=60000)
        if fresh is True:
            continue
        size = sizing.result() if sizing else du(path, timeout=30)
        if size < DERIVED_ASK_MIN:
            continue
        idle = ctx.now - last
        yield Item("derived_ask", "ask",
                   f"с вашего согласия: сборка Xcode {derived_label(ws)} — не открывали {age(idle)},"
                   f" пересоберётся", size, lambda p=path: remove(p), target=path, key=path)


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


SIM_ASK_MIN = GB


def sweep_sims_ask(ctx):
    """Общие симуляторы (не агентские) — только стереть и только с согласия
    человека: в них могут быть настроенные аккаунты и данные приложений.
    Выключенные, ≥ 1 ГБ, не запускались час, никем не заняты. Сами устройства
    не удаляются никогда."""
    if not ERASE_IDLE_SIMS:
        return
    raw = run(["xcrun", "simctl", "list", "devices", "-j"], timeout=60)
    try:
        catalog = json.loads(raw or "").get("devices", {})
    except ValueError:
        return
    for devices in catalog.values():
        for dev in devices:
            name, udid = dev.get("name") or "", dev.get("udid") or ""
            path = os.path.join(SIM_DEVICES, udid)
            if not udid or AGENT_SIM.search(name):
                continue   # агентские — это sweep_sims
            if ASK_PATHS is not None and os.path.realpath(path) not in ASK_PATHS:
                continue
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
            if idle < HOUR:
                continue
            size = du(path, timeout=60)
            if size < SIM_ASK_MIN:
                continue

            def erase(udid=udid, path=path):
                if not DRY_RUN:
                    sim_still_idle(udid, path)
                    checked_run(["xcrun", "simctl", "erase", udid], timeout=120)
            yield Item("sims_ask", "ask",
                       f"с вашего согласия: стереть общий симулятор «{name}» — не запускался {age(idle)}"
                       f" (устройство остаётся, приложения ставить заново)",
                       size, erase, target=path, meta={"name": name}, key=path)


def sweep_worktree_ask(ctx):
    """Воркtree целиком — только с согласия: «приземлённый» (0 правок, 0
    невыгруженных коммитов), тишина больше суток, никем не занят. Удаляет его
    `git worktree remove` без --force: git сам откажет, если что-то появилось.
    Ветка и коммиты остаются в репозитории. Воркtree, где за RESUME_WINDOW
    работала сессия агента (resume_guard), не предлагается: --resume вернулся
    бы в несуществующую папку."""
    guard = heuristic_mode("resume_guard")
    cands = []
    for repo in repo_roots():
        for wt in worktrees(repo):
            if ASK_PATHS is not None and os.path.realpath(wt) not in ASK_PATHS:
                continue
            if not wanted(wt):
                continue
            last = worktree_last_activity(wt)
            if not last or ctx.now - last < DAY:
                continue
            if ctx.live.busy(wt) or ctx.live.cmd_mentions(wt):
                continue
            if guard != "off" and session_warm_in(ctx_sessions(ctx), wt) is not None:
                if guard == "on":
                    continue
                shadow_log("resume_guard", ctx.now, would="hide", path=wt)
            cands.append((repo, wt, last))
    prefetch_worktrees(ctx, [w for _, w, _ in cands], need_landed=True)
    for repo, wt, last in cands:
        if worktree_probe(wt, need_landed=True).get("landed") is not True:
            continue
        size = du(wt, timeout=60)
        if size < WORKTREE_ASK_MIN:
            continue
        idle = ctx.now - last
        yield Item("worktree_ask", "ask",
                   f"с вашего согласия: воркtree {os.path.basename(repo)}/{os.path.basename(wt)} целиком —"
                   f" приземлён (0 правок, всё выгружено), тишина {age(idle)}",
                   size, lambda r=repo, w=wt: remove_worktree(r, w), target=wt,
                   meta={"name": f"{os.path.basename(repo)} · {os.path.basename(wt)}"}, key=wt)


def remove_worktree(repo, wt):
    """git worktree remove (без --force) — только по согласию человека на этот
    самый каталог (тот же inode) и после всех проверок заново."""
    if DRY_RUN:
        return
    assert_config()
    key = canonical(wt)
    approved = APPROVED_IDENTITIES is not None and key in APPROVED_IDENTITIES
    if not approved and not (ASK_PATHS is not None and key in ASK_PATHS):
        raise Skipped("воркtree удаляется только по согласию человека")
    try:
        ident = identity(os.lstat(wt))
    except OSError as exc:
        raise Skipped("воркtree уже нет") from exc
    if approved and tuple(APPROVED_IDENTITIES[key]) != ident:
        raise Skipped("Объект заменён после согласия")
    if worktree_of(key) != key or not os.path.isfile(os.path.join(wt, ".git")):
        raise Refused(wt)   # только связанный воркtree (.git — файл), не основной чекаут
    live = guard_live(fresh=True)
    if live.busy(wt) or live.cmd_mentions(wt):
        raise Skipped("воркtree занят живым процессом")
    last = worktree_last_activity(wt)
    if last is None or time.time() - last < HOUR:
        raise Skipped("в воркtree недавно была активность git")
    if worktree_landed(wt) is not True:
        raise Skipped("в воркtree появились правки или невыгруженные коммиты")
    checked_run(["git", "-C", repo, "worktree", "remove", wt], timeout=300)
    REMOVED_NOW.append(key)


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
    """node_modules в воркtree без активности сутки. Сам воркtree, ветка и
    незакоммиченная работа остаются; уходит только то, что в .gitignore.
    .build (и Packages/*/.build) — в spm_builds_idle: там тишина меряется по
    самой сборке, а не по воркtree, и занятая часть не держит остальные."""
    pairs = []
    for repo in repo_roots():
        for wt in worktrees(repo):
            if not wanted(wt):
                continue
            cands = []   # .build — в spm_builds_idle
            for depth in ("", "*", "*/*"):
                cands += glob.glob(os.path.join(wt, depth, "node_modules"))
            # симлинк на общий node_modules места не занимает
            cands = [c for c in cands if not os.path.islink(c) and os.path.isdir(c) and wanted(c)]
            if cands:   # убирать нечего — git этому воркtree не нужен (замер 2026-10: 10 из 64)
                pairs.append((repo, wt, worktree_need(ctx, wt), cands))
    # git нужен только воркtree, прошедшим дешёвые проверки (тишина, никем не занят).
    slow = [wt for _, wt, need, _ in pairs if need < DAY and worktree_last_activity(wt)
            and ctx.now - worktree_last_activity(wt) >= need
            and not ctx.live.busy(wt) and not ctx.live.cmd_mentions(wt)]
    prefetch_worktrees(ctx, slow, need_edit=True)
    for repo, wt, need, cands in pairs:
        idle = worktree_idle_for(ctx, wt, need)
        if idle is None:
            continue
        for c in cands:
            size = du(c)
            if size < 50 * MB:
                continue
            yield Item("worktree_caches", "deep",
                       f"{os.path.basename(repo)}/{os.path.basename(wt)}: {os.path.relpath(c, wt)}"
                       f" (воркtree без активности {age(idle)})",
                       size, lambda p=c, w=wt, n=need: remove_if_worktree_idle(p, w, n), target=c, key=c)


def remove_if_worktree_idle(path, wt, need=DAY):
    """План собирался минутами (или взял проверки из кэша): сессия могла
    вернуться в воркtree. Правки в рабочей копии — заново, мимо кэша."""
    if wt and not DRY_RUN:
        live = guard_live()
        if live.busy(wt) or live.cmd_mentions(wt):
            raise Skipped("воркtree снова занят живым процессом")
        last = worktree_last_activity(wt)
        if last is None or time.time() - last < RECENT_WRITE:
            raise Skipped("в воркtree только что была активность git")
        if need < DAY:
            edit = worktree_last_edit(wt)
            if edit is None or time.time() - edit < need:
                raise Skipped("в воркtree недавно правили файлы")
    remove(path)


def _clone_app(clone):
    """«Google Chrome» из code_sign_clone.XXXX/Google Chrome.app.bundle."""
    try:
        names = os.listdir(clone)
    except OSError:
        return None
    for n in names:
        m = re.match(r"^(.+?)\.app(\.bundle)?$", n)
        if m:
            return m.group(1)
    return None


def sweep_sign_clones(ctx):
    """Брошенные копии приложений для проверки подписи:
    $DARWIN_USER_DIR/X/<bundle>.code_sign_clone/code_sign_clone.*. Chrome и другие
    Chromium-браузеры на каждом запуске клонируют себя туда (APFS-клон), чтобы
    обновление на диске не ломало подпись запущенной копии, и убирают клон на
    выходе. После падений и принудительных перезапусков клоны остаются: 2026-10 —
    102 штуки за 16 дней, du 202 ГБ, по df +6 ГБ (блоки общие с приложением, пока
    его не обновили — поэтому оценка приблизительная). Пересоздаётся при запуске.
    Свою копию запущенный браузер держит открытой — её видит lsof; самая свежая
    копия работающего приложения остаётся в любом случае."""
    if not SIGN_CLONES or not os.path.isdir(SIGN_CLONES):
        return
    for bundle in sorted(glob.glob(os.path.join(SIGN_CLONES, "*.code_sign_clone"))):
        try:
            clones = [os.path.join(bundle, n) for n in os.listdir(bundle) if n.startswith("code_sign_clone.")]
            clones = [(os.lstat(c).st_mtime, c) for c in clones]
        except OSError:
            continue
        clones = sorted((m, c) for m, c in clones if os.path.isdir(c) and not os.path.islink(c))
        if not clones:
            continue
        app = _clone_app(clones[-1][1])
        running = bool(app) and ctx.live.cmd_mentions(app + ".app/")
        if running:
            clones = clones[:-1]
        stale = []
        for mtime, c in clones:
            if ctx.now - mtime < HOUR or ctx.live.busy(c) or ctx.live.cmd_mentions(c):
                continue
            MEASURED_IDENTITIES[canonical(c)] = identity(os.lstat(c))
            stale.append(c)
        if not stale:
            continue
        # Оценка — одна копия: клоны делят блоки, сумма du по ним (202 ГБ на
        # 102 копии) в разы больше того, что вернёт df (6 ГБ).
        one = du(stale[-1], timeout=60)
        label = os.path.basename(bundle)[:-len(".code_sign_clone")]
        yield Item("sign_clones", "safe",
                   f"брошенные копии {app or label} для проверки подписи: {len(stale)}"
                   f"{' (запущенная копия оставлена)' if running else ''}",
                   one, lambda ps=stale: remove_each(ctx, ps), approx=True, key=bundle)


# Корень сборки во временной папке: Xcode (-derivedDataPath) или SwiftPM
# (--scratch-path). Удаляются только пересобираемые части; SourcePackages
# (чекауты с .git), info.plist и всё незнакомое остаются.
XCODE_DD_PARTS = {"Build", "Index.noindex", "ModuleCache.noindex", "SDKExplicitPrecompiledModules",
                  "CompilationCache.noindex", "SDKStatCaches.noindex", "SymbolCache.noindex",
                  "Logs", "TextIndex"}
# out — продукты сборки у SwiftPM со swiftbuild (debug/release там лишь ссылки на
# out/Products/…). 19.10 без неё 1,1 ГБ в /private/tmp считались «сборкой на 0 байт».
SPM_SCRATCH_PARTS = {"arm64-apple-macosx", "x86_64-apple-macosx", "debug", "release",
                     "plugins", "index-build", "out"}
TMP_BUILD_MIN = 50 * MB
# Части вложенного корня сборки (/private/tmp/x/dd/Build): глубина 1 и сам
# /private/tmp/x/y уже есть в ALLOWED, здесь — ровно пересобираемые части на глубине 2.
# Внутри артефактов треда Codex — только каталоги-кэши сборки (ARTIFACT_CACHE_RE);
# сами файлы треда удаляются только вместе с ним (с бэкапом).
ALLOWED.append(re.compile("^" + re.escape(CODEX_VIS) + r"/[^/]+/[^/]+/[^/]+/[^/]+/(?:[^/]+/){0,3}"
                          + r"(?i:" + ARTIFACT_CACHE_RE.pattern.strip("^$") + r")$"))
ALLOWED.extend(_glob_re(SHARED_TMP + "/*/*/" + part) for part in sorted(XCODE_DD_PARTS | SPM_SCRATCH_PARTS))
SOURCE_MARKERS = ("Package.swift", ".git", "project.yml", "Podfile", "package.json")


def _build_root_kind(names):
    """'xcode' / 'spm' / None по именам верхнего уровня."""
    if any(m in names for m in SOURCE_MARKERS) or any(n.endswith((".xcodeproj", ".xcworkspace")) for n in names):
        return None   # исходники, а не вывод сборки
    if ("info.plist" in names or "Logs" in names) and \
            names & {"Build", "Index.noindex", "ModuleCache.noindex", "SDKExplicitPrecompiledModules", "SourcePackages"}:
        return "xcode"
    if "workspace-state.json" in names:
        return "spm"
    return None


def is_tmp_build_root(path):
    try:
        return _build_root_kind(set(os.listdir(path))) is not None
    except OSError:
        return False


def tmp_build_parts(path):
    """Пересобираемые части корня сборки ([] — не сборка или уже убрано)."""
    try:
        names = set(os.listdir(path))
    except OSError:
        return []
    kind = _build_root_kind(names)
    parts = names & (XCODE_DD_PARTS if kind == "xcode" else SPM_SCRATCH_PARTS if kind == "spm" else set())
    return sorted(os.path.join(path, p) for p in parts)


# --- Простаивающие сборки SwiftPM в репозиториях ------------------------------
# .build основного чекаута и воркtree. 21.10 при 4,4 ГБ свободного аварийная
# чистка сказала «удалять нечего», а вручную нашлось 6 ГБ: .build основных
# чекаутов не смотрел никто, а воркtree целиком считался занятым — sourcekit-lsp
# держал .build/index-build, а простаивающая сессия Claude стояла в корне
# воркtree (cwd). Поэтому тишина и занятость меряются по самой сборке, каждая
# пересобираемая часть отдельно; checkouts, repositories, artifacts и
# workspace-state.json остаются, исходники и git не трогаются.
SPM_IDLE_MIN = 50 * MB
SPM_BUILD_NAMES = {"swift-build", "swift-test", "swift-package", "swift-run", "xcode" + "build"}
SPM_DRIVER_RX = re.compile(r"(^|/)swift\s+(build|test|package|run)(\s|$)")
_SPM_BASES = ["**/.claude/worktrees/*", H("*")] + [r + "/*" for r in DEV_ROOTS]
SPM_PART_RX = [_glob_re(base + sub + "/.build/" + part)
               for base in _SPM_BASES for sub in ("", "/Packages/*") for part in sorted(SPM_SCRATCH_PARTS)]
ALLOWED.extend(SPM_PART_RX)


def is_spm_scratch(path):
    try:
        return _build_root_kind(set(os.listdir(path))) == "spm"
    except OSError:
        return False


def spm_scratch_part(path):
    """Пересобираемая часть .build пакета SwiftPM в чекауте или воркtree."""
    c = canonical(path)
    return any(r.match(c) for r in SPM_PART_RX) and is_spm_scratch(os.path.dirname(c))


def spm_checkouts():
    """[(корень, подпись)]: репозитории с воркtree, их воркtree и пакеты в
    DEV_ROOTS (Package.swift в корне или в Packages/*). Без повторов."""
    seen, out = set(), []

    def add(root, label):
        r = os.path.realpath(root)
        if r not in seen and os.path.isdir(r):
            seen.add(r)
            out.append((r, label))
    def name(d):   # «any» для ~/Developer/any, иначе путь: в доме бывают одноимённые копии
        return os.path.basename(d) if os.path.dirname(os.path.realpath(d)) in DEV_ROOTS else short(d)
    for repo in repo_roots():
        add(repo, name(repo))
        for wt in worktrees(repo):
            add(wt, f"{os.path.basename(repo)}/{os.path.basename(wt)}")
    for root in DEV_ROOTS:
        base = glob.escape(root)
        found = glob.glob(os.path.join(base, "*", "Package.swift")) + \
            [os.path.dirname(os.path.dirname(m)) for m in glob.glob(os.path.join(base, "*", "Packages", "*", "Package.swift"))]
        for m in sorted(found):
            d = os.path.dirname(m) if m.endswith("/Package.swift") else m
            add(d, name(d))
    return out


def spm_scratch_dirs(root):
    """.build и Packages/*/.build — только настоящие scratch SwiftPM, не ссылки."""
    cands = [os.path.join(root, ".build")] + sorted(glob.glob(os.path.join(glob.escape(root), "Packages", "*", ".build")))
    return [c for c in cands if not os.path.islink(c) and os.path.isdir(c) and is_spm_scratch(c)]


def spm_builds(live):
    """[(команда, cwd или None)] идущих сборок SwiftPM/Xcode по снимку ps."""
    own = getattr(live, "own", ())
    found = []
    for pid, _ppid, _et, cmd in getattr(live, "procs", None) or []:
        if pid in own:
            continue
        if os.path.basename(cmd.split(" ", 1)[0]) in SPM_BUILD_NAMES or SPM_DRIVER_RX.search(cmd) \
                or BUILD_RX.search(cmd):
            found.append((pid, cmd))
    cwds = process_cwds([pid for pid, _ in found])
    return [(cmd, os.path.realpath(cwds[pid]) if cwds[pid] else None) for pid, cmd in found if pid in cwds]


def build_in_checkout(builds, root):
    """Сборка идёт в этом чекауте: её cwd внутри него или команда называет его
    путь. Воркtree внутри основного чекаута — отдельные чекауты; cwd не узнали —
    считаем, что здесь."""
    own_part = re.compile(re.escape(root) + r"(?!/\.claude/worktrees/)(?=/|\s|$|[\"'])")
    for cmd, cwd in builds:
        if cwd is None or own_part.match(cwd) or own_part.search(cmd):
            return True
    return False


def spm_idle_parts(live, scratch, need, now):
    """(части к удалению, занятые части, новейшая запись) или None. Часть, которую
    держит или называет живой процесс, остаётся (index-build у sourcekit-lsp), а
    остальным это не мешает. Тишина — по всем незанятым частям и служебным
    файлам .build (build.db, manifest.pif …): новейшая запись старше need.
    Ссылка (debug → out/Products/Debug) уходит только вместе со своей частью."""
    parts = tmp_build_parts(scratch)
    busy = {p for p in parts if live.busy(p) or live.cmd_mentions(p) or live.cmd_mentions(os.path.realpath(p))}
    free = [p for p in parts if p not in busy]
    if not free:
        return None
    stamps = []
    try:
        for e in os.scandir(scratch):
            if e.name != ".lock" and not e.is_dir(follow_symlinks=False):
                stamps.append(e.stat(follow_symlinks=False).st_mtime)
    except OSError:
        return None
    for p in free:
        stamps.append(newest_tree_mtime(p))
    if any(s is None for s in stamps):
        return None
    newest = max(stamps)
    if now - newest < max(need, RECENT_WRITE):
        return None
    real_scratch = os.path.realpath(scratch)
    real = {p for p in free if not os.path.islink(p)}
    chosen = sorted(real)
    for p in free:
        if p in real:
            continue
        target = os.path.realpath(p)
        if not os.path.lexists(target):
            chosen.append(p)   # висячая ссылка
        elif target.startswith(real_scratch + "/"):
            top = os.path.join(scratch, os.path.relpath(target, real_scratch).split("/", 1)[0])
            if top in real:
                chosen.append(p)
    return (sorted(chosen), sorted(busy), newest) if chosen else None


def remove_spm_parts_if_idle(ctx, root, scratch, parts):
    """План собирался минутами: могла стартовать сборка или ожить часть."""
    if not DRY_RUN:
        live = guard_live()
        if build_in_checkout(spm_builds(live), root):
            raise Skipped("в каталоге пакета идёт сборка")
        fresh = spm_idle_parts(live, scratch, RECENT_WRITE, time.time())
        if fresh is None:
            raise Skipped("в сборке свежая запись или её не удалось проверить")
        parts = [p for p in parts if p in fresh[0]]
        if not parts:
            raise Skipped("части сборки заняты живым процессом")
    remove_each(ctx, parts)


def sweep_spm_builds_idle(ctx):
    """Сборки SwiftPM (.build) в основных чекаутах и воркtree, которые молчат
    дольше cache_idle (2 ч при < 8 ГБ, 6 ч при < 20 ГБ, иначе сутки). Удаляются
    только пересобираемые части; сам чекаут, ветки и незакоммиченное остаются."""
    need = max(getattr(ctx, "cache_idle", None) or cache_idle_after(getattr(ctx, "free_before", None)),
               RECENT_WRITE)
    builds = None
    for root, label in spm_checkouts():
        for scratch in spm_scratch_dirs(root):
            if builds is None:
                builds = spm_builds(ctx.live)
            if build_in_checkout(builds, root):
                break
            pick = spm_idle_parts(ctx.live, scratch, need, ctx.now)
            if not pick:
                continue
            parts, busy, newest = pick
            parts = [p for p in parts if permitted(p) and second_key(p)]
            size = sum(du(p) for p in parts)
            if not parts or size < SPM_IDLE_MIN:
                continue
            note = f" ({', '.join(os.path.basename(b) for b in busy)} занят — остаётся)" if busy else ""
            yield Item("spm_builds_idle", "deep",
                       f"{label}: {os.path.relpath(scratch, root)} — сборка не менялась {age(ctx.now - newest)},"
                       f" пересоберётся{note}",
                       size, lambda r=root, s=scratch, ps=parts: remove_spm_parts_if_idle(ctx, r, s, ps),
                       target=scratch, key=scratch)


# --- Мусор git: брошенные временные пакеты и снимки Codex --------------------
#
# Авария 2026-10: Codex после каждого хода пишет снимок всей рабочей папки в
# служебные ссылки refs/codex/** — вместе с неотслеживаемыми файлами, которых
# нет в .gitignore. Агент сложил 4,4 ГБ роликов в такую папку: за полчаса ~3 ГБ
# новых объектов, упавший от нехватки места repack оставил в objects/pack
# временный файл на 1,4 ГБ, а следующий repack — пакет на 4,8 ГБ. Движок не
# видел ни того, ни другого: .git целиком защищён обоими ключами.
#
# Временные файлы упаковки (pack-objects и index-pack пишут их в objects/pack и
# переименовывают в pack-*.pack, только когда файл готов целиком). Сам git их не
# читает никогда, `git prune` удаляет tmp_* лишь через две недели. Файл, который
# не растёт, никем не открыт, при том что в репозитории не идёт ни один git, —
# остаток упавшей операции: данных в нём нет, есть только место. Поэтому safe.
GIT_PACK_TMP_PART = r"(?:tmp_(?:pack|idx|rev|mtimes)_[A-Za-z0-9]+|\.tmp-(\d+)-pack[A-Za-z0-9._-]*)"
GIT_PACK_TMP_NAME = re.compile("^" + GIT_PACK_TMP_PART + "$")
GIT_PACK_TMP_RX = re.compile(r"^(/.+)/\.git/objects/pack/" + GIT_PACK_TMP_PART + "$")
GIT_TMP_IDLE = 30 * 60        # не менялся столько — брошен
GIT_TMP_IDLE_LOW = 15 * 60    # при нехватке места хватает и 15 мин (не меньше RECENT_WRITE)
GIT_TMP_LOW_GB = 8
# Процесс git: сам git (в т. ч. по полному пути с пробелами) или его помощник
# git-<команда>. Демон fsmonitor (WATCHER_RX) работой не считается.
GIT_PROC_RX = re.compile(r"^(?:.*?/)?git(?:-[a-z][\w.-]*)?(?:\s|$)")


def git_common_dir(root):
    """Общий каталог .git чекаута — по файлам, без запуска git. У воркtree это
    .git основного чекаута (через commondir). Подмодули и каталоги не с именем
    .git — None: их движок не трогает."""
    dotgit = os.path.join(root, ".git")
    try:
        st = os.lstat(dotgit)
    except OSError:
        return None
    if stat.S_ISDIR(st.st_mode):
        g = dotgit
    elif stat.S_ISREG(st.st_mode):
        g = git_dir(root)
        if not g:
            return None
        try:
            with open(os.path.join(g, "commondir"), encoding="utf-8") as fh:
                common = fh.read().strip()
            g = common if os.path.isabs(common) else os.path.normpath(os.path.join(g, common))
        except OSError:
            return None   # .git-файл без commondir — подмодуль или чужая схема
    else:
        return None
    g = os.path.realpath(g)
    if os.path.basename(g) != ".git" or not os.path.isdir(os.path.join(g, "objects", "pack")):
        return None
    return g


def git_dir_allowed(gitdir):
    """Каталог .git внутри разрешённых корней, не в защищённом и не в каталоге,
    который защищён целиком (работа задачи, ~/.codex, Desktop, Documents …)."""
    return permitted(os.path.join(gitdir, "objects", "pack", "tmp_pack_check"))


def git_checkouts(gitdir):
    """Корни чекаутов репозитория: основной и все воркtree (по <.git>/worktrees/*/gitdir)."""
    out = [os.path.dirname(gitdir)]
    for f in sorted(glob.glob(os.path.join(glob.escape(gitdir), "worktrees", "*", "gitdir"))):
        try:
            with open(f, encoding="utf-8") as fh:
                p = fh.read().strip()
        except OSError:
            continue
        wt = os.path.realpath(os.path.dirname(p))
        if wt not in out and os.path.isdir(wt):
            out.append(wt)
    return out


def git_repos():
    """[(общий .git, корни чекаутов и сам .git, подпись)]: репозитории с воркtree
    (repo_roots) и чекауты в DEV_ROOTS. У воркtree общий .git — один раз."""
    seen, out = set(), []
    cands = list(repo_roots())
    for root in DEV_ROOTS:
        try:
            names = sorted(os.listdir(root))
        except OSError:
            continue
        cands += [os.path.join(root, n) for n in names]
    for d in cands:
        if not os.path.isdir(d):
            continue
        g = git_common_dir(d)
        if not g or g in seen:
            continue
        seen.add(g)
        if not git_dir_allowed(g):
            continue
        out.append((g, [g] + git_checkouts(g), os.path.basename(os.path.dirname(g))))
    return out


def git_procs(live):
    """[(pid, команда)] живых процессов git по снимку ps — кроме fsmonitor, себя и своих детей."""
    own = getattr(live, "own", ())
    out = []
    for pid, ppid, _et, cmd in getattr(live, "procs", None) or []:
        if pid in own or ppid in own or WATCHER_RX.search(cmd):
            continue
        if GIT_PROC_RX.match(cmd):
            out.append((pid, cmd))
    return out


def _inside(path, root):
    return path == root or path.startswith(root + "/")


def _git_path_args(cmd, cwd):
    """Пути из -C / --git-dir / --work-tree команды git, раскрытые от её cwd."""
    import shlex
    try:
        argv = shlex.split(cmd)
    except ValueError:
        argv = cmd.split()
    out, base, i = [], cwd, 0
    while i < len(argv):
        a, val = argv[i], None
        if a in ("-C", "--git-dir", "--work-tree") and i + 1 < len(argv):
            val = argv[i + 1]
            i += 1
        elif a.startswith("--git-dir=") or a.startswith("--work-tree="):
            val = a.split("=", 1)[1]
        if val:
            p = os.path.realpath(os.path.join(base, os.path.expanduser(val)))
            out.append(p)
            if a == "-C":
                base = p
        i += 1
    return out


def git_busy(live, roots, procs=None, cwds=None):
    """Идёт ли git, относящийся к этому репозиторию: его cwd внутри репозитория,
    воркtree или .git, или команда называет такой путь (-C, --git-dir, путь в
    строке). cwd узнать не удалось — считаем, что идёт (неизвестное не трогаем)."""
    if not getattr(live, "ps_ok", True):
        return True
    procs = git_procs(live) if procs is None else procs
    if not procs:
        return False
    if cwds is None:
        cwds = process_cwds([pid for pid, _ in procs])
    roots = [os.path.realpath(r) for r in roots]
    for pid, cmd in procs:
        if pid not in cwds:
            continue   # завершился между ps и lsof
        cwd = cwds[pid]
        if cwd is None:
            return True
        cwd = os.path.realpath(cwd)
        if any(_inside(cwd, r) for r in roots):
            return True
        if any(re.search(re.escape(r) + r"(?=/|\s|$|[\"'])", cmd) for r in roots):
            return True
        if any(_inside(p, r) for p in _git_path_args(cmd, cwd) for r in roots):
            return True
    return False


def git_tmp_need(free):
    return GIT_TMP_IDLE_LOW if free is not None and free < GIT_TMP_LOW_GB * GB else GIT_TMP_IDLE


def _pid_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def git_tmp_files(gitdir, live, need, now):
    """[(путь, mtime)] брошенных временных файлов упаковки: обычный файл свой,
    не менялся need, никем не открыт; у .tmp-<pid>-pack* процесс pid не жив."""
    pack = os.path.join(gitdir, "objects", "pack")
    found = []
    try:
        entries = list(os.scandir(pack))
    except OSError:
        return found
    for e in entries:
        m = GIT_PACK_TMP_NAME.match(e.name)
        if not m:
            continue
        try:
            st = e.stat(follow_symlinks=False)
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
            continue
        if now - st.st_mtime < max(need, RECENT_WRITE):
            continue
        if m.group(1) and _pid_alive(int(m.group(1))):
            continue   # .tmp-<pid>-pack: его repack ещё жив
        if live.busy(e.path):
            continue
        found.append((e.path, st.st_mtime))
    return found


def remove_git_tmp_if_abandoned(ctx, gitdir, roots, path, need):
    """План мог собираться минутами: git мог стартовать, файл — ожить."""
    if not DRY_RUN:
        live = guard_live(fresh=True)
        if live.busy(path):
            raise Skipped("временный пакет открыт процессом")
        if git_busy(live, roots):
            raise Skipped("в репозитории работает git")
        try:
            st = os.lstat(path)
        except OSError as exc:
            raise Skipped("временного пакета уже нет") from exc
        if time.time() - st.st_mtime < max(need, RECENT_WRITE):
            raise Skipped("временный пакет менялся недавно")
    remove(path)


def sweep_git_pack_garbage(ctx):
    """Брошенные временные пакеты git в общих .git репозиториев (safe)."""
    need = git_tmp_need(getattr(ctx, "free_before", None))
    cache = {}
    for gitdir, roots, label in git_repos():
        files = [(p, m) for p, m in git_tmp_files(gitdir, ctx.live, need, ctx.now) if wanted(p)]
        files = [(p, m) for p, m in files if permitted(p) and second_key(p)]
        if not files:
            continue
        if "procs" not in cache:
            cache["procs"] = git_procs(ctx.live)
            cache["cwds"] = process_cwds([pid for pid, _ in cache["procs"]]) if cache["procs"] else {}
        if git_busy(ctx.live, roots, cache["procs"], cache["cwds"]):
            continue
        for p, mtime in files:
            yield Item("git_pack_garbage", "safe",
                       f"{label}: брошенный временный пакет git (упавшая упаковка), не менялся {age(ctx.now - mtime)}",
                       du(p), lambda g=gitdir, r=roots, q=p: remove_git_tmp_if_abandoned(ctx, g, r, q, need),
                       target=p, key=p)


# Снимки Codex (refs/codex/**: turn-diffs/checkpoints — деревья, snapshots —
# коммиты). Они держат объекты, которых нет ни в одной ветке; Codex их не
# удаляет. Удаляются только с согласия человека: пропадает откат этих ходов
# Codex, а файлы в рабочей папке остаются. Размер — только крупные объекты
# (CODEX_BIG_BLOB), недостижимые из веток, тегов, remote, других ссылок,
# reflog и индексов: столько и освободит уплотнение.
CODEX_REFS = "refs/codex/"
CODEX_ASK_MIN = 500 * MB
CODEX_BIG_BLOB = MB
CODEX_SCAN_SECONDS = 60          # на один репозиторий; не уложились — спросим в другой раз
CODEX_DIRS_MAX = 5
CODEX_CACHE = os.path.join(STATE_DIR, "codex-refs-cache.json")
GIT_REPACK_PENDING = os.path.join(STATE_DIR, "git-repack-pending.json")
GIT_REPACK_TIMEOUT = 30 * 60
# Недостижимые объекты моложе этого срока repack/prune не трогают: их мог только
# что записать параллельный git, ещё не обновивший ссылку (как gc.pruneExpire).
GIT_PRUNE_GRACE = "15.minutes.ago"
GIT_REPACK_ASK_TIMEOUT = 5 * 60  # по ответу в панели: DiskPulse ждёт ответа 7 мин
GIT_REPACK_RESERVE = 512 * MB
GIT_REPACK_PENDING_TTL = 7 * DAY
ASK_REFS = None   # decide: снимки, показанные человеку ({ссылка: oid}), — не новее


def _git_env():
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_OPTIONAL_LOCKS"] = "0"
    return env


def _git(gitdir, args, timeout=60, input=None):
    """subprocess.CompletedProcess или None (не запустился, не уложился)."""
    try:
        return subprocess.run(["git", "--git-dir=" + gitdir, "-c", "core.fsmonitor=false", *args],
                              input=input, capture_output=True, text=True, timeout=timeout,
                              check=False, env=_git_env())
    except (OSError, subprocess.SubprocessError):
        return None


def _git_wt(root, args, timeout=60):
    """git в рабочей папке чекаута (ls-files, check-ignore) — только чтение."""
    try:
        return subprocess.run(["git", "-C", root, "-c", "core.fsmonitor=false", *args], capture_output=True,
                              text=True, timeout=timeout, check=False, env=_git_env())
    except (OSError, subprocess.SubprocessError):
        return None


def _git_stream(gitdir, args, seconds, on_line):
    """Вывод git построчно в on_line. False — ошибка или не уложились в seconds."""
    try:
        proc = subprocess.Popen(["git", "--git-dir=" + gitdir, "-c", "core.fsmonitor=false", *args],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, env=_git_env())
    except OSError:
        return False
    timer = threading.Timer(max(0.1, seconds), proc.kill)
    timer.start()
    try:
        for line in proc.stdout:
            on_line(line)
        proc.wait()
    finally:
        timer.cancel()
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        proc.stdout.close()
    return proc.returncode == 0


def has_codex_refs(gitdir):
    """Дёшево, без git: есть ли ссылки refs/codex (россыпью или в packed-refs)."""
    if os.path.isdir(os.path.join(gitdir, "refs", "codex")):
        return True
    try:
        with open(os.path.join(gitdir, "packed-refs"), "rb") as fh:
            return b" refs/codex/" in fh.read()
    except OSError:
        return False


def _codex_ref_bigs(gitdir, oid, seconds):
    """[[oid, байт на диске, путь]] крупных blob снимка — или None (не уложились)."""
    lines = []
    if not _git_stream(gitdir, ["rev-list", "--objects", oid], seconds, lines.append):
        return None
    p = _git(gitdir, ["cat-file", "--batch-check=%(objectname) %(objecttype) %(objectsize:disk) %(rest)"],
             timeout=max(5, seconds), input="".join(lines))
    if p is None or p.returncode != 0:
        return None
    out = []
    for line in p.stdout.splitlines():
        parts = line.split(" ", 3)
        if len(parts) >= 3 and parts[1] == "blob":
            try:
                size = int(parts[2])
            except ValueError:
                continue
            if size >= CODEX_BIG_BLOB:
                out.append([parts[0], size, parts[3] if len(parts) > 3 else ""])
    return out


def _codex_newest(gitdir):
    """Время последнего снимка: новейший файл ссылки в refs/codex, иначе packed-refs."""
    newest = 0
    for cur, _dirs, files in os.walk(os.path.join(gitdir, "refs", "codex")):
        for f in files:
            try:
                newest = max(newest, os.lstat(os.path.join(cur, f)).st_mtime)
            except OSError:
                pass
    if not newest:
        try:
            newest = os.lstat(os.path.join(gitdir, "packed-refs")).st_mtime
        except OSError:
            pass
    return newest


def codex_heavy(gitdir, cached=True, seconds=CODEX_SCAN_SECONDS):
    """{"refs": {ссылка: oid}, "bytes", "dirs": [[верхний путь, байт, "dir"|"file"]],
    "newest"} — снимки Codex, которые держат крупные объекты, недостижимые ни
    откуда больше. None — не удалось проверить. Крупные объекты снимка кэшируются
    по его oid (снимок не меняется), итог — по состоянию всех ссылок и HEAD."""
    deadline = time.monotonic() + seconds
    p = _git(gitdir, ["for-each-ref", "--format=%(objectname) %(refname)"], timeout=30)
    if p is None or p.returncode != 0:
        return None
    codex = {}
    for line in p.stdout.splitlines():
        oid, _, name = line.partition(" ")
        if name.startswith(CODEX_REFS):
            codex[name] = oid
    if not codex:
        return {"refs": {}, "bytes": 0, "dirs": [], "newest": 0}
    heads = []
    for f in [os.path.join(gitdir, "HEAD")] + glob.glob(os.path.join(glob.escape(gitdir), "worktrees", "*", "HEAD")):
        try:
            with open(f, encoding="utf-8") as fh:
                heads.append(fh.read().strip())
        except OSError:
            pass
    key = hashlib.sha1((p.stdout + "\n".join(sorted(heads))).encode()).hexdigest()
    store = _read_json(CODEX_CACHE, {})
    repos = store.get("repos") if isinstance(store.get("repos"), dict) else {}
    prev = repos.get(gitdir) if isinstance(repos.get(gitdir), dict) else {}
    if cached and prev.get("key") == key and isinstance(prev.get("result"), dict):
        return prev["result"]
    objs = prev.get("objects") if isinstance(prev.get("objects"), dict) else {}
    dirty, complete = False, True
    for oid in sorted(set(codex.values())):
        if isinstance(objs.get(oid), list):
            continue
        left = deadline - time.monotonic()
        if left <= 0:
            complete = False
            break
        bigs = _codex_ref_bigs(gitdir, oid, left)
        if bigs is None:
            complete = False
            break
        objs[oid] = bigs
        dirty = True
    result = None
    if complete:
        union = {}
        for oid in set(codex.values()):
            for b, size, path in objs.get(oid) or []:
                union.setdefault(b, (size, path))
        if sum(s for s, _ in union.values()) < CODEX_ASK_MIN:
            result = {"refs": {}, "bytes": 0, "dirs": [], "newest": 0}
        else:
            reachable = set()
            width = len(next(iter(union)))

            def seen(line):
                oid = line[:width]
                if oid in union:
                    reachable.add(oid)
            ok = _git_stream(gitdir, ["rev-list", "--objects", "--exclude=" + CODEX_REFS + "*", "--all",
                                      "--reflog", "--indexed-objects"],
                             deadline - time.monotonic(), seen)
            if ok:
                unique = {b: v for b, v in union.items() if b not in reachable}
                refs = {n: o for n, o in sorted(codex.items())
                        if any(b in unique for b, _s, _p in objs.get(o) or [])}
                tops = {}
                for size, path in unique.values():
                    top, sep, _rest = path.partition("/")
                    if top:
                        t = tops.setdefault(top, [top, 0, "dir" if sep else "file"])
                        t[1] += size
                dirs = sorted(tops.values(), key=lambda t: -t[1])[:CODEX_DIRS_MAX]
                result = {"refs": refs, "bytes": sum(s for s, _ in unique.values()), "dirs": dirs,
                          "newest": _codex_newest(gitdir)}
    if result is not None or dirty:
        # Крупные объекты снимков — по oid, только для ссылок, которые ещё есть.
        repos[gitdir] = {"key": key if result is not None else None, "result": result, "ts": int(time.time()),
                         "objects": {o: v for o, v in objs.items() if o in set(codex.values())}}
        keep = {g: r for g, r in repos.items() if isinstance(r, dict) and os.path.isdir(g)}
        _write_atomic(CODEX_CACHE, json.dumps({"repos": keep}, ensure_ascii=False))
    return result


def _codex_dirs_text(dirs):
    return ", ".join(d[0] + ("/" if d[2] == "dir" else "") for d in dirs) or "—"


def codex_exclude_lines(dirs):
    return ["/" + d[0] + ("/" if d[2] == "dir" else "") for d in dirs]


def add_codex_excludes(gitdir, roots, dirs):
    """Дописать верхние каталоги крупных путей в <.git>/info/exclude, чтобы Codex
    больше не снимал их: только если строки там ещё нет, путь не отслеживается
    ни в одном чекауте и не игнорируется уже. Возвращает добавленные строки."""
    path = os.path.join(gitdir, "info", "exclude")
    try:
        with open(path, encoding="utf-8") as fh:
            have = {ln.strip() for ln in fh}
    except FileNotFoundError:
        have = set()
    except OSError:
        return []
    checkouts = [r for r in roots if r != gitdir and os.path.isdir(r)]
    add = []
    for d, line in zip(dirs, codex_exclude_lines(dirs)):
        name = d[0]
        if line in have or line.rstrip("/") in have or not name or name in (".", "..", ".git"):
            continue
        tracked = not checkouts
        for root in checkouts:
            p = _git_wt(root, ["ls-files", "--cached", "--", name])
            if p is None or p.returncode != 0 or p.stdout.strip():
                tracked = True   # отслеживается или не смогли проверить — не трогаем
                break
        if tracked:
            continue
        ign = _git_wt(checkouts[0], ["check-ignore", "-q", "--", name + ("/" if d[2] == "dir" else "")])
        if ign is None or ign.returncode == 0:
            continue   # уже игнорируется (или не смогли проверить)
        add.append(line)
    if not add:
        return []
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        with open(path, "rb") as fh:
            tail = fh.read()[-1:]
    except OSError:
        tail = b""
    with open(path, "a", encoding="utf-8") as fh:
        if tail and tail != b"\n":
            fh.write("\n")
        fh.write(f"# DiskPulse {dt.date.today().isoformat()}: крупные неотслеживаемые файлы попадали"
                 f" в снимки Codex (refs/codex) — с согласия человека\n")
        for line in add:
            fh.write(line + "\n")
    return add


def _pack_bytes(gitdir):
    total = 0
    for cur, _dirs, files in os.walk(os.path.join(gitdir, "objects")):
        for f in files:
            try:
                total += os.lstat(os.path.join(cur, f)).st_blocks * 512
            except OSError:
                pass
    return total


def _pending_repacks():
    data = _read_json(GIT_REPACK_PENDING, {})
    now = time.time()
    return {g: v for g, v in data.items() if isinstance(v, dict) and now - v.get("ts", 0) < GIT_REPACK_PENDING_TTL}


def _set_pending_repack(gitdir, entry):
    data = _pending_repacks()
    if entry is None:
        data.pop(gitdir, None)
    else:
        data[gitdir] = entry
    _write_atomic(GIT_REPACK_PENDING, json.dumps(data, ensure_ascii=False))


def _log_loud(event, **data):
    append_json_record(LOG, {"ts": dt.datetime.now().isoformat(timespec="seconds"), "event": event, **data})


def git_repack(gitdir, roots, label, expect, timeout=GIT_REPACK_TIMEOUT):
    """Уплотнить хранилище после удаления снимков (по согласию человека):
    git repack -d --cruft --cruft-expiration=now, затем git prune --expire=now.
    (освобождено байт, отложено-почему или None, ошибки[]). Идёт git в
    репозитории или мало места под новый пакет — откладывается: фоновая уборка
    (git_repack_pending) сделает это позже. После — git fsck; не чисто — громко."""
    live = guard_live(fresh=True)
    if git_busy(live, roots):
        _set_pending_repack(gitdir, {"ts": int(time.time()), "bytes": int(expect), "label": label})
        return 0, "уплотнение отложено: в репозитории сейчас работает git — DiskPulse сделает его позже", []
    before = _pack_bytes(gitdir)
    free = free_bytes()
    if free is not None and free < max(0, before - expect) + GIT_REPACK_RESERVE:
        _set_pending_repack(gitdir, {"ts": int(time.time()), "bytes": int(expect), "label": label})
        return 0, "уплотнение отложено: не хватает места под новую упаковку — DiskPulse повторит позже", []
    assert_config()
    # Срок не «now»: параллельный git (commit/stash в соседнем воркtree) пишет
    # объекты раньше ссылки на них — с «now» repack/prune мог удалить только что
    # записанный объект, и ссылка указала бы в пустоту. Снимки Codex старше
    # GIT_PRUNE_GRACE уходят как раньше; свежее уйдёт при следующем уплотнении.
    p = _git(gitdir, ["repack", "-d", "--cruft", f"--cruft-expiration={GIT_PRUNE_GRACE}", "-q"],
             timeout=timeout)
    if p is None:
        _set_pending_repack(gitdir, {"ts": int(time.time()), "bytes": int(expect), "label": label})
        return 0, "уплотнение не уложилось по времени — DiskPulse закончит его позже", []
    errors = []
    if p.returncode != 0:
        msg = f"git repack в {label} не удался: {(p.stderr or '').strip()[:300]}"
        _log_loud("git_repack_failed", repo=short(gitdir), output=(p.stderr or "")[:2000])
        errors.append(msg)
    else:
        # repack оставляет недостижимые объекты, лежащие россыпью (свежие снимки ещё
        # не упакованы): их убирает prune с тем же сроком. repack мог идти долго —
        # git в репозитории проверяется заново прямо перед prune.
        if git_busy(guard_live(fresh=True), roots):
            # repack уже сделан; россыпь подберёт отложенное уплотнение позже
            _set_pending_repack(gitdir, {"ts": int(time.time()), "bytes": 0, "label": label})
            return max(0, before - _pack_bytes(gitdir)), \
                "prune отложен: в репозитории начал работать git — DiskPulse закончит позже", []
        q = _git(gitdir, ["prune", f"--expire={GIT_PRUNE_GRACE}"], timeout=timeout)
        if q is None or q.returncode != 0:
            msg = f"git prune в {label} не удался: {((q.stderr if q else '') or 'нет ответа').strip()[:300]}"
            _log_loud("git_prune_failed", repo=short(gitdir), output=((q.stderr if q else '') or "")[:2000])
            errors.append(msg)
    _set_pending_repack(gitdir, None)   # попытка была: не повторять каждые 5 мин, ошибка уже в журнале
    after = _pack_bytes(gitdir)
    f = _git(gitdir, ["fsck", "--connectivity-only", "--no-dangling", "--no-progress"], timeout=GIT_REPACK_TIMEOUT)
    if f is None or f.returncode != 0 or (f.stdout or "").strip():
        out = "не завершился" if f is None else ((f.stdout or "") + (f.stderr or "")).strip()
        msg = f"ВНИМАНИЕ: git fsck --connectivity-only в {label} не чистый после уплотнения: {out[:300]}"
        _log_loud("git_fsck_failed", repo=short(gitdir), output=out[:4000])
        errors.append(msg)
        notify("DiskPulse: проверьте git", f"После уплотнения {label} git fsck сообщил об ошибках — см. журнал.")
    return max(0, before - after), None, errors


def drop_codex_refs(ctx, gitdir, roots, label, refs, dirs, key):
    """По согласию: удалить показанные снимки Codex (одной транзакцией update-ref,
    каждая — только если указывает туда же), дописать exclude, уплотнить."""
    if DRY_RUN:
        return None
    assert_config()
    approved = APPROVED_IDENTITIES is not None and key in APPROVED_IDENTITIES
    if not approved and not (ASK_PATHS is not None and key in ASK_PATHS):
        raise Skipped("снимки Codex удаляются только по согласию человека")
    try:
        ident = identity(os.lstat(gitdir))
    except OSError as exc:
        raise Skipped("репозитория уже нет") from exc
    if approved and tuple(APPROVED_IDENTITIES[key]) != ident:
        raise Skipped("Объект заменён после согласия")
    if not git_dir_allowed(gitdir) or git_common_dir(os.path.dirname(gitdir)) != gitdir:
        raise Refused(gitdir)
    fresh = codex_heavy(gitdir, cached=False)
    if fresh is None:
        raise Skipped("не удалось заново проверить снимки Codex")
    todo = {n: o for n, o in refs.items() if n.startswith(CODEX_REFS) and fresh["refs"].get(n) == o}
    if not todo:
        raise Skipped("снимки Codex изменились или больше не держат крупных файлов")
    p = _git(gitdir, ["update-ref", "--stdin"], timeout=120,
             input="".join(f"delete {n} {o}\n" for n, o in sorted(todo.items())))
    if p is None or p.returncode != 0:
        raise Skipped("git не дал удалить снимки: " + ((p.stderr if p else "") or "нет ответа").strip()[:200])
    REMOVED_NOW.extend(os.path.join(gitdir, n) for n in sorted(todo))
    result = GroupResult(removed=len(todo))
    try:
        added = add_codex_excludes(gitdir, roots, dirs)
    except (OSError, subprocess.SubprocessError) as exc:
        added = []
        result.failed.append(f"не удалось дописать .git/info/exclude: {exc}")
    if added:
        print(f"  + .git/info/exclude ({label}): {', '.join(added)}", file=sys.stderr)   # stdout — JSON для DiskPulse
    timeout = GIT_REPACK_ASK_TIMEOUT if getattr(ctx, "trigger", "") == "decision" else GIT_REPACK_TIMEOUT
    freed, later, errors = git_repack(gitdir, roots, label, fresh["bytes"], timeout=timeout)
    result.removed_bytes = freed
    if later:
        result.skipped.append(later)
    result.failed.extend(errors)
    return result


def sweep_codex_refs_ask(ctx):
    """Снимки Codex с крупными файлами — только вопрос человеку (ask)."""
    for gitdir, roots, label in git_repos():
        if getattr(ctx, "out_of_time", lambda: False)():
            break
        target = os.path.join(gitdir, "refs", "codex")
        key = canonical(target)
        if ASK_PATHS is not None and key not in ASK_PATHS:
            continue
        if not wanted(target) or not has_codex_refs(gitdir):
            continue
        res = codex_heavy(gitdir)
        if not res or res["bytes"] < CODEX_ASK_MIN or not res["refs"]:
            continue
        refs = dict(res["refs"])
        if ASK_REFS is not None:
            refs = {n: o for n, o in refs.items() if ASK_REFS.get(n) == o}
            if not refs:
                continue
        try:
            # Ключ решения — сам .git (его inode): каталог refs/codex git сносит при pack-refs.
            MEASURED_IDENTITIES[key] = identity(os.lstat(gitdir))
        except OSError:
            continue
        dirs = [list(d) for d in res["dirs"]]
        names = _codex_dirs_text(dirs)
        yield Item("codex_refs_ask", "ask",
                   f"с вашего согласия: снимки Codex в {label} ({len(refs)} шт.) держат {fmt(res['bytes'])}"
                   f" крупных файлов ({names}) — удалить снимки, уплотнить git, дописать {names}"
                   f" в .git/info/exclude; рабочие файлы остаются",
                   res["bytes"], lambda g=gitdir, r=roots, n=label, rf=refs, d=dirs, k=key:
                       drop_codex_refs(ctx, g, r, n, rf, d, k),
                   target=target, key=key,
                   meta={"name": label, "refs": refs, "dirs": dirs, "count": len(refs),
                         "idle_s": int(ctx.now - res["newest"]) if res.get("newest") else None})


def sweep_git_repack_pending(ctx):
    """Отложенное уплотнение после удаления снимков Codex — согласие уже дано."""
    pending = _pending_repacks()
    if not pending:
        return
    procs = git_procs(ctx.live)
    cwds = process_cwds([pid for pid, _ in procs]) if procs else {}
    for gitdir, entry in sorted(pending.items()):
        if not wanted(gitdir) or not os.path.isdir(gitdir) or not git_dir_allowed(gitdir) \
                or git_common_dir(os.path.dirname(gitdir)) != gitdir:
            continue
        roots = [gitdir] + git_checkouts(gitdir)
        if git_busy(ctx.live, roots, procs, cwds):
            continue
        label = entry.get("label") or os.path.basename(os.path.dirname(gitdir))

        def act(g=gitdir, r=roots, n=label, b=int(entry.get("bytes") or 0)):
            if DRY_RUN:
                return None
            freed, later, errors = git_repack(g, r, n, b)
            if later:
                raise Skipped(later)
            return GroupResult(removed_bytes=freed, removed=1, failed=errors)
        yield Item("git_repack_pending", "safe",
                   f"{label}: отложенное уплотнение git после удаления снимков Codex (с вашего согласия)",
                   int(entry.get("bytes") or 0), act, approx=True, target=gitdir, key=gitdir)


def _own_tmp_dirs(parent):
    """Свои каталоги (не ссылки) прямо в parent, которые пускают оба ключа."""
    try:
        entries = list(os.scandir(parent))
    except OSError:
        return
    for e in sorted(entries, key=lambda e: e.name):
        try:
            st = e.stat(follow_symlinks=False)
        except OSError:
            continue
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
            continue
        if not permitted(e.path) or not second_key(e.path):
            continue
        yield e.path


def _tmp_children(ctx):
    """Свои каталоги верхнего уровня /private/tmp, не защищённые, не занятые."""
    for path in _own_tmp_dirs(SHARED_TMP):
        if ctx.live.busy(path) or ctx.live.cmd_mentions(path):
            continue   # идущая сборка с -derivedDataPath сюда
        yield path


def _build_runs_in(builds, folder):
    """Идёт сборка, чья рабочая папка внутри folder или чья команда его называет
    (в командах пишут /tmp/…). Рабочую папку не узнали — считаем, что здесь."""
    needles = [folder]
    if folder.startswith("/private/tmp/"):
        needles.append(folder[len("/private"):])
    for cmd, cwd in builds:
        if cwd is None or cwd == folder or cwd.startswith(folder + "/") or any(n in cmd for n in needles):
            return True
    return False


def _tmp_build_roots(ctx):
    """Корни сборок в /private/tmp: /private/tmp/<x> и /private/tmp/<x>/<y>.
    22.10 агент положил DerivedData в /private/tmp/x/dd, рядом — свои рабочие
    файлы; движок смотрел только /private/tmp/<x> и сборку не видел. У вложенного
    корня занятость меряется по нему самому: сессия, стоящая в /private/tmp/x
    (cwd) или держащая там свои файлы, сборке не помеха; идущая сборка из x — помеха.
    Корень сборки на глубине 1 внутрь не просматривается: его подпапки — части."""
    builds = None
    for top in _own_tmp_dirs(SHARED_TMP):
        if is_tmp_build_root(top):
            if not (ctx.live.busy(top) or ctx.live.cmd_mentions(top)):
                yield top
            continue
        for sub in _own_tmp_dirs(top):
            if not is_tmp_build_root(sub) or ctx.live.busy(sub) or ctx.live.cmd_mentions(sub):
                continue
            if builds is None:
                builds = spm_builds(ctx.live)
            if _build_runs_in(builds, top):
                continue
            yield sub


def tmp_builds_need(ctx):
    """Тишина, после которой сборка в /private/tmp уходит в deep: как у кэшей
    воркtree (cache_idle) — сутки; < 20 ГБ — 6 ч; < 8 ГБ или авария — 2 ч."""
    return max(getattr(ctx, "cache_idle", None) or cache_idle_after(getattr(ctx, "free_before", None)),
               RECENT_WRITE)


def tmp_build_pick(ctx, root, need):
    """(части к удалению, занятые части, тишина в секундах) или None. Тишина — по
    самим частям (обход каталогов по mtime, как у SwiftPM) и файлам корня
    (info.plist, workspace-state.json); остальное рядом с вложенным корнем не в счёт."""
    pick = spm_idle_parts(ctx.live, root, need, ctx.now)
    if not pick:
        return None
    parts, busy, newest = pick
    parts = [p for p in parts if permitted(p) and second_key(p)]
    return (parts, busy, ctx.now - newest) if parts else None


def remove_tmp_build_parts(ctx, root, parts):
    """План собирался минутами: могла стартовать сборка или ожить часть."""
    if not DRY_RUN:
        live = guard_live()
        if live.busy(root) or live.cmd_mentions(root):
            raise Skipped("сборку держит или называет живой процесс")
        top = os.path.dirname(root)
        if top != SHARED_TMP and _build_runs_in(spm_builds(live), top):
            raise Skipped("в папке сборки идёт сборка")
        fresh = spm_idle_parts(live, root, RECENT_WRITE, time.time())
        if fresh is None:
            raise Skipped("в сборке свежая запись или её не удалось проверить")
        parts = [p for p in parts if p in fresh[0]]
        if not parts:
            raise Skipped("части сборки заняты живым процессом")
    remove_each(ctx, parts)


def _tmp_build_desc(root, idle, busy):
    top = os.path.dirname(root)
    keep = "SourcePackages остаётся" if top == SHARED_TMP else f"остальное в {short(top)} остаётся"
    note = f"; {', '.join(os.path.basename(b) for b in busy)} занят — остаётся" if busy else ""
    return f"сборка во временной папке {short(root)} (не трогали {age(idle)}; {keep}{note})"


def sweep_tmp_builds(ctx):
    """Сборки, брошенные в /private/tmp: агенты собирают туда, чтобы не трогать
    общий DerivedData, и не убирают за собой (2026-10: 8 ГБ за 4 дня). Без
    записи сутки — safe; дольше tmp_builds_need (6 ч / 2 ч при нехватке места
    и в аварии) — deep. 22.10 при 4–5 ГБ свободного аварийная чистка раз за разом
    говорила «удалять нечего», пока сборка 776 МБ молчала 2+ ч: deep ждал 6 ч.
    Удаляются только пересобираемые части; перед удалением — последний взгляд."""
    need = min(tmp_builds_need(ctx), DAY)
    for root in _tmp_build_roots(ctx):
        pick = tmp_build_pick(ctx, root, need)
        if not pick:
            continue
        parts, busy, idle = pick
        tier = "safe" if idle >= DAY else "deep"
        if tier == "deep" and not ctx.deep:
            continue
        size = sum(du(p) for p in parts)
        if size < TMP_BUILD_MIN:
            continue
        yield Item("tmp_builds", tier, _tmp_build_desc(root, idle, busy), size,
                   lambda r=root, ps=parts: remove_tmp_build_parts(ctx, r, ps), key=root)


def sweep_tmp_builds_ask(ctx):
    """Сборка в /private/tmp, которая молчит меньше 6 ч, — с согласия и только
    когда места мало (< 12 ГБ). Удаляются те же пересобираемые части, что и в
    tmp_builds; хозяин, если вернётся, соберёт заново за несколько минут.
    Вопрос привязан к корню сборки (его inode) и к inode каждой части: 22.10
    вопрос не задавался никогда — du мерил только части, у корня не было
    отпечатка, и scan_decisions молча отбрасывал пункт."""
    need = ask_idle_after(getattr(ctx, "free_before", None), 6 * HOUR)
    if need >= 6 * HOUR:
        return   # места хватает — дождётся tmp_builds
    for root in _tmp_build_roots(ctx):
        if ASK_PATHS is not None and os.path.realpath(root) not in ASK_PATHS:
            continue
        pick = tmp_build_pick(ctx, root, need)
        if not pick:
            continue
        parts, busy, idle = pick
        if idle >= 6 * HOUR or (getattr(ctx, "deep", False) and idle >= tmp_builds_need(ctx)):
            continue   # это уже tmp_builds (6+ ч или deep при нехватке места) — без вопросов
        size = sum(du(p) for p in parts)
        if size < ASK_MIN:
            continue
        try:
            MEASURED_IDENTITIES[canonical(root)] = identity(os.lstat(root))
        except OSError:
            continue
        idents = {canonical(p): list(MEASURED_IDENTITIES[canonical(p)]) for p in parts
                  if canonical(p) in MEASURED_IDENTITIES}
        if len(idents) != len(parts):
            continue
        yield Item("tmp_builds_ask", "ask",
                   f"с вашего согласия: сборка во временной папке {short(root)} — не трогали {age(idle)},"
                   f" пересоберётся", size, lambda r=root, ps=parts: remove_tmp_build_parts(ctx, r, ps),
                   target=root, key=root, meta={"idle_s": int(idle), "parts": idents})


class _ModuleView:
    """Этот модуль как объект для pressure.py (тот принимает движок параметром): тесты грузят
    движок под другим именем, и sys.modules[__name__] там нет."""

    def __getattr__(self, name):
        try:
            return globals()[name]
        except KeyError:
            raise AttributeError(name) from None


def sweep_live_build_ask(ctx):
    """Простаивающие сборки живых владельцев — только с согласия (heuristics.ask_live_builds).
    Обычные правила их пропускают: владелец жив. Ниже ASK_LIVE_FREE_GB (8 ГБ) или в кризисе
    движок спрашивает человека, назвав владельца: задача Claude, процесс claude в папке, ветка.
    При «да» (ASK_PATHS) порог места не нужен, а свежесть и занятость проверяются заново."""
    import pressure
    mode = heuristic_mode("ask_live_builds", config())
    if mode == "off" or (mode == "shadow" and not getattr(ctx, "live_probe", False)):
        return
    me = _ModuleView()
    approving = ASK_PATHS is not None
    free = getattr(ctx, "ask_free", None)
    free = free if free is not None else getattr(ctx, "free_before", None)
    if not approving and not pressure.ask_due(me, free, getattr(ctx, "crisis", False)):
        return
    for cand, data, why in pressure.ask_candidates(me, ctx.live, ctx.now, only=ASK_PATHS):
        if why:
            if approving:
                ctx.skipped.append(f"{short(cand.root)}: {why}")
            continue
        size = sum(du(p) for p in cand.paths)
        if size < ASK_MIN and not approving:
            continue
        root = canonical(cand.root)
        try:
            MEASURED_IDENTITIES[root] = identity(os.lstat(root))
        except OSError:
            continue
        meta = {"idle_s": data["idle"], "owner": data["owner"], "kind": cand.kind,
                "text": pressure.ask_text(me, cand, data, size)}
        if cand.paths != [cand.root]:
            idents = {canonical(p): list(MEASURED_IDENTITIES[canonical(p)]) for p in cand.paths
                      if canonical(p) in MEASURED_IDENTITIES}
            if len(idents) != len(cand.paths):
                continue
            meta["parts"] = idents
        yield Item("live_build_ask", "ask",
                   f"с вашего согласия: сборка живой сессии {short(cand.root)} — не трогали {age(data['idle'])},"
                   f" владелец: {pressure.owner_text(me, data['owner'])}", size,
                   lambda c=cand: drop_live_build(ctx, c), target=root, key=root, meta=meta)


def drop_live_build(ctx, cand):
    """Человек сказал «да». Между вопросом и ответом сессия могла снова начать сборку."""
    import pressure
    if not DRY_RUN:
        why = pressure.ask_recheck(_ModuleView(), cand)
        if why:
            raise Skipped(why)
    if cand.paths == [cand.root]:
        remove(canonical(cand.root))
    else:
        remove_each(ctx, [canonical(p) for p in cand.paths])


def _special_inside(path, deadline):
    """Сокет, канал или устройство внутри — признак живого сервиса. None — не проверено."""
    stack = [path]
    while stack:
        if time.monotonic() > deadline:
            return None
        try:
            with os.scandir(stack.pop()) as it:
                for e in it:
                    st = e.stat(follow_symlinks=False)
                    if stat.S_ISSOCK(st.st_mode) or stat.S_ISFIFO(st.st_mode) or \
                            stat.S_ISCHR(st.st_mode) or stat.S_ISBLK(st.st_mode):
                        return True
                    if stat.S_ISDIR(st.st_mode):
                        stack.append(e.path)
        except OSError:
            return None
    return False


ASK_MIN = 500 * MB
ASK_PATHS = None   # clean --ask --ask-path: только эти папки (поимённое согласие)


def sweep_tmp_ask(ctx):
    """Крупные незнакомые папки в /private/tmp — только с согласия человека.
    Что это, движок не знает, поэтому сам не трогает: показывает в плане
    DiskPulse «Глубже…» (или `plan --ask`), удаляет после подтверждения.
    Условия: своя, не сборка, ≥ 500 МБ, сутки без записи, никем не занята, без
    сокетов и без git с несохранённой работой."""
    for root in _tmp_children(ctx):
        if ASK_PATHS is not None and os.path.realpath(root) not in ASK_PATHS:
            continue
        if is_tmp_build_root(root):
            continue   # это tmp_builds (а остаток с SourcePackages не трогается)
        if recently_written(root, window=DAY, limit=60000) is not False:
            continue
        size = du(root, timeout=30)
        if size < ASK_MIN:
            continue
        if _special_inside(root, time.monotonic() + 3) is not False:
            continue
        if unsaved_git_work(root):
            continue
        idle = ctx.now - newest_mtime(root)
        yield Item("tmp_ask", "ask",
                   f"с вашего согласия: временная папка {short(root)} — назначение неизвестно,"
                   f" не трогали {age(idle)}", size, lambda p=root: remove(p), target=root, key=root)


CACHES = H("Library/Caches")
CACHE_ASK_MIN = GB
CACHE_IDLE = 3 * DAY
# Кэши, которые уже ведут другие уборки или которые трогать нельзя.
CACHE_SKIP = {"Homebrew", "Google", "BraveSoftware", "Firefox", "go-build", "com.microsoft.VSCode.ShipIt",
              "CloudKit", "GeoServices", "FamilyCircle", "PassKit", "SiriTTS", "Metadata"}


def sweep_caches_ask(ctx):
    """Крупные незнакомые кэши приложений (~/Library/Caches/<приложение>) — только
    с согласия человека. По правилам Apple содержимое Caches приложение обязано
    пересоздать само, но движок этих приложений не знает, поэтому не удаляет
    без «да». Условия: своё, ≥ 1 ГБ, не обновлялось 3 дня, никем не открыто,
    без сокетов и git, не системное и не склад пакетов."""
    try:
        entries = sorted(os.scandir(CACHES), key=lambda e: e.name)
    except OSError:
        return
    known = _known_paths()
    for e in entries:
        p = os.path.realpath(e.path)
        if ASK_PATHS is not None and p not in ASK_PATHS:
            continue
        if e.name in CACHE_SKIP or e.name.startswith("com.apple.") or e.name.startswith("."):
            continue
        try:
            st = e.stat(follow_symlinks=False)
        except OSError:
            continue
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
            continue
        if any(k == p or k.startswith(p + "/") or p.startswith(k + "/") for k in known):
            continue   # склад SPM, Homebrew и прочее известное — не сюда
        if not permitted(p) or not second_key(p):
            continue
        if ctx.live.busy(p) or ctx.live.cmd_mentions(p):
            continue
        if recently_written(p, window=CACHE_IDLE, limit=60000) is not False:
            continue
        size = du(p, timeout=30)
        if size < CACHE_ASK_MIN:
            continue
        if _special_inside(p, time.monotonic() + 3) is not False:
            continue
        idle = ctx.now - newest_mtime(p)
        yield Item("caches_ask", "ask",
                   f"с вашего согласия: кэш {e.name} — движку незнакомый, не обновлялся {age(idle)}",
                   size, lambda p=p: remove(p), target=p, key=p)



# --- Скрытые кэши -------------------------------------------------------------
# То, что человек сам не найдёт и одной кнопкой не уберёт: кэши движка Chromium
# внутри Application Support (Claude, VS Code, Notion, Figma, Slack, браузеры —
# все Electron-приложения), остатки автообновлений, старые логи и отчёты о
# сбоях, прошивки iPhone, установщики в Загрузках, бэкапы устройств, модели ИИ.
#
# Открытые программы не трогаются и закрыть их не предлагается: если программа
# открыта, ею пользуются. Её кэш подождёт, пока она закрыта.

APP_SUPPORT = H("Library/Application Support")
# Подпапки профиля Chromium/Electron, которые движок пересоздаёт сам: HTTP-кэш,
# байткод JS/wasm, шейдеры GPU. Service Worker / CacheStorage / IndexedDB /
# Local Storage сюда не входят: там бывают офлайн-данные и входы в аккаунты.
CHROMIUM_CACHE_NAMES = ("Cache", "Code Cache", "GPUCache", "DawnCache", "DawnGraphiteCache",
                        "DawnWebGPUCache", "GrShaderCache", "ShaderCache")
# Профиль Chromium узнаётся по соседям кэша: без них папка «Cache» — чужая.
CHROMIUM_PROFILE_MARKERS = {"Preferences", "Local State", "Cookies", "Network", "Local Storage",
                            "Session Storage", "IndexedDB", "Service Worker", "TransportSecurity"}
APP_CACHE_DEPTH = 4          # <app>/<…>/<…>/<…>/Cache: Partitions/<name>/Cache, Profile/v39/Cache
APP_CACHE_IDLE = HOUR        # кэш, тронутый за час, не берём: программа могла только что закрыться
APP_CACHE_MIN = 30 * MB      # меньше на приложение — не шуметь в плане
APP_SKIP = {"diskcare", "DiskPulse", "MobileSync", "CrashReporter"}   # + TCC_NAMES (ниже, у discover)


def chromium_cache(path):
    """Папка — кэш движка Chromium (по содержимому и соседям), а не данные."""
    name = os.path.basename(path)
    if name not in CHROMIUM_CACHE_NAMES or os.path.islink(path) or not os.path.isdir(path):
        return False
    try:
        names = set(os.listdir(path))
        siblings = set(os.listdir(os.path.dirname(path)))
    except OSError:
        return False
    if not names or ".git" in names or not (siblings & CHROMIUM_PROFILE_MARKERS):
        return False
    if name == "Code Cache":
        return names <= {"js", "wasm", "webui_js"}
    if "Cache_Data" in names and names <= {"Cache_Data", "No_Vary_Search"}:
        return True   # No_Vary_Search — индекс того же HTTP-кэша (Chromium ≥ 128)
    # blockfile (index + data_N + f_*) или simple cache (index + index-dir + хэши)
    return "index" in names and bool(names & {"data_0", "index-dir"})


def _singleton_alive(folder, live):
    """Chromium держит в профиле ссылку SingletonLock → «хост-pid», пока запущен.
    Ссылка после падения указывает на мёртвый pid. Не разобрать — считаем живым."""
    lock = os.path.join(folder, "SingletonLock")
    if not os.path.lexists(lock):
        return False
    try:
        pid = int(os.readlink(lock).rsplit("-", 1)[1])
    except (OSError, ValueError, IndexError):
        return True
    return not live.ps_ok or pid in live.by_pid


def app_open(app_root, live, inner=()):
    """Программа, чьи это данные, сейчас открыта (или проверить не удалось)."""
    if live.busy(app_root) or live.cmd_mentions(app_root):
        return True
    return any(_singleton_alive(d, live) for d in (app_root, *inner))


def _app_caches(app_root):
    """Кэши Chromium внутри папки приложения, не глубже APP_CACHE_DEPTH."""
    out, stack = [], [(app_root, 0)]
    while stack:
        cur, depth = stack.pop()
        try:
            entries = list(os.scandir(cur))
        except OSError:
            continue
        for e in entries:
            if not e.is_dir(follow_symlinks=False) or e.name == ".git":
                continue
            if e.name in CHROMIUM_CACHE_NAMES:
                if chromium_cache(e.path):
                    out.append(e.path)
                continue   # внутрь кэша не спускаемся
            if depth + 1 < APP_CACHE_DEPTH:
                stack.append((e.path, depth + 1))
    return sorted(out)


def _drop_app_caches(ctx, app_root, paths):
    live = guard_live(fresh=True)
    if app_open(app_root, live, {os.path.dirname(p) for p in paths}):
        raise Skipped("программа открыта — её кэш подождёт")
    remove_each(ctx, [p for p in paths if chromium_cache(p)])


def sweep_app_support_caches(ctx):
    """Кэши Chromium/Electron в ~/Library/Application Support закрытых программ.
    2026-10: 2,5 ГБ на одной машине (Claude, VS Code, Figma, Antigravity, браузеры),
    которых не видели ни уборка, ни discover («данные приложения — не трогаем»).
    Программа пересоздаёт их при запуске; первый запуск чуть медленнее."""
    try:
        apps = sorted(os.scandir(APP_SUPPORT), key=lambda e: e.name)
    except OSError:
        return
    for app in apps:
        if app.name in APP_SKIP or app.name in TCC_NAMES or app.name.startswith(("com.apple.", ".")):
            continue
        if not app.is_dir(follow_symlinks=False) or not wanted(app.path):
            continue
        if ctx.live.busy(app.path) or ctx.live.cmd_mentions(app.path):
            continue   # открыта (app_open сказал бы то же) — не обходить её папку зря: у Chrome это тысячи каталогов
        caches = _app_caches(app.path)
        caches = [c for c in caches if permitted(c) and second_key(c)]   # wanted(): ключ — папка приложения
        if not caches:
            continue
        if app_open(app.path, ctx.live, {os.path.dirname(c) for c in caches}):
            continue   # открыта — молча ждём, закрыть не предлагаем
        idle = [c for c in caches if ctx.now - newest_mtime(c) > APP_CACHE_IDLE]
        sized = [(c, du(c, timeout=60)) for c in idle]
        sized = [(c, b) for c, b in sized if b > MB]
        total = sum(b for _, b in sized)
        if total < APP_CACHE_MIN:
            continue
        kinds = sorted({os.path.basename(c) for c, _ in sized})
        yield Item("app_support_caches", "safe",
                   f"кэш программы {app.name} ({', '.join(kinds)}) — программа закрыта, пересоздаст сама",
                   total, lambda r=app.path, ps=[c for c, _ in sized]: _drop_app_caches(ctx, r, ps),
                   key=canonical(app.path))


# Остатки автообновлений: Squirrel.Mac (Electron) кладёт скачанное обновление в
# ~/Library/Caches/<bundle>.ShipIt, electron-updater — в ~/Library/Caches/<app>-updater
# (pending/update.zip). После установки или отказа файлы остаются; если удалить
# до установки — программа скачает обновление заново.
UPDATER_RX = re.compile(r"(?i)(\.ShipIt|-updater)$")
UPDATER_IDLE = 2 * DAY
UPDATER_MIN = 20 * MB


def sweep_updater_leftovers(ctx):
    try:
        entries = sorted(os.scandir(CACHES), key=lambda e: e.name)
    except OSError:
        return
    for e in entries:
        if not UPDATER_RX.search(e.name) or e.name in CACHE_SKIP or e.name.startswith("com.apple."):
            continue
        p = e.path
        if not e.is_dir(follow_symlinks=False) or not wanted(p) or not permitted(p) or not second_key(p):
            continue
        if ctx.live.busy(p) or ctx.live.cmd_mentions(p) or ctx.live.cmd_matches(r"(?i)ShipIt"):
            continue   # идёт установка обновления
        if ctx.now - newest_mtime(p) < UPDATER_IDLE:
            continue
        size = du(p, timeout=30)
        if size >= UPDATER_MIN:
            yield Item("updater_leftovers", "safe",
                       f"остатки автообновления {e.name} (не менялись {age(ctx.now - newest_mtime(p))})",
                       size, lambda p=p: remove(p), key=p)


# Старые логи и отчёты о сбоях в ~/Library/Logs. Свои журналы защищены (PROTECTED_RE).
LOGS_DIR = H("Library/Logs")
LOG_AGE = 30 * DAY
LOG_MIN = 20 * MB
LOG_DEPTH = 3


def _is_log_file(name):
    low = name.lower()
    return any(low.endswith("." + x) for x in LOG_EXTS) or ".log." in low


def sweep_old_logs(ctx):
    if not os.path.isdir(LOGS_DIR) or not wanted(LOGS_DIR):
        return
    members, total = [], 0
    base = LOGS_DIR.count("/")
    for cur, dirs, files in os.walk(LOGS_DIR):
        if cur.count("/") - base >= LOG_DEPTH:
            dirs[:] = []
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for f in files:
            if not _is_log_file(f):
                continue
            p = os.path.join(cur, f)
            try:
                st = os.lstat(p)
            except OSError:
                continue
            # Дешёвые проверки (возраст, тип, владелец) — до регулярных выражений правил:
            # свежих логов тысячи, а старых, которым правила вообще нужны, — единицы.
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or ctx.now - st.st_mtime < LOG_AGE:
                continue
            if not permitted(p) or not second_key(p):   # ключ пункта — LOGS_DIR
                continue
            if ctx.live.busy(p):
                continue
            MEASURED_IDENTITIES[canonical(p)] = identity(st)
            members.append((p, st.st_blocks * 512))
            total += st.st_blocks * 512
    if total >= LOG_MIN:
        yield Item("old_logs", "safe", f"логи и отчёты о сбоях старше {LOG_AGE // DAY} дней: {len(members)} файлов",
                   total, lambda ms=members: remove_group(ms), key=LOGS_DIR)


# Единый журнал (unified log) внутри симулятора: data/var/db/diagnostics/**/*.tracev3.
# Долго запущенный симулятор набрал там 2,4 ГБ (2026-10), а прежние уборки трогали
# устройство только целиком. Старый .tracev3 logd симулятора больше не пишет и не
# держит — его удаление не останавливает ни симулятор, ни приложение. Поэтому safe и
# для загруженных устройств: только *.tracev3 старше часа, не открытые никем (один
# lsof +D на устройство — lsof на каждый файл шёл бы десятки минут). Само устройство,
# всё вне diagnostics и /Library/Developer/CoreSimulator/Caches не трогаются.
SIM_LOG_AGE = HOUR
SIM_LOG_MIN = 50 * MB
SIM_LOG_SUBDIR = "data/var/db/diagnostics"
SIM_LOG_LSOF_TIMEOUT = 120


def open_files_under(directory, timeout=SIM_LOG_LSOF_TIMEOUT, runner=None):
    """Открытые файлы под directory одним `lsof +D` — множество путей или None,
    если lsof не ответил или ответил ошибкой (тогда ничего не удаляем). Код 1 без
    вывода и без ошибки — «ничего не открыто»; код 1 с выводом — снимок полный
    (lsof так выходит, если до чужого процесса не достучался)."""
    runner = runner or (lambda: subprocess.run(
        ["lsof", "-n", "-w", "+D", directory, "-Fn"], capture_output=True, text=True, timeout=timeout))
    try:
        r = runner()
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode not in (0, 1):
        return None
    if not r.stdout and (r.returncode != 1 or (r.stderr or "").strip()):
        return None
    return {os.path.realpath(line[1:]) for line in r.stdout.splitlines() if line.startswith("n/")}


def sim_log_dirs():
    """[(udid, каталог diagnostics)] — только настоящие каталоги, без ссылок по пути."""
    out = []
    for diag in sorted(glob.glob(os.path.join(SIM_DEVICES, "*", SIM_LOG_SUBDIR))):
        if os.path.realpath(diag) != diag or not os.path.isdir(diag):
            continue
        out.append((os.path.basename(diag[:-len(SIM_LOG_SUBDIR) - 1]), diag))
    return out


def _sim_log_files(diag, now, held):
    """[(путь, байты)] старых закрытых *.tracev3 под diag."""
    members = []
    for cur, dirs, files in os.walk(diag):
        for f in files:
            if not f.endswith(".tracev3"):
                continue
            fp = os.path.join(cur, f)
            if fp in held or not permitted(fp) or not second_key(fp):
                continue
            try:
                st = os.lstat(fp)
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or now - st.st_mtime < SIM_LOG_AGE:
                continue
            members.append((fp, st.st_blocks * 512, st))
    return members


def _sim_name(udid):
    try:
        with open(os.path.join(SIM_DEVICES, udid, "device.plist"), "rb") as fh:
            name = plistlib.load(fh).get("name")
        return name if isinstance(name, str) and name else udid[:8]
    except Exception:
        return udid[:8]


def sweep_sim_logs(ctx):
    for udid, diag in sim_log_dirs():
        if not wanted(diag):
            continue
        held = open_files_under(diag)
        if held is None:
            ctx.skipped.append(f"журналы симулятора {udid[:8]}: lsof не ответил")
            continue
        members = [m for m in _sim_log_files(diag, ctx.now, held) if not ctx.live.busy(m[0])]
        total = sum(m[1] for m in members)
        if total < SIM_LOG_MIN:
            continue
        for fp, _size, st in members:
            MEASURED_IDENTITIES[canonical(fp)] = identity(st)

        def clean_logs(d=diag, ms=[(m[0], m[1]) for m in members]):
            if DRY_RUN:
                return remove_group(ms)
            fresh = open_files_under(d)   # прямо перед удалением — заново, один раз
            if fresh is None:
                raise Skipped("lsof не ответил — открытые журналы не проверить")
            return remove_group([m for m in ms if m[0] not in fresh])
        yield Item("sim_logs", "safe",
                   f"журналы симулятора «{_sim_name(udid)}» старше часа: {len(members)} файлов .tracev3",
                   total, clean_logs, key=diag)


# Прошивки iPhone/iPad, скачанные Finder: 5–8 ГБ каждая, Finder скачает снова
# при следующем обновлении устройства.
FIRMWARE_GLOB = H("Library/iTunes/*Software Updates/*.ipsw")
FIRMWARE_IDLE = 7 * DAY
# Символы устройств других платформ — как iOS в tool_caches: две свежие версии остаются.
DEVICE_SUPPORT_OTHER = [H(f"Library/Developer/Xcode/{p} DeviceSupport") for p in ("watchOS", "tvOS", "visionOS")]


def sweep_firmware(ctx):
    for p in sorted(glob.glob(FIRMWARE_GLOB)):
        if not wanted(p) or not permitted(p) or not second_key(p) or ctx.live.busy(p):
            continue
        try:
            st = os.lstat(p)
        except OSError:
            continue
        if stat.S_ISREG(st.st_mode) and ctx.now - st.st_mtime > FIRMWARE_IDLE:
            yield Item("firmware", "safe", f"прошивка устройства {os.path.basename(p)} — Finder скачает снова",
                       du(p), lambda p=p: remove(p), key=p)
    for root in DEVICE_SUPPORT_OTHER:
        if not os.path.isdir(root):
            continue
        vers = sorted((os.path.join(root, v) for v in os.listdir(root)), key=newest_mtime, reverse=True)
        for v in vers[2:]:
            if wanted(v) and not ctx.live.busy(v):
                yield Item("firmware", "safe", f"символы старой {os.path.basename(root).split()[0]} {os.path.basename(v)}",
                           du(v), lambda p=v: remove(p), key=v)


# --- Скрытое, но ценное: только с согласия ------------------------------------
# Загрузки и бэкапы охраняет macOS (TCC): читать их можно только по действию
# человека («Глубже…», plan/clean/audit), не из фона — иначе launchd-агент
# получит системный запрос доступа. Флаг "tcc" у SWEEPS.
TCC_OK_MODES = {"app", "plan", "clean", "audit"}
DOWNLOADS = H("Downloads")
INSTALLER_EXTS = (".dmg", ".pkg", ".mpkg", ".zip", ".xip", ".iso", ".ipsw")
INSTALLER_AGE = 30 * DAY
INSTALLER_MIN = 20 * MB


def sweep_downloads_ask(ctx):
    """Установщики и архивы в корне Загрузок старше 30 дней. Только с согласия:
    это файлы человека, хотя обычно программа из них давно установлена."""
    try:
        entries = sorted(os.scandir(DOWNLOADS), key=lambda e: e.name)
    except OSError:
        return
    for e in entries:
        if not e.name.lower().endswith(INSTALLER_EXTS) or e.name.startswith("."):
            continue
        p = e.path
        if not wanted(p) or not permitted(p) or not second_key(p):
            continue
        try:
            st = os.lstat(p)
        except OSError:
            continue
        old = ctx.now - max(st.st_mtime, getattr(st, "st_birthtime", 0) or 0)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or old < INSTALLER_AGE:
            continue
        if st.st_blocks * 512 < INSTALLER_MIN or ctx.live.busy(p) or ctx.live.cmd_mentions(p):
            continue   # открыт или подключён (образ держит diskimages-helper)
        yield Item("downloads_ask", "ask",
                   f"с вашего согласия: установщик {e.name} в Загрузках, лежит {age(old)}",
                   st.st_blocks * 512, lambda p=p: remove(p), target=p, key=p)


MOBILE_BACKUPS = H("Library/Application Support/MobileSync/Backup")
BACKUP_AGE = 180 * DAY


def _backup_info(path):
    """(имя устройства, время последнего бэкапа) из Info.plist или (None, None)."""
    try:
        import plistlib
        with open(os.path.join(path, "Info.plist"), "rb") as fh:
            info = plistlib.load(fh)
    except Exception:
        return None, None
    when = info.get("Last Backup Date")
    ts = when.timestamp() if hasattr(when, "timestamp") else None
    return info.get("Device Name") or info.get("Display Name"), ts


def sweep_iphone_backups_ask(ctx):
    """Бэкапы iPhone/iPad старше полугода. Только с согласия: удаление необратимо,
    а другой копии может не быть. Без «Полного доступа к диску» папка не читается —
    тогда просто ничего не находим."""
    try:
        entries = sorted(os.scandir(MOBILE_BACKUPS), key=lambda e: e.name)
    except OSError:
        return
    for e in entries:
        p = e.path
        if not e.is_dir(follow_symlinks=False) or not wanted(p) or not permitted(p) or not second_key(p):
            continue
        name, ts = _backup_info(p)
        if ts is None or ctx.now - ts < BACKUP_AGE or ctx.live.busy(p) or ctx.live.cmd_matches(r"AppleMobileBackup"):
            continue
        yield Item("iphone_backups_ask", "ask",
                   f"с вашего согласия: резервная копия устройства «{name or e.name[:8]}» от"
                   f" {dt.datetime.fromtimestamp(ts).strftime('%d.%m.%Y')} — удаляется навсегда",
                   du(p, timeout=120), lambda p=p: remove(p), target=p, key=p)


# Модели ИИ: гигабайты, скачиваются заново при следующем использовании (сеть,
# время). По mtime не видно, пользуются ли моделью, поэтому только с согласия.
HF_HUB = H(".cache/huggingface/hub")
LM_STUDIO_MODELS = [H(".lmstudio/models"), H(".cache/lm-studio/models")]
MODEL_MIN = 300 * MB
MODEL_IDLE = 30 * DAY


def sweep_ai_models_ask(ctx):
    found = []
    if os.path.isdir(HF_HUB):
        found += [(p, "Hugging Face") for p in sorted(glob.glob(os.path.join(HF_HUB, "models--*")) +
                                                   glob.glob(os.path.join(HF_HUB, "datasets--*")))]
    for root in LM_STUDIO_MODELS:
        found += [(p, "LM Studio") for p in sorted(glob.glob(os.path.join(root, "*", "*")))]
    for p, owner in found:
        if not os.path.isdir(p) or os.path.islink(p) or not wanted(p) or not permitted(p) or not second_key(p):
            continue
        if ctx.live.busy(p) or ctx.live.cmd_mentions(p):
            continue   # модель загружена в память (lsof видит отображённые файлы)
        idle = ctx.now - newest_mtime(p)
        if idle < MODEL_IDLE:
            continue
        size = du(p, timeout=60)
        if size < MODEL_MIN:
            continue
        label = os.path.basename(p).split("--", 1)[-1].replace("--", "/") if owner == "Hugging Face" \
            else os.path.relpath(p, os.path.dirname(os.path.dirname(p)))
        yield Item("ai_models_ask", "ask",
                   f"с вашего согласия: модель {owner} {label} (скачана {age(idle)} назад; скачается заново"
                   f" при следующем использовании)", size, lambda p=p: remove(p), target=p, key=p)


# Движки prisma: по версии на каждый когда-либо установленный @prisma/client.
PRISMA_ENGINES = H(".cache/prisma/master")
PRISMA_IDLE = 14 * DAY


def prisma_items(ctx):
    if not os.path.isdir(PRISMA_ENGINES):
        return
    vers = sorted((os.path.join(PRISMA_ENGINES, v) for v in os.listdir(PRISMA_ENGINES)), key=newest_mtime,
                  reverse=True)
    for v in vers[1:]:   # самая свежая версия остаётся всегда
        if not os.path.isdir(v) or os.path.islink(v) or not wanted(v) or ctx.live.busy(v) \
                or ctx.live.cmd_mentions(os.path.basename(v)) or ctx.now - newest_mtime(v) < PRISMA_IDLE:
            continue
        size = du(v, timeout=30)
        if size > 20 * MB:
            yield Item("tool_caches", "safe", f"старый движок prisma {os.path.basename(v)[:10]}",
                       size, lambda p=v: remove(p), key=v)


# Порядок = порядок исполнения. В --emergency сначала самое крупное и быстрое.
SWEEPS = [
    ("app_caches",        "safe", cache_items,             set()),
    # имя,              уровень, функция,               флаги
    ("jobs_tmp",          "safe", sweep_jobs_tmp,          set()),
    ("sign_clones",       "safe", sweep_sign_clones,       set()),
    ("tmp_builds",        "safe", sweep_tmp_builds,        set()),   # deep-пункты внутри
    ("derived_orphans",   "safe", sweep_derived_orphans,   set()),
    ("pif",               "safe", sweep_pif,               set()),
    ("module_cache",      "safe", sweep_module_cache,      set()),
    ("docker",            "safe", sweep_docker,            set()),
    ("coredevice_deltas", "safe", sweep_coredevice_deltas, {"containers"}),
    ("tool_caches",       "safe", sweep_tool_caches,       set()),
    ("app_support_caches", "safe", sweep_app_support_caches, set()),
    ("updater_leftovers", "safe", sweep_updater_leftovers, set()),
    ("old_logs",          "safe", sweep_old_logs,          set()),
    ("sim_logs",          "safe", sweep_sim_logs,          set()),
    ("firmware",          "safe", sweep_firmware,          set()),
    ("git_pack_garbage",  "safe", sweep_git_pack_garbage,  set()),
    ("git_repack_pending", "safe", sweep_git_repack_pending, set()),
    ("pkg_prune",         "safe", sweep_pkg_prune,         {"slow"}),
    ("derived_idle",      "deep", sweep_derived_idle,      set()),
    ("sims",              "deep", sweep_sims,              set()),
    ("worktree_caches",   "deep", sweep_worktree_caches,   {"costly"}),
    ("spm_builds_idle",   "deep", sweep_spm_builds_idle,   set()),
    ("nsird",             "safe", sweep_nsird,             {"long"}),
    ("tmp_ask",           "ask",  sweep_tmp_ask,           set()),
    ("caches_ask",        "ask",  sweep_caches_ask,        set()),
    ("derived_ask",       "ask",  sweep_derived_ask,       set()),
    ("sims_ask",          "ask",  sweep_sims_ask,          set()),
    ("worktree_ask",      "ask",  sweep_worktree_ask,      {"costly"}),
    ("jobs_cache_ask",    "ask",  sweep_jobs_cache_ask,    set()),
    ("jobs_tmp_ask",      "ask",  sweep_jobs_tmp_ask,      set()),
    ("tmp_builds_ask",    "ask",  sweep_tmp_builds_ask,    set()),
    ("live_build_ask",    "ask",  lambda ctx: sweep_live_build_ask(ctx), set()),
    ("downloads_ask",     "ask",  sweep_downloads_ask,     {"tcc"}),
    ("iphone_backups_ask", "ask", sweep_iphone_backups_ask, {"tcc"}),
    ("ai_models_ask",     "ask",  sweep_ai_models_ask,     set()),
    ("codex_refs_ask",    "ask",  sweep_codex_refs_ask,    {"costly"}),
    # Подтверждённое в окне «Неактивные сессии» (session --approve): пункты собирает
    # session_action после проверок и бэкапа; без него уборка пуста.
    ("session_act",       "ask",  lambda ctx: sweep_session_act(ctx), set()),
]
EMERGENCY_ORDER = ["jobs_tmp", "git_pack_garbage", "sign_clones", "tmp_builds", "derived_orphans", "sims", "derived_idle", "pif",
                   "docker", "coredevice_deltas", "spm_builds_idle", "app_support_caches", "firmware",
                   "worktree_caches", "module_cache", "tool_caches", "updater_leftovers", "old_logs", "sim_logs", "nsird"]


SWEEP_THREADS = 6   # уборки одновременно по кнопке (ctx.parallel); фон — по одной
# По кнопке — первыми в очередь потоков: самые долгие (замер 2026-10), чтобы не
# стартовать последними и не растягивать план. На порядок пунктов не влияет.
SWEEP_FIRST = ("derived_ask", "app_support_caches", "caches_ask", "old_logs", "tmp_builds_ask", "tool_caches")


def collect(ctx, only=None, skip=None, quiet=False):
    if not ctx.live.ps_ok or not ctx.live.lsof_ok:
        ctx.failed.append(ctx.live.unchecked_reason())
        return []
    items = []
    order = SWEEPS
    if ctx.emergency:
        rank = {n: i for i, n in enumerate(EMERGENCY_ORDER)}
        order = sorted(SWEEPS, key=lambda s: rank.get(s[0], 99))
    elif ctx.deadline is not None:
        # С бюджетом времени дорогие проходы (git по десяткам воркtree) — последними:
        # если бюджет кончится, потеряются они, а не дешёвые пункты.
        order = sorted(SWEEPS, key=lambda s: "costly" in s[3])
    chosen = []
    for name, tier, func, flags in order:
        if only and name not in only:
            continue
        if skip and name in skip:
            continue
        if tier == "deep" and not ctx.deep:
            continue
        if tier == "ask" and not ctx.ask:
            continue
        if "slow" in flags and (ctx.mode in ("hook", "scheduled", "watch", "app") or ctx.emergency):
            continue   # brew/pnpm/uv идут минутами — не в хуке, не в фоне, не по кнопке, не в аварии
        if "containers" in flags and ctx.mode in ("scheduled", "watch", "app"):
            continue   # launchd/DiskPulse получили бы запрос TCC на чужой контейнер
        if "tcc" in flags and ctx.mode not in TCC_OK_MODES:
            continue   # Загрузки и бэкапы — только по действию человека, не из фона
        chosen.append((name, func))
    late = []

    def one(name, func):
        """Пункты одной уборки; None — не начата: бюджет кончился до её старта."""
        if ctx.out_of_time():
            late.append(name)
            return None
        got = []
        try:
            for item in func(ctx):
                got.append(item)
        except Exception as exc:  # одна сломанная уборка не должна срывать остальные
            ctx.failed.append(f"{name}: не удалось построить план")
            if not quiet:
                print(f"  ! уборка {name} упала при планировании: {exc}", file=sys.stderr)
        return got

    if getattr(ctx, "parallel", False) and len(chosen) > 1:
        # По кнопке человек ждёт: уборки почти всё время ждут диск и du/git/lsof,
        # поэтому идут одновременно (замер 2026-10: 10 с подряд → время самой
        # долгой). Пункты складываются в порядке SWEEPS — план тот же, что подряд.
        first = {n: i for i, n in enumerate(SWEEP_FIRST)}
        start = sorted(range(len(chosen)), key=lambda i: first.get(chosen[i][0], len(first)))
        with ThreadPoolExecutor(max_workers=SWEEP_THREADS) as pool:
            futures = {i: pool.submit(one, *chosen[i]) for i in start}
            results = [futures[i].result() for i in range(len(chosen))]
    else:
        results = []   # фон, хук, авария — подряд: не мешать работе, в аварии важен порядок
        for name, func in chosen:
            got = one(name, func)
            if got is None:
                break
            results.append(got)
    for got in results:
        items.extend(got or [])
    if late:
        ctx.skipped.append("План неполный: исчерпан бюджет времени")
    try:
        save_probes()
    except Exception:
        pass   # кэш проверок — только ускорение
    # Что уже убирается без вопросов (сборка, просидевшая сутки, в deep), не спрашивать.
    taken = {canonical(i.target) for i in items if i.tier != "ask" and i.target}
    items = [i for i in items if not (i.tier == "ask" and i.target and canonical(i.target) in taken)]
    return order_items(items, ctx.emergency)


def print_plan(items, ctx):
    total = {"safe": 0, "deep": 0, "ask": 0}
    for tier, title in (("ask", "С СОГЛАСИЯ — назначение неизвестно, удаляется навсегда; сами не удаляются"),
                        ("safe", "SAFE — мусор и кэши, пересоздаются сами"),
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
          f" (deep {'включён' if ctx.deep else 'выключен; включается отдельно'})"
          + (f", с согласия ≈ {fmt(total['ask'])}" if total["ask"] else ""))
    print("Оценка по du: клоны APFS (cp -c) считаются дважды — фактический итог смотреть по df.")


REBUILD = {"safe": "Кэш пересоздаётся",
           "deep": "Полная пересборка или повторная установка",
           "ask": "Не пересоздаётся: удаляется навсегда — проверьте путь"}


def plan_summary(ctx, items):
    ask = sum(i.size for i in items if i.tier == "ask")
    return {
        "updated_epoch": time.time(), "deep": ctx.deep,
        "safe_bytes": sum(i.size for i in items if i.tier == "safe"),
        # Пункты «с согласия» входят в deep_bytes: DiskPulse показывает safe + deep.
        "deep_bytes": sum(i.size for i in items if i.tier == "deep") + ask,
        "ask_bytes": ask,
        "items": [{"sweep": i.sweep, "tier": i.tier, "description": i.desc, "key": i.key,
                   "bytes": i.size, "approximate": i.approx, "rebuild": REBUILD.get(i.tier, REBUILD["deep"])}
                  for i in items],
        "skipped": ctx.skipped, "failed": ctx.failed,
    }


def consume_plan(plan_id, request, selection=None):
    plan = _read_json(os.path.join(STATE_DIR, "pending-plan.json"), {})
    if plan.get("id") != plan_id or plan.get("config") != CFG or plan.get("request") != request or \
            not 0 <= time.time() - plan.get("updated_epoch", 0) <= 120:
        raise Refused("План устарел или изменился — выполните проверку снова")
    if selection is not None:
        try:
            indices = {int(value) for value in selection.split(",")}
        except ValueError:
            raise Refused("Неверный выбор пунктов очистки") from None
        items = plan["items"]
        if not indices or min(indices) < 0 or max(indices) >= len(items):
            raise Refused("Выбранные пункты отсутствуют в плане очистки")
        plan["items"] = [item for index, item in enumerate(items) if index in indices]
    os.unlink(os.path.join(STATE_DIR, "pending-plan.json"))
    return plan


def collect_approved(ctx, approved_plan, only=None, skip=None, quiet=False):
    """Пункты подтверждённого плана — без полного прохода заново. Проходят только
    уборки, у которых в плане есть пункты, и внутри них — только пути, ведущие к
    ключам плана (wanted). Каждый пункт затем, как и раньше, проходит
    filter_approved, сверку inode и last_look перед удалением."""
    global APPROVED_KEYS
    entries = approved_plan.get("items") or []
    sweeps = {e.get("sweep") for e in entries if e.get("sweep")}
    if only:
        sweeps &= set(only)
    if not sweeps:
        return []
    keys = [e.get("key") for e in entries]
    if all(isinstance(k, str) and k for k in keys):   # старые планы без ключей — без сужения
        APPROVED_KEYS = {canonical(k) if k.startswith("/") else k for k in keys}
    try:
        return collect(ctx, only=sweeps, skip=skip, quiet=quiet)
    finally:
        APPROVED_KEYS = None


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
    append_json_record(LOG, {
        "ts": dt.datetime.now().isoformat(timespec="seconds"),
        "mode": ctx.mode, "emergency": ctx.emergency, "deep": ctx.deep,
        "free_before": ctx.free_before, "free_after": free_after, "sweeps": results,
    })


def _block(ctx, item, reason):
    """Пункт плана есть, но проверки не дали его удалить: это не «мусора нет»."""
    if not isinstance(getattr(ctx, "blocked", None), list):
        ctx.blocked = []
    ctx.blocked.append({"sweep": item.sweep, "tier": item.tier, "description": item.desc,
                        "bytes": int(item.size or 0), "reason": str(reason)[:200],
                        "path": item.key if isinstance(item.key, str) and item.key.startswith("/") else None})


def apply_items(ctx, items, quiet=False):
    results = {}
    ctx.completed_items = 0
    if not isinstance(getattr(ctx, "blocked", None), list):
        ctx.blocked = []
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
        REMOVED_NOW.clear()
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
            _block(ctx, i, exc)
            if not quiet:
                print(f"  ⏸ пропущено, {exc}: {i.desc}")
        except Refused as exc:
            ok = False
            ctx.skipped.append(i.desc + ": отказ правил безопасности")
            _block(ctx, i, "отказ правил безопасности")
            if not quiet:
                print(f"  ✗ отказ белого списка: {short(str(exc))}")
        except Exception as exc:
            ok = False
            ctx.failed.append(i.desc + ": " + str(exc))
            if not quiet:
                print(f"  ✗ {i.desc}: {exc}")
        if ok and not DRY_RUN:
            journal(ctx, i, list(REMOVED_NOW), APPROVED_IDENTITIES is not None)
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

OFFER_MIN = GB
OFFER_EVERY = 6 * HOUR
OFFER_FRESH = DAY


def offers_from_sizes(sizes, now=None):
    """Данные «только с согласия» (ASK) крупнее OFFER_MIN — что предложить человеку."""
    items = [{"label": what, "path": short(path), "bytes": sizes.get(path) or 0, "how": how}
             for path, what, how in ASK if (sizes.get(path) or 0) >= OFFER_MIN]
    return {"ts": int(now or time.time()), "items": sorted(items, key=lambda i: -i["bytes"])}


def measure_offers(state, now, timeout=30):
    """Перемерить данные «только с согласия» (не чаще OFFER_EVERY). Только в
    интерактивных запусках: из launchd du по чужим контейнерам (Telegram, Docker)
    и по Загрузкам вызвал бы запрос доступа macOS."""
    if now - (state.get("offers") or {}).get("ts", 0) < OFFER_EVERY:
        return state.get("offers")
    sizes = {}
    for path, _what, _how in ASK:
        if os.path.exists(path):
            out = run(["du", "-skx", path], timeout=timeout, any_code=True)
            try:
                sizes[path] = int(out.split()[0]) * 1024 if out else 0
            except (IndexError, ValueError):
                sizes[path] = 0
    state["offers"] = offers_from_sizes(sizes, now)
    return state["offers"]


def fresh_offers(state, now=None):
    o = state.get("offers") or {}
    return o if o.get("items") and (now or time.time()) - o.get("ts", 0) <= OFFER_FRESH else None


ORPHAN_RX = re.compile("|".join([r"server\.py|http\.server|cloudflared|ngrok|"
                                  r"xcodebuild|vite|next dev|tsx watch|simctl"] +
                                 [re.escape(p) for p in CFG.get("orphan_patterns") or []
                                  if isinstance(p, str) and p]))


# --- Поиск неучтённого места -------------------------------------------------
#
# Белый список видит только то, что в нём записано. 2026-10 движок 35 раз за
# два часа ответил «мусора нет», пока 14 ГБ лежали в /private/tmp и в копиях
# Chrome. discover() только читает: обходит временные папки и кэши с бюджетом
# времени, пропускает известное (HOTSPOTS, уборки, защищённое) и другие тома
# (fskit-проекция симуляторов DeviceFS «весит» 70+ ГБ, но места не занимает) и
# называет крупное. Что с этим делать, решают уборки или человек.

DISCOVER_MIN = GB
# Каталоги Application Support, чтение которых macOS охраняет (TCC): не лезть.
TCC_NAMES = {"AddressBook", "CallHistoryDB", "CallHistoryTransactions", "com.apple.TCC",
             "Knowledge", "MobileSync", "FileProvider", "CloudDocs", "Safari", "Mail"}


def discover_roots(interactive):
    roots = [SHARED_TMP, SIGN_CLONES, _USER_VAR and os.path.join(_USER_VAR, "C"), TMPDIR,
             H("Library/Caches"), HOME]
    if interactive:   # из launchd — без Application Support: там охраняемое macOS
        roots.append(H("Library/Application Support"))
    return [r for r in roots if r and os.path.isdir(r)]


def _known_paths():
    known = [h[1] for h in HOTSPOTS] + [a[0] for a in ASK] + list(PROTECTED) + [
        DERIVED, SIM_DEVICES, JOBS, DELTAS, NSIRD_DIR, DOCKER_UPDATES, DEVICE_SUPPORT,
        H("Library/Developer"), H("Library/Containers"), H("Library/Group Containers"),
        os.path.join(SHARED_TMP, f"claude-{os.getuid()}")]
    return sorted({os.path.realpath(k) for k in known if k})


def _tree_bytes(path, dev, deadline):
    """(байты, полностью ли) — без выхода на другие тома и без симлинков."""
    total, stack, complete = 0, [path], True
    while stack:
        if time.monotonic() > deadline:
            return total, False
        try:
            with os.scandir(stack.pop()) as it:
                for e in it:
                    try:
                        st = e.stat(follow_symlinks=False)
                    except OSError:
                        complete = False
                        continue
                    if st.st_dev != dev:
                        continue
                    if stat.S_ISDIR(st.st_mode):
                        stack.append(e.path)
                    else:
                        total += st.st_blocks * 512
        except OSError:
            complete = False
    return total, complete


def classify(path):
    """(вид, подсказка): auto — уберёт уборка; ask — с согласия; unknown — решает человек."""
    real = os.path.realpath(path)
    if SIGN_CLONES and real.startswith(SIGN_CLONES + "/"):
        return "auto", "брошенные копии приложения для проверки подписи — уберёт sign_clones (свою держит запущенная копия)"
    if os.path.dirname(real) == SHARED_TMP:
        if not permitted(real) or not second_key(real):
            return "unknown", "служебная временная папка (сессии, сокеты, система) — не трогается"
        if tmp_build_parts(real):
            return "auto", "сборка во временной папке — уберёт tmp_builds после 2–24 ч простоя (чем меньше места, тем раньше)"
        if is_tmp_build_root(real):
            return "unknown", "остаток сборки: SourcePackages (SPM-чекауты с git) — движок не трогает, удалить можно вручную"
        return "ask", "временная папка — удалить с согласия: DiskPulse → «Глубже…» или `diskcare.py clean --ask --ask-path <путь>`"
    if real == H(".ollama") or real.startswith(H(".ollama") + "/"):
        return "unknown", "модели Ollama — список: `ollama list`, удалить ненужную: `ollama rm <модель>`"
    if real == H(".cache/huggingface") or real.startswith(H(".cache/huggingface") + "/"):
        return "ask", "модели Hugging Face — давно не скачивавшиеся предложит «Глубже…» (ai_models_ask)"
    if real.startswith(H("Library/Application Support") + "/"):
        return "unknown", ("данные приложения — движок берёт из них только кэши Chromium (Cache, Code Cache,"
                           " GPUCache), пока программа закрыта; остальное — из самого приложения")
    if real.startswith(H("Library/Caches") + "/"):
        return "unknown", "кэш приложения, движку незнакомый — уйдёт с вашего согласия, когда не обновлялся 3 дня"
    if _USER_VAR and real.startswith(_USER_VAR + "/"):
        return "unknown", "системный кэш пользователя ($DARWIN_USER_DIR) — macOS чистит сам, иначе перезагрузка"
    return "unknown", "назначение неизвестно — решает человек (`diskcare.py audit`)"


def discover(budget=20.0, interactive=False, prev=None, min_bytes=DISCOVER_MIN):
    """Крупное неучтённое: {'ts', 'items', 'auto_bytes', 'ask_bytes', 'unknown_bytes', 'complete'}."""
    deadline = time.monotonic() + budget
    known = _known_paths()
    prev_sizes = {i["path"]: i["bytes"] for i in (prev or {}).get("items", [])}

    def is_known(p):
        return any(p == k or p.startswith(k + "/") for k in known)

    def holds_known(p):
        return any(k.startswith(p + "/") for k in known)

    found, complete = [], True
    queue = [(r, 0) for r in discover_roots(interactive)]
    seen = set()
    while queue:
        if time.monotonic() > deadline:
            complete = False
            break
        root, depth = queue.pop(0)
        try:
            root_dev = os.lstat(root).st_dev
            entries = list(os.scandir(root))
        except OSError:
            continue
        for e in entries:
            p = os.path.realpath(e.path)
            if p in seen or (root == HOME and not e.name.startswith(".")):
                continue   # из дома — только скрытое: остальное видно в HOTSPOTS
            seen.add(p)
            if root == H("Library/Application Support") and (e.name in TCC_NAMES or e.name.startswith("com.apple.")):
                continue
            try:
                st = e.stat(follow_symlinks=False)
            except OSError:
                continue
            if not stat.S_ISDIR(st.st_mode) or st.st_dev != root_dev:
                continue
            if holds_known(p):
                if depth < 2:
                    queue.append((p, depth + 1))
                continue
            if is_known(p):
                continue
            size, done = _tree_bytes(p, root_dev, deadline)
            complete &= done
            if size < min_bytes:
                continue
            kind, hint = classify(p)
            grew = size - prev_sizes[short(p)] if short(p) in prev_sizes else None
            found.append({"path": short(p), "bytes": size, "complete": done, "kind": kind,
                          "hint": hint, "idle_s": int(time.time() - newest_mtime(p)), "grew": grew})
    found.sort(key=lambda i: -i["bytes"])
    total = {k: sum(i["bytes"] for i in found if i["kind"] == k) for k in ("auto", "ask", "unknown")}
    return {"ts": int(time.time()), "items": found[:12], "complete": complete,
            "auto_bytes": total["auto"], "ask_bytes": total["ask"], "unknown_bytes": total["unknown"]}


def discovery_lines(disc, limit=5):
    out = []
    for i in (disc or {}).get("items", [])[:limit]:
        grew = f", +{fmt(i['grew'])} с прошлого раза" if i.get("grew") and i["grew"] > 256 * MB else ""
        out.append(f"{'≥' if not i['complete'] else ''}{fmt(i['bytes'])} {i['path']}"
                   f" (не трогали {age(i['idle_s'])}{grew}) — {i['hint']}")
    return out


def measure_all(paths):
    with ThreadPoolExecutor(max_workers=6) as pool:
        return dict(zip(paths, pool.map(lambda p: du(p) if os.path.exists(p) else None, paths)))


def audit(args):
    ctx = Ctx("audit", deep=True, ask=True)
    live = ctx.live
    free = ctx.free_before
    total = shutil.disk_usage(HOME).total
    print(f"# Диск: свободно {fmt(free)} из {fmt(total)}"
          f" — порог deep {THRESHOLD_GB} ГБ, аварийный {EMERGENCY_GB} ГБ")
    if free is not None and free < EMERGENCY_GB * GB:
        print("  !!! Аварийно мало. Сразу: diskcare.py clean --emergency")
    apfs = run(["diskutil", "apfs", "list"], timeout=30) or ""
    vols, data_used = [], None
    for block in apfs.split("+-> Volume")[1:]:
        name = re.search(r"Name:\s+(.+?)\s+\(Case", block)
        used = re.search(r"Capacity Consumed:\s+(\d+) B \(([\d.]+ [GMK]B)\)", block)
        if name and used:
            vols.append(f"{name.group(1)} {used.group(2)}")
            if re.search(r"(^| - )Data$", name.group(1)):
                data_used = int(used.group(1))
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

    print("\n## Неучтённое место (вне списка выше; только чтение)")
    disc = discover(budget=60, interactive=True, prev=load_state().get("discovery"), min_bytes=500 * MB)
    marks = {"auto": "уберётся само", "ask": "С СОГЛАСИЯ", "unknown": "решает человек"}
    for i in disc["items"]:
        print(f"  {('≥' if not i['complete'] else '') + fmt(i['bytes']):>10}  {marks[i['kind']]:<15} {i['path']}"
              f"  (не трогали {age(i['idle_s'])})\n             {i['hint']}")
    if not disc["items"]:
        print("  крупного неучтённого нет")
    if not disc["complete"]:
        print("  (обход прерван по времени — размеры с «≥» неполные)")
    if data_used:
        seen_bytes = sum(s for s in sizes.values() if s) + sum(i["bytes"] for i in disc["items"])
        print(f"  Том Data занят на {fmt(data_used)}, найдено по папкам ~{fmt(seen_bytes)};"
              f" не объяснено ~{fmt(max(0, data_used - seen_bytes))} — система, Spotlight, /private/var/db"
              " и то, что без sudo не читается (обычно 20–40 ГБ; больше — искать дальше).")

    print("\n## Что уберёт diskcare (план; deep показан, даже если выключен)")
    items = collect(ctx, quiet=True)
    print_plan(items, ctx)

    print("\n## Только с согласия человека (данные — скрипт их не удаляет)")
    ask_sizes = measure_all([a[0] for a in ASK])
    st = load_state()
    st["offers"] = offers_from_sizes(ask_sizes)
    save_state(st)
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

    removed = read_journal(days=3)[-8:]
    if removed:
        print(f"\n## Что удалено за 3 дня ({short(REMOVED_LOG)}; всё — `diskcare.py history`)")
        for r in removed:
            print("  " + journal_line(r))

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
PRESSURE_LABEL = "local.diskpulse.pressure"

WATCH_OK_GB = 30              # выше и место не тает — «ok»
WATCH_HORIZON_H = 1.0         # чистить заранее, если до EMERGENCY_GB меньше часа
CLEAN_COOLDOWN = 30 * 60
EMERGENCY_COOLDOWN = 10 * 60
MAX_BACKOFF = 4 * HOUR
PREEMPT_H = 0.25              # до аварии меньше 15 мин — аварийная чистка, не дожидаясь < 3 ГБ
FAILED_RETRY = 2 * 60         # чистка не смогла проверить процессы — повтор скоро, без отката
ROUTINE_EVERY = 6 * HOUR      # плановая safe-чистка, даже когда места много
USELESS_FREED = 512 * MB      # чистка нашла меньше — мусора нет, дело в живой работе
BLOCKED_RETRY = 15 * 60       # план есть, но заблокирован проверками — повтор скоро, без отката
FAST_MELT = 2 * GB / HOUR     # место тает быстрее — паузы 30 мин/4 ч не ждать, повтор через BLOCKED_RETRY
REFILL_WINDOW = 2 * HOUR
HOOK_MIN_GAP = 10 * 60        # хук сессии чистит не чаще (кроме аварии)
SAMPLE_KEEP = 6 * HOUR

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
    "worktree_caches": "node_modules неактивных воркtree",
    "spm_builds_idle": "простаивающие сборки SwiftPM (.build)",
    "nsird": "пустые NSIRD_*",
    "sign_clones": "брошенные копии приложений (подпись)",
    "tmp_builds": "сборки в /private/tmp",
    "tmp_ask": "временные папки (с согласия)",
    "caches_ask": "кэши приложений (с согласия)",
    "derived_ask": "сборки Xcode (с согласия)",
    "sims_ask": "общие симуляторы (с согласия)",
    "worktree_ask": "воркtree целиком (с согласия)",
    "jobs_cache_ask": "кэши сборок задач на паузе (с согласия)",
    "jobs_tmp_ask": "файлы задач, к которым можно вернуться (с согласия)",
    "tmp_builds_ask": "недавние сборки в /private/tmp при нехватке места (с согласия)",
    "live_build_ask": "простаивающие сборки живых сессий при нехватке места (с согласия)",
    "git_pack_garbage": "брошенные временные пакеты git",
    "git_repack_pending": "отложенное уплотнение git (с согласия)",
    "codex_refs_ask": "снимки Codex с крупными файлами (с согласия)",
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


# Инструменты сборки, брошенные сиротами (PPID=1) в удалённой папке: воркtree
# или временную сборку уже стёрли, а сборщик, компилятор или node продолжают
# крутить CPU и держать удалённые файлы. Их автоуборка завершает сама — родителя
# нет, рабочей папки нет, работы там быть не может.
BUILD_TOOL_NAMES = {"xcode" + "build", "swift-build", "swift-frontend", "swift-test", "swift-package",
                    "swift-driver", "clang", "clang++", "node"}
ORPHAN_REAP_AGE = HOUR


def process_cwd(pid):
    """(путь, inode) рабочей папки процесса по lsof или None."""
    out = run(["lsof", "-a", "-d", "cwd", "-p", str(pid), "-Fin"], timeout=20, any_code=True)
    path = ino = None
    for line in (out or "").splitlines():
        if line.startswith("n"):
            path = line[1:]
        elif line.startswith("i"):
            try:
                ino = int(line[1:])
            except ValueError:
                ino = None
    return (path, ino) if path else None


def process_cwds(pids):
    """{pid: рабочая папка или None} одним вызовом lsof. None — процесс жив, но
    его папку узнать не удалось; ушедшие процессы в ответ не попадают."""
    pids = sorted({int(p) for p in pids})
    if not pids:
        return {}
    out = run(["lsof", "-a", "-d", "cwd", "-p", ",".join(map(str, pids)), "-Fpn"],
              timeout=20, any_code=True)
    found, pid = {}, None
    for line in (out or "").splitlines():
        if line.startswith("p"):
            try:
                pid = int(line[1:])
            except ValueError:
                pid = None
        elif line.startswith("n") and pid is not None:
            found[pid] = line[1:]
    result = {}
    for p in pids:
        if p in found:
            result[p] = found[p]
            continue
        try:
            os.kill(p, 0)
        except ProcessLookupError:
            continue   # завершился между ps и lsof
        except OSError:
            pass
        result[p] = None
    return result


def cwd_deleted(pid):
    """True — рабочей папки процесса больше нет (или на её месте другой каталог).
    Не удалось узнать — False: неизвестное не трогаем."""
    info = process_cwd(pid)
    if not info:
        return False
    path, ino = info
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return ino is not None and st.st_ino != ino


def build_orphan_candidates(procs):
    """Сироты-инструменты сборки старше часа — по снимку ps (cwd ещё не проверен)."""
    return [(pid, et, cmd) for pid, ppid, et, cmd in procs or []
            if ppid == 1 and et >= ORPHAN_REAP_AGE
            and os.path.basename(cmd.split(" ", 1)[0]) in BUILD_TOOL_NAMES]


def reap_orphans(procs, token=None, kill=None, cwd_gone=None, current_cmd=None):
    """Сама завершает только два класса сирот (PPID=1, старше часа):
    помощники карантинных копий, чьего приложения нет, и инструменты сборки,
    чья рабочая папка удалена. Остальных только показывает. Сигнал — SIGTERM
    после сверки с ядром (время старта, uid, команда): переиспользованный PID
    не пострадает. Возвращает [{'pid', 'age_s', 'cmd', 'why'}]."""
    token = token or process_token
    kill = kill or terminate_orphan
    cwd_gone = cwd_gone or cwd_deleted
    current_cmd = current_cmd or (lambda pid: (run(["ps", "-o", "command=", "-p", str(pid)], timeout=5) or "").strip())
    killed = []
    cands = [(pid, et, cmd, "приложения на диске нет") for pid, et, cmd in dead_translocated(procs)]
    cands += [(pid, et, cmd, "рабочая папка удалена") for pid, et, cmd in build_orphan_candidates(procs)]
    for pid, et, cmd, why in cands:
        tok = token(pid)   # uid свой и PPID=1, иначе None
        if not tok or current_cmd(pid) != cmd.strip():
            continue
        if why == "рабочая папка удалена" and not cwd_gone(pid):
            continue
        try:
            kill(pid, tok)
        except (Refused, OSError):
            continue
        killed.append({"pid": pid, "age_s": int(et), "cmd": cmd[:160], "why": why})
    return killed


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
    чистки, которая вернула место, не берутся: скачок вверх — не тренд. Пустые
    чистки тренд не режут: 2026-10 хук на каждой сессии чистил вхолостую раз в
    минуты, и скорость падения не считалась вовсе."""
    if "last_jump_epoch" in state:
        jump = state["last_jump_epoch"] or 0
    else:   # состояние старой версии
        jump = (state.get("last_clean") or {}).get("ts_epoch", 0)
    since = max(now - 45 * 60, jump)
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
    blocked = recent and (last.get("blocked_bytes") or 0) >= USELESS_FREED
    if free is not None and free < EMERGENCY_GB * GB:
        level = "critical"
    elif (low or falling) and recent and not blocked and \
            (last.get("useless") or (rate is not None and rate < -GB / HOUR)):
        level = "refilling"
    elif low or falling:
        level = "low"
    elif free is not None and free < WATCH_OK_GB * GB:
        level = "tight"
    else:
        level = "ok"
    return level, eta_h


def eta_to_low_h(free, rate):
    """Часов до порога THRESHOLD_GB при текущей скорости (None — не тает)."""
    if rate is None or rate >= 0 or free is None or free < THRESHOLD_GB * GB:
        return None
    return (free - THRESHOLD_GB * GB) / -rate / HOUR


# --- журнал shadow: что сделала бы эвристика в режиме shadow -----------------
#
# Эвристика в режиме shadow не действует, а пишет сюда «я бы сделала X, а на деле Y».
# По журналу видно, права ли она; режим меняет человек: config.json → heuristics.

SHADOW_LOG = os.environ.get("DISKCARE_SHADOW_LOG") or H("Library/Logs/diskcare-shadow.jsonl")
SHADOW_MAX = 512 * 1024
SHADOW_REPEAT = 30 * 60   # то же событие чаще раза в 30 минут не пишем


def heuristic_mode(name, cfg=None):
    mode = ((cfg if cfg is not None else CFG).get("heuristics") or {}).get(name, HEURISTICS[name])
    return mode if mode in ("off", "shadow", "on") else HEURISTICS[name]


_SHADOW_LOCK = threading.Lock()   # план по кнопке гоняет уборки в потоках


def shadow_log(event, now, **data):
    """Дописывает событие в журнал. Повтор того же события — не чаще SHADOW_REPEAT
    (по хвосту самого файла: watch каждый раз новый процесс). Ошибки молча глотаем."""
    with _SHADOW_LOCK:
        return _shadow_log(event, now, **data)


def _shadow_log(event, now, **data):
    try:
        os.makedirs(os.path.dirname(SHADOW_LOG), exist_ok=True)
        tail = ""
        try:
            with open(SHADOW_LOG, "rb") as fh:
                fh.seek(0, os.SEEK_END)
                size = fh.tell()
                fh.seek(max(0, size - 32768))
                tail = fh.read().decode("utf-8", "replace")
        except OSError:
            size = 0
        for line in reversed(tail.splitlines()):
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if rec.get("event") == event:
                if now - rec.get("epoch", 0) < SHADOW_REPEAT:
                    return False
                break
        if size > SHADOW_MAX:   # оставить вторую половину, не раздувать диск
            with open(SHADOW_LOG, "rb") as fh:
                fh.seek(size // 2)
                fh.readline()
                keep = fh.read()
            with open(SHADOW_LOG, "wb") as fh:
                fh.write(keep)
        with open(SHADOW_LOG, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": dt.datetime.fromtimestamp(now).isoformat(timespec="seconds"),
                                 "epoch": int(now), "event": event, **data}, ensure_ascii=False) + "\n")
        return True
    except OSError:
        return False


# --- атрибуция: кто съел место --------------------------------------------------
#
# Когда место тает или его мало, раз в ATTR_EVERY замеряем «рабочие» каталоги и
# сравниваем с прошлым замером: что выросло сильнее всего. Только du, ничего не
# удаляется. Берём категории agent/cache/work: личные папки с защитой TCC из фонового
# агента не трогаем, чтобы не вызвать системный запрос доступа. Не измерилось
# (du вернул 0) — это «неизвестно», а не «стало меньше».

ATTR_EVERY = 15 * 60
ATTR_BUDGET = 90           # с на все замеры; не успели — часть каталогов «неизвестна»
ATTR_RATE = GB / HOUR      # тает быстрее — повод мерить даже при ok/tight
ATTR_MIN_DELTA = 512 * MB
ATTR_MAX_AGE = 3 * HOUR
ATTR_CATEGORIES = {"agent", "cache", "work"}


def attribution_due(state, level, rate, now):
    distress = level in ("low", "refilling", "critical") or (rate is not None and rate < -ATTR_RATE)
    return distress and now - (state.get("attrib") or {}).get("ts", 0) >= ATTR_EVERY


def attribute_growth(prev, sizes, now):
    """Топ-3 роста между прошлым и этим замером или None, если сравнивать не с чем."""
    if not prev or now - prev.get("ts", 0) > ATTR_MAX_AGE:
        return None
    top = []
    for label, path, cat in HOTSPOTS:
        if cat not in ATTR_CATEGORIES:
            continue
        before, after = (prev.get("sizes") or {}).get(path), sizes.get(path)
        if before and after and after - before >= ATTR_MIN_DELTA:
            top.append({"label": label, "category": cat, "delta_bytes": after - before, "size_bytes": after})
    top.sort(key=lambda t: -t["delta_bytes"])
    return {"since_s": int(now - prev["ts"]), "top": top[:3]}


def run_attribution(state, now):
    global MEASURE_DEADLINE
    paths = [h[1] for h in HOTSPOTS if h[2] in ATTR_CATEGORIES]
    MEASURE_DEADLINE = time.time() + ATTR_BUDGET
    try:
        measured = measure_all(paths)
    finally:
        MEASURE_DEADLINE = None
    sizes = {k: v for k, v in measured.items() if v}
    prev = state.get("attrib")
    state["attrib"] = {"ts": int(now), "sizes": sizes, "result": attribute_growth(prev, sizes, now)}


def current_attribution(state, now):
    a = state.get("attrib") or {}
    res = a.get("result")
    return res if res and res.get("top") and now - a.get("ts", 0) <= ATTR_MAX_AGE else None


def attribution_tip(state, now):
    """Строка «за N мин сильнее всего выросло: …» или None."""
    res = current_attribution(state, now)
    if not res:
        return None
    return (f"За ~{max(1, round(res['since_s'] / 60))} мин сильнее всего выросло: "
            + ", ".join(f"{t['label']} +{fmt(t['delta_bytes'])}" for t in res["top"]) + ".")


def decide(state, level, free, eta_h, now, rate=None, mem=None):
    """(режим чистки или None, причина). Паузы считаются от чисток автоуборки:
    хук сессии чистит safe-уровнем и не должен откладывать аварийную чистку.
    rate — скорость (байт/с): до порога меньше часа — чистить заранее; тает
    быстрее FAST_MELT или прошлый план заблокирован — не ждать длинной паузы.
    mem — секция памяти (memory_section): при critical и диске «tight» обычная
    safe-чистка идёт раньше, права чистки те же."""
    last = state.get("last_auto") or state.get("last_clean") or {}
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
    if CFG.get("auto_idle_build_cache") is True and free is not None and free < IDLE_BUILD_START_GB * GB:
        if since >= urgent_wait:
            return "clean", f"свободно {fmt(free)} — меньше {IDLE_BUILD_START_GB} ГБ"
        return None, f"мало места, прошлая чистка {age(since)} назад"
    fast = rate is not None and rate <= -FAST_MELT
    blocked = blocked_summary(state.get("last_clean"), now) is not None
    if level in ("low", "refilling"):
        why = (f"до {EMERGENCY_GB} ГБ осталось ~{eta_h:.1f} ч" if falling
               else f"свободно {fmt(free)} — меньше {THRESHOLD_GB} ГБ")
        if falling:
            # Откат паузы нужен против пустых кругов при стоячем месте; при
            # обвале он молча ждал до аварии (2026-10: −27 ГБ/ч под паузой).
            cooldown = min(cooldown, CLEAN_COOLDOWN)
        if fast or blocked:
            # 2026-10-17: −4,2 ГБ/ч при 6,5 ГБ, а пауза отката — 4 ч.
            cooldown = min(cooldown, BLOCKED_RETRY)
        if since >= cooldown:
            return "clean", why
        return None, f"{why}; следующая чистка через {age(cooldown - since)}"
    to_low = eta_to_low_h(free, rate)
    if to_low is not None and to_low < WATCH_HORIZON_H:
        why = f"до {THRESHOLD_GB} ГБ ~{max(1, round(to_low * 60))} мин при текущей скорости — чистка заранее"
        if since >= min(cooldown, CLEAN_COOLDOWN):
            return "forecast", why
        return None, f"{why}; прошлая чистка {age(since)} назад"
    # Память под давлением, а диск ещё «tight»: своп растёт на том же диске, так
    # что обычная (safe) чистка освобождает ему место заранее. Права чистки те же.
    if level == "tight" and mem and mem.get("level") == "critical":
        why = f"память под давлением ({mem.get('headline') or 'критично'}), свободно {fmt(free)}"
        if since >= cooldown:
            return "clean", why
        return None, f"{why}; следующая чистка через {age(cooldown - since)}"
    if since >= ROUTINE_EVERY:
        return "routine", "плановая safe-уборка"
    return None, None


def pending_decision(disc):
    """Свежая находка, которой нужен человек: (байты, самый крупный путь) или None."""
    if not disc or time.time() - disc.get("ts", 0) > 12 * HOUR:
        return None
    need = (disc.get("ask_bytes") or 0) + (disc.get("unknown_bytes") or 0)
    top = next((i for i in disc.get("items", []) if i["kind"] != "auto"), None)
    return (need, top["path"]) if top and need >= 2 * GB else None


def blocked_summary(last, now=None):
    """Свежая чистка, план которой заблокирован проверками: {'bytes', 'items',
    'reasons': [(причина, байты)]} или None."""
    now = now or time.time()
    last = last or {}
    if now - last.get("ts_epoch", 0) > REFILL_WINDOW or (last.get("blocked_bytes") or 0) < USELESS_FREED:
        return None
    # Пункт о пути, которого уже нет, ничего не блокирует: статус не ссылается на удалённое.
    items = [b for b in last.get("blocked") or [] if not b.get("path") or path_state(b["path"]) != "missing"]
    gone = len(items) != len(last.get("blocked") or [])
    total = sum(b.get("bytes") or 0 for b in items) if gone else last["blocked_bytes"]
    if total < USELESS_FREED:
        return None
    reasons = {}
    for b in items:
        reasons[b.get("reason", "?")] = reasons.get(b.get("reason", "?"), 0) + (b.get("bytes") or 0)
    return {"bytes": total, "items": items[:10],
            "reasons": sorted(reasons.items(), key=lambda kv: -kv[1])}


def live_discovery(disc):
    """Находка discover без путей, которых уже нет (нет прав / неясно — оставляем)."""
    if not disc or not disc.get("items"):
        return disc
    items = [i for i in disc["items"] if path_state(i.get("path")) != "missing"]
    if len(items) == len(disc["items"]):
        return disc
    gone = [i for i in disc["items"] if i not in items]
    out = dict(disc, items=items)
    for key, kind in (("ask_bytes", "ask"), ("unknown_bytes", "unknown")):
        if isinstance(out.get(key), int):
            out[key] = max(0, out[key] - sum(i.get("bytes") or 0 for i in gone if i.get("kind") == kind))
    return out


def advice(level, act, rate, disc=None, blocked=None, offers=None, mem=None):
    """Советы по диску. Память советует в своей секции (status.memory.advice);
    пока она не «в порядке», совет про своп здесь не повторяется."""
    skip_swap = bool(mem) and mem.get("level") not in (None, "ok")
    tips = []
    if level not in ("low", "refilling", "critical"):
        return tips
    if blocked:
        for b in blocked["items"][:3]:
            tips.append(f"Заблокировано проверкой ({b['reason']}): {fmt(b['bytes'])} — {b['description']}.")
    for o in (offers or {}).get("items", [])[:3]:
        tips.append(f"С вашего согласия: {o['label']} {fmt(o['bytes'])} ({o['path']}) — {o['how']}.")
    if pending_decision(disc):
        tips += ["Нужно решение: " + line for line in
                 discovery_lines({"items": [i for i in disc["items"] if i["kind"] != "auto"]}, limit=3)]
    # Идущую работу (сборки, симуляторы, сессии, открытые программы) не советуем
    # останавливать: ею пользуются. Советы — о том, что человек сам не найдёт.
    if act["builds"] >= 2:
        tips.append(f"Идут {act['builds']} сборки одновременно — каждая пишет гигабайты; их кэши уберутся,"
                    f" когда сборки затихнут.")
    if not skip_swap and act["swap_used_bytes"] and act["swap_used_bytes"] > 6 * GB:
        tips.append(f"Своп {fmt(act['swap_used_bytes'])} лежит на диске — место под него освобождает уборка"
                    f" кэшей, программы закрывать не нужно.")
    tips.append("Скрытые кэши приложений, старые логи, установщики и модели — «Глубже…»"
                " или `diskcare.py plan --deep --ask`.")
    if act["orphans"]:
        tips.append(f"Осиротевших процессов: {len(act['orphans'])} — проверить в DiskPulse и завершить.")
    if level in ("refilling", "critical"):
        tips.append("Разбор того, что не мусор: `diskcare.py audit`.")
    return tips


def headline(level, free, rate, act, auto=True, disc=None, blocked=None):
    f = fmt(free)
    pending = pending_decision(disc) if level in ("low", "refilling", "critical") else None
    blocked = blocked if level in ("low", "refilling", "critical", "tight") else None
    why = "; ".join(r for r, _ in blocked["reasons"][:2]) if blocked else ""
    if level == "critical":
        return f"Свободно {f} — авария, сборки и Bash падают" + \
            (f"; план {fmt(blocked['bytes'])} заблокирован проверками ({why})" if blocked else "") + \
            (f"; ждёт решения {fmt(pending[0])}: {pending[1]}" if pending else "")
    if blocked:
        return f"Свободно {f} — план {fmt(blocked['bytes'])} заблокирован проверками ({why})"
    if pending:
        return (f"Свободно {f} — автоуборке удалять нечего, но {fmt(pending[0])} неопознанного"
                f" ждут решения: {pending[1]}")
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


def _enqueue_notification(title, text, *, kind="review", limit=None, decision=None, amount=None):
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
        if kind == "space":
            queue = [item for item in queue if item.get("kind") != "space"]
            episode = os.path.join(STATE_DIR, "space-notice")
            if os.path.exists(episode):
                return False
        queue.append({"id": uuid.uuid4().hex, "title": title, "text": text, "ts": time.time(),
                      "kind": kind, "limit": limit, "decision": decision, "amount": amount})
        written = _write_atomic(NOTIFY_QUEUE, json.dumps(queue[-10:], ensure_ascii=False))
        if written and kind == "space":
            _write_atomic(episode, str(limit))
        return written


def notify(title, text, *, kind="review", limit=None, decision=None, amount=None):
    """Only the signed app submits system notifications."""
    if kind not in ("ready", "ready-once") and not config().get("notify", True):
        return False
    try:
        if not _enqueue_notification(title, text, kind=kind, limit=limit, decision=decision, amount=amount):
            return False
        app = os.path.realpath(os.path.join(os.path.dirname(__file__), "../../.."))
        if app.endswith("/DiskPulse.app") and os.path.isdir(app) and not is_diskpulse_running():
            run(["/usr/bin/open", "-g", "-j", "-a", app], timeout=5, any_code=True)
        return True
    except (OSError, ValueError):
        return False


def reset_space_notice(free):
    import fcntl
    path = os.path.join(STATE_DIR, "space-notice")
    if free is None or not os.path.exists(path):
        return
    try:
        with open(NOTIFY_LOCK, "a+") as lock_file:
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with open(path, encoding="utf-8") as fh:
                target = int(fh.read())
            if free >= target:
                os.unlink(path)
    except (OSError, ValueError):
        pass


def notify_space(free, target):
    if free is None or free >= target:
        return False
    now = time.time()
    pending = (item for item in load_decisions()["pending"] if item.get("expires", 0) > now
               and item.get("bytes") and not is_memory_decision(item) and not is_build_decision(item))
    decision = max(pending, key=lambda item: item["bytes"], default=None)
    if decision:
        build = decision.get("sweep") == "live_build_ask"
        body = ("Если удалить эту сборку, её придётся собрать заново." if build
                else "Проверьте, какие данные можно удалить.")
        return notify("Можно освободить место", body,
                      kind="space", limit=target, decision=decision["id"], amount=decision["bytes"])
    return notify("Нужно освободить место", "После автоуборки места всё ещё не хватает.",
                  kind="space", limit=target)


def maintenance_status(cfg, now):
    domain = f"gui/{os.getuid()}"

    def loaded(label):
        return run(["/bin/launchctl", "print", f"{domain}/{label}"], timeout=2) is not None

    monitor = loaded(PRESSURE_LABEL)
    pressure = pressure_section(now) if monitor else None
    return {
        "installed": loaded(AGENT_LABEL),
        "configured": os.path.exists(AGENT_PLIST),
        "interval_s": 300,
        "notify": cfg.get("notify", True),
        "notify_build_ready": cfg.get("notify_build_ready", False),
        "deep": cfg.get("auto_deep", False),
        "emergency_deep": cfg.get("emergency_deep", True),
        "idle_build_cache": cfg.get("auto_idle_build_cache", False),
        "pressure_loaded": monitor,
        "pressure_fresh": bool(pressure and not pressure["stale"]),
        "pressure_active_policy": any(heuristic_mode(key, cfg) == "on"
                                      for key in ("pressure_evict", "pressure_crisis")),
    }


def write_status(state, free, rate, level, eta_h, act, note=None, running=None, persist=True):
    now = time.time()
    cfg = config()
    try:
        total = shutil.disk_usage(DATA_VOLUME if os.path.isdir(DATA_VOLUME) else HOME).total
    except OSError:
        total = None
    auto = maintenance_status(cfg, now)
    disc = live_discovery(state.get("discovery"))
    last = state.get("last_clean")
    blocked = blocked_summary(last, now)
    head = headline(level, free, rate, act, auto=auto["installed"], disc=disc, blocked=blocked)
    mem = memory_section()
    offers = fresh_offers(state, now)
    tips = advice(level, act, rate, disc=disc, blocked=blocked, offers=offers, mem=mem)
    tip = attribution_tip(state, now) if level in ("low", "refilling", "critical") else None
    if tip:
        tips.insert(0, tip)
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
        "note": "Настройки повреждены — очистка запрещена" if cfg.get("invalid") else note,
        "running": running,
        "last_clean": last,
        "blocked": blocked,
        "offers": offers,
        "history": state.get("history", [])[-10:],
        "cooldown_s": state.get("cooldown", CLEAN_COOLDOWN),
        "auto": auto,
        "unaccounted": disc if disc and time.time() - disc.get("ts", 0) <= 12 * HOUR else None,
        "memory": mem,
        "throttle": _throttle_status(cfg),
        "crisis_explain": crisis_explain_section(now),
        "pressure": pressure_section(now),
        "attribution": current_attribution(state, now),
        "layers": layers_section(),
        "build_capacity": build_capacity_safe(free, now),
        "pins": {"paths": [short(p) for p in PIN_PATHS], "jobs": sorted(PIN_JOBS)},
        "files": {"status": short(STATUS), "report": short(REPORT), "log": short(LOG),
                  "removed": short(REMOVED_LOG)},
    }
    if persist:
        _write_atomic(STATUS, json.dumps(status, ensure_ascii=False, indent=1))
        _write_atomic(REPORT, render_report(status))
    return status


def pressure_section(now=None):
    """Что пишет постоянный процесс pressure.py: только существующие пути, с отметкой «устарело»."""
    data = _read_json(os.path.join(STATE_DIR, "pressure.json"), {})
    if not isinstance(data, dict) or not data:
        return None
    now = now if now is not None else time.time()
    data["stale"] = now - (data.get("updated_epoch") or 0) > 120
    data["blockers"] = [b for b in data.get("blockers") or []
                        if isinstance(b, dict) and path_state(b.get("path")) != "missing"]
    return data


def _throttle_status(cfg):
    try:
        return throttle_summary(cfg)
    except Exception:
        return None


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
    ce = s.get("crisis_explain")
    if ce and ce.get("lines"):
        lines.append(f"- кризис места: {ce['lines'][0]}")
        for t in ce["lines"][1:]:
            lines.append(f"  - {t.lstrip('• ')}")
    th = s.get("throttle") or {}
    if th.get("paused"):
        lines.append(f"- очередь сборок: приостановлено {len(th['paused'])} ("
                     + ", ".join(f"{x['name']} pid {x['pid']}" for x in th["paused"])
                     + f"), продолжу от {th['resume_gb']:g} ГБ")
        for x in th["paused"]:
            if x.get("text"):
                lines.append(f"  - {x['text']}")
    at = s.get("attribution")
    if at and at.get("top"):
        lines.append(f"- выросло за ~{max(1, round(at['since_s'] / 60))} мин: "
                     + ", ".join(f"{t['label']} +{fmt(t['delta_bytes'])}" for t in at["top"]))
    pins = s.get("pins") or {}
    if pins.get("paths") or pins.get("jobs"):
        lines.append(f"- закреплено: путей {len(pins.get('paths', []))}, задач {len(pins.get('jobs', []))}")
    if s.get("running"):
        lines.append(f"- идёт чистка ({s['running'].get('trigger')}) с {s['running'].get('since')}")
    lc = s.get("last_clean")
    if lc:
        top = sorted((lc.get("by_sweep") or {}).items(), key=lambda kv: -kv[1])[:4]
        what = ", ".join(f"{SWEEP_LABELS.get(k, k)} {fmt(v)}" for k, v in top) or "мусора не нашлось"
        lines.append(f"- последняя чистка {lc['ts']} ({lc['trigger']}, {lc['tier']}): "
                     f"{fmt(lc.get('free_before'))} → {fmt(lc.get('free_after'))}; {what}")
        if (lc.get("returned_itself") or 0) >= USELESS_FREED:
            lines.append(f"  - движок освободил {fmt(lc.get('freed_engine') or 0)}; "
                         f"{fmt(lc['returned_itself'])} вернулось само (не его заслуга)")
        if lc.get("killed"):
            lines.append(f"- завершены осиротевшие процессы: {len(lc['killed'])}")
    bl = s.get("blocked")
    if bl:
        lines.append(f"- заблокировано проверками: {fmt(bl['bytes'])} — это НЕ «мусора нет», план есть:")
        for b in bl["items"][:6]:
            lines.append(f"  - {fmt(b['bytes'])} {b['description']} — {b['reason']}")
    mem = s.get("memory")
    if mem:
        lines.append(f"- {mem.get('headline')}")
        for t in (mem.get("advice") or [])[:2]:
            lines.append(f"  - {t}")
    if s.get("note"):
        lines.append(f"- решение: {s['note']}")
    for t in s["advice"]:
        lines.append(f"- надо: {t}")
    pr = s.get("pressure")
    if pr:
        lines.append(f"- вытеснитель: режим {pr.get('mode')}, освободил {fmt(pr.get('engine_freed_bytes') or 0)}, "
                     f"вернулось само {fmt(pr.get('returned_itself_bytes') or 0)}"
                     + (" (данные устарели)" if pr.get("stale") else ""))
        for w in (pr.get("writers") or [])[:3]:
            lines.append(f"  - пишет: {w}")
        for b in (pr.get("blockers") or [])[:3]:
            lines.append(f"  - мешает: {short(b.get('path'))} — {b.get('reason')}")
        if pr.get("escalation"):
            lines.append(f"  - нужен человек: {pr['escalation'].get('text')}")
    lines.append(f"- автоуборка: {'включена, раз в 5 мин' if s['auto']['installed'] else 'ВЫКЛЮЧЕНА (schedule.sh install)'}")
    return "\n".join(lines) + "\n"


def record_clean(state, ctx, results, free_after, trigger, killed):
    now = time.time()
    est = sum(results.values())
    tier = "emergency" if ctx.emergency else ("deep" if ctx.deep else "safe")
    failed = bool(getattr(ctx, "failed", [])) and not est
    blocked = sorted(getattr(ctx, "blocked", None) or [], key=lambda b: -b["bytes"])
    blocked_bytes = sum(b["bytes"] for b in blocked)
    # План нашёл место, а проверки не дали удалить — это не «мусора нет»:
    # пауза не удваивается, уровень не refilling, человек узнаёт причины.
    is_blocked = blocked_bytes >= USELESS_FREED
    useless = est < USELESS_FREED and not killed and not failed and not is_blocked
    still_low = free_after is not None and free_after < THRESHOLD_GB * GB
    prev = state.get("cooldown", CLEAN_COOLDOWN)
    if failed:
        state["cooldown"] = prev          # сбой проверки ничего не говорит о мусоре
    elif is_blocked and est < USELESS_FREED:
        state["cooldown"] = min(prev, BLOCKED_RETRY)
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
        # freed_df — разница df, а не работа движка: 31.10 при sweeps {} он показал
        # +4,6 ГБ от чужой ручной чистки. Прирост сверх удалённого — «вернулось само».
        "freed_engine": est,
        "returned_itself": max(0, (free_after - ctx.free_before) - est)
        if (free_after is not None and ctx.free_before is not None) else None,
        "by_sweep": results,
        "killed": killed,
        "useless": useless,
        "blocked_bytes": blocked_bytes,
        "blocked": blocked[:20],
        "completed_items": getattr(ctx, "completed_items", 0),
        "skipped": getattr(ctx, "skipped", []),
        "failed": getattr(ctx, "failed", []),
    }
    state["last_clean"] = rec
    if trigger.startswith("watch") or trigger == "routine":
        state["last_auto"] = {"ts_epoch": rec["ts_epoch"], "failed": rec["failed"], "freed_estimate": est}
    state.setdefault("last_jump_epoch", 0)
    if rec["freed_df"] is not None and rec["freed_df"] >= USELESS_FREED:
        state["last_jump_epoch"] = rec["ts_epoch"]
    hist = state.get("history", [])
    hist.append({k: rec[k] for k in ("ts", "trigger", "tier", "free_before", "free_after", "freed_estimate", "freed_df", "completed_items", "blocked_bytes", "skipped", "failed")})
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
    if persist:
        reset_space_notice(free)
        state["level"] = level
        save_state(state)
    return write_status(state, free, rate, level, eta_h, act, note=note, running=running,
                        persist=persist)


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
        cached["auto"] = maintenance_status(config(), time.time())
        return cached
    return refresh_status(load_state(), persist=False)


def idle_build_cache_items(ctx):
    """Последний этап автоуборки: только пересобираемые части SwiftPM и Xcode."""
    import pressure

    declined = load_decisions()["declined"]
    live = guard_live(fresh=True)
    candidates = []
    for cand, data, why in pressure.ask_candidates(_ModuleView(), live, time.time()):
        if ctx.out_of_time():
            break
        if (why or cand.kind not in ("checkout_build", "worktree_build", "derived")
                or any(job["id"] in PIN_JOBS for job in data["owner"]["jobs"])):
            continue
        if pressure.declined_reason(_ModuleView(), cand, declined, time.time()):
            continue
        paths = [p for p in tmp_build_parts(cand.root)
                 if os.path.basename(p) not in ("plugins", "Logs") and not os.path.islink(p)
                 and permitted(p) and second_key(p)]
        size = sum(du(p) for p in paths)
        if size >= ASK_MIN and all(canonical(p) in MEASURED_IDENTITIES for p in paths):
            candidates.append((data["idle"], size, cand, paths))

    def clean(cand, paths):
        why = pressure.ask_recheck(_ModuleView(), cand)
        if why:
            raise Skipped(why)
        remove_each(ctx, paths)

    target = pressure.target_from(CFG) * GB
    for idle, size, cand, paths in sorted(candidates, key=lambda row: (-row[0], -row[1])):
        free = free_bytes()
        if free is None or free >= target:
            break
        yield Item("idle_build_cache", "safe",
                   f"кэш сборки {short(cand.root)} — не менялся {age(idle)}, пересоберётся",
                   size, lambda c=cand, p=paths: clean(c, p), target=cand.root, key=cand.root)


def run_clean(state, trigger, mode, deep=False, emergency=False, budget=None,
              only=None, skip=None, quiet=True, cache_paths=None, approved_plan=None, ask=False,
              approved_identities=None):
    """Чистка с записью в статус. Блокировку берёт вызывающий."""
    assert_config()
    refresh_status(state, running={"trigger": trigger,
                                   "since": dt.datetime.now().isoformat(timespec="seconds"),
                                   "since_epoch": int(time.time())})
    global DRY_RUN, APPROVED_IDENTITIES, APPROVED_KEYS
    APPROVED_IDENTITIES = None
    APPROVED_KEYS = None
    ctx = Ctx(mode, deep=deep, emergency=emergency, budget=budget, ask=ask)
    ctx.trigger = trigger
    if not quiet:
        print(f"Свободно: {fmt(ctx.free_before)}. deep: {'да' if ctx.deep else 'нет'}."
              f"{' АВАРИЙНЫЙ РЕЖИМ.' if ctx.emergency else ''}")
    MEASURED_IDENTITIES.clear()
    if cache_paths is not None:
        items = list(cache_items(ctx, cache_paths))
    elif approved_plan is not None:
        items = collect_approved(ctx, approved_plan, only=only, skip=skip, quiet=quiet)
    else:
        items = collect(ctx, only=only, skip=skip, quiet=quiet)
    if approved_plan is not None:
        items = filter_approved(ctx, items, approved_plan)
        # Use identities from the displayed plan, not identities of replacement objects.
        APPROVED_IDENTITIES = {p: tuple(v) for p, v in approved_plan.get("identities", {}).items()}
        MEASURED_IDENTITIES.update(APPROVED_IDENTITIES)
    if approved_identities is not None:
        # Решение человека: удалить можно только показанный ему объект — тот же inode.
        APPROVED_IDENTITIES = {canonical(p): tuple(v) for p, v in approved_identities.items()}
        MEASURED_IDENTITIES.update(APPROVED_IDENTITIES)
    DRY_RUN = False
    if not quiet:
        print(f"Удаляю {len(items)} пунктов…")
    results = apply_items(ctx, items, quiet=quiet)
    killed = []
    reap = mode in ("watch", "hook", "clean", "scheduled") and cache_paths is None and approved_plan is None \
        and not (only and "procs" not in only) and not (skip and "procs" in skip)
    if reap and ctx.live.ps_ok:
        try:
            killed = reap_orphans(ctx.live.procs)
        except Exception:
            killed = []   # завершение сирот не должно ронять чистку
    if killed and not quiet:
        for k in killed:
            print(f"  ✓ завершён сирота pid {k['pid']} ({k['why']}, {age(k['age_s'])}): {k['cmd'][:90]}")
    free_after = free_bytes()
    if (mode == "watch" and only is None and skip is None and reap
            and CFG.get("auto_idle_build_cache") is True and not ctx.failed
            and not ctx.out_of_time() and free_after is not None and free_after < IDLE_BUILD_START_GB * GB):
        completed = ctx.completed_items
        # Сначала собираем первый пункт: apply_items проверяет правила при непустом списке.
        items = iter(idle_build_cache_items(ctx))
        first = next(items, None)
        if first is not None:
            results.update(apply_items(ctx, chain((first,), items), quiet=quiet))
            ctx.completed_items += completed
            free_after = free_bytes()
    log_run(ctx, results, free_after)
    rec = record_clean(state, ctx, results, free_after, trigger, killed)
    if mode == "clean" and free_after is not None and free_after < THRESHOLD_GB * GB:
        try:
            measure_offers(state, time.time())
        except Exception:
            pass   # предложение человеку не должно ронять чистку
    status = refresh_status(state, procs=ctx.live.procs, jobs=ctx.jobs)
    if not quiet and rec.get("blocked_bytes", 0) >= USELESS_FREED:
        print(f"\nЗаблокировано проверками: {fmt(rec['blocked_bytes'])} (это не «мусора нет»):")
        for b in rec["blocked"][:10]:
            print(f"  {fmt(b['bytes']):>9}  [{b['sweep']}] {b['description']} — {b['reason']}")
    return ctx, results, free_after, status


# --- Решения человека: «удалить или оставить?» -------------------------------
#
# Пункты уровня ask (незнакомые временные папки, кэши приложений, простаивающие
# сборки Xcode) движок сам не удаляет. Фоновый поиск складывает их в
# decisions.json; DiskPulse показывает
# панель у значка в строке меню («Оставить» / «Удалить»), без DiskPulse —
# уведомление. «Удалить» → `decide --id … --approve`: все проверки заново, и
# удаляется только тот же объект (inode), что был показан. «Оставить»
# запоминается: снова спросим, только если папка выросла на 1 ГБ или через 30 дней.

DECISIONS = os.path.join(STATE_DIR, "decisions.json")
ASK_SWEEPS = {"tmp_ask", "caches_ask", "derived_ask", "sims_ask", "worktree_ask", "jobs_cache_ask",
              "tmp_builds_ask", "jobs_tmp_ask", "codex_refs_ask", "live_build_ask"}
DECISION_SCAN_EVERY = 30 * 60   # вопросы ищутся чаще, чем идёт поиск неучтённого
DECISION_TTL = DAY
DECISION_MAX = 3
DECISION_FREE_GB = 30          # спрашивать, когда свободно меньше…
DECISION_BIG = 5 * GB          # …или кандидат очень крупный
DECLINE_REGROW = GB
DECLINE_FORGET = 30 * DAY        # отказ человека действует столько
DECLINE_AGENT_TTL = 2 * HOUR     # отказ агента: не блокирует надолго
DECLINE_UNKNOWN_TTL = DAY        # старая запись без источника: кто сказал, не записано


def load_decisions():
    d = _read_json(DECISIONS, {})
    if not isinstance(d.get("pending"), list):
        d["pending"] = []
    if not isinstance(d.get("declined"), dict):
        d["declined"] = {}
    return d


def job_session_title(job):
    """Read the actual session title; never guess from other sessions in its cwd."""
    name = context_text(job.get("name"), 120)
    if name and not re.fullmatch(r"(?:agent-)?[a-fA-F0-9-]{8,}", name):
        return name   # same label as Claude Agents, including user renames
    transcript = {}
    for path in claude_transcripts(ids=job.get("sessions") or ())[-CONTEXT_FILES:]:
        transcript.update(transcript_context(path))
    for value in (transcript.get("custom"), transcript.get("ai"),
                  clean_title(transcript.get("first") or job.get("intent") or "")):
        title = context_text(value, 120)
        if title:
            return title
    return ""


def decline_source(explicit=None):
    """Кто отказал: human / agent. Без явного --by: окружение агента — agent, иначе human
    (приложение и терминал человека этих переменных не задают)."""
    if explicit in ("human", "agent"):
        return explicit
    env = os.environ
    return "agent" if any(env.get(k) for k in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_JOB_DIR",
                                               "CODEX_HOME", "CODEX_SANDBOX", "CODEX_THREAD_ID")) else "human"


def decline_active(entry, now=None):
    """Действует ли отказ. Источник и срок записаны в самой записи; у старых записей
    (без by) срок короткий: отказ неизвестно от кого не держит место месяц."""
    now = now if now is not None else time.time()
    if not isinstance(entry, dict):
        return False
    if isinstance(entry.get("expires"), (int, float)):
        return now < entry["expires"]
    ttl = {"human": DECLINE_FORGET, "agent": DECLINE_AGENT_TTL}.get(entry.get("by"), DECLINE_UNKNOWN_TTL)
    return now - entry.get("ts", 0) < ttl


def _decision_text(item, idle):
    """(заголовок, что это, почему безопасно) — коротко, для панели DiskPulse."""
    name = os.path.basename(item.target)
    size = fmt(item.size).replace(".", ",")
    if item.sweep == "live_build_ask" and isinstance(item.meta.get("text"), tuple):
        return item.meta["text"]   # pressure.ask_text: путь, размер, владелец и его состояние
    if item.sweep == "derived_ask":
        ws = next((d["ws"] for d in derived_projects() if d["path"] == item.target), None)
        return ("Удалить сборку Xcode?",
                f"Сборка проекта «{derived_label(ws)}» занимает {size}, её не открывали {age(idle)}.",
                "Исходники не трогаются. Xcode пересоберёт её при следующем запуске за несколько минут.")
    if item.sweep == "sims_ask":
        return ("Стереть симулятор?",
                f"Симулятор «{item.meta.get('name', name)}» занимает {size}, не запускался {age(idle)}.",
                "Устройство остаётся в списке; стираются установленные приложения и их данные."
                " Выключен и никем не занят.")
    if item.sweep == "worktree_ask":
        return ("Удалить воркtree?",
                f"Воркtree «{item.meta.get('name', name)}» занимает {size}: правок нет, всё выгружено,"
                f" тишина {age(idle)}.",
                "Ветка и коммиты остаются в репозитории. Сессия, работавшая в этой папке, в неё"
                " уже не вернётся. git сам откажет, если появятся правки.")
    if item.sweep == "tmp_builds_ask":
        return ("Удалить временную сборку?",
                f"Сборка во временной папке «{name}» занимает {size} и молчит {age(idle)}, а места мало.",
                "Её никто не держит и не упоминает. Удаляются только пересобираемые части;"
                " если сессия вернётся, соберёт заново за несколько минут.")
    if item.sweep == "jobs_cache_ask":
        return ("Удалить кэш сборки задачи?",
                f"Фоновая задача {item.meta.get('job', '')} на паузе ({item.meta.get('state') or 'без статуса'}),"
                f" её кэш сборки «{name}» занимает {size} и не менялся {age(idle)}.",
                "Это пересоздаваемая сборка: код и результаты задачи не трогаются. Если задачу"
                " продолжить, она соберёт кэш заново за несколько минут.")
    if item.sweep == "jobs_tmp_ask":
        return ("Удалить файлы задачи?",
                f"Фоновая задача {item.meta.get('job', '')} завершилась ({item.meta.get('state') or 'без статуса'}),"
                f" но к её сессии ещё можно вернуться. Её временные файлы занимают {size},"
                f" не менялись {age(idle)}.",
                "Разговор сохранится, а скриншоты, выводы и скрипты задачи — нет: если продолжить"
                " сессию, агент их не найдёт. Кэши сборки уходят отдельно без вопросов.")
    if item.sweep == "codex_refs_ask":
        dirs = item.meta.get("dirs") or []
        names = _codex_dirs_text(dirs)
        return ("Удалить снимки Codex с крупными файлами?",
                f"В репозитории «{item.meta.get('name', name)}» служебные снимки Codex"
                f" ({item.meta.get('count', 0)} шт., refs/codex) держат {size} файлов, которых нет ни в одной"
                f" ветке: {names}.",
                "Пропадёт только откат этих ходов Codex; файлы в рабочей папке, ветки и коммиты останутся."
                " Затем DiskPulse уплотнит хранилище git (git repack и prune), если git в репозитории сейчас не"
                " работает, — иначе сделает это позже, — и допишет " + names + " в .git/info/exclude:"
                " Codex перестанет их снимать, а git status — показывать.")
    if item.sweep == "caches_ask":
        return ("Удалить кэш приложения?",
                f"Кэш «{name}» занимает {size} и не обновлялся {age(idle)}. "
                f"Движок не знает это приложение, поэтому спрашивает.",
                "Никто его не держит открытым. Приложение пересоздаст кэш при следующем запуске.")
    return ("Удалить временную папку?",
            f"Во временной папке «{name}» лежит {size}, её не трогали {age(idle)}. "
            f"Чья она, движок не знает, поэтому спрашивает.",
            "Не открыта ни одной программой, внутри нет git и сокетов. Удаляется навсегда.")


def _declined(declined, path, ident, size):
    no = declined.get(path)
    return bool(no and tuple(no.get("identity", ())) == tuple(ident) and size < no.get("bytes", 0) + DECLINE_REGROW)


def _decision_entry(it, path, ident, prev, now):
    """(запись decisions.json, тот же ли это вопрос, что уже задан)."""
    idle = it.meta.get("idle_s")
    idle = int(now - newest_mtime(path)) if not isinstance(idle, int) else idle
    title, explain, safe = _decision_text(it, idle)
    same = bool(prev and tuple(prev.get("identity", ())) == tuple(ident))
    entry = {"id": prev["id"] if same else hashlib.sha1(f"{path}:{ident}".encode()).hexdigest()[:12],
             "sweep": it.sweep, "path": path, "short": short(path), "bytes": it.size, "idle_s": idle,
             "title": title, "explain": explain, "safe": safe, "identity": list(ident),
             "created": prev["created"] if same else int(now), "expires": int(now + DECISION_TTL)}
    if isinstance(it.meta.get("refs"), dict):
        entry["refs"] = it.meta["refs"]   # снимки Codex: удаляются только показанные
    if isinstance(it.meta.get("parts"), dict):
        entry["parts"] = it.meta["parts"]   # части сборки: удаляются только показанные (те же inode)
    if isinstance(it.meta.get("owner"), dict):
        entry["owner"] = it.meta["owner"]   # сборка живой сессии: кто её держит (задача, процесс, ветка)
    return entry, same


def clear_live_build_questions():
    if any(x.get("sweep") == "live_build_ask" for x in load_decisions()["pending"]):
        def clear(fresh):
            fresh["pending"] = [x for x in fresh["pending"] if x.get("sweep") != "live_build_ask"]
        update_decisions(clear)


def scan_live_build_decisions(free, crisis=False, now=None, ctx=None):
    """Сборки живых владельцев → вопросы человеку (heuristics.ask_live_builds). Зовёт постоянный
    процесс pressure.py ниже 8 ГБ или в кризисе, не чаще раза в 5 мин. Только читает и пишет
    decisions.json: удаляет лишь `decide --approve`. shadow — только строка в журнал shadow."""
    now = now or time.time()
    if config().get("auto_idle_build_cache") is True:
        clear_live_build_questions()
        return []
    mode = heuristic_mode("ask_live_builds", config())
    if mode == "off":
        return []
    ctx = ctx or Ctx("decide-scan", ask=True, live=guard_live(fresh=True))
    ctx.crisis = bool(crisis)
    ctx.ask_free = free
    ctx.live_probe = True
    MEASURED_IDENTITIES.clear()
    items = [i for i in collect(ctx, only={"live_build_ask"}, quiet=True) if i.target]
    if mode == "shadow":
        for it in items:
            shadow_log("ask_live_builds:" + hashlib.sha1(it.target.encode()).hexdigest()[:10], now,
                       would="ask", actual="none", path=short(it.target), bytes=it.size,
                       idle_s=it.meta.get("idle_s"), owner=it.meta.get("owner"), free_bytes=free)
        return []
    d = load_decisions()
    declined = {p: v for p, v in d["declined"].items() if decline_active(v, now)}
    old = {x["path"]: x for x in d["pending"] if x.get("expires", 0) > now and not is_memory_decision(x)
           and not is_build_decision(x)}
    pending, new = [], []
    for it in sorted(items, key=lambda i: -i.size):
        path = canonical(it.target)
        ident = MEASURED_IDENTITIES.get(path)
        if ident is None or _declined(declined, path, ident, it.size):
            continue
        entry, same = _decision_entry(it, path, ident, old.get(path), now)
        pending.append(entry)
        if not same:
            new.append(entry)
        if len(pending) >= DECISION_MAX:
            break
    paths = {e["path"] for e in pending}

    def merge(fresh):
        # Прежние вопросы о сборках живых сессий заменяются свежими (ожила — вопрос снят),
        # остальные вопросы и ответы не трогаются.
        keep = [x for x in fresh["pending"] if x.get("sweep") != "live_build_ask"
                and (is_build_decision(x) or x.get("path") not in paths)]
        builds = [x for x in keep if is_build_decision(x)]   # пауза сборок — впереди
        fresh["pending"] = builds + [x for x in keep if not is_build_decision(x)] + pending
    update_decisions(merge)
    return new


def scan_decisions(free, now=None, ctx=None):
    """Кандидаты ask → очередь решений. Только читает файлы. Возвращает новые."""
    now = now or time.time()
    ctx = ctx or Ctx("decide-scan", ask=True)
    MEASURED_IDENTITIES.clear()
    items = [i for i in collect(ctx, only=ASK_SWEEPS, quiet=True) if i.tier == "ask" and i.target]
    d = load_decisions()
    declined = {p: v for p, v in d["declined"].items() if decline_active(v, now)}
    old = {x["path"]: x for x in d["pending"] if x.get("expires", 0) > now and not is_memory_decision(x)
           and not is_build_decision(x)}
    # Вытеснитель включён: пересобираемое уходит само, человека о нём не спрашиваем.
    # Сборки задач на паузе — только если разрешены; воркtree и симуляторы — как раньше.
    auto = set()
    if heuristic_mode("pressure_evict", config()) == "on":
        auto = {"derived_ask", "tmp_builds_ask"}
        if config().get("evict_paused_job_builds") is True:
            auto.add("jobs_cache_ask")
    pending, new = [], []
    for it in sorted(items, key=lambda i: -i.size):
        if it.sweep in auto:
            continue
        path = canonical(it.target)
        if any(p["path"] == path for p in pending):
            continue   # тот же объект из двух уборок (кэш задачи на паузе и сборка живой сессии)
        ident = MEASURED_IDENTITIES.get(path)
        if ident is None:
            continue
        if _declined(declined, path, ident, it.size):
            continue   # человек уже сказал «оставить»
        if path not in old and not (free is not None and free < DECISION_FREE_GB * GB) and it.size < DECISION_BIG:
            continue   # места хватает — не дёргать по мелочи
        entry, same = _decision_entry(it, path, ident, old.get(path), now)
        session_title = job_session_title(ctx.jobs.get(it.meta.get("job"), {})) if it.meta.get("job") else ""
        if session_title:
            entry["session_title"] = session_title
        pending.append(entry)
        if not same:
            new.append(entry)
        if len(pending) >= DECISION_MAX:
            break
    def merge(fresh):
        # Поиск шёл до минуты: вопросы о памяти и ответы, пришедшие за это время, не стирать.
        mem = [x for x in fresh["pending"] if (is_memory_decision(x) or is_build_decision(x))
               and x.get("expires", 0) > now]
        builds = [x for x in mem if is_build_decision(x)]   # пауза сборок — впереди
        fresh["pending"] = builds + [x for x in mem if not is_build_decision(x)] + pending
        fresh["declined"] = {p: v for p, v in fresh["declined"].items() if decline_active(v, now)}
    update_decisions(merge)
    return new


def _decision_parts(x):
    """Части, которые удаляет решение (tmp_builds_ask удаляет не корень, а части
    сборки внутри него): {путь: inode}, только внутри самого корня."""
    parts = x.get("parts")
    if not isinstance(parts, dict):
        return {}
    root = x["path"].rstrip("/") + "/"
    return {p: v for p, v in parts.items() if isinstance(p, str) and p.startswith(root)
            and "/" not in p[len(root):] and isinstance(v, list) and len(v) == 3}


def is_memory_decision(x):
    return str(x.get("sweep", "")).startswith("mem_")


DECISIONS_UI = os.path.join(STATE_DIR, "decisions-ui")


def decisions_ui_alive():
    """DiskPulse с панелью решений отмечается здесь раз в 5 мин. Нет свежей
    отметки (старая версия, приложение закрыто или упало) — спросить уведомлением."""
    try:
        return time.time() - os.path.getmtime(DECISIONS_UI) < 15 * 60
    except OSError:
        return False


def answer_decision(decision_id, approve, wait=90, by=None):
    """Ответ на вопрос. by — кто отказал (human / agent; см. decline_source).
    Возвращает словарь для DiskPulse."""
    d = load_decisions()
    x = next((p for p in d["pending"] if p.get("id") == decision_id), None)
    if x is None:
        raise Refused("Решение не найдено или уже принято")
    if is_memory_decision(x):
        return answer_memory_decision(x, approve)
    if is_build_decision(x):
        return answer_build_decision(x, approve, by=by)
    now = time.time()

    def forget(fresh):
        fresh["pending"] = [p for p in fresh["pending"] if p.get("id") != decision_id]
        if not approve:
            ttl = DECLINE_AGENT_TTL if who == "agent" else DECLINE_FORGET
            fresh["declined"][x["path"]] = {"ts": int(now), "bytes": x["bytes"], "identity": x["identity"],
                                            "by": who, "expires": int(now + ttl)}
    who = decline_source(by)
    if not approve:
        update_decisions(forget)
        journal_note(x, "оставлено по решению человека" if who == "human"
                     else f"оставлено по ответу агента на {DECLINE_AGENT_TTL // HOUR} ч")
        return {"ok": True, "kept": x["short"], "by": who}
    if now > x.get("expires", 0):
        update_decisions(forget)
        raise Refused("Решение устарело — движок проверит и спросит заново")
    assert_config()
    lock = Lock()
    deadline = time.time() + wait
    while not lock.acquire():
        if lock.error or time.time() > deadline:
            raise Refused(lock.error or "Идёт другая уборка — попробуйте через минуту")
        time.sleep(3)
    global ASK_PATHS, ASK_REFS
    ASK_PATHS = {x["path"]}
    ASK_REFS = x.get("refs") if isinstance(x.get("refs"), dict) else None
    try:
        ctx, results, free_after, status = run_clean(
            load_state(), "decision", "decision", ask=True, only={x["sweep"]}, budget=300,
            approved_identities={x["path"]: x["identity"], **_decision_parts(x)})
    finally:
        ASK_PATHS = None
        ASK_REFS = None
        lock.release()
    update_decisions(forget)
    if results.get(x["sweep"]) or (x["sweep"] == "codex_refs_ask" and x["sweep"] in results):
        # Снимки Codex удалены, а уплотнение могло отложиться — место освободится позже.
        out = {"ok": True, "freed": results[x["sweep"]], "free_after": free_after, "path": x["short"]}
        note = next((s.split(": ", 1)[-1] for s in ctx.skipped + ctx.failed), None)
        if note:
            out["note"] = note
        return out
    why = next((s.split(": ", 1)[-1] for s in ctx.skipped + ctx.failed), None)
    return {"ok": False, "reason": why or "объект изменился или занят — не удалён", "path": x["short"]}


def journal_pressure(event, meta, why):
    """Что сделал вытеснитель: строка в журнал удалённого (что, откуда, сколько, почему, кем)."""
    if event not in ("removed", "restored", "held"):
        return
    rec = {"ts": dt.datetime.now().isoformat(timespec="seconds"), "trigger": "pressure",
           "sweep": "pressure_" + str(meta.get("kind")), "tier": "auto", "event": event, "why": why,
           "bytes": meta.get("bytes"), "approved": False, "n_paths": 1, "paths": [short(meta.get("orig"))],
           "idle_s": meta.get("idle_s"), "task_tier": meta.get("tier"), "job": meta.get("job"),
           "free_before": meta.get("free_before")}
    append_json_record(REMOVED_LOG, rec)


def record_pressure(report):
    """Крупное вытеснение попадает в историю статуса под своим именем, а не как чистка."""
    def change(state):
        hist = state.get("history", [])
        total = sum(r.get("bytes") or 0 for r in report.get("removed") or [])
        hist.append({"ts": dt.datetime.now().isoformat(timespec="seconds"), "trigger": "pressure", "tier": "auto",
                     "free_before": report.get("free_before"), "free_after": report.get("free_after"),
                     "freed_estimate": total, "freed_df": None, "completed_items": len(report.get("removed") or []),
                     "blocked_bytes": 0, "skipped": [], "failed": []})
        state["history"] = hist[-30:]
    lock = Lock()
    if not lock.acquire():
        return False   # идёт большая чистка: история подождёт, журнал удалённого уже записан
    try:
        state = load_state()
        change(state)
        save_state(state)
        return True
    finally:
        lock.release()


def journal_note(x, why):
    """Отказ человека тоже в журнале: видно, что спрашивали и что ответили."""
    append_json_record(REMOVED_LOG, {"ts": dt.datetime.now().isoformat(timespec="seconds"), "trigger": "decision",
                           "sweep": x["sweep"], "tier": "ask", "why": why, "bytes": x["bytes"],
                           "approximate": False, "approved": False, "kept": True, "n_paths": 0,
                           "paths": [x["short"]]})



# --- Сессии агентов: инвентарь, неактивность, бэкап, удаление ----------------
#
# Сессия агента — то, что оставляет за собой одна задача: tmp фоновой задачи
# Claude (~/.claude/jobs/<id>/tmp), воркtree Claude (**/.claude/worktrees/<имя>)
# и Codex (~/.codex/worktrees/<имя>/<репо>), артефакты треда Codex
# (~/.codex/visualizations/<гггг>/<мм>/<дд>/<тред>) и сборки в /private/tmp,
# привязанные к ней по имени (без привязки — «ничья»). 2026-10: за неделю
# скопилось ~23 ГБ таких остатков, и ни одна уборка их не предлагала (~/.codex
# был закрыт целиком, mtime файлов Codex — 2036 г., кандидаты искались только
# при нехватке места). Здесь — единая модель: кто владелец, когда была последняя
# активность, кто её держит и чем рискуем при удалении.
#
# Неактивна = нет активности session_idle_hours (24 ч; время из будущего не в
# счёт), ни один процесс не держит и не упоминает её пути, транскрипт сессии не
# трогали за этот срок. Независимо от свободного места: watch проверяет раз в
# session_scan_hours и предлагает заранее. Ничего не удаляется без явного
# согласия (окно DiskPulse или `session --approve`); прямо перед удалением всё
# проверяется заново (отпечаток сессии), и данные сначала уходят в бэкап.

SESSIONS_FILE = os.path.join(STATE_DIR, "sessions.json")
SESSIONS_STATE = os.path.join(STATE_DIR, "sessions-state.json")   # «оставить», объявленные события
BACKUP_ROOT = os.path.join(STATE_DIR, "backups")
SESSION_IDLE_HOURS = 24
SESSION_SCAN_HOURS = 6
BACKUP_DAYS = 14
BACKUP_UNTRACKED_MB = 50       # неотслеживаемые (и игнорируемые, не кэш) файлы воркtree в архив
BACKUP_ARTIFACTS_MB = 50       # текстовые артефакты (json/log/md/txt…) в архив
BACKUP_HASH_MAX = MB           # sha256 в манифесте — для файлов не больше
BACKUP_MAX_FILES = 200_000
SESSION_SHOW_MIN = 5 * MB      # мельче — не показывать в окне
TMP_SESSION_MIN = 50 * MB      # ничья папка в /private/tmp — от такого размера
SESSION_SCAN_BUDGET = 150      # с на весь инвентарь; не успели — сессия «не проверена»
SESSION_KEEP_FORGET = 30 * DAY
ACTIVITY_LIMIT = 400_000       # записей на обход одной сессии
ACTIVITY_SECONDS = 20.0
# Пересобираемое и служебное: внутри смотрим только каталоги (активность), в
# бэкап не берём.
REBUILD_DIRS = {"node_modules", ".build", "DerivedData", "build", "dist", ".next", "target", "__pycache__",
                ".venv", "venv", "Pods", ".gradle", ".swiftpm", "ModuleCache", "ModuleCache.noindex",
                ".cache", ".pytest_cache", ".mypy_cache", ".turbo", ".parcel-cache", "SourcePackages",
                # Codex собирает прямо в артефакты треда: swift build --scratch-path,
                # xcodebuild -derivedDataPath (~/.codex/visualizations/…/<тред>/<имя>/…)
                "spm-build", "xcode-build"}
TEXT_EXTS = {"json", "jsonl", "log", "md", "txt", "csv", "tsv", "yaml", "yml", "toml", "ini", "xml", "html",
             "patch", "diff", "sh", "py", "swift", "js", "ts", "tsx", "jsx", "css", "plist", "strings", "rtf"}
MEDIA_EXTS = {"wav", "aif", "aiff", "caf", "m4a", "mp3", "flac", "mov", "mp4", "m4v", "webm", "avi", "png", "jpg",
              "jpeg", "gif", "heic", "tif", "tiff", "webp", "bmp", "pdf", "trace", "zip", "gz", "tar"}
SESSION_KINDS = {"claude_job": "cj", "claude_worktree": "cw", "codex_worktree": "xw",
                 "codex_artifacts": "xa", "tmp": "tm", "antigravity": "ag"}
WORKTREE_KINDS = ("claude_worktree", "codex_worktree")
# Сессии делятся по агенту: agent_id → как показывать. "" — чья, неизвестно
# (ничья папка в /private/tmp). Окно фильтрует по agent_id, `session --id all
# --agent X` чистит кэш только у сессий этого агента.
AGENT_NAMES = {"claude": "Claude Code", "codex": "Codex", "antigravity": "Antigravity", "gemini": "Gemini CLI",
               "cursor": "Cursor", "opencode": "OpenCode", "hermes": "Hermes", "qwen": "Qwen Code",
               "aider": "Aider", "copilot": "Copilot"}
_AGENT_BY_LABEL = {"Claude": "claude", "Codex": "codex", "Antigravity": "antigravity"}
_KIND_AGENT = {"claude_job": "Claude", "claude_worktree": "Claude", "codex_worktree": "Codex",
               "codex_artifacts": "Codex", "antigravity": "Antigravity", "tmp": ""}
# Ничья запись /private/tmp — по слову агента в имени (claude-build, x_codex, gemini.tmp).
_TMP_AGENT_RE = re.compile(r"(?:^|[^a-z0-9])(claude|codex|antigravity|gemini|cursor|opencode|hermes|qwen|aider|copilot)"
                           r"(?:$|[^a-z])")
# Сессии других агентов «только просмотр» (view_only): показываются, но целиком
# не удаляются; есть временные файлы — чистятся только они. Сейчас таких нет:
# Antigravity удаляет неактивный разговор целиком по согласию человека (решение
# пользователя 2026-10-29: насовсем, без копии — бэкап занял бы столько же места).
VIEW_ONLY_KINDS = ()
VIEW_ONLY_TEXT = "только просмотр: удалять сессии этого агента DiskPulse пока не умеет"
CACHE_ONLY_TEXT = "сам разговор DiskPulse не удаляет — только временные файлы"
# Antigravity (Google, ~/.gemini/antigravity): разговор = conversations/<id>.db|pb
# + brain/<id>/ (планы, скриншоты, логи); заголовки — conversation_summaries.db.
ANTIGRAVITY = H(".gemini", "antigravity")
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def tmp_agent(name):
    """agent_id ничьей записи /private/tmp по имени; "" — не понять."""
    m = _TMP_AGENT_RE.search(name.lower())
    return m.group(1) if m else ""
SESSION_PENDING = None         # пункты session_act (только внутри session_action)
SESSION_THREADS = 6


def _cfg_number(key, default, minimum=0):
    v = CFG.get(key)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v < minimum:
        return default
    return v


def session_idle_hours():
    return _cfg_number("session_idle_hours", SESSION_IDLE_HOURS, 1)


def session_scan_hours():
    return _cfg_number("session_scan_hours", SESSION_SCAN_HOURS, 1)


def backup_days():
    return _cfg_number("backup_days", BACKUP_DAYS, 1)


def clean_title(text, limit=72):
    """Первая содержательная строка заголовка/запроса (у Codex title — весь запрос)."""
    if not isinstance(text, str):
        return ""
    if "## My request:" in text:
        text = text.split("## My request:", 1)[1]
    for line in text.splitlines():
        line = re.sub(r"&#x20;|\\+$", "", line)
        line = re.sub(r"^[#>*\-\s]+", "", line).strip(" *`")
        if not line or line.lower().startswith(("files mentioned", "image attachment", "distinguish instructions")):
            continue
        return line if len(line) <= limit else line[:limit - 1].rstrip() + "…"
    return ""


def _sqlite_uri(path, mode):
    return "file:" + path.replace("%", "%25").replace("?", "%3f").replace("#", "%23") + "?" + mode


def codex_threads():
    """{тред: {"title", "cwd", "updated"}} — из ~/.codex/state_*.sqlite, ТОЛЬКО
    чтение (mode=ro, при неудаче immutable=1), запасной путь — session_index.jsonl.
    Ошибка — {} (тогда показываем thread-id). Сами файлы Codex движок не меняет."""
    out = {}

    def num(p):
        m = re.search(r"_(\d+)\.sqlite$", p)
        return int(m.group(1)) if m else -1
    dbs = sorted(glob.glob(os.path.join(glob.escape(CODEX_HOME), "state_*.sqlite")), key=num)
    if dbs:
        try:
            import sqlite3
        except ImportError:
            sqlite3 = None
        for mode in ("mode=ro", "immutable=1"):
            if sqlite3 is None:
                break
            try:
                con = sqlite3.connect(_sqlite_uri(dbs[-1], mode), uri=True, timeout=1)
                try:
                    cols = {r[1] for r in con.execute("pragma table_info(threads)")}
                    name = "name" if "name" in cols else "''"
                    first = "first_user_message" if "first_user_message" in cols else "''"
                    branch = "git_branch" if "git_branch" in cols else "''"
                    rows = con.execute(f"select id, {name}, title, cwd, updated_at, {first}, {branch} "
                                       "from threads").fetchall()
                finally:
                    con.close()
            except Exception:
                continue
            for tid, nm, title, cwd, upd, first, branch in rows:
                if isinstance(tid, str):
                    out[tid] = {"title": clean_title(nm) or clean_title(title),
                                "cwd": cwd if isinstance(cwd, str) else None,
                                "updated": upd if isinstance(upd, (int, float)) else None,
                                "first": first if isinstance(first, str) else "",
                                "branch": branch if isinstance(branch, str) else ""}
            return out
    try:
        with open(os.path.join(CODEX_HOME, "session_index.jsonl"), encoding="utf-8") as fh:
            for line in fh:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if isinstance(d, dict) and isinstance(d.get("id"), str):
                    out[d["id"]] = {"title": clean_title(d.get("thread_name")), "cwd": None, "updated": None}
    except OSError:
        pass
    return out


# --- Контекст сессии: что это была за работа ---------------------------------
#
# Имя воркtree («unified-search») или номер задачи не говорят, что там делали.
# Подпись собирается из того, что агенты уже записали сами, ТОЛЬКО чтением:
# Claude — заголовок сессии (custom-title от /rename, ai-title), первый и
# последний запрос из транскрипта ~/.claude/projects/<папка>/<id>.jsonl, у
# фоновой задачи — intent/detail из state.json; Codex — name/title и
# first_user_message из state_*.sqlite; воркtree — коммиты ветки сверх main.
# Текст обрезается, похожее на ключи/токены заменяется на «•••»; в журналы не
# пишется, живёт только в sessions.json (локальное состояние окна).

CONTEXT_HEAD = 2 * MB          # первый запрос — в начале транскрипта
CONTEXT_TAIL = 512 * 1024      # заголовок и последний запрос — в конце
CONTEXT_FILES = 3              # транскриптов на сессию (самые свежие + самый старый)
_SECRETISH = re.compile(
    r"(?:sk|pk|rk)-[A-Za-z0-9_\-]{12,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
    r"|xox[abprs]-[A-Za-z0-9\-]{10,}|AKIA[0-9A-Z]{16}|eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-.]+"
    r"|\b\d{6,}:[A-Za-z0-9_\-]{30,}|\b[A-Fa-f0-9]{32,}\b|[A-Za-z0-9+/_\-]{40,}={0,2}"
    r"|(?i:(?:password|passwd|пароль|token|secret|api[_ -]?key)\s*[:=]\s*)\S+")


def context_text(text, limit=220):
    """Одна чистая строка для подписи: без тегов и разметки, ключи — «•••»."""
    if not isinstance(text, str):
        return ""
    if "## My request:" in text:
        text = text.split("## My request:", 1)[1]
    text = re.sub(r"<[a-zA-Z_\-]{1,40}>.*?</[a-zA-Z_\-]{1,40}>", " ", text, flags=re.S)
    text = re.sub(r"</?[a-zA-Z_\-]{1,40}[^>]{0,200}>", " ", text)
    # Пути — по последней части (в них имя пользователя, и читать их незачем);
    # пути в самом начале запроса (рабочая папка, вложения) — убрать совсем.
    text = re.sub(r"^\s*(?:(?:~|/(?:Users|private|var|tmp|Volumes))(?:/[^\s/]+)+/?\s*)+", "", text)
    text = re.sub(r"(?:~|/(?:Users|private|var|tmp|Volumes|Library|Applications|opt))(?:/[^\s/\"'`]+)+/?",
                  lambda m: os.path.basename(m.group(0).rstrip("/.,;:")), text)
    text = _SECRETISH.sub("•••", text)
    text = re.sub(r"[`*#>]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip(" -–—:")
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def humanize_slug(slug):
    """«notch-expanded-panel-resize» -> «Notch expanded panel resize»; не слаг — как есть."""
    if not isinstance(slug, str) or not slug.strip():
        return ""
    slug = slug.strip()
    if re.fullmatch(r"[a-z0-9]+(?:[-_][a-z0-9]+)+", slug):
        words = re.split(r"[-_]", slug)
        return " ".join(words)[:1].upper() + " ".join(words)[1:]
    return slug


def claude_project_dir(folder):
    """Папка транскриптов Claude Code для рабочей папки (все не-буквоцифры -> «-»)."""
    return os.path.join(CLAUDE_PROJECTS, re.sub(r"[^A-Za-z0-9]", "-", folder))


_COMMANDISH = re.compile(r"\s*(?:!|/[A-Za-z][\w:-]*(?:\s|$))")   # «! git status», «/clear» — не запрос


def _user_prompt(d):
    """Текст запроса человека из строки транскрипта Claude; служебное — None."""
    if d.get("type") != "user" or d.get("isMeta") or d.get("isSidechain") or d.get("toolUseResult") is not None:
        return None
    m = d.get("message")
    c = m.get("content") if isinstance(m, dict) else None
    if isinstance(c, list):
        c = " ".join(x.get("text", "") for x in c if isinstance(x, dict) and x.get("type") == "text")
    if not isinstance(c, str):
        return None
    c = c.strip()
    if not c or c.startswith(("<", "Caveat:", "[Request interrupted")):
        return None
    return c


def transcript_context(path):
    """{"custom", "ai", "first", "last"} из транскрипта Claude: голова и хвост файла,
    только чтение. Нет файла или прав — {}."""
    out = {}
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as fh:
            head = fh.read(CONTEXT_HEAD)
            tail = b""
            if size > len(head):
                fh.seek(max(len(head), size - CONTEXT_TAIL))
                tail = fh.read()
    except OSError:
        return out
    for chunk, is_tail in ((head, False), (tail, True)):
        for raw in chunk.splitlines():
            kind = None
            probe = raw[:4096].replace(b'"type": "', b'"type":"')
            for k in (b'"type":"custom-title"', b'"type":"ai-title"', b'"type":"last-prompt"', b'"type":"user"'):
                if k in probe:
                    kind = k
                    break
            if kind is None or (kind == b'"type":"user"' and "first" in out and not is_tail):
                continue
            try:
                d = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(d, dict):
                continue
            typ = d.get("type")
            if typ == "custom-title" and isinstance(d.get("customTitle"), str):
                out["custom"] = d["customTitle"]
            elif typ == "ai-title" and isinstance(d.get("aiTitle"), str):
                out["ai"] = d["aiTitle"]
            elif typ == "last-prompt" and isinstance(d.get("lastPrompt"), str):
                if not _COMMANDISH.match(d["lastPrompt"]):   # не команды shell/slash
                    out["last"] = d["lastPrompt"]
            elif typ == "user":
                text = _user_prompt(d)
                if text and _COMMANDISH.match(text):
                    text = None
                if text:
                    if "first" not in out:
                        out["first"] = text
                    if is_tail or size <= len(head):
                        out["last_user"] = text
    if "last" not in out and out.get("last_user"):
        out["last"] = out["last_user"]
    out.pop("last_user", None)
    return out


TRANSCRIPT_CWDS = os.path.join(STATE_DIR, "transcript-cwds.json")
TRANSCRIPT_INDEX_SECONDS = 30.0
SHARED_SESSION_WORKTREES = 2   # сессия, бывшая в большем числе воркtree, — общая: её запрос не про этот
_WT_CWD_RE = re.compile(rb'"cwd": ?"([^"]{1,600}?/\.claude/worktrees/[^"/]{1,200})')


def _wt_key(path):
    """<репо>/.claude/worktrees/<имя> — ключ воркtree без начала пути (симлинки, TCC)."""
    return "/".join(path.rstrip("/").split("/")[-4:])


def transcript_worktree_index(budget=TRANSCRIPT_INDEX_SECONDS):
    """{ключ воркtree: [транскрипт, …]} — в каких транскриптах Claude рабочая папка
    бывала внутри воркtree (сессии часто начинаются в домашней папке и уходят в
    воркtree позже, их транскрипт лежит не в папке воркtree). Транскрипты только
    дописываются, поэтому кэш (размер, mtime, ключи) дочитывает лишь новое;
    не уложились в budget — остальное в следующий раз."""
    cache = _read_json(TRANSCRIPT_CWDS, {})
    files = cache.get("files") if isinstance(cache.get("files"), dict) else {}
    out_files = {}
    deadline = time.monotonic() + budget
    stamped = []
    # Сами сессии и их субагенты: агент с изоляцией в воркtree пишет свой транскрипт
    # в <сессия>/subagents/, его первый запрос — поручение, ради которого создан воркtree.
    for path in glob.glob(os.path.join(glob.escape(CLAUDE_PROJECTS), "*", "*.jsonl")) + \
            glob.glob(os.path.join(glob.escape(CLAUDE_PROJECTS), "*", "*", "subagents", "*.jsonl")):
        try:
            st = os.stat(path)
        except OSError:
            continue
        stamped.append((st.st_mtime, st.st_size, path))
    for mtime, size, path in sorted(stamped, reverse=True):      # свежие первыми
        old = files.get(path) if isinstance(files.get(path), dict) else None
        keys, start = set(), 0
        if old and isinstance(old.get("size"), int) and old["size"] <= size:
            if old["size"] == size and old.get("mtime") == mtime:
                out_files[path] = old
                continue
            keys = set(old.get("keys") or [])
            start = max(0, old["size"] - 4096)
        if time.monotonic() > deadline:
            if old:
                out_files[path] = old
            continue
        try:
            with open(path, "rb") as fh:
                fh.seek(start)
                carry = b""
                while True:
                    chunk = fh.read(8 * MB)
                    if not chunk:
                        break
                    buf = carry + chunk
                    for m in _WT_CWD_RE.findall(buf):
                        keys.add(_wt_key(m.decode("utf-8", "replace")))
                    carry = buf[-4096:]
        except OSError:
            continue
        out_files[path] = {"size": size, "mtime": mtime, "keys": sorted(keys)}
    _write_atomic(TRANSCRIPT_CWDS, json.dumps({"files": out_files}, ensure_ascii=False))
    idx = {}
    for path, v in out_files.items():
        keys = v.get("keys") or []
        for k in keys:
            idx.setdefault(k, []).append((path, len(keys)))
    return idx


def claude_transcripts(folder=None, ids=(), extra=()):
    """Транскрипты Claude сессии: по папке (её каталог в projects) и по id сессий."""
    found = set(extra)
    if folder:
        found.update(glob.glob(os.path.join(glob.escape(claude_project_dir(folder)), "*.jsonl")))
    for sid in ids:
        if isinstance(sid, str) and re.fullmatch(r"[0-9a-fA-F\-]{8,64}", sid):
            found.update(glob.glob(os.path.join(glob.escape(CLAUDE_PROJECTS), "*", sid + ".jsonl")))
    stamped = []
    for f in found:
        try:
            stamped.append((os.path.getmtime(f), f))
        except OSError:
            pass
    return [f for _, f in sorted(stamped)]


def branch_commits(wt, limit=3):
    """Темы коммитов ветки воркtree сверх main/master (новые первыми); [] — своих нет,
    None — не с чем сравнить или git не ответил."""
    for base in ("origin/main", "main", "origin/master", "master"):
        if run(["git", "-C", wt, "rev-parse", "--verify", "-q", base], timeout=20):
            out = run(["git", "-C", wt, "--no-optional-locks", "log", f"-{limit}", "--format=%s",
                       "HEAD", "--not", base], timeout=20)
            if out is None:
                return None
            return [context_text(x, 90) for x in out.splitlines() if x.strip()]
    return None


def session_context(sc, s, folder=None, ids=(), job=None, thread=None, wt=None):
    """s["context"] = {"title", "task", "last", "commits"} — подпись, по которой человек
    узнаёт сессию. Ничего не находится — поля пустые, имя остаётся прежним."""
    ctx = {"title": "", "task": "", "last": "", "commits": []}
    if sc.late():
        s["context"] = ctx
        return
    tr = {}
    files, shared = [], []
    if s.get("agent") == "Claude":
        own, shared = (sc.worktree_transcripts(folder) if folder and s.get("kind") == "claude_worktree"
                       else ([], []))
        files = claude_transcripts(folder, ids, own)
    if files:
        pick = files[-CONTEXT_FILES:]
        if files[0] not in pick:
            pick = [files[0]] + pick[1:]
        for f in pick:                        # старые -> новые: заголовок и последний — из свежего
            got = transcript_context(f)
            for k, v in got.items():
                if k == "first":
                    tr.setdefault("first", v)
                else:
                    tr[k] = v
    if job:
        tr.setdefault("first", job.get("intent") or "")
        if job.get("detail"):
            tr["status"] = job["detail"]
    if thread:
        tr.setdefault("first", thread.get("first") or "")
        if thread.get("title"):
            tr.setdefault("ai", thread["title"])
    name = s.get("name") or ""
    title = context_text(tr.get("custom"), 80)
    ai = humanize_slug(tr.get("ai"))
    if not title and ai and ai.lower().replace(" ", "-") != name.lower():
        title = context_text(ai, 80)
    task = context_text(tr.get("first"))
    if not title and task:
        title = context_text(clean_title(tr.get("first")) or task, 80)
    if not title and job and job.get("name") and job["name"] != name:
        title = humanize_slug(job["name"])
    ctx["title"] = title
    ctx["task"] = task if task and task != title else ""
    last = context_text(tr.get("status") or tr.get("last"), 160)
    ctx["last"] = last if last and last not in (task, title) and not task.startswith(last.rstrip("…")) else ""
    if not files and shared:
        # Своей сессии нет — воркtree вела общая (оркестратор, интеграция). Её запрос
        # не про этот воркtree, поэтому только «из какой сессии», без задачи.
        got = transcript_context(claude_transcripts(extra=shared)[-1])
        parent = context_text(got.get("custom"), 80) or context_text(humanize_slug(got.get("ai")), 80) \
            or context_text(clean_title(got.get("first")), 80)
        if parent:
            ctx["parent"] = parent
    if wt:
        commits = branch_commits(wt)
        ctx["commits"] = commits or []
        ctx["own_commits"] = None if commits is None else len(commits)
        facts = s.get("git") or {}
        ctx["changed"] = [os.path.basename(c) or c for c in facts.get("changed") or []][:3]
        try:
            st = os.lstat(os.path.join(wt, ".git"))
            ctx["started"] = int(getattr(st, "st_birthtime", 0) or st.st_mtime)
        except OSError:
            pass
    s["context"] = ctx


def tree_activity(path, now=None, limit=ACTIVITY_LIMIT, seconds=ACTIVITY_SECONDS, files=None):
    """Последняя активность под path: max(mtime, ctime, birthtime) по всем записям,
    время из будущего не в счёт (activity_time). В пересобираемых кэшах и .git —
    только каталоги (в них сборка создаёт и переименовывает файлы). None — не
    уложились в бюджет, нет прав или другой том: такая сессия не предлагается.
    files — список, куда сложить (путь, размер, mtime) обычных файлов вне кэшей."""
    now = time.time() if now is None else now
    try:
        st = os.lstat(path)
    except OSError:
        return None
    newest = activity_time(st, now)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        if files is not None and stat.S_ISREG(st.st_mode):
            files.append((path, st.st_size))
        return newest
    deadline = time.monotonic() + seconds
    stack, seen = [(path, False)], 0
    while stack:
        cur, in_cache = stack.pop()
        try:
            it = os.scandir(cur)
        except (FileNotFoundError, NotADirectoryError):
            if cur == path:
                return None
            continue
        except OSError:
            return None
        with it:
            for e in it:
                seen += 1
                if seen > limit or time.monotonic() > deadline:
                    return None
                try:
                    is_dir = e.is_dir(follow_symlinks=False)
                    if in_cache and not is_dir:
                        continue
                    est = e.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                except OSError:
                    return None
                if est.st_dev != st.st_dev:
                    return None
                newest = max(newest, activity_time(est, now))
                if is_dir:
                    stack.append((e.path, in_cache or e.name in REBUILD_DIRS or e.name == ".git"))
                elif files is not None and not in_cache and stat.S_ISREG(est.st_mode):
                    files.append((e.path, est.st_size))
    return newest


def _ext(path):
    return os.path.splitext(path)[1].lower().lstrip(".")


def copy_coverage(files, budget):
    """Что из файлов уйдёт в бэкап: (байт в копии, байт без копии)."""
    copied = left = 0
    for _p, size in files:
        if _ext(_p) in TEXT_EXTS and copied + size <= budget:
            copied += size
        else:
            left += size
    return copied, left


def _git_lines(args, cwd, timeout=60):
    out = run(["git", "-C", cwd, "-c", "core.fsmonitor=false", "--no-optional-locks"] + args, timeout=timeout)
    return None if out is None else [l for l in out.splitlines() if l.strip()]


def worktree_repo(wt):
    g = git_dir(wt)
    if g and "/.git/worktrees/" in g:
        return os.path.realpath(g.split("/.git/worktrees/")[0])
    return None


def worktree_git_facts(wt):
    """git-ответы о воркtree: dirty (число строк status), head, branch, pushed
    (HEAD есть в удалённой ветке или влит в main/master), remote_github.
    Любой None — git не ответил (= неизвестно = целиком нельзя)."""
    status = _git_lines(["status", "--porcelain", "--untracked-files=normal"], wt)
    head = _git_lines(["rev-parse", "HEAD"], wt)
    branch = run(["git", "-C", wt, "symbolic-ref", "--short", "-q", "HEAD"], timeout=30)
    remote = _git_lines(["branch", "-r", "--contains", "HEAD"], wt)
    pushed = None
    if remote is not None:
        pushed = bool([r for r in remote if "->" not in r] or remote)
        if not pushed:
            for ref in ("main", "master", "origin/main", "origin/master"):
                ok = run(["git", "-C", wt, "rev-parse", "--verify", "-q", ref], timeout=30)
                if ok and run(["git", "-C", wt, "merge-base", "--is-ancestor", "HEAD", ref], timeout=30) is not None:
                    pushed = True
                    break
    urls = _git_lines(["remote", "-v"], wt) or []
    return {"dirty": None if status is None else len(status),
            "changed": [ln[3:].strip().strip('"').rstrip("/") for ln in (status or [])[:4]],
            "head": head[0] if head else None,
            "branch": (branch or "").strip() or None,
            "pushed": pushed,
            "github": any("github.com" in u for u in urls)}


def ignored_keepers(wt, limit_bytes):
    """Игнорируемые git файлы, которые не кэш (.env, локальные настройки):
    `git worktree remove` удалит их молча, поэтому они идут в бэкап.
    (список путей, байт) или None — git не ответил / не уложились."""
    out = run(["git", "-C", wt, "-c", "core.fsmonitor=false", "--no-optional-locks", "ls-files", "-z",
               "--others", "--ignored", "--exclude-standard", "--directory"], timeout=60)
    if out is None:
        return None
    paths, total = [], 0
    for rel in [r for r in out.split("\0") if r]:
        if any(part in REBUILD_DIRS for part in rel.rstrip("/").split("/")):
            continue
        full = os.path.join(wt, rel.rstrip("/"))
        if os.path.islink(full):
            continue
        if os.path.isdir(full):
            for cur, dirs, files in os.walk(full):
                dirs[:] = [d for d in dirs if d not in REBUILD_DIRS and d != ".git"
                           and not os.path.islink(os.path.join(cur, d))]
                for f in files:
                    fp = os.path.join(cur, f)
                    try:
                        st = os.lstat(fp)
                    except OSError:
                        continue
                    if stat.S_ISREG(st.st_mode):
                        paths.append(fp)
                        total += st.st_size
                if len(paths) > BACKUP_MAX_FILES or total > limit_bytes * 4:
                    return paths, total
        else:
            try:
                st = os.lstat(full)
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode):
                paths.append(full)
                total += st.st_size
    return paths, total


def untracked_files(wt):
    out = run(["git", "-C", wt, "-c", "core.fsmonitor=false", "--no-optional-locks", "ls-files", "-z",
               "--others", "--exclude-standard"], timeout=60)
    if out is None:
        return None
    return [os.path.join(wt, r) for r in out.split("\0") if r]


WORKTREE_CACHE_GLOBS = (".build", "Packages/*/.build", "node_modules", "*/node_modules", "*/*/node_modules")


def worktree_cache_parts(wt):
    found = []
    for g in WORKTREE_CACHE_GLOBS:
        for c in glob.glob(os.path.join(glob.escape(wt), g)):
            if os.path.isdir(c) and not os.path.islink(c) and permitted(c):
                found.append(os.path.realpath(c))
    # вложенные (node_modules внутри node_modules) не дублировать
    found = sorted(set(found))
    return [c for c in found if not any(c.startswith(o + "/") for o in found if o != c)]


class SessionScan:
    """Общие факты одного прохода: процессы, транскрипты, треды Codex, задачи."""

    def __init__(self, now=None, live=None, budget=SESSION_SCAN_BUDGET):
        self.now = now or time.time()
        self.live = live or Live()
        self.idle_need = session_idle_hours() * HOUR
        self.index = session_index(now=self.now, window=self.idle_need)
        self.threads = codex_threads()
        self.jobs = load_jobs()
        self.deadline = time.monotonic() + budget
        self.backup_limit = _cfg_number("backup_untracked_mb", BACKUP_UNTRACKED_MB) * MB
        self.artifact_limit = _cfg_number("backup_artifacts_mb", BACKUP_ARTIFACTS_MB) * MB
        self.state = _read_json(SESSIONS_STATE, {})

    def late(self):
        return time.monotonic() > self.deadline

    def procs_state(self, paths):
        if not self.live.ps_ok or not self.live.lsof_ok:
            return "unknown"
        for p in paths:
            if self.live.busy(p) or self.live.cmd_mentions(os.path.realpath(p)):
                return "bad"
        return "ok"

    def transcript_ts(self, folder=None, ids=()):
        """Время последнего касания транскрипта сессии за порог; None — не трогали;
        неполный индекс — «сейчас» (держать)."""
        if not self.index.get("complete", False):
            return self.now
        best = None
        if folder:
            best = session_warm_in(self.index, folder)
        for i in ids:
            ts = self.index.get("ids", {}).get(i)
            if ts:
                best = max(best or 0, ts)
        return best

    def worktree_transcripts(self, wt):
        """Транскрипты Claude, где рабочая папка бывала внутри воркtree (индекс — один на проход):
        ([своя сессия — была в 1–2 воркtree], [общая — ходила по многим])."""
        if getattr(self, "_wt_index", None) is None:
            self._wt_index = transcript_worktree_index()
        own, shared = [], []
        for path, n in self._wt_index.get(_wt_key(wt), []):
            (own if n <= SHARED_SESSION_WORKTREES else shared).append(path)
        return own, shared

    def thread_for_cwd(self, root):
        best = None
        for tid, t in self.threads.items():
            cwd = t.get("cwd")
            if cwd and (cwd == root or cwd.startswith(root + "/")):
                if best is None or (t.get("updated") or 0) > (best[1].get("updated") or 0):
                    best = (tid, t)
        return best


def _part(path, cat, size, copy):
    return {"path": path, "cat": cat, "bytes": int(size), "copy": copy}


def _ident(path):
    try:
        return list(identity(os.lstat(path)))
    except OSError:
        return None


def _finish(sc, s, activity_paths, extra_ts=()):
    """Общая часть: активность, процессы, итоговые флаги и отпечаток."""
    now = sc.now
    last = None
    unknown = False
    for p in activity_paths:
        ts = tree_activity(p, now)
        if ts is None:
            unknown = True
        else:
            last = max(last or 0, ts)
    for ts in extra_ts:
        if ts is not None and ts <= now + FUTURE_SLACK:
            last = max(last or 0, ts)
    s["last_activity"] = None if unknown else last
    s["idle_s"] = None if s["last_activity"] is None else max(0, int(now - s["last_activity"]))
    s["checks"]["procs"] = sc.procs_state(s["paths"])
    if CURRENT_JOB and any(p == CURRENT_JOB or p.startswith(CURRENT_JOB + "/") for p in s["paths"]):
        s["checks"]["procs"] = "bad"   # задача, в которой запущен сам движок
    blockers = s["blockers"]
    if unknown:
        blockers.insert(0, {"code": "unchecked", "text": "не удалось проверить активность (обход не уложился)"})
    if s["checks"]["procs"] == "bad":
        blockers.insert(0, {"code": "busy", "text": "её держит или упоминает живой процесс"})
    elif s["checks"]["procs"] == "unknown":
        blockers.insert(0, {"code": "unchecked", "text": "не удалось проверить процессы"})
    pinned = any(p == q or p.startswith(q + "/") for p in s["paths"] for q in PIN_PATHS) or \
        (s["kind"] == "claude_job" and s.get("job") in PIN_JOBS)
    s["pinned"] = pinned
    s["inactive"] = bool(s["idle_s"] is not None and s["idle_s"] >= sc.idle_need
                         and s["checks"]["procs"] == "ok")
    cache = [p for p in s["parts"] if p["cat"] == "cache"]
    s["cache_bytes"] = sum(p["bytes"] for p in cache)
    whole_blockers = [b for b in blockers if b["code"] not in ("unchecked", "busy")]
    s["whole_reason"] = "; ".join(b["text"] for b in whole_blockers) or None
    s["can_cache"] = bool(s["inactive"] and not pinned and cache)
    s["can_whole"] = bool(s["inactive"] and not pinned and not whole_blockers and s.get("whole_bytes", 0) > 0)
    s["freeable"] = s["whole_bytes"] if s["can_whole"] else (s["cache_bytes"] if s["can_cache"] else 0)
    fp = {"kind": s["kind"], "paths": s["paths"],
          "parts": sorted((p["path"], tuple(_ident(p["path"]) or ())) for p in s["parts"]),
          "activity": int(s["last_activity"] or 0) // 60, "git": s.get("git_key")}
    s["fingerprint"] = hashlib.sha1(json.dumps(fp, sort_keys=True, default=list).encode()).hexdigest()[:16]
    s["fp_detail"] = {"activity": fp["activity"], "parts": hashlib.sha1(repr(fp["parts"]).encode()).hexdigest()[:8],
                      "git": s.get("git_key")}
    kept = (sc.state.get("kept") or {}).get(s["id"])
    s["kept"] = bool(isinstance(kept, dict) and kept.get("fp") == s["fingerprint"]
                     and now - kept.get("ts", 0) < SESSION_KEEP_FORGET)
    s["offered"] = bool(s["inactive"] and not pinned and not s["kept"] and s["size"] >= SESSION_SHOW_MIN)
    s["listed"] = s["offered"]   # видна в окне (у «только просмотр» — своё правило)
    if s["kind"] in VIEW_ONLY_KINDS:
        _view_only(s)
    return s


def _view_only(s):
    """Сессия другого агента: целиком — никогда; временные файлы («кэш») — можно,
    если есть и сессия неактивна. Без них — только просмотр."""
    s["blockers"] = [b for b in s["blockers"] if b["code"] not in ("view_only", "cache_only")]
    s["listed"] = bool(s.get("offered"))
    s["can_whole"] = False
    s["view_only"] = not s.get("can_cache")
    if s["view_only"]:
        s["blockers"].append({"code": "view_only", "text": VIEW_ONLY_TEXT})
        s["can_cache"] = s["offered"] = False
        s["freeable"] = 0
        s["whole_reason"] = VIEW_ONLY_TEXT
    else:
        s["blockers"].append({"code": "cache_only", "text": CACHE_ONLY_TEXT})
        s["freeable"] = s["cache_bytes"]
        s["whole_reason"] = CACHE_ONLY_TEXT
    return s


def _base(kind, key, root, agent, name, project, paths=None, title="", agent_id=None):
    sid = SESSION_KINDS[kind] + "-" + (key if re.match(r"^[0-9a-f]{8}$", key or "")
                                       else hashlib.sha1(key.encode()).hexdigest()[:10])
    if agent_id is None:
        agent_id = _AGENT_BY_LABEL.get(agent, "")
    return {"id": sid, "kind": kind, "agent": agent, "agent_id": agent_id, "name": name, "title": title,
            "project": project,
            "root": root, "paths": paths or [root], "parts": [], "blockers": [],
            "checks": {"procs": "unknown", "clean": "na", "pushed": "na"}, "size": 0, "whole_bytes": 0,
            "context": {"title": "", "task": "", "last": "", "commits": []}}


def inspect_worktree(sc, kind, wt, repo=None):
    """Воркtree Claude или Codex. Целиком — только чистый (git status пуст) и
    выгруженный (HEAD в удалённой ветке или влит в main); иначе только кэши."""
    wt = os.path.realpath(wt)
    if not os.path.isfile(os.path.join(wt, ".git")):
        return None   # не связанный воркtree (основной чекаут или мусор) — не наше
    repo = repo or worktree_repo(wt)
    if kind == "codex_worktree":
        name, project, agent = os.path.basename(os.path.dirname(wt)), os.path.basename(wt), "Codex"
    else:
        name, project, agent = os.path.basename(wt), os.path.basename(repo or os.path.dirname(wt)), "Claude"
    th = sc.thread_for_cwd(wt)
    title = th[1].get("title") if th else ""
    wjob = None
    for jid, job in sc.jobs.items():
        where = [w for w in (job.get("worktree"), job.get("cwd")) if w]
        if any(os.path.realpath(w) == wt or w == wt or w.startswith(wt + "/") for w in where):
            wjob = job
            title = title or job.get("name") or ""
            break
    s = _base(kind, wt, wt, agent, name, project, title=title)
    s["repo"] = repo
    for c in worktree_cache_parts(wt):
        s["parts"].append(_part(c, "cache", du(c, timeout=60), "rebuild"))
    s["size"] = du(wt, timeout=120)
    s["whole_bytes"] = s["size"]
    s["parts"].append(_part(wt, "worktree", s["size"], "git"))
    facts = worktree_git_facts(wt) if not sc.late() else {"dirty": None, "pushed": None, "head": None,
                                                           "branch": None, "github": False}
    s["git"] = facts
    s["git_key"] = [facts.get("head"), facts.get("dirty"), facts.get("pushed")]
    if facts["dirty"] is None:
        s["checks"]["clean"] = "unknown"
        s["blockers"].append({"code": "git_unknown", "text": "git не ответил"})
    elif facts["dirty"]:
        s["checks"]["clean"] = "bad"
        s["blockers"].append({"code": "dirty", "n": facts["dirty"],
                              "text": f"{facts['dirty']} {plural(facts['dirty'], 'незакоммиченный файл', 'незакоммиченных файла', 'незакоммиченных файлов')}"})
    else:
        s["checks"]["clean"] = "ok"
    if facts["pushed"] is None:
        s["checks"]["pushed"] = "unknown"
        if facts["dirty"] is not None:
            s["blockers"].append({"code": "git_unknown", "text": "git не ответил"})
    elif not facts["pushed"]:
        s["checks"]["pushed"] = "bad"
        s["blockers"].append({"code": "unpushed", "github": facts["github"],
                              "text": "коммит не на GitHub" if facts["github"] else "коммит не выгружен на remote"})
    else:
        s["checks"]["pushed"] = "ok"
    if not s["blockers"]:
        keep = ignored_keepers(wt, sc.backup_limit)
        if keep is None or keep[1] > sc.backup_limit:
            s["blockers"].append({"code": "ignored_big",
                                  "text": f"игнорируемых файлов (не кэш) больше {fmt(sc.backup_limit)} — без копии не удаляю"})
    # Активность git — коммиты и переключения (HEAD, logs/HEAD). index не в счёт:
    # его mtime обновляет любой `git status` без --no-optional-locks (IDE,
    # другие агенты) — это не работа. Правки видны по самим файлам (ctime).
    g = git_dir(wt)
    stamps = [sc.transcript_ts(folder=wt)]
    for p in ([os.path.join(g, "HEAD"), os.path.join(g, "logs", "HEAD")] if g else []):
        try:
            stamps.append(activity_time(os.lstat(p), sc.now))
        except OSError:
            pass
    if th and th[1].get("updated"):
        stamps.append(th[1]["updated"])
    session_context(sc, s, folder=wt, ids=(wjob or {}).get("sessions") or (), job=wjob,
                    thread=th[1] if th else None, wt=wt if facts.get("head") else None)
    return _finish(sc, s, [wt], stamps)


def plural(n, one, few, many):
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def inspect_job(sc, jid, job):
    """Фоновая задача Claude: tmp (кэши сборки — без вопросов о данных, остальное — данные)."""
    root = job["dir"]
    tmp = os.path.join(root, "tmp")
    if not os.path.isdir(tmp) or os.path.islink(tmp):
        return None
    name = job.get("name") or jid
    project = os.path.basename(job.get("cwd") or "") or "—"
    s = _base("claude_job", jid, root, "Claude", name, project, paths=[tmp])
    s["job"], s["job_state"] = jid, job.get("state")
    caches = job_tmp_caches(tmp)
    for c in caches:
        s["parts"].append(_part(c, "cache", du(c, timeout=60), "rebuild"))
    s["size"] = du(tmp, timeout=120)
    files = []
    if s["size"]:
        tree_activity(tmp, sc.now, files=files)
        cache_set = tuple(c + "/" for c in caches)
        files = [f for f in files if not f[0].startswith(cache_set)]
    copied, left = copy_coverage(files, sc.artifact_limit)
    data_bytes = max(0, s["size"] - sum(p["bytes"] for p in s["parts"]))
    s["parts"].append(_part(tmp, "data", data_bytes, "full" if not left else ("none" if not copied else "partial")))
    s["whole_bytes"] = s["size"]
    if not job.get("terminal"):
        st = job.get("state") or "без статуса"
        s["blockers"].append({"code": "job_open", "state": st,
                              "text": f"задача не завершена ({st})" if job.get("alive") is False
                              else f"сессия задачи открыта ({st})"})
    if job.get("alive"):
        s["checks"]["procs"] = "bad"
    if unsaved_git_work(tmp, skip=caches):
        s["blockers"].append({"code": "git_in_tmp", "text": "в tmp есть несохранённая работа в git"})
    # Только по id сессии задачи: cwd задачи часто — домашняя папка, и «папка»
    # совпала бы с любой сессией на машине.
    stamps = [sc.transcript_ts(ids=job.get("sessions") or ())]
    session_context(sc, s, ids=job.get("sessions") or (), job=job)
    try:
        stamps.append(activity_time(os.lstat(os.path.join(root, "state.json")), sc.now))
    except OSError:
        pass
    out = _finish(sc, s, [tmp], stamps)
    if job.get("alive") and out["checks"]["procs"] == "ok":
        out["checks"]["procs"] = "bad"
        out["inactive"] = out["can_cache"] = out["can_whole"] = out["offered"] = False
        out["freeable"] = 0
    return out


ARTIFACT_CACHE_DEPTH = 4


def artifact_caches(root, depth=ARTIFACT_CACHE_DEPTH):
    """Пересобираемые каталоги внутри артефактов треда Codex (ARTIFACT_CACHE_RE):
    spm-build, xcode-build, .build, DerivedData, node_modules; dd/DD/DDdev — только
    если по содержимому это DerivedData/SwiftPM (job_tmp_cache). Без вложенных,
    без симлинков, каждый ещё раз через permitted()."""
    found, stack = [], [(root, 0)]
    while stack:
        cur, level = stack.pop()
        try:
            entries = list(os.scandir(cur))
        except OSError:
            continue
        for e in entries:
            try:
                if not e.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue
            if ARTIFACT_CACHE_RE.match(e.name) and (not ARTIFACT_DD_RE.match(e.name) or job_tmp_cache(e.path)):
                if permitted(e.path):
                    found.append(e.path)
                continue
            if level + 1 < depth:
                stack.append((e.path, level + 1))
    return sorted(found)


def inspect_artifacts(sc, tid, dirs):
    """Артефакты треда Codex (visualizations): данные; текст — в архив, медиа — без копии."""
    th = sc.threads.get(tid) or {}
    project = os.path.basename(th.get("cwd") or "") or "—"
    dirs = sorted(os.path.realpath(d) for d in dirs)
    s = _base("codex_artifacts", tid, dirs[0], "Codex", th.get("title") or tid, project, paths=dirs,
              title=th.get("title") or "")
    s["thread"] = tid
    session_context(sc, s, thread=th)
    if s["context"]["title"] == s["name"]:
        s["context"]["title"] = ""     # имя уже и есть заголовок треда
    total = 0
    for d in dirs:
        files = []
        tree_activity(d, sc.now, files=files)
        caches = artifact_caches(d)
        cache_set = tuple(c + "/" for c in caches)
        files = [f for f in files if not f[0].startswith(cache_set)]
        copied, left = copy_coverage(files, sc.artifact_limit)
        size = du(d, timeout=60)
        cache_bytes = 0
        for c in caches:
            b = du(c, timeout=60)
            cache_bytes += b
            s["parts"].append(_part(c, "cache", b, "rebuild"))
        total += size
        s["parts"].append(_part(d, "data", max(0, size - cache_bytes),
                                "full" if not left else ("none" if not copied else "partial")))
    s["size"] = s["whole_bytes"] = total
    stamps = [sc.transcript_ts(ids=[tid]), th.get("updated")]
    return _finish(sc, s, dirs, stamps)


def tmp_entries(sc):
    """Верхние записи /private/tmp, которые вообще можно удалить: [(путь, байт)]."""
    out = []
    try:
        entries = list(os.scandir(SHARED_TMP))
    except OSError:
        return out
    for e in entries:
        p = os.path.join(SHARED_TMP, e.name)
        if e.is_symlink() or not permitted(p) or not second_key(p):
            continue
        size = du(p, timeout=60)
        out.append((p, size))
    return out


def _tmp_parts(path, size):
    """Части записи /private/tmp: пересобираемое — кэш, остальное — данные."""
    if os.path.isdir(path) and is_tmp_build_root(path):
        return [_part(c, "cache", du(c, timeout=60), "rebuild") for c in tmp_build_parts(path)] + \
            [_part(path, "data", 0, "full")]
    files = []
    tree_activity(path, files=files)
    copied, left = copy_coverage(files, _cfg_number("backup_artifacts_mb", BACKUP_ARTIFACTS_MB) * MB)
    return [_part(path, "data", size, "full" if not left else ("none" if not copied else "partial"))]


def tmp_owner(name, tokens):
    """Сессия-владелец записи /private/tmp по имени: имя воркtree (от 6 знаков) или id задачи."""
    low = name.lower()
    for token, sid in tokens:
        if re.search(r"(^|[^a-z0-9])" + re.escape(token) + r"($|[^a-z0-9])", low):
            return sid
    return None


def inspect_tmp(sc, path, size):
    name = os.path.basename(path)
    s = _base("tmp", path, path, "", name, "—", agent_id=tmp_agent(name))
    s["parts"] = _tmp_parts(path, size)
    if s["parts"] and s["parts"][-1]["cat"] == "data" and s["parts"][-1]["bytes"] == 0:
        s["parts"][-1]["bytes"] = max(0, size - sum(p["bytes"] for p in s["parts"] if p["cat"] == "cache"))
    s["size"] = s["whole_bytes"] = size
    if os.path.isdir(path) and unsaved_git_work(path, skip=tmp_build_parts(path)):
        s["blockers"].append({"code": "git_in_tmp", "text": "внутри несохранённая работа в git"})
    return _finish(sc, s, [path])


def attach_tmp(sc, s, entries):
    """Записи /private/tmp этой сессии — её части (та же проверка активности)."""
    for path, size in entries:
        parts = _tmp_parts(path, size)
        for p in parts:
            if p["cat"] == "data" and p["bytes"] == 0:
                p["bytes"] = max(0, size - sum(q["bytes"] for q in parts if q["cat"] == "cache"))
            s["parts"].append(p)
        s["paths"].append(path)
        s["size"] += size
        if s["kind"] not in WORKTREE_KINDS:
            s["whole_bytes"] += size
        ts = tree_activity(path, sc.now)
        if ts is None or (s["last_activity"] is not None and ts > s["last_activity"]):
            s["last_activity"] = ts if ts is not None else None
    return s


def _refinish_with_tmp(sc, s, entries):
    """Сессия + её записи /private/tmp: активность, процессы и флаги заново."""
    known = s["last_activity"] is not None
    attach_tmp(sc, s, entries)
    s["blockers"] = [b for b in s["blockers"] if b["code"] not in ("busy", "unchecked")]
    last = s["last_activity"] if known else None
    _finish(sc, s, [], [last] if last else [])
    if last is None:
        s["blockers"].insert(0, {"code": "unchecked", "text": "не удалось проверить активность (обход не уложился)"})
        s["last_activity"] = s["idle_s"] = None
        s["inactive"] = s["can_cache"] = s["can_whole"] = s["offered"] = False
        s["freeable"] = 0
    return s


def _iso_epoch(v):
    try:
        return dt.datetime.fromisoformat(str(v).strip().replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def _file_uri_path(uri):
    """file:///a/my%20site -> /a/my site (без сетевых модулей: только разбор строки)."""
    path = re.sub(r"^file://[^/]*", "", str(uri or "")).split("?", 1)[0].split("#", 1)[0]
    raw = re.sub(rb"%([0-9A-Fa-f]{2})", lambda m: bytes([int(m.group(1), 16)]), path.encode("utf-8"))
    return raw.decode("utf-8", "replace")


def antigravity_summaries(root=None):
    """{id разговора: {"title", "project", "updated"}} из conversation_summaries.db —
    ТОЛЬКО чтение (mode=ro, при неудаче immutable=1). Ошибка — {}."""
    db = os.path.join(root or ANTIGRAVITY, "conversation_summaries.db")
    if not os.path.isfile(db):
        return {}
    try:
        import sqlite3
    except ImportError:
        return {}
    for mode in ("mode=ro", "immutable=1"):
        try:
            con = sqlite3.connect(_sqlite_uri(db, mode), uri=True, timeout=1)
            try:
                cols = {r[1] for r in con.execute("pragma table_info(conversation_summaries)")}
                if "conversation_id" not in cols:
                    return {}
                pick = [c if c in cols else "''" for c in ("title", "preview", "workspace_uris", "last_modified_time")]
                rows = con.execute(f"select conversation_id, {', '.join(pick)} from conversation_summaries").fetchall()
            finally:
                con.close()
        except Exception:
            continue
        out = {}
        for cid, title, preview, uris, modified in rows:
            project = ""
            try:
                first = (json.loads(uris or "[]") or [""])[0]
                project = os.path.basename(_file_uri_path(first).rstrip("/"))
            except (TypeError, ValueError, IndexError, AttributeError):
                pass
            name = (title or preview or "").strip()
            out[str(cid)] = {"title": name.splitlines()[0][:120] if name else "", "project": project,
                             "updated": _iso_epoch(modified)}
        return out
    return {}


def antigravity_candidates(root=None):
    """[(id, {"files", "brain", ...сводка})] разговоров Antigravity: файл разговора
    (без -wal/-shm) и папка brain/<id>. Ничего не открывает на запись."""
    root = root or ANTIGRAVITY
    conv, brain = os.path.join(root, "conversations"), os.path.join(root, "brain")
    found = {}
    try:
        for n in os.listdir(conv):
            stem, _, ext = n.partition(".")
            p = os.path.join(conv, n)
            if _UUID_RE.match(stem) and ext in ("db", "pb") and os.path.isfile(p) and not os.path.islink(p):
                found.setdefault(stem, {"files": [], "brain": None})["files"].append(p)
    except OSError:
        pass
    try:
        for n in os.listdir(brain):
            p = os.path.join(brain, n)
            if _UUID_RE.match(n) and os.path.isdir(p) and not os.path.islink(p):
                found.setdefault(n, {"files": [], "brain": None})["brain"] = p
    except OSError:
        pass
    if not found:
        return []
    for cid, info in found.items():
        a = os.path.join(root, "annotations", cid + ".pbtxt")
        if os.path.isfile(a) and not os.path.islink(a):
            info["annotation"] = a
        # -wal/-shm живут, пока базу разговора держит открытой Antigravity
        info["open"] = any(os.path.lexists(f + sfx) for f in info["files"] for sfx in ("-wal", "-shm"))
    meta = antigravity_summaries(root)
    out = []
    for cid in sorted(found):
        info = dict(found[cid])
        info.update(meta.get(cid) or {})
        out.append((cid, info))
    return out


def inspect_antigravity(sc, cid, info):
    """Разговор Antigravity: файл разговора + brain/<id> (+ аннотация). Временные
    файлы — «кэш»; целиком — только неактивный и не открытый (-wal/-shm).
    Мельче SESSION_SHOW_MIN — не сессия (None)."""
    paths = sorted(info.get("files") or []) + ([info["brain"]] if info.get("brain") else [])
    if paths and info.get("annotation"):
        paths.append(info["annotation"])
    if not paths:
        return None
    sizes = [du(p, timeout=60) for p in paths]
    if sum(sizes) < SESSION_SHOW_MIN:
        return None
    title = info.get("title") or ""
    s = _base("antigravity", cid, paths[0], "Antigravity", title or cid[:8], info.get("project") or "—",
              paths=paths, title=title, agent_id="antigravity")
    s["conversation"] = cid
    for p, b in zip(paths, sizes):
        temp = 0
        if p == info.get("brain"):
            for rel in ANTIGRAVITY_TEMP_PARTS:
                t = os.path.join(p, rel)
                if os.path.isdir(t) and not os.path.islink(t):
                    tb = du(t, timeout=60)
                    if tb:
                        temp += tb
                        s["parts"].append(_part(t, "cache", tb, "temp"))
        s["parts"].append(_part(p, "data", max(0, b - temp), "none"))
    s["size"] = s["whole_bytes"] = sum(sizes)
    if info.get("open"):
        s["blockers"].append({"code": "ag_open", "text": "разговор открыт в Antigravity"})
    return _finish(sc, s, paths, [info.get("updated")])


def session_candidates(sc):
    """[(вид, аргументы)] всех сессий на машине — без проверок."""
    out = []
    for jid, job in sorted(sc.jobs.items()):
        if os.path.isdir(os.path.join(job["dir"], "tmp")):
            out.append(("claude_job", (jid, job)))
    for repo in repo_roots():
        for wt in worktrees(repo):
            out.append(("claude_worktree", (wt, repo)))
    for wt in sorted(glob.glob(os.path.join(glob.escape(CODEX_WT), "*", "*"))):
        if os.path.isdir(wt) and not os.path.islink(wt) and os.path.isfile(os.path.join(wt, ".git")):
            out.append(("codex_worktree", (wt, None)))
    threads = {}
    for d in sorted(glob.glob(os.path.join(glob.escape(CODEX_VIS), "*", "*", "*", "*"))):
        if os.path.isdir(d) and not os.path.islink(d):
            threads.setdefault(os.path.basename(d), []).append(d)
    for tid, dirs in sorted(threads.items()):
        out.append(("codex_artifacts", (tid, dirs)))
    for cid, info in antigravity_candidates():
        out.append(("antigravity", (cid, info)))
    return out


def _inspect(sc, kind, args):
    if kind == "claude_job":
        return inspect_job(sc, *args)
    if kind in WORKTREE_KINDS:
        wt, repo = args
        return inspect_worktree(sc, kind, wt, repo)
    if kind == "codex_artifacts":
        return inspect_artifacts(sc, *args)
    if kind == "antigravity":
        return inspect_antigravity(sc, *args)
    return None


def _unchecked(kind, args):
    root = args[0] if kind != "claude_job" else args[1]["dir"]
    s = _base(kind, args[0] if kind != "claude_job" else args[0], root if isinstance(root, str) else str(root),
              _KIND_AGENT.get(kind, ""), os.path.basename(str(args[0])), "—")
    s.update(last_activity=None, idle_s=None, inactive=False, can_cache=False, can_whole=False, offered=False,
             listed=False, pinned=False, kept=False, freeable=0, cache_bytes=0, fingerprint="",
             whole_reason="не проверена: кончилось время")
    s["blockers"] = [{"code": "unchecked", "text": "не проверена: кончилось время прохода"}]
    if kind in VIEW_ONLY_KINDS:
        s["view_only"] = True
    return s


def scan_sessions(now=None, live=None, budget=SESSION_SCAN_BUDGET, only_ids=None):
    """Полный инвентарь сессий. Только читает (du, git, lsof, транскрипты, sqlite ro)."""
    sc = SessionScan(now=now, live=live, budget=budget)
    cands = session_candidates(sc)
    sessions, tokens = [], []
    if only_ids is not None:
        cands = [(k, a) for k, a in cands if _base(k, a[0], str(a[0]), "", "", "")["id"] in only_ids]

    def one(kind, args):
        if sc.late():
            return _unchecked(kind, args)
        try:
            return _inspect(sc, kind, args)
        except Exception as exc:   # одна сломанная сессия не срывает остальные
            s = _unchecked(kind, args)
            s["blockers"] = [{"code": "unchecked", "text": f"ошибка проверки: {type(exc).__name__}"}]
            return s
    # du, git и обход ждут диск — несколько сессий одновременно (порядок сохраняется).
    with ThreadPoolExecutor(max_workers=SESSION_THREADS) as pool:
        for s in pool.map(lambda ka: one(*ka), cands):
            if s:
                sessions.append(s)
    # Привязка /private/tmp: по имени воркtree (от 6 знаков) или id задачи.
    for s in sessions:
        if s["kind"] in WORKTREE_KINDS and len(s["name"]) >= 6:
            tokens.append((s["name"].lower(), s["id"]))
        if s["kind"] == "claude_job":
            tokens.append((s["job"], s["id"]))
    tokens.sort(key=lambda t: -len(t[0]))
    by_id = {s["id"]: s for s in sessions}
    if not sc.late():
        owned = {}
        orphans = []
        for path, size in tmp_entries(sc):
            owner = tmp_owner(os.path.basename(path), tokens)
            if owner and owner in by_id:
                owned.setdefault(owner, []).append((path, size))
            elif size >= TMP_SESSION_MIN:
                orphans.append((path, size))
        for sid, entries in owned.items():
            _refinish_with_tmp(sc, by_id[sid], entries)
        for path, size in orphans:
            if only_ids is not None and _base("tmp", path, path, "", "", "")["id"] not in only_ids:
                continue
            if sc.late():
                break
            sessions.append(inspect_tmp(sc, path, size))
    sessions.sort(key=lambda s: (not s.get("offered"), -s.get("freeable", 0), -s.get("size", 0), s["name"]))
    return sessions, sc


def backups_summary():
    total = count = manual_bytes = manual_count = 0
    oldest = None
    for d in glob.glob(os.path.join(glob.escape(BACKUP_ROOT), "*", "*")):
        parent = os.path.dirname(d)
        if os.path.islink(parent) or os.path.islink(d) or not os.path.isdir(d):
            continue
        count += 1
        size = du(d, timeout=30)
        total += size
        day = os.path.basename(parent)
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
            manual_count += 1
            manual_bytes += size
        elif oldest is None or day < oldest:
            oldest = day
    return {"bytes": total, "count": count, "oldest": oldest, "path": short(BACKUP_ROOT), "days": backup_days(),
            "manual_bytes": manual_bytes, "manual_count": manual_count}


def prune_backups(now=None):
    """Бэкапы старше backup_days — удалить (только свои папки <гггг-мм-дд> в BACKUP_ROOT)."""
    now = now or time.time()
    cutoff = dt.date.fromtimestamp(now - backup_days() * DAY).isoformat()
    removed = []
    root = os.path.realpath(BACKUP_ROOT)
    try:
        names = os.listdir(root)
    except OSError:
        return removed
    for n in names:
        p = os.path.join(root, n)
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", n) or n >= cutoff:
            continue
        if os.path.islink(p) or not os.path.isdir(p) or os.path.realpath(p) != p:
            continue
        try:
            shutil.rmtree(p)
            removed.append(n)
        except OSError:
            pass
    return removed


def _public(s):
    return {k: v for k, v in s.items() if k not in ("fp_detail",)}


def agent_name(agent_id, fallback=""):
    return AGENT_NAMES.get(agent_id or "") or fallback or ("ничья" if not agent_id else agent_id)


def agents_summary(sessions):
    """По агентам: сколько сессий всего и в окне, сколько можно освободить —
    [{"id", "name", "count", "listed", "bytes", "freeable"}]; ничьи — последними."""
    by = {}
    for s in sessions:
        a = s.get("agent_id")
        if a is None:
            a = _AGENT_BY_LABEL.get(s.get("agent") or "", "")
        g = by.setdefault(a, {"id": a, "name": agent_name(a), "count": 0, "listed": 0, "bytes": 0, "freeable": 0})
        g["count"] += 1
        g["bytes"] += int(s.get("size") or 0)
        if s.get("offered") or s.get("listed"):
            g["listed"] += 1
        if s.get("offered"):
            g["freeable"] += int(s.get("freeable") or 0)
    return sorted(by.values(), key=lambda g: (g["id"] == "", -g["listed"], -g["freeable"], -g["bytes"], g["id"]))


def write_sessions(sessions, sc, events=None):
    data = {"scan_id": uuid.uuid4().hex[:12], "updated_epoch": int(time.time()),
            "idle_hours": session_idle_hours(), "scan_hours": session_scan_hours(),
            "sessions": [_public(s) for s in sessions],
            "offered_bytes": sum(s.get("freeable", 0) for s in sessions if s.get("offered")),
            "agents": agents_summary(sessions),
            "backups": backups_summary(), "events": events or []}
    _write_atomic(SESSIONS_FILE, json.dumps(data, ensure_ascii=False))
    return data


def session_event(s):
    hours = int((s.get("idle_s") or 0) // HOUR)
    return f"EVENT SESSION: {s['name']} {fmt(s.get('freeable') or s.get('size', 0))}, неактивна {hours} ч (id {s['id']})"


def announce_sessions(sessions, quiet=False):
    """Новые неактивные сессии → строки EVENT SESSION (один раз на отпечаток)."""
    st = _read_json(SESSIONS_STATE, {})
    seen = st.get("announced") if isinstance(st.get("announced"), dict) else {}
    events, fresh = [], {}
    for s in sessions:
        if not s.get("offered") or not s.get("freeable"):
            continue
        fresh[s["id"]] = s["fingerprint"]
        if seen.get(s["id"]) != s["fingerprint"]:
            line = session_event(s)
            events.append(line)
            if not quiet:
                print(line, flush=True)
    st["announced"] = fresh

    def keep(fresh_state):
        fresh_state["announced"] = fresh
    _update_sessions_state(keep)
    return events


def _update_sessions_state(fn):
    lock = os.path.join(STATE_DIR, "sessions-state.lock")
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(lock, "a+") as fh:
        try:
            import fcntl
            fcntl.flock(fh, fcntl.LOCK_EX)
        except (ImportError, OSError):
            pass
        st = _read_json(SESSIONS_STATE, {})
        if not isinstance(st, dict):
            st = {}
        fn(st)
        _write_atomic(SESSIONS_STATE, json.dumps(st, ensure_ascii=False))


def sessions_lines(data, show_all=False, agent=None):
    ss = data["sessions"]
    if agent is not None:
        ss = [s for s in ss if (s.get("agent_id") or "") == agent]
    offered = [s for s in ss if s.get("offered") or s.get("listed")]
    out = [f"Неактивные сессии (порог {data['idle_hours']:g} ч) · освободится {fmt(data['offered_bytes'])}"
           f" · бэкапы {fmt(data['backups']['bytes'])} ({data['backups']['count']}, хранятся {data['backups']['days']:g} дн.)"]
    if data["backups"].get("manual_count"):
        out.append(f"Вне автоматического срока: {fmt(data['backups']['manual_bytes'])} "
                   f"({data['backups']['manual_count']} архивов в каталогах без стандартной даты).")
    groups = [g for g in (data.get("agents") or agents_summary(data["sessions"])) if g.get("listed")]
    if groups and agent is None:
        out.append("По агентам: " + " · ".join(f"{g['name']} {g['listed']}" for g in groups))
    mark = {"ok": "✓", "bad": "✗", "unknown": "?", "na": "—"}
    for s in (ss if show_all else offered):
        idle = "активность неизвестна" if s.get("idle_s") is None else f"нет активности {age(s['idle_s'])}"
        who = agent_name(s.get("agent_id"), s.get("agent") or "")
        ctx = s.get("context") or {}
        out.append(f"• {s['name']} — {who} · {s.get('project') or '—'} · {idle} · {fmt(s['size'])}"
                   + (f" · «{ctx.get('title') or s['title']}»" if (ctx.get("title") or s.get("title"))
                      and (ctx.get("title") or s["title"]) != s["name"] else ""))
        if ctx.get("task"):
            out.append(f"    задача: {ctx['task']}")
        if ctx.get("parent"):
            out.append(f"    из сессии «{ctx['parent']}»")
        c = s["checks"]
        checks = [f"процессов нет {mark[c['procs']]}" if c["procs"] != "bad" else "процесс держит ✗"]
        if c["clean"] != "na":
            checks.append(f"чисто {mark[c['clean']]}")
        if c["pushed"] != "na":
            checks.append(f"на GitHub {mark[c['pushed']]}" if (s.get("git") or {}).get("github", True)
                          else f"на remote {mark[c['pushed']]}")
        out.append("    проверки: " + " · ".join(checks))
        for p in s["parts"]:
            label = {"cache": "временные файлы — без копии" if p.get("copy") == "temp" else "кэш сборки — пересоберётся",
                     "worktree": "воркtree целиком",
                     "data": {"full": "данные — копия в бэкап", "partial": "данные — часть без копии",
                              "none": "данные — без копии"}.get(p["copy"], "данные")}[p["cat"]]
            out.append(f"      {fmt(p['bytes']):>9}  {label}: {short(p['path'])}")
        if s.get("view_only"):
            verdict = "только просмотр — удалять сессии этого агента DiskPulse пока не умеет"
        elif s.get("pinned"):
            verdict = "закреплена — не спрашивать"
        elif not s.get("inactive"):
            verdict = "активна — не предлагается" + (f" ({s['whole_reason']})" if s.get("whole_reason") and s.get("idle_s") is None else "")
        elif s["can_whole"]:
            verdict = f"можно целиком ({fmt(s['whole_bytes'])})" + (f" или только кэш ({fmt(s['cache_bytes'])})" if s["can_cache"] else "")
        elif not s.get("whole_bytes"):
            verdict = "пусто — удалять нечего"
        else:
            verdict = ("только кэш" + (f" ({fmt(s['cache_bytes'])})" if s["cache_bytes"] else " (кэша нет)")
                       + ", целиком нельзя: " + (s.get("whole_reason") or "?"))
        out.append(f"    {verdict}   [id {s['id']}]")
    rest = len(ss) - len(offered)
    if not show_all and rest:
        out.append(f"Ещё {rest}: активны, закреплены, оставлены или мельче {fmt(SESSION_SHOW_MIN)} (--all — показать)")
    return out


def sessions_command(scan=False, dry_run=False, as_json=False, show_all=False, max_age=None, agent=None):
    """sessions: по умолчанию свежий файл (моложе max_age), иначе проход. --dry-run —
    проход без записи (ни sessions.json, ни событий, ни чистки старых бэкапов)."""
    data = _read_json(SESSIONS_FILE, {})
    max_age = 10 * 60 if max_age is None else max_age
    fresh = isinstance(data, dict) and isinstance(data.get("sessions"), list) and \
        time.time() - data.get("updated_epoch", 0) < max_age and data.get("idle_hours") == session_idle_hours()
    if scan or dry_run or not fresh:
        sessions, sc = scan_sessions()
        if dry_run:
            data = {"scan_id": None, "updated_epoch": int(time.time()), "idle_hours": session_idle_hours(),
                    "scan_hours": session_scan_hours(), "sessions": [_public(s) for s in sessions],
                    "offered_bytes": sum(s.get("freeable", 0) for s in sessions if s.get("offered")),
                    "agents": agents_summary(sessions),
                    "backups": backups_summary(), "events": [session_event(s) for s in sessions
                                                             if s.get("offered") and s.get("freeable")],
                    "dry_run": True}
        else:
            prune_backups()
            events = announce_sessions(sessions, quiet=as_json)
            data = write_sessions(sessions, sc, events)
    if as_json:
        print(json.dumps(data, ensure_ascii=False, indent=1))
    else:
        print("\n".join(sessions_lines(data, show_all=show_all, agent=agent)))
        if data.get("dry_run"):
            for line in data["events"]:
                print(line)
    return data


SESSION_SCAN_KEY = "sessions_scan_epoch"


def maybe_scan_sessions(state, now):
    """Из watch: фоновый инвентарь сессий и события для истории."""
    if os.environ.get("DISKCARE_NO_SESSION_SCAN"):
        return None   # тесты watch: не обходить настоящие сессии машины
    if now - state.get(SESSION_SCAN_KEY, 0) < session_scan_hours() * HOUR:
        return None
    state[SESSION_SCAN_KEY] = now
    background_priority()
    sessions, sc = scan_sessions(now=now)
    prune_backups(now)
    events = announce_sessions(sessions)
    data = write_sessions(sessions, sc, events)
    return data


# --- Бэкап и восстановление -------------------------------------------------

class BackupFailed(Exception):
    pass


def _tar_add(tar, path, arcname):
    """Обычный файл без перехода по ссылкам (O_NOFOLLOW): содержимое — то, что лежит."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as fh:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode):
            return False
        info = tar.gettarinfo(arcname=arcname, fileobj=fh)
        tar.addfile(info, fh)
    return True


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _backup_dir(s, now):
    day = dt.date.fromtimestamp(now).isoformat()
    d = os.path.join(BACKUP_ROOT, day, s["id"])
    if os.path.exists(d):
        d += time.strftime("-%H%M%S", time.localtime(now))
    os.makedirs(d, mode=0o700)
    return d


def _manifest_files(root, budget, tar, index, skip=()):
    """Файлы данных: манифест (путь, размер, sha256 для ≤ 1 МБ); текст — в архив до
    budget. Пересобираемые каталоги (skip, REBUILD_DIRS) — одной строкой, без копии."""
    entries, used = [], 0
    for cur, dirs, files in os.walk(root):
        keep = []
        for d in sorted(dirs):
            full = os.path.join(cur, d)
            if os.path.islink(full):
                continue
            if full in skip or d in REBUILD_DIRS or d == ".git":
                entries.append({"rel": os.path.relpath(full, root), "dir": True, "rebuild": d != ".git"})
                continue
            keep.append(d)
        dirs[:] = keep
        for f in sorted(files) + [d for d in os.listdir(cur) if os.path.islink(os.path.join(cur, d))
                                  and os.path.isdir(os.path.join(cur, d))]:
            p = os.path.join(cur, f)
            rel = os.path.relpath(p, root)
            st = os.lstat(p)
            if stat.S_ISLNK(st.st_mode):
                entries.append({"rel": rel, "link": os.readlink(p)})
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            e = {"rel": rel, "bytes": st.st_size}
            if st.st_size <= BACKUP_HASH_MAX:
                e["sha256"] = _sha256(p)
            if _ext(p) in TEXT_EXTS and used + st.st_size <= budget:
                if _tar_add(tar, p, f"{index}/{rel}"):
                    e["archived"] = True
                    used += st.st_size
            entries.append(e)
            if len(entries) > BACKUP_MAX_FILES:
                raise BackupFailed("слишком много файлов для манифеста")
    return entries, used


def make_backup(s, action, now=None):
    """Бэкап перед удалением. Кэши — только манифест; данные — манифест + текст в
    архив; воркtree — манифест + git bundle неотправленных коммитов + git diff +
    tar.gz неотслеживаемых (и игнорируемых не-кэш) файлов. Неудача — BackupFailed:
    тогда ничего не удаляется."""
    import tarfile
    now = now or time.time()
    try:
        d = _backup_dir(s, now)
    except OSError as exc:
        raise BackupFailed(f"нет папки бэкапа: {exc.strerror or exc}") from exc
    manifest = {"version": 1, "created": int(now), "action": action,
                "session": {k: s.get(k) for k in ("id", "kind", "agent", "name", "title", "project", "root",
                                                  "paths", "fingerprint")},
                "parts": []}
    try:
        limit = _cfg_number("backup_artifacts_mb", BACKUP_ARTIFACTS_MB) * MB
        ulimit = _cfg_number("backup_untracked_mb", BACKUP_UNTRACKED_MB) * MB
        whole_wt = action == "whole" and s["kind"] in WORKTREE_KINDS
        with tarfile.open(os.path.join(d, "data.tar.gz"), "w:gz") as tar:
            for i, p in enumerate(s["parts"]):
                entry = {"path": p["path"], "cat": p["cat"], "bytes": p["bytes"]}
                if p["cat"] == "cache":
                    entry["copy"] = "none"
                    entry["why"] = ("временные файлы агента — без копии" if p.get("copy") == "temp"
                                    else "пересобираемый кэш — без копии")
                elif p["cat"] == "worktree":
                    if not whole_wt:
                        continue
                    entry["copy"] = "git"
                elif action == "whole":
                    if os.path.isdir(p["path"]) and not os.path.islink(p["path"]):
                        skip = {q["path"] for q in s["parts"] if q["cat"] == "cache"}
                        files, used = _manifest_files(p["path"], limit, tar, i, skip=skip)
                        limit -= used
                    else:
                        st = os.lstat(p["path"])
                        files = [{"rel": ".", "bytes": st.st_size}]
                        if stat.S_ISREG(st.st_mode) and st.st_size <= BACKUP_HASH_MAX:
                            files[0]["sha256"] = _sha256(p["path"])
                        if _ext(p["path"]) in TEXT_EXTS and st.st_size <= limit and _tar_add(tar, p["path"], f"{i}/."):
                            files[0]["archived"] = True
                            limit -= st.st_size
                    entry["files"] = files
                    n_arch = sum(1 for f in files if f.get("archived"))
                    entry["copy"] = "full" if n_arch == len([f for f in files if "bytes" in f]) else (
                        "none" if not n_arch else "partial")
                else:
                    continue
                manifest["parts"].append(entry)
        if whole_wt:
            manifest["git"] = _backup_worktree(s, d, ulimit)
        _write_atomic(os.path.join(d, "manifest.json"), json.dumps(manifest, ensure_ascii=False, indent=1))
        if not _read_json(os.path.join(d, "manifest.json"), {}):
            raise BackupFailed("манифест не записался")
    except BackupFailed:
        shutil.rmtree(d, ignore_errors=True)
        raise
    except (OSError, ValueError, EOFError) as exc:
        shutil.rmtree(d, ignore_errors=True)
        raise BackupFailed(getattr(exc, "strerror", None) or str(exc) or type(exc).__name__) from exc
    return d


def _backup_worktree(s, d, ulimit):
    import tarfile
    wt, repo = s["root"], s.get("repo") or worktree_repo(s["root"])
    if not repo:
        raise BackupFailed("не найден основной репозиторий воркtree")
    head = run(["git", "-C", wt, "rev-parse", "HEAD"], timeout=30)
    if not head:
        raise BackupFailed("git не ответил (HEAD)")
    head = head.strip()
    branch = (run(["git", "-C", wt, "symbolic-ref", "--short", "-q", "HEAD"], timeout=30) or "").strip() or None
    info = {"repo": repo, "worktree": wt, "head": head, "branch": branch, "bundle": False, "patch": False,
            "untracked": 0}
    ahead = run(["git", "-C", wt, "rev-list", "HEAD", "--not", "--remotes"], timeout=60)
    if ahead is None:
        raise BackupFailed("git не ответил (rev-list)")
    if ahead.strip():
        rc = subprocess.run(["git", "-C", wt, "bundle", "create", os.path.join(d, "bundle.git"), "HEAD",
                             "--not", "--remotes"], capture_output=True, text=True, timeout=300)
        if rc.returncode != 0 or not os.path.getsize(os.path.join(d, "bundle.git")):
            raise BackupFailed("git bundle не создался")
        info["bundle"] = True
    diff = subprocess.run(["git", "-C", wt, "-c", "core.fsmonitor=false", "--no-optional-locks", "diff", "HEAD",
                           "--binary"], capture_output=True, timeout=120)
    if diff.returncode != 0:
        raise BackupFailed("git diff не ответил")
    if diff.stdout:
        with open(os.path.join(d, "diff.patch"), "wb") as fh:
            fh.write(diff.stdout)
        info["patch"] = True
    untracked = untracked_files(wt)
    keep = ignored_keepers(wt, ulimit)
    if untracked is None or keep is None:
        raise BackupFailed("git не ответил (неотслеживаемые файлы)")
    files = sorted(set(untracked) | set(keep[0]))
    total = 0
    for f in files:
        try:
            total += os.lstat(f).st_size
        except OSError:
            pass
    if total > ulimit:
        raise BackupFailed(f"неотслеживаемых файлов {fmt(total)} — больше {fmt(ulimit)}")
    if files:
        with tarfile.open(os.path.join(d, "untracked.tar.gz"), "w:gz") as tar:
            for f in files:
                if os.path.islink(f) or not os.path.isfile(f):
                    continue
                _tar_add(tar, f, os.path.relpath(f, wt))
                info["untracked"] += 1
    return info


def find_backup(sid):
    best = None
    for m in glob.glob(os.path.join(glob.escape(BACKUP_ROOT), "*", glob.escape(sid) + "*", "manifest.json")):
        data = _read_json(m, {})
        if (data.get("session") or {}).get("id") != sid:
            continue
        if best is None or data.get("created", 0) > best[1].get("created", 0):
            best = (os.path.dirname(m), data)
    return best


def _safe_extract(tar, member, target_root, rel):
    """Один файл из архива в target_root/rel: только обычный файл, только внутри,
    существующее не перезаписывается, родители без ссылок."""
    if not member.isfile() or rel.startswith("/") or ".." in rel.split("/"):
        return "skip"
    target = os.path.normpath(os.path.join(target_root, rel)) if rel != "." else target_root
    if target != target_root and not target.startswith(target_root.rstrip("/") + "/"):
        return "skip"
    if os.path.lexists(target):
        return "exists"
    parent = os.path.dirname(target)
    os.makedirs(parent, exist_ok=True)
    if os.path.realpath(parent) != parent:
        return "skip"
    src = tar.extractfile(member)
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    with os.fdopen(fd, "wb") as out:
        shutil.copyfileobj(src, out)
    os.utime(target, (member.mtime, member.mtime))
    return "ok"


def restore_session(sid, dry_run=False):
    """Вернуть то, что есть в бэкапе: воркtree (git worktree add + diff +
    неотслеживаемые), текстовые данные (из архива, без перезаписи). Медиа без
    копии и кэши — только в отчёте."""
    import tarfile
    found = find_backup(sid)
    if not found:
        raise Refused(f"Бэкапа сессии {sid} нет (хранятся {backup_days():g} дн.)")
    d, m = found
    out = {"ok": True, "backup": short(d), "session": (m.get("session") or {}).get("name"), "dry_run": dry_run,
           "restored": [], "skipped": [], "no_copy": [], "rebuild": []}
    parts = m.get("parts") or []
    git = m.get("git")
    for p in parts:
        if p.get("cat") == "cache":
            out["rebuild"].append(short(p["path"]))
        for f in p.get("files") or []:
            if "bytes" in f and not f.get("archived"):
                out["no_copy"].append(short(os.path.join(p["path"], f["rel"])) if f["rel"] != "." else short(p["path"]))
    if git:
        wt, repo = git["worktree"], git["repo"]
        if os.path.exists(wt):
            out["skipped"].append(f"{short(wt)}: воркtree уже на месте")
        elif dry_run:
            out["restored"].append(f"{short(wt)}: git worktree add ({git.get('branch') or git['head'][:10]})")
        else:
            if git.get("bundle"):
                if run(["git", "-C", repo, "fetch", "-q", os.path.join(d, "bundle.git"), "HEAD"], timeout=300) is None:
                    raise Refused("git fetch из бэкапа не удался")
            branch = git.get("branch")
            args = ["git", "-C", repo, "worktree", "add"]
            have_branch = branch and run(["git", "-C", repo, "show-ref", "--verify", "-q", "refs/heads/" + branch],
                                         timeout=30) is not None
            if branch and not have_branch:
                run(["git", "-C", repo, "branch", branch, git["head"]], timeout=30)
                have_branch = True
            rc = subprocess.run(args + [wt, branch] if have_branch else args + ["--detach", wt, git["head"]],
                                capture_output=True, text=True, timeout=600)
            if rc.returncode != 0:
                rc = subprocess.run(args + ["--detach", wt, git["head"]], capture_output=True, text=True, timeout=600)
            if rc.returncode != 0:
                raise Refused("git worktree add не удался: " + rc.stderr.strip()[:200])
            out["restored"].append(f"{short(wt)}: воркtree ({branch or git['head'][:10]})")
            if git.get("patch"):
                ok = subprocess.run(["git", "-C", wt, "apply", "--binary", os.path.join(d, "diff.patch")],
                                    capture_output=True, timeout=120).returncode == 0
                (out["restored"] if ok else out["skipped"]).append(
                    f"{short(wt)}: незакоммиченные правки" + ("" if ok else " — git apply не прошёл"))
        ut = os.path.join(d, "untracked.tar.gz")
        if os.path.exists(ut) and (os.path.isdir(wt) or dry_run):
            with tarfile.open(ut, "r:gz") as tar:
                for mem in tar.getmembers():
                    if dry_run:
                        out["restored"].append(short(os.path.join(wt, mem.name)))
                        continue
                    res = _safe_extract(tar, mem, os.path.realpath(wt), mem.name)
                    (out["restored"] if res == "ok" else out["skipped"]).append(
                        short(os.path.join(wt, mem.name)) + ("" if res == "ok" else f": {res}"))
    arch = os.path.join(d, "data.tar.gz")
    if os.path.exists(arch):
        with tarfile.open(arch, "r:gz") as tar:
            for mem in tar.getmembers():
                idx, _, rel = mem.name.partition("/")
                if not idx.isdigit() or int(idx) >= len(parts):
                    continue
                root = parts[int(idx)]["path"]
                target = root if rel == "." else os.path.join(root, rel)
                if dry_run:
                    (out["skipped"] if os.path.lexists(target) else out["restored"]).append(
                        short(target) + (": уже есть" if os.path.lexists(target) else ""))
                    continue
                if rel == ".":
                    res = _safe_extract(tar, mem, os.path.dirname(root), os.path.basename(root))
                else:
                    os.makedirs(root, exist_ok=True)
                    res = _safe_extract(tar, mem, os.path.realpath(root), rel)
                (out["restored"] if res == "ok" else out["skipped"]).append(
                    short(target) + ("" if res == "ok" else f": {res}"))
    return out


# --- Удаление по согласию -----------------------------------------------------

def _fresh_session(s, live):
    """Та же сессия, проверенная заново прямо сейчас (TOCTOU)."""
    sc = SessionScan(live=live, budget=SESSION_SCAN_BUDGET)
    kind = s["kind"]
    if kind == "claude_job":
        job = sc.jobs.get(s.get("job"))
        fresh = inspect_job(sc, s["job"], job) if job else None
    elif kind in WORKTREE_KINDS:
        fresh = inspect_worktree(sc, kind, s["root"], s.get("repo")) if os.path.isdir(s["root"]) else None
    elif kind == "antigravity":
        found = dict(antigravity_candidates()).get(s.get("conversation"))
        fresh = inspect_antigravity(sc, s["conversation"], found) if found else None
    elif kind == "codex_artifacts":
        dirs = [d for d in glob.glob(os.path.join(glob.escape(CODEX_VIS), "*", "*", "*", glob.escape(s["thread"])))
                if os.path.isdir(d) and not os.path.islink(d)]
        fresh = inspect_artifacts(sc, s["thread"], dirs) if dirs else None
    else:
        fresh = inspect_tmp(sc, s["root"], du(s["root"], timeout=60)) if os.path.lexists(s["root"]) else None
    if fresh is not None and kind != "tmp":
        extra = [p for p in s["paths"] if p.startswith(SHARED_TMP + "/") and os.path.lexists(p)]
        if extra:
            _refinish_with_tmp(sc, fresh, [(p, du(p, timeout=60)) for p in extra])
    return fresh


def _changed(old, new):
    a, b = old.get("fp_detail") or {}, new.get("fp_detail") or {}
    if a.get("activity") != b.get("activity"):
        return "в сессии была активность после показа"
    if a.get("git") != b.get("git"):
        return "в воркtree изменилось состояние git"
    if a.get("parts") != b.get("parts"):
        return "состав файлов сессии изменился"
    return "сессия изменилась после показа"


def session_drop(s, path):
    """Часть сессии (кэш или данные): сессия снова никем не занята — и remove()."""
    if not DRY_RUN:
        live = guard_live()
        for p in s["paths"]:
            if live.busy(p) or live.cmd_mentions(os.path.realpath(p)):
                raise Skipped("сессию снова держит живой процесс")
        if s.get("_backup_failed"):
            raise Skipped("бэкап не удался — не удаляю")
    remove(path)


def session_remove_worktree(s):
    """Воркtree целиком: `git worktree remove` без --force — только по согласию на
    этот самый каталог (тот же inode), после бэкапа и всех проверок заново."""
    wt = canonical(s["root"])
    repo = s.get("repo") or worktree_repo(wt)
    if DRY_RUN:
        return
    assert_config()
    if APPROVED_IDENTITIES is None or wt not in APPROVED_IDENTITIES:
        raise Skipped("воркtree удаляется только по согласию человека")
    try:
        ident = identity(os.lstat(wt))
    except OSError as exc:
        raise Skipped("ворктree уже нет") from exc
    if tuple(APPROVED_IDENTITIES[wt]) != ident:
        raise Skipped("Объект заменён после согласия")
    if worktree_of(wt) != wt or not os.path.isfile(os.path.join(wt, ".git")) or not repo:
        raise Refused(wt)   # только связанный воркtree (.git — файл), не основной чекаут
    if any(wt == p or wt.startswith(p + "/") for p in PIN_PATHS + EXTRA_PROTECTED) or \
            (CURRENT_JOB and (wt == CURRENT_JOB or wt.startswith(CURRENT_JOB + "/"))):
        raise Refused(wt)
    if not s.get("_backup"):
        raise Skipped("нет бэкапа — не удаляю")
    live = guard_live(fresh=True)
    if live.busy(wt) or live.cmd_mentions(wt):
        raise Skipped("воркtree занят живым процессом")
    facts = worktree_git_facts(wt)
    if facts["dirty"] != 0:
        raise Skipped("в воркtree появились правки" if facts["dirty"] else "git не ответил")
    if facts["pushed"] is not True:
        raise Skipped("коммит не выгружен" if facts["pushed"] is False else "git не ответил")
    if facts["head"] != (s.get("git") or {}).get("head"):
        raise Skipped("HEAD воркtree сменился после показа")
    checked_run(["git", "-C", repo, "worktree", "remove", wt], timeout=300)
    REMOVED_NOW.append(wt)


def sweep_session_act(ctx):
    """Пункты, подтверждённые в окне сессий (session_action ставит SESSION_PENDING)."""
    for item in SESSION_PENDING or []:
        yield item


def session_items(s, action):
    label = f"сессия «{s['name']}»"
    items = []
    if action == "cache":
        for p in s["parts"]:
            if p["cat"] == "cache":
                what = "временные файлы" if p.get("copy") == "temp" else "кэш сборки"
                items.append(Item("session_act", "ask", f"{label}: {what} {short(p['path'])}", p["bytes"],
                                  lambda ss=s, pp=p["path"]: session_drop(ss, pp), target=p["path"], key=p["path"]))
        return items
    if s["kind"] in VIEW_ONLY_KINDS:
        return items     # разговор другого агента целиком — никогда
    if s["kind"] in WORKTREE_KINDS:
        items.append(Item("session_act", "ask", f"{label}: воркtree целиком", s["whole_bytes"] - sum(
            p["bytes"] for p in s["parts"] if p["path"].startswith(SHARED_TMP + "/")),
            lambda ss=s: session_remove_worktree(ss), target=s["root"], key=s["root"]))
        for p in s["parts"]:
            if p["path"].startswith(SHARED_TMP + "/") and p["bytes"]:
                items.append(Item("session_act", "ask", f"{label}: {short(p['path'])}", p["bytes"],
                                  lambda ss=s, pp=p["path"]: session_drop(ss, pp), target=p["path"], key=p["path"]))
        return items
    roots = [p for p in s["parts"] if p["cat"] == "data"]
    for p in roots:
        size = p["bytes"] + sum(q["bytes"] for q in s["parts"] if q["cat"] == "cache"
                                and q["path"].startswith(p["path"] + "/"))
        items.append(Item("session_act", "ask", f"{label}: {short(p['path'])}", size,
                          lambda ss=s, pp=p["path"]: session_drop(ss, pp), target=p["path"], key=p["path"]))
    return items


def _rewrite_after(ids_done, refreshed):
    data = _read_json(SESSIONS_FILE, {})
    if not isinstance(data.get("sessions"), list):
        return
    out = []
    for s in data["sessions"]:
        if s.get("id") in refreshed:
            if refreshed[s["id"]] is not None:
                out.append(_public(refreshed[s["id"]]))
        else:
            out.append(s)
    data["sessions"] = out
    data["offered_bytes"] = sum(s.get("freeable", 0) for s in out if s.get("offered"))
    data["agents"] = agents_summary(out)
    data["backups"] = backups_summary()
    _write_atomic(SESSIONS_FILE, json.dumps(data, ensure_ascii=False))


def session_action(sid, action, token, approve=False, dry_run=False, wait=90, agent=None):
    """cache | whole | keep | pin для сессии из sessions.json (или sid=all: кэш у
    всех предложенных, agent — только у сессий этого агента, "" — у ничьих;
    whole для all — только с agent: все сессии агента, которые можно целиком).
    token — отпечаток показанной сессии (для all — scan_id).
    Без --approve — только что было бы (dry-run)."""
    if action not in ("cache", "whole", "keep", "pin"):
        raise Refused("действие: cache, whole, keep или pin")
    data = _read_json(SESSIONS_FILE, {})
    shown = {s.get("id"): s for s in data.get("sessions") or [] if isinstance(s, dict)}
    if sid == "all":
        if action not in ("cache", "whole"):
            raise Refused("для всех сразу — только кэш или сессии целиком")
        if action == "whole" and not agent:
            raise Refused("Целиком сразу — только сессии одного агента")
        if not token or token != data.get("scan_id"):
            raise Refused("Список сессий обновился — посмотрите его ещё раз")
        want = "can_cache" if action == "cache" else "can_whole"
        targets = [s for s in shown.values() if s.get("offered") and s.get(want) and not s.get("view_only")
                   and (agent is None or (s.get("agent_id") or "") == agent)]
    else:
        s = shown.get(sid)
        if s is None:
            raise Refused("Сессия не найдена — обновите список")
        if not token or token != s.get("fingerprint"):
            raise Refused("Сессия изменилась — обновите список")
        if action != "keep" and s.get("view_only"):
            raise Refused("Эту сессию DiskPulse только показывает — удалять сессии этого агента он пока не умеет")
        if action == "whole" and s.get("kind") in VIEW_ONLY_KINDS:
            raise Refused("Разговоры этого агента DiskPulse целиком не удаляет — только временные файлы")
        targets = [s]
    if action == "keep":
        if dry_run or not approve:
            return {"ok": True, "dry_run": True, "would": f"не предлагать «{targets[0]['name']}», пока не изменится"}

        def keep(st):
            st.setdefault("kept", {})[sid] = {"fp": targets[0]["fingerprint"], "ts": int(time.time())}
        _update_sessions_state(keep)
        targets[0]["kept"], targets[0]["offered"], targets[0]["freeable"] = True, False, 0
        targets[0]["listed"] = False
        _rewrite_after([sid], {sid: targets[0]})
        return {"ok": True, "kept": targets[0]["name"]}
    if action == "pin":
        pins = [p for p in targets[0]["paths"] if not p.startswith(SHARED_TMP + "/")] or targets[0]["paths"]
        if targets[0]["kind"] == "claude_job":
            pins = [targets[0]["job"]]
        if dry_run or not approve:
            return {"ok": True, "dry_run": True, "would": "закрепить: " + ", ".join(short(p) for p in pins)}
        assert_config()
        lock = Lock()
        deadline = time.time() + wait
        while not lock.acquire():
            if lock.error or time.time() > deadline:
                raise Refused(lock.error or "Идёт уборка — попробуйте через минуту")
            time.sleep(2)
        try:
            cfg = dict(CFG)
            cur = list(cfg.get("pin") or [])
            for p in pins:
                if p not in cur:
                    cur.append(p)
            cfg["pin"] = cur
            if not _write_atomic(CONFIG, json.dumps(cfg, ensure_ascii=False)):
                raise Refused("Не удалось сохранить настройки")
        finally:
            lock.release()
        targets[0]["pinned"], targets[0]["offered"], targets[0]["freeable"] = True, False, 0
        targets[0]["listed"] = False
        targets[0]["can_cache"] = targets[0]["can_whole"] = False
        _rewrite_after([sid], {sid: targets[0]})
        return {"ok": True, "pinned": targets[0]["name"]}

    if not targets:
        return {"ok": False, "reason": "нечего чистить"}
    if dry_run or not approve:
        would = []
        for s in targets:
            for it in session_items(s, action):
                would.append({"path": short(it.target), "bytes": it.size})
        return {"ok": True, "dry_run": True, "would": would, "bytes": sum(w["bytes"] for w in would),
                "backup": short(BACKUP_ROOT) if action == "whole" else None}

    assert_config()
    lock = Lock()
    deadline = time.time() + wait
    while not lock.acquire():
        if lock.error or time.time() > deadline:
            raise Refused(lock.error or "Идёт другая уборка — попробуйте через минуту")
        time.sleep(3)
    global SESSION_PENDING
    refused, items, identities, backups, refreshed = [], [], {}, [], {}
    try:
        live = guard_live(fresh=True)
        for s in targets:
            fresh = _fresh_session(s, live)
            refreshed[s["id"]] = fresh
            if fresh is None:
                refused.append(f"«{s['name']}»: сессии уже нет")
                continue
            if fresh["fingerprint"] != s.get("fingerprint"):
                refused.append(f"«{s['name']}»: {_changed(s, fresh)} — ничего не удалено")
                continue
            if not fresh["inactive"]:
                why = "; ".join(b["text"] for b in fresh["blockers"] if b["code"] in ("busy", "unchecked")) \
                    or "сессия снова активна"
                refused.append(f"«{s['name']}»: {why}")
                continue
            if action == "whole" and not fresh["can_whole"]:
                refused.append(f"«{s['name']}»: целиком нельзя — {fresh.get('whole_reason') or 'проверки не прошли'}")
                continue
            if action == "cache" and not fresh["can_cache"]:
                refused.append(f"«{s['name']}»: кэша нет")
                continue
            try:
                fresh["_backup"] = make_backup(fresh, action)
                backups.append(short(fresh["_backup"]))
            except BackupFailed as exc:
                refused.append(f"«{s['name']}»: бэкап не удался ({exc}) — ничего не удалено")
                continue
            for it in session_items(fresh, action):
                ident = _ident(it.target)
                if ident is None:
                    continue
                identities[canonical(it.target)] = ident
                items.append(it)
        results, ctx = {}, None
        if items:
            SESSION_PENDING = items
            try:
                ctx, results, free_after, _status = run_clean(
                    load_state(), "session", "session", ask=True, only={"session_act"}, budget=900,
                    approved_identities=identities)
            finally:
                SESSION_PENDING = None
    finally:
        lock.release()
    # Обновить карточки: удалённое исчезает, остальное — свежие факты.
    after = {}
    for s in targets:
        f = refreshed.get(s["id"])
        if f is None:
            after[s["id"]] = None
            continue
        still = _fresh_session(f, guard_live(fresh=True)) if items else f
        after[s["id"]] = still
    _rewrite_after(list(after), after)
    freed = results.get("session_act", 0)
    notes = refused + ([x.split(": ", 1)[-1] for x in (ctx.skipped + ctx.failed)] if ctx else [])
    out = {"ok": bool(freed) or (bool(items) and not notes), "freed": freed, "backups": backups,
           "removed": sum(1 for v in after.values() if v is None) if action == "whole" else 0}
    if notes:
        out["reason"] = notes[0]
        out["notes"] = notes[:20]
    return out


DISCOVER_EVERY = 3 * HOUR         # при нехватке места; в аварии — раз в 30 мин


def maybe_discover(state, level, now, force=False):
    """Поиск неучтённого из watch: когда места мало (или плановая уборка), не
    чаще DISCOVER_EVERY, ≤ 20 с на низком приоритете. Только читает."""
    if level not in ("tight", "low", "refilling", "critical") and not force:
        return None
    gap = 30 * 60 if level == "critical" else DISCOVER_EVERY
    due = now - (state.get("discovery") or {}).get("ts", 0) >= gap
    ask = now - state.get("decisions_ts", 0) >= DECISION_SCAN_EVERY
    if not (due or ask):
        return None
    background_priority()
    disc = discover(budget=20, prev=state.get("discovery")) if due else None
    if disc is not None:
        state["discovery"] = disc
    if ask:
        state["decisions_ts"] = int(now)
        try:
            scan_decisions(free_bytes(), now)
        except Exception:
            pass   # поиск решений не должен ронять тик
    save_state(state)
    return disc


# --- Оперативная память ------------------------------------------------------
#
# 2026-10-15/16: 16 ГБ при спросе ~31 ГБ — macOS показывала «В системе
# закончилась память для программ» и сама завершала программы (четыре отчёта
# JetsamEvent-*.ips за сутки). Своп лежит на диске (/System/Volumes/VM, доходил
# до 12 ГБ): когда место кончается, своп расти не может, и окно появляется
# раньше. Поэтому память оценивается вместе со свободным местом.
#
# Три уровня, как у уборки диска:
#   safe  — строгие сироты (PPID=1, известное имя, клиента нет): SIGTERM после
#           сверки с ядром, сам и только при давлении или прогнозе < 15 мин;
#   место — своп лежит на диске, поэтому при давлении памяти помогает свободное
#           место (memory_link: обычная safe-чистка раньше), а не закрытие программ;
#   никогда — открытые программы (если программа открыта, ею пользуются: закрыть
#           её человек может сам), запущенные симуляторы и Docker, системные и
#           чужие процессы, сессии Claude и их дети, окна и Dock, SIGKILL, purge, sudo.
#
# До 2026-10-21 здесь был уровень ask: «закрыть приложение как ⌘Q», «выключить
# симулятор», «остановить Docker». Он выключен (MEM_OFFER_STOPS): вопрос
# «закрыть Chrome?» в момент нехватки места мешает работе, а освобождает меньше,
# чем скрытые кэши, которые человек сам найти не может.
#
# Только чтение: sysctl, vm_stat, ps, top, имена отчётов jetsam. Без sudo и сети.

MEMORY = os.path.join(STATE_DIR, "memory.json")
MEMORY_LOCK = os.path.join(STATE_DIR, "memory.lock")
DECISIONS_LOCK = os.path.join(STATE_DIR, "decisions.lock")
JETSAM_DIR = os.environ.get("DISKCARE_JETSAM_DIR") or "/Library/Logs/DiagnosticReports"
SWAP_VOLUME = "/System/Volumes/VM"

MEM_LEVELS = ["ok", "tight", "pressure", "critical"]
MEM_TITLES = {"ok": "в порядке", "tight": "впритык", "pressure": "не хватает", "critical": "критично"}
MEM_TIGHT_PCT = 25            # kern.memorystatus_level: свободно ≤ 25 % — впритык
MEM_PRESSURE_PCT = 15         # ≤ 15 % — давление (macOS вот-вот предупредит)
MEM_CRITICAL_PCT = 8          # ≤ 8 % — критично: jetsam начинает завершать программы
SWAP_DISK_RESERVE = 2 * GB    # на диске меньше — своп расти не может, окно «закончилась память»
SWAP_DISK_LOW = 5 * GB        # меньше — при тесной памяти это уже давление
MEM_CALM = 3 * 60             # гистерезис: уровень снижается, только если лучше держится 3 мин
MEM_HORIZON_MIN = 15          # прогноз до критики меньше — действовать заранее
MEM_SAMPLE_KEEP = 30 * 60
MEM_TREND_WINDOW = 15 * 60
MEM_ORPHAN_SETTLE = 10 * 60   # сирота моложе — может ещё сама доделывать выход
MEM_AUTO_ENOUGH = 512 * MB    # автоматика вернула меньше — человеку нужно предложить шаги
MEM_ASK_MIN = GB              # приложение легче — не спрашивать
MEM_SIM_ASK_MIN = 500 * MB
MEM_SIM_IDLE = 30 * 60
MEM_DECISION_TTL = 30 * 60    # память меняется быстро — вопрос живёт полчаса
MEM_DECISION_MAX = 2
MEM_DECLINE_FORGET = 4 * HOUR
MEM_TOP = 8
# Предлагать ли остановить запущенное (закрыть программу, выключить симулятор,
# остановить Docker). Выключено: открытым пользуются. Код вопросов и ответов
# оставлен, чтобы ответ на уже показанный старый вопрос не падал.
MEM_OFFER_STOPS = False

# Приложения, которые не предлагается закрывать: терминалы держат сессии
# агентов, Finder/Dock — часть системы, Claude может держать сессии, Docker и
# Simulator — своими путями (остановка Docker, выключение симулятора).
TERMINAL_APPS = {"Terminal", "iTerm", "iTerm2", "Ghostty", "Warp", "WezTerm", "Alacritty", "kitty",
                 "Hyper", "Tabby"}
MEM_NEVER_QUIT = TERMINAL_APPS | {"Finder", "Dock", "DiskPulse", "Claude", "Simulator", "Docker",
                                  "SystemUIServer", "loginwindow", "ControlCenter"}
BROWSER_APPS = {"Google Chrome", "Google Chrome Canary", "Chromium", "Brave Browser", "Microsoft Edge",
                "Arc", "Opera", "Vivaldi", "Firefox", "Safari", "Yandex", "Comet", "Dia", "Orion"}
BUILDING_NAMES = {"xcode" + "build", "swift-build", "swift-frontend", "swift-driver", "clang", "clang++",
                  "ld", "ibtool", "actool"}

APP_PATH_RX = re.compile(r"^(/.*?\.app)/Contents/")
SIM_APP_RX = re.compile(r"^(/.*?/Simulator\.app)/Contents/")
LAUNCHD_SIM_RX = re.compile(r"(?:^|/)launchd_sim\s.*?/Devices/([0-9A-Fa-f-]{36})/")
XPC_RX = re.compile(r"/([^/]+)\.xpc/Contents/MacOS/")
SYSTEM_PREFIXES = ("/System/", "/usr/", "/bin/", "/sbin/", "/Library/Apple/", "/private/var/db/",
                   "/Library/Developer/CoreSimulator/")

# Служебные процессы агентов. MCP-серверы и языковые серверы говорят с клиентом
# через stdio: клиент — тот, кто их запустил. PPID=1 значит, что он умер, и
# говорить с сервером больше некому. SourceKitService сюда не входит: это
# XPC-служба, у неё PPID=1 всегда, а клиенты (Xcode, sourcekit-lsp) живы.
MCP_RX = re.compile(r"(?i)modelcontextprotocol|(?:^|[\s/@_-])mcp(?:[\s/._@-]|$)")
LSP_NAMES = {"sourcekit-lsp", "typescript-language-server", "tsserver", "pyright-langserver",
             "basedpyright-langserver", "pylsp", "gopls", "rust-analyzer", "clangd",
             "vscode-json-language-server", "vscode-html-language-server", "vscode-css-language-server",
             "vscode-eslint-language-server", "yaml-language-server", "bash-language-server",
             "lua-language-server", "kotlin-language-server", "jdtls"}
SCRIPT_HOSTS = {"node", "bun", "deno", "python", "python3", "uv", "uvx", "npx", "pnpm", "npm"}


def _size_token(num, unit):
    val = float(num.replace(",", "."))
    return int(val * {"K": 1024, "M": MB, "G": GB, "T": 1024 * GB}.get(unit.upper(), 1))


def parse_sysctl(text):
    """`sysctl a b c` → {имя: значение строкой}."""
    out = {}
    for line in (text or "").splitlines():
        if ":" in line:
            key, val = line.split(":", 1)
            out[key.strip()] = val.strip()
    return out


def parse_swapusage(text):
    """`vm.swapusage`: «total = 3072,00M  used = 2024,06M  free = 1047,94M» (десятичная
    запятая — от локали) → {'total', 'used', 'free'} в байтах или None."""
    found = {k: _size_token(n, u) for k, n, u in
             re.findall(r"(total|used|free) = ([\d.,]+)([KMGT])", text or "")}
    return found if "used" in found else None


def parse_vm_stat(text):
    """vm_stat → байты сжатого и занятого компрессором, счётчики выгрузки."""
    m = re.search(r"page size of (\d+) bytes", text or "")
    page = int(m.group(1)) if m else 4096
    vals = {}
    for line in (text or "").splitlines()[1:]:
        key, _, val = line.rpartition(":")
        val = val.strip().rstrip(".")
        if key and val.isdigit():
            vals[key.strip().strip('"')] = int(val)
    if not vals:
        return None

    def pages(key):
        return vals[key] * page if key in vals else None
    return {"page_size": page, "free_bytes": pages("Pages free"),
            "compressed_bytes": pages("Pages stored in compressor"),
            "compressor_bytes": pages("Pages occupied by compressor"),
            "swapins": vals.get("Swapins"), "swapouts": vals.get("Swapouts"), "pageouts": vals.get("Pageouts")}


def read_memory(runner=None, disk_free=None, now=None):
    """Снимок памяти без прав и без сети. Отказ любой команды — None в поле, не ошибка."""
    runner = runner or run
    sc = parse_sysctl(runner(["sysctl", "kern.memorystatus_vm_pressure_level", "kern.memorystatus_level",
                              "hw.memsize", "vm.swapusage"], timeout=10, any_code=True))

    def num(key):
        try:
            return int(sc.get(key, "").split()[0])
        except (ValueError, IndexError):
            return None
    pct = num("kern.memorystatus_level")
    if pct is None:   # старые macOS: то же число печатает memory_pressure -Q (только чтение)
        m = re.search(r"free percentage:\s*(\d+)", runner(["memory_pressure", "-Q"], timeout=10) or "")
        pct = int(m.group(1)) if m else None
    if disk_free is None:
        try:
            disk_free = shutil.disk_usage(SWAP_VOLUME if os.path.isdir(SWAP_VOLUME) else HOME).free
        except OSError:
            disk_free = free_bytes()
    return {"ts": now or time.time(), "pressure": num("kern.memorystatus_vm_pressure_level"),
            "free_pct": pct, "total": num("hw.memsize"), "swap": parse_swapusage(sc.get("vm.swapusage", "")),
            "vm": parse_vm_stat(runner(["vm_stat"], timeout=10)), "disk_free": disk_free}


def recent_jetsam(now=None, directory=None):
    """macOS уже завершала программы из-за памяти: по именам JetsamEvent-*.ips (сами отчёты
    принадлежат root и не читаются). None — каталог не открыть."""
    now = now or time.time()
    try:
        names = os.listdir(directory or JETSAM_DIR)
    except OSError:
        return None
    stamps = []
    for name in names:
        m = re.match(r"JetsamEvent-(\d{4}-\d{2}-\d{2}-\d{6})", name)
        if m:
            try:
                stamps.append(dt.datetime.strptime(m.group(1), "%Y-%m-%d-%H%M%S").timestamp())
            except ValueError:
                pass
    stamps.sort()
    last = stamps[-1] if stamps else None
    return {"count_24h": sum(1 for s in stamps if 0 <= now - s <= DAY),
            "last_epoch": int(last) if last else None,
            "last": dt.datetime.fromtimestamp(last).isoformat(timespec="seconds") if last else None,
            "recent": bool(last and now - last <= HOUR)}


def mem_ps(runner=None):
    """[{pid, ppid, uid, bytes (RSS), age, cmd}] или None, если ps не ответил."""
    out = (runner or run)(["ps", "-Ao", "pid=,ppid=,uid=,rss=,etime=,command="], timeout=20)
    if out is None:
        return None
    procs = []
    for line in out.splitlines():
        parts = line.split(None, 5)
        if len(parts) < 6:
            continue
        try:
            procs.append({"pid": int(parts[0]), "ppid": int(parts[1]), "uid": int(parts[2]),
                          "bytes": int(parts[3]) * 1024, "age": etime_seconds(parts[4]), "cmd": parts[5]})
        except ValueError:
            continue
    return procs


def parse_top_mem(text):
    """`top -l 1 -stats pid,mem` → {pid: байты}. MEM у top — «след» процесса, как в
    Мониторинге системы: вместе со сжатым и выгруженным, которых не видит RSS."""
    out = {}
    for line in (text or "").splitlines():
        m = re.match(r"\s*(\d+)\s+([\d.,]+)([BKMGT])[+-]?\s*$", line)
        if m:
            out[int(m.group(1))] = _size_token(m.group(2), m.group(3))
    return out


def mem_footprints(procs, runner=None):
    """Подставить «след» из top вместо RSS, где он есть. top ~0,4 с; не ответил — остаётся RSS."""
    fp = parse_top_mem((runner or run)(["top", "-l", "1", "-stats", "pid,mem"], timeout=15))
    for p in procs:
        if p["pid"] in fp:
            p["bytes"] = fp[p["pid"]]
    return bool(fp)


def _chain(p, by_pid, limit=64):
    """Сам процесс и его предки до launchd."""
    out, cur = [], p
    while cur is not None and len(out) < limit:
        out.append(cur)
        if cur["ppid"] in (0, 1) or cur["ppid"] == cur["pid"]:
            break
        cur = by_pid.get(cur["ppid"])
    return out


def mem_group(p, by_pid, uid=None):
    """К какому приложению отнести процесс: все помощники Chrome — «Google Chrome», всё,
    что запустили сессии Claude, — «Claude Code», процессы симулятора — по устройству."""
    uid = os.getuid() if uid is None else uid
    cmd = p["cmd"]
    exe = cmd.split(" ", 1)[0]
    if p["uid"] != uid:
        return {"key": "other:" + os.path.basename(exe), "name": os.path.basename(exe) or exe, "kind": "system"}
    chain = _chain(p, by_pid)
    if any(CLAUDE_RX.search(q["cmd"]) for q in chain):
        return {"key": "claude", "name": "Claude Code", "kind": "claude"}
    for q in chain:
        m = LAUNCHD_SIM_RX.search(q["cmd"])
        if m:
            return {"key": "sim:" + m.group(1).upper(), "name": "Симулятор", "kind": "sim",
                    "udid": m.group(1).upper()}
    if p["ppid"] == 1 and XPC_RX.search(cmd):
        name = XPC_RX.search(cmd).group(1)
        if "Virtualization.VirtualMachine" in name:
            return {"key": "vm", "name": "Виртуальные машины", "kind": "vm"}
        return {"key": "xpc:" + name, "name": name, "kind": "service"}
    for q in chain:
        m = SIM_APP_RX.match(q["cmd"]) or APP_PATH_RX.match(q["cmd"])
        if m and not m.group(1).startswith("/System/"):
            return {"key": "app:" + m.group(1), "name": os.path.basename(m.group(1))[:-4], "kind": "app",
                    "path": m.group(1)}
    name = os.path.basename(exe) or exe
    kind = "system" if exe.startswith(SYSTEM_PREFIXES) or "/" not in exe and name in ("kernel_task", "launchd") \
        else "proc"
    return {"key": "proc:" + name, "name": name, "kind": kind}


def memory_groups(procs, uid=None):
    """Потребители, сгруппированные по приложению, по убыванию памяти."""
    by_pid = {p["pid"]: p for p in procs}
    groups = {}
    for p in procs:
        g = mem_group(p, by_pid, uid=uid)
        cur = groups.setdefault(g["key"], dict(g, bytes=0, count=0, pids=[], main_pid=None))
        cur["bytes"] += p["bytes"]
        cur["count"] += 1
        cur["pids"].append(p["pid"])
        if g["kind"] == "app" and p["ppid"] == 1 and p["cmd"].startswith(g["path"] + "/Contents/MacOS/"):
            cur["main_pid"] = p["pid"]
    return sorted(groups.values(), key=lambda g: -g["bytes"])


def mem_raw_level(snap):
    """(уровень, причина) по одному снимку — без гистерезиса."""
    p, pct, disk = snap.get("pressure"), snap.get("free_pct"), snap.get("disk_free")
    used = (snap.get("swap") or {}).get("used") or 0
    total = snap.get("total")
    tight_pct = pct is not None and pct <= MEM_TIGHT_PCT
    if p == 4:
        return "critical", "macOS сообщает о критическом давлении памяти"
    if pct is not None and pct <= MEM_CRITICAL_PCT:
        return "critical", f"свободно {pct} % памяти"
    if disk is not None and disk < SWAP_DISK_RESERVE and (p == 2 or tight_pct):
        return "critical", f"своп упёрся в диск: свободно {fmt(disk)}"
    if p == 2:
        return "pressure", "macOS сообщает о давлении памяти"
    if pct is not None and pct <= MEM_PRESSURE_PCT:
        return "pressure", f"свободно {pct} % памяти"
    if disk is not None and disk < SWAP_DISK_LOW and tight_pct:
        return "pressure", f"памяти впритык, а своп может вырасти только на {fmt(disk)}"
    if tight_pct:
        return "tight", f"свободно {pct} % памяти"
    if total and used >= total // 2:
        return "tight", f"своп {fmt(used)} — половина объёма памяти"
    return "ok", None


def mem_hysteresis(st, raw, now):
    """Хуже — сразу; лучше — только когда держится MEM_CALM: у порога уровень не дёргается."""
    prev = st.get("level") if st.get("level") in MEM_LEVELS else "ok"
    if MEM_LEVELS.index(raw) >= MEM_LEVELS.index(prev) or now - st.get("level_ts", 0) >= MEM_CALM:
        st["level"], st["level_ts"] = raw, int(now)
        return raw
    return prev


def _slope(points):
    """Наклон (единиц/с) по наименьшим квадратам; None — мало точек."""
    n = len(points)
    if n < 2:
        return None
    mt = sum(t for t, _ in points) / n
    mv = sum(v for _, v in points) / n
    den = sum((t - mt) ** 2 for t, _ in points)
    return sum((t - mt) * (v - mv) for t, v in points) / den if den > 0 else None


def mem_sample(snap):
    swap = snap.get("swap") or {}
    vm = snap.get("vm") or {}
    return {"t": int(snap["ts"]), "pct": snap.get("free_pct"), "swap": swap.get("used"),
            "comp": vm.get("compressor_bytes"), "disk": snap.get("disk_free")}


def mem_forecast(samples, snap, now):
    """(минут до критики или None, причина, скорости). Две дороги к окну «закончилась
    память»: тает свободная память или своп растёт, а места на диске под него нет."""
    pts = [s for s in samples if now - s["t"] <= MEM_TREND_WINDOW]

    def rate(key):
        series = [(s["t"], s[key]) for s in pts if s.get(key) is not None]
        if len(series) < 3 or series[-1][0] - series[0][0] < 120:
            return None
        return _slope(series)
    rates = {k: rate(k) for k in ("pct", "swap", "comp", "disk")}
    etas = []
    pct = snap.get("free_pct")
    if rates["pct"] is not None and rates["pct"] < 0 and pct is not None and pct > MEM_CRITICAL_PCT:
        etas.append(((pct - MEM_CRITICAL_PCT) / -rates["pct"], f"свободная память тает: {pct} % → {MEM_CRITICAL_PCT} %"))
    disk = snap.get("disk_free")
    grow = max(rates["swap"] or 0, -(rates["disk"] or 0))
    if grow > 0 and disk is not None:
        etas.append((max(0, disk - SWAP_DISK_RESERVE) / grow,
                     f"место под своп кончается: на диске {fmt(disk)}, тает {fmt(grow * 60)}/мин"))
    if not etas:
        return None, None, rates
    secs, why = min(etas)
    return round(secs / 60, 1), why, rates


def helper_kind(cmd):
    """'mcp' / 'lsp' / None — служебный сервер агента по командной строке."""
    tokens = cmd.split()
    if not tokens:
        return None
    exe = os.path.basename(tokens[0])
    names = [re.sub(r"\.(?:[cm]?js|py)$", "", os.path.basename(t)) for t in tokens[:4]]
    if any(n in LSP_NAMES for n in names):
        return "lsp"
    host = exe in SCRIPT_HOSTS or re.match(r"^python3(\.\d+)?$", exe)
    if MCP_RX.search(cmd) and (host or "mcp" in exe.lower()):
        return "mcp"
    return None


def mem_orphan_candidates(procs, uid=None, protect=()):
    """Строгие сироты по снимку ps: PPID=1, свой uid, старше MEM_ORPHAN_SETTLE, не
    приложение, не XPC-служба, не сессия Claude. [(процесс, правило, почему)]:
    'stdio' — MCP/языковой сервер (клиентом был умерший родитель),
    'job' — инструмент сборки (проверяется, что его задача Claude завершена)."""
    uid = os.getuid() if uid is None else uid
    out = []
    for p in procs or []:
        cmd = p["cmd"]
        if p["ppid"] != 1 or p["uid"] != uid or p["age"] < MEM_ORPHAN_SETTLE or p["pid"] in protect:
            continue
        if ".app/Contents/MacOS/" in cmd or ".xpc/" in cmd or CLAUDE_RX.search(cmd):
            continue   # окно, Dock или служба с живыми клиентами
        kind = helper_kind(cmd)
        if kind:
            out.append((p, "stdio", ("MCP-сервер" if kind == "mcp" else "языковой сервер") +
                        " без клиента: запустивший его процесс завершился"))
        elif os.path.basename(cmd.split(" ", 1)[0]) in BUILD_TOOL_NAMES - {"node"}:
            out.append((p, "job", "сборка без хозяина"))
    return out


def _lsof(args, empty_ok=False):
    """(ответил ли lsof, вывод). Код 1 без вывода — «ничего не нашлось» (если empty_ok)."""
    try:
        r = subprocess.run(["lsof", "-n", "-P"] + args, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return False, ""
    if r.returncode == 0:
        return True, r.stdout
    if empty_ok and r.returncode == 1 and not r.stdout.strip() and not r.stderr.strip():
        return True, ""
    return False, r.stdout


def stdio_client_gone(pid, lsof=None):
    """stdin — канал или сокет-пара (клиент говорил через stdio, а его уже нет) и
    слушающих TCP-портов нет (иначе у сервера могут быть другие клиенты).
    Не удалось проверить — False: неизвестное не трогаем."""
    lsof = lsof or _lsof
    ok, out = lsof(["-a", "-p", str(pid), "-d", "0", "-Ft"])
    types = [line[1:] for line in out.splitlines() if line.startswith("t")] if ok else []
    if not types or types[0] not in ("PIPE", "FIFO", "unix"):
        return False
    ok, out = lsof(["-a", "-p", str(pid), "-iTCP", "-sTCP:LISTEN", "-Fn"], empty_ok=True)
    return ok and not any(line.startswith("n") for line in out.splitlines())


def job_finished_for(pid, jobs, cwd=None):
    """Рабочая папка сборщика — внутри задачи Claude, и задача завершена (её процесса
    нет, состояние терминальное). Возвращает id задачи или None."""
    info = (cwd or process_cwd)(pid)
    path = info[0] if info else None
    prefix = os.path.realpath(JOBS) + "/"
    if not path or not os.path.realpath(path).startswith(prefix):
        return None
    jid = os.path.realpath(path)[len(prefix):].split("/", 1)[0]
    job = (jobs or {}).get(jid)
    return jid if job and job.get("terminal") else None


def own_ancestors(by_pid):
    """Текущий процесс и его предки (сессия Claude, что позвала движок): их не трогаем."""
    me = by_pid.get(os.getpid()) or {"pid": os.getpid(), "ppid": os.getppid(), "cmd": ""}
    return {p["pid"] for p in _chain(me, by_pid)}


def mem_reap(procs, jobs=None, dry=False, token=None, kill=None, stdio_check=None, job_check=None,
             current_cmd=None, uid=None):
    """Строгие сироты: проверить и (dry=False) завершить SIGTERM после сверки с ядром
    (время старта, uid, PPID=1, команда). Возвращает [{'pid','bytes','cmd','why'}]."""
    token = token or process_token
    kill = kill or terminate_orphan
    stdio_check = stdio_check or stdio_client_gone
    job_check = job_check or (lambda pid: job_finished_for(pid, jobs))
    current_cmd = current_cmd or (lambda pid: (run(["ps", "-o", "command=", "-p", str(pid)], timeout=5) or "").strip())
    by_pid = {p["pid"]: p for p in procs or []}
    done = []
    for p, rule, why in mem_orphan_candidates(procs, uid=uid, protect=own_ancestors(by_pid)):
        if rule == "stdio":
            if not stdio_check(p["pid"]):
                continue
        else:
            jid = job_check(p["pid"])
            if not jid:
                continue
            why = f"сборка завершённой задачи Claude {jid}"
        tok = token(p["pid"])   # свой uid и PPID=1, иначе None
        if not tok or current_cmd(p["pid"]) != p["cmd"].strip():
            continue
        if not dry:
            try:
                kill(p["pid"], tok)
            except (Refused, OSError):
                continue
        done.append({"pid": p["pid"], "bytes": p["bytes"], "cmd": p["cmd"][:160], "why": why})
    return done


def app_bundle_id(path):
    try:
        with open(os.path.join(path, "Contents", "Info.plist"), "rb") as fh:
            bid = plistlib.load(fh).get("CFBundleIdentifier")
    except (OSError, ValueError, plistlib.InvalidFileException):
        return None
    return bid if isinstance(bid, str) and re.match(r"^[A-Za-z0-9.-]+$", bid) else None


def booted_sims(now=None, runner=None):
    """{UDID: {'name', 'idle_s'}} загруженных симуляторов или None, если simctl не ответил."""
    raw = (runner or run)(["xcrun", "simctl", "list", "devices", "booted", "-j"], timeout=30)
    try:
        catalog = json.loads(raw or "").get("devices", {})
    except ValueError:
        return None
    now = now or time.time()
    out = {}
    for devices in catalog.values():
        for dev in devices:
            udid = (dev.get("udid") or "").upper()
            if not udid or dev.get("state") != "Booted":
                continue
            last = newest_mtime(os.path.join(SIM_DEVICES, udid, "data"))
            booted = dev.get("lastBootedAt")
            if booted:
                try:
                    last = max(last, dt.datetime.strptime(booted, "%Y-%m-%dT%H:%M:%SZ")
                               .replace(tzinfo=dt.timezone.utc).timestamp())
                except ValueError:
                    pass
            out[udid] = {"name": dev.get("name") or udid[:8], "idle_s": int(now - last) if last else None}
    return out


def docker_idle(runner=None):
    """True — Docker отвечает и запущенных контейнеров нет; False — есть; None — не узнать."""
    exe = _find_bin("docker") or "/Applications/Docker.app/Contents/Resources/bin/docker"
    if not os.path.exists(exe):
        return None
    out = (runner or run)([exe, "ps", "-q"], timeout=15)
    if out is None:
        return None
    return not out.strip()


def _quit_text(name, bytes_, count):
    size = fmt(bytes_)
    if name in BROWSER_APPS:
        lost = ("Закрывается как ⌘Q. Вкладки вернутся, если в браузере включено «продолжить с того же"
                " места»; несохранённое в формах на страницах пропадёт.")
    elif name == "Xcode":
        lost = ("Закрывается как ⌘Q: Xcode сам спросит о несохранённых файлах. Сборок сейчас не идёт."
                " Проект откроется снова за минуту, индекс останется.")
    else:
        lost = ("Закрывается как ⌘Q: программа сама спросит о несохранённых документах — без вашего"
                " ответа ничего не теряется.")
    return (f"Закрыть {name}?", f"{name} занимает {size} памяти ({count} процессов).", lost)


def mem_offers(groups, procs, mem_text="", sims=None, docker=None):
    """Что предложить человеку (ask). Ничего не исполняет. sims — booted_sims(),
    docker — функция docker_idle (зовётся, только если Docker запущен)."""
    by_pid = {p["pid"]: p for p in procs}
    pid_group = {}
    for g in groups:
        for pid in g["pids"]:
            pid_group[pid] = g["key"]
    claude_hosts = set()   # приложения, внутри которых живут сессии Claude (терминалы)
    for p in procs:
        if pid_group.get(p["pid"]) == "claude":
            claude_hosts.update(pid_group.get(q["pid"]) for q in _chain(p, by_pid)[1:])
    vm_bytes = sum(g["bytes"] for g in groups if g["kind"] == "vm")
    offers = []
    for g in groups:
        if g["kind"] == "app" and g["name"] == "Docker" and g["main_pid"]:
            if docker is None or g["bytes"] + vm_bytes < MEM_ASK_MIN:
                continue
            if docker() is not True:
                continue   # контейнеры работают или Docker не ответил — не предлагаем
            bid = app_bundle_id(g["path"]) or "com.docker.docker"
            offers.append({"sweep": "mem_docker", "key": "mem_docker:" + bid, "name": "Docker",
                           "bytes": g["bytes"] + vm_bytes, "path": g["path"], "verb": "Остановить",
                           "target": {"pid": g["main_pid"], "bundle": bid},
                           "title": "Остановить Docker?",
                           "explain": f"Docker Desktop и его виртуальная машина занимают ≈{fmt(g['bytes'] + vm_bytes)}"
                                      f" памяти; запущенных контейнеров нет. {mem_text}".strip(),
                           "safe": "Образы, тома и контейнеры остаются на диске. Docker запустится снова,"
                                   " когда вы его откроете."})
        elif g["kind"] == "app":
            if g["name"] in MEM_NEVER_QUIT or not g["main_pid"] or g["bytes"] < MEM_ASK_MIN:
                continue
            if g["key"] in claude_hosts:
                continue   # закрыть — значит оборвать сессии агентов внутри
            building = any(os.path.basename(p["cmd"].split(" ", 1)[0]) in BUILDING_NAMES
                           and any(pid_group.get(q["pid"]) == g["key"] for q in _chain(p, by_pid))
                           for p in procs)
            if building:
                continue   # идёт сборка — не предлагаем
            bid = app_bundle_id(g["path"])
            if not bid:
                continue
            title, explain, safe = _quit_text(g["name"], g["bytes"], g["count"])
            offers.append({"sweep": "mem_quit", "key": "mem_quit:" + bid, "name": g["name"],
                           "bytes": g["bytes"], "path": g["path"], "verb": "Закрыть",
                           "target": {"pid": g["main_pid"], "bundle": bid},
                           "title": title, "explain": f"{explain} {mem_text}".strip(), "safe": safe})
        elif g["kind"] == "sim" and sims:
            dev = sims.get(g["udid"])
            if not dev or g["bytes"] < MEM_SIM_ASK_MIN or (dev["idle_s"] or 0) < MEM_SIM_IDLE:
                continue
            outside = [p for p in procs if g["udid"] in p["cmd"].upper() and pid_group.get(p["pid"]) != g["key"]]
            if outside:
                continue   # его упоминает сборка или тест — устройство занято
            offers.append({"sweep": "mem_sim", "key": "mem_sim:" + g["udid"], "name": dev["name"],
                           "bytes": g["bytes"], "path": os.path.join(SIM_DEVICES, g["udid"]),
                           "verb": "Выключить", "target": {"udid": g["udid"], "name": dev["name"]},
                           "title": f"Выключить симулятор «{dev['name']}»?",
                           "explain": f"Загружен и занимает {fmt(g['bytes'])} памяти; по файлам устройства"
                                      f" его не трогали {age(dev['idle_s'])}. {mem_text}".strip(),
                           "safe": "Выключение не стирает данные: приложения и настройки остаются,"
                                   " запустится снова за полминуты. Прогонов на нём сейчас не видно."})
    return sorted(offers, key=lambda o: -o["bytes"])


def mem_top(groups, offers, limit=MEM_TOP):
    """Топ для статуса: имя, байты, можно ли закрыть и как."""
    by_name = {(o["sweep"], o["name"]) for o in offers}
    out = []
    for g in groups[:limit]:
        item = {"name": g["name"], "kind": g["kind"], "bytes": g["bytes"], "count": g["count"],
                "can_close": False, "how": None, "hint": None}
        if g["kind"] == "app" and ("mem_quit", g["name"]) in by_name:
            item.update(can_close=True, how="quit", hint="закрыть с вашего согласия (как ⌘Q)")
        elif g["kind"] == "app" and g["name"] == "Docker" and ("mem_docker", "Docker") in by_name:
            item.update(can_close=True, how="docker", hint="остановить: контейнеров нет")
        elif g["kind"] == "sim" and any(o["sweep"] == "mem_sim" and o["target"]["udid"] == g.get("udid")
                                        for o in offers):
            item.update(can_close=True, how="simctl", hint="выключить (данные остаются)")
        elif g["kind"] == "claude":
            item["hint"] = "сессии агентов — не трогаются"
        elif g["kind"] == "sim":
            item["hint"] = "запущенный симулятор — не трогается"
        elif g["kind"] in ("service", "vm"):
            item["hint"] = "служба — не трогается"
        elif g["kind"] == "system":
            item["hint"] = "системное — не трогается"
        elif g["kind"] == "app":
            item["hint"] = "открытая программа — не трогается"
        out.append(item)
    return out


def _flock(path, blocking):
    """Открытый файл с flock или None (занято / не открыть)."""
    import fcntl
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        fh = open(path, "a+")
    except OSError:
        return None
    try:
        fcntl.flock(fh, fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fh
    except OSError:
        fh.close()
        return None


def update_decisions(fn):
    """decisions.json пишут поиск дисковых вопросов (watch, до минуты) и проверка памяти
    (раз в минуту из DiskPulse): чтение-изменение-запись под своей блокировкой, чтобы
    один не стёр вопросы другого."""
    fh = _flock(DECISIONS_LOCK, blocking=True)
    try:
        d = load_decisions()
        fn(d)
        _write_atomic(DECISIONS, json.dumps(d, ensure_ascii=False, indent=1))
        return d
    finally:
        if fh:
            fh.close()


def mem_sync_decisions(offers, now=None):
    """Вопросы о памяти → decisions.json рядом с дисковыми. offers пуст — снять все
    вопросы о памяти (давление прошло). Возвращает новые."""
    now = now or time.time()
    new = []

    def apply(d):
        keep = [x for x in d["pending"] if not str(x.get("sweep", "")).startswith("mem_")]
        old = {x.get("key"): x for x in d["pending"] if str(x.get("sweep", "")).startswith("mem_")}
        mine = []
        for o in offers:
            no = d["declined"].get("mem:" + o["key"])
            if no and now - no.get("ts", 0) < MEM_DECLINE_FORGET:
                continue   # человек сказал «оставить» — не дёргать несколько часов
            ident = [o["target"].get("bundle") or o["target"].get("udid"), process_token(o["target"]["pid"])
                     if "pid" in o["target"] else o["target"].get("name")]
            if ident[1] is None:
                continue   # процесс не сверить с ядром — не спрашивать
            prev = old.get(o["key"])
            same = prev and prev.get("identity") == ident
            entry = {"id": prev["id"] if same else hashlib.sha1(f"{o['key']}:{ident}".encode()).hexdigest()[:12],
                     "sweep": o["sweep"], "key": o["key"], "path": o["path"], "short": o["name"],
                     "bytes": int(o["bytes"]), "idle_s": 0, "title": o["title"], "explain": o["explain"],
                     "safe": o["safe"], "verb": o["verb"], "target": o["target"], "identity": ident,
                     "created": prev["created"] if same else int(now), "expires": int(now + MEM_DECISION_TTL)}
            mine.append(entry)
            if not same:
                new.append(entry)
            if len(mine) >= MEM_DECISION_MAX:
                break
        d["pending"] = mine + keep
    update_decisions(apply)
    return new


def journal_memory(trigger, sweep, tier, why, bytes_, what, approved):
    """Действие с памятью — строкой в общий журнал (diskcare.py history)."""
    append_json_record(REMOVED_LOG, {"ts": dt.datetime.now().isoformat(timespec="seconds"), "trigger": trigger,
                           "sweep": sweep, "tier": tier, "why": why, "bytes": bytes_,
                           "approximate": True, "approved": approved, "memory": True, "n_paths": 1,
                           "paths": [what[:160]]})


def mem_headline(level, snap, eta, groups):
    pct = snap.get("free_pct")
    used = (snap.get("swap") or {}).get("used")
    text = f"Память: {MEM_TITLES[level]}" + (f" — свободно {pct} %" if pct is not None else "") + \
        (f", своп {fmt(used)}" if used else "")
    if eta is not None and eta < 60:
        text += f", до критики ~{max(1, round(eta))} мин"
    big = [g for g in groups if g["kind"] not in ("system",)][:2]
    if big and level != "ok":
        text += "; больше всех: " + ", ".join(f"{g['name']} {fmt(g['bytes'])}" for g in big)
    return text


def mem_advice(level, groups, offers, snap=None):
    """Советы при нехватке памяти. Закрыть программу не советуем: открытой пользуются.
    Своп лежит на диске — помогает свободное место, его и освобождаем."""
    tips = []
    if level in ("ok",):
        return tips
    for o in offers[:3]:   # пусто, пока MEM_OFFER_STOPS выключен
        tips.append(f"{o['title']} Вернёт ≈{fmt(o['bytes'])}.")
    snap = snap or {}
    used = (snap.get("swap") or {}).get("used")
    disk = snap.get("disk_free")
    if used:
        tips.append(f"Своп {fmt(used)} лежит на диске: место под него освобождается уборкой кэшей —"
                    f" программы закрывать не нужно.")
    if disk is not None and disk < SWAP_DISK_LOW:
        tips.append(f"На диске {fmt(disk)} — своп расти не может; «Глубже…» найдёт скрытые кэши,"
                    f" старые логи и установщики.")
    return tips


def memory_panel_ok():
    """Можно ли класть вопросы о памяти в decisions.json. Панель DiskPulse старше этой
    версии показала бы «Закрыть Chrome?» с кнопкой «Удалить» — тогда только уведомление.
    Новая панель пишет в отметку «2»; нет живой панели — вопрос ждёт `decisions`."""
    if not decisions_ui_alive():
        return True
    try:
        with open(DECISIONS_UI, encoding="utf-8") as fh:
            return int(fh.read().strip() or 0) >= 2
    except (OSError, ValueError):
        return False


def memory_section():
    """Последняя секция памяти для status.json (не старше 15 мин) или None."""
    sec = _read_json(MEMORY, {}).get("section")
    if not isinstance(sec, dict) or time.time() - sec.get("updated_epoch", 0) > 15 * 60:
        return None
    return sec


def _patch_status(section, key="memory"):
    """Секцию памяти (или объяснения кризиса) — в уже записанный status.json; поля диска не трогаются."""
    s = _read_json(STATUS, {})
    if not s.get("level"):
        return
    s[key] = section
    _write_atomic(STATUS, json.dumps(s, ensure_ascii=False, indent=1))
    try:
        _write_atomic(REPORT, render_report(s))
    except (KeyError, TypeError):
        pass


def memory_tick(act=False, trigger="manual", now=None, snap=None, procs=None, jobs=None,
                sims=None, docker=None, reap=None):
    """Замер памяти и (act=True) безрисковые действия + вопросы человеку.
    Без act — только отчёт: что сделал бы. Возвращает секцию для status.json
    или None, если проверка уже идёт в другом процессе."""
    fh = _flock(MEMORY_LOCK, blocking=False)
    if fh is None:
        return None
    try:
        now = now or time.time()
        st = _read_json(MEMORY, {})
        snap = snap or read_memory(now=now)
        if procs is None:
            procs = mem_ps() or []
            mem_footprints(procs)
        samples = [s for s in st.get("samples", []) if now - s.get("t", 0) <= MEM_SAMPLE_KEEP]
        samples.append(mem_sample(snap))
        st["samples"] = samples[-120:]
        raw, reason = mem_raw_level(snap)
        level = mem_hysteresis(st, raw, now)
        eta, eta_why, rates = mem_forecast(st["samples"], snap, now)
        urgent = level in ("pressure", "critical") or (eta is not None and eta < MEM_HORIZON_MIN)
        groups = memory_groups(procs)
        if jobs is None:
            jobs = load_jobs()
        do = act and urgent and not CFG.get("invalid")
        # Строгие сироты: свои новые правила и прежние (карантинные копии, сборщики
        # в удалённой папке — reap_orphans, a50da40).
        if reap is None:
            def reap(dry):
                found = mem_reap(procs, jobs, dry=dry)
                if dry:
                    old = reap_orphans(ps_procs(), kill=lambda pid, tok: None)
                else:
                    assert_config()
                    old = reap_orphans(ps_procs())
                sizes = {p["pid"]: p["bytes"] for p in procs}
                seen = {k["pid"] for k in found}
                return found + [dict(k, bytes=sizes.get(k["pid"], 0)) for k in old if k["pid"] not in seen]
        auto = reap(dry=not do)
        actions = st.get("actions", [])
        for k in auto if do else []:
            journal_memory(trigger, "memory", "safe", f"завершён сирота pid {k['pid']}: {k['why']}",
                           k["bytes"], k["cmd"], approved=False)
            actions.append({"ts": int(now), "what": f"завершён сирота pid {k['pid']} ({k['why']})",
                            "bytes": k["bytes"], "ok": True, "auto": True})
        st["actions"] = actions[-20:]
        # simctl и docker — секунда-другая: в фоне только при тревоге, в отчёте — всегда.
        look = MEM_OFFER_STOPS and (urgent or not act)
        has_sims = look and any(g["kind"] == "sim" for g in groups)
        has_docker = look and any(g["kind"] == "app" and g["name"] == "Docker" for g in groups)
        pct = snap.get("free_pct")
        used = (snap.get("swap") or {}).get("used")
        mem_text = (f"Свободно {pct} % памяти" if pct is not None else "") + \
            (f", своп {fmt(used)}." if used else ("." if pct is not None else ""))
        if sims is None and has_sims:
            sims = booted_sims(now)
        for g in groups:
            if g["kind"] == "sim" and g["udid"] in (sims or {}):
                g["name"] = f"Симулятор «{sims[g['udid']]['name']}»"
        offers = mem_offers(groups, procs, mem_text=mem_text, sims=sims,
                            docker=docker if docker is not None else (docker_idle if has_docker else None)) \
            if MEM_OFFER_STOPS else []
        asked = []
        if act:
            freed = sum(k["bytes"] for k in auto) if do else 0
            need = urgent and freed < MEM_AUTO_ENOUGH and memory_panel_ok()
            asked = mem_sync_decisions(offers if need else [], now)
        head = mem_headline(level, snap, eta, groups)
        tips = mem_advice(level, groups, offers, snap)
        swap = snap.get("swap") or {}
        vm = snap.get("vm") or {}
        pending = [x for x in load_decisions()["pending"] if str(x.get("sweep", "")).startswith("mem_")]
        section = {
            "updated_epoch": int(now),
            "level": level, "raw_level": raw, "reason": reason, "headline": head,
            "pressure": snap.get("pressure"),
            "pressure_label": {1: "норма", 2: "предупреждение", 4: "критично"}.get(snap.get("pressure")),
            "free_percent": pct, "total_bytes": snap.get("total"),
            "swap_total_bytes": swap.get("total"), "swap_used_bytes": swap.get("used"),
            "compressor_bytes": vm.get("compressor_bytes"), "compressed_bytes": vm.get("compressed_bytes"),
            "disk_free_bytes": snap.get("disk_free"),
            "swap_rate_bytes_per_min": int(rates["swap"] * 60) if rates.get("swap") is not None else None,
            "free_percent_per_min": round(rates["pct"] * 60, 2) if rates.get("pct") is not None else None,
            "eta_minutes": eta, "eta_reason": eta_why, "urgent": urgent,
            "jetsam": recent_jetsam(now),
            "top": mem_top(groups, offers),
            "auto": [{"pid": k["pid"], "bytes": k["bytes"], "why": k["why"], "cmd": k["cmd"][:120]} for k in auto],
            "auto_done": bool(do),
            "offers": [{"title": o["title"], "bytes": o["bytes"], "verb": o["verb"], "sweep": o["sweep"]}
                       for o in offers[:5]],
            "asked": [{"id": x["id"], "title": x["title"], "bytes": x["bytes"]} for x in pending],
            "actions": st["actions"][-10:],
            "advice": tips,
        }
        st["section"] = section
        _write_atomic(MEMORY, json.dumps(st, ensure_ascii=False))
        _patch_status(section)
        return section
    finally:
        fh.close()


def answer_memory_decision(x, approve, now=None):
    """Ответ человека на вопрос о памяти. Всё перепроверяется прямо перед действием:
    тот же процесс (время старта, uid), то же устройство, контейнеров по-прежнему нет."""
    now = now or time.time()
    key = x.get("key") or x["path"]

    def drop(d):
        d["pending"] = [p for p in d["pending"] if p.get("id") != x["id"]]
        if not approve:
            d["declined"]["mem:" + key] = {"ts": int(now), "bytes": x["bytes"], "identity": x.get("identity")}
    update_decisions(drop)
    if not approve:
        journal_memory("decision", x["sweep"], "ask", "оставлено по решению человека: " + x["title"],
                       x["bytes"], x["short"], approved=False)
        return {"ok": True, "kept": x["short"]}
    if now > x.get("expires", 0):
        raise Refused("Вопрос устарел — проверю память и спрошу заново")
    assert_config()
    target = x.get("target") or {}
    if x["sweep"] in ("mem_quit", "mem_docker"):
        pid, bundle = target.get("pid"), target.get("bundle") or ""
        if not isinstance(pid, int) or not re.match(r"^[A-Za-z0-9.-]+$", bundle):
            raise Refused("Непонятная цель")
        if process_token(pid) != (x.get("identity") or [None, None])[1]:
            raise Refused("Приложение перезапустилось или уже закрыто — ничего не сделано")
        if x["sweep"] == "mem_docker" and docker_idle() is not True:
            raise Refused("В Docker появились запущенные контейнеры — не останавливаю")
        if run(["osascript", "-e", f'tell application id "{bundle}" to quit'], timeout=60) is None:
            raise Refused("Приложение не закрылось: нет разрешения на управление или оно отказалось")
        for _ in range(20):   # закрытие может ждать ответа «сохранить?»
            if process_token(pid) is None:
                break
            time.sleep(0.5)
        gone = process_token(pid) is None
        what = f"закрыто {x['short']}" if gone else f"{x['short']}: отправлен запрос закрыть"
    elif x["sweep"] == "mem_sim":
        udid = target.get("udid") or ""
        sims = booted_sims(now)
        if sims is None:
            raise Refused("simctl не ответил")
        if udid not in sims or sims[udid]["name"] != target.get("name"):
            raise Refused("Симулятор уже выключен или это другое устройство")
        if any(udid in p["cmd"].upper() and not LAUNCHD_SIM_RX.search(p["cmd"]) and "/CoreSimulator/" not in p["cmd"]
               for p in mem_ps() or []):
            raise Refused("Симулятор сейчас использует сборка или тест")
        checked_run(["xcrun", "simctl", "shutdown", udid], timeout=120)
        gone, what = True, f"выключен симулятор {x['short']}"
    else:
        raise Refused("Неизвестный вопрос о памяти")
    journal_memory("decision", x["sweep"], "ask", what, x["bytes"], x["short"], approved=True)
    st = _read_json(MEMORY, {})
    st["actions"] = (st.get("actions", []) + [{"ts": int(now), "what": what, "bytes": x["bytes"],
                                               "ok": True, "auto": False}])[-20:]
    _write_atomic(MEMORY, json.dumps(st, ensure_ascii=False))
    return {"ok": True, "freed": x["bytes"] if gone else 0, "path": x["short"],
            "reason": None if gone else "Приложение ещё закрывается — возможно, ждёт ответа в своём окне"}


def memory_lines(sec):
    """Текстовый отчёт команды memory."""
    if not sec:
        return ["Проверка памяти уже идёт в другом процессе — повторите через минуту."]
    lines = [sec["headline"]]
    lines.append(f"  давление macOS: {sec.get('pressure_label') or '?'}; сжато {fmt(sec.get('compressed_bytes'))}"
                 f" (занято компрессором {fmt(sec.get('compressor_bytes'))}); на диске под своп {fmt(sec.get('disk_free_bytes'))}")
    if sec.get("reason"):
        lines.append(f"  причина уровня: {sec['reason']}")
    if sec.get("eta_minutes") is not None:
        lines.append(f"  прогноз: до критики ~{sec['eta_minutes']} мин — {sec.get('eta_reason')}")
    j = sec.get("jetsam") or {}
    if j.get("last"):
        lines.append(f"  jetsam: последний {j['last']}, за сутки {j.get('count_24h', 0)}")
    lines.append("  больше всех:")
    for t in sec.get("top", []):
        lines.append(f"    {fmt(t['bytes']):>9}  {t['name']} ({t['count']})" + (f" — {t['hint']}" if t.get("hint") else ""))
    verb = "сделано автоматически" if sec.get("auto_done") else (
        "сделал бы сам" + ("" if sec.get("urgent") else " (только при давлении или прогнозе < 15 мин)"))
    lines.append(f"  {verb}: " + ("ничего — строгих сирот нет" if not sec.get("auto") else ""))
    for k in sec.get("auto", []):
        lines.append(f"    SIGTERM pid {k['pid']} ({fmt(k['bytes'])}) — {k['why']}: {k['cmd'][:90]}")
    lines.append("  спросил бы человека" + ("" if sec.get("urgent") else " (при давлении)") + ": " +
                 ("ничего" if not sec.get("offers") else ""))
    for o in sec.get("offers", []):
        lines.append(f"    {o['title']} ≈{fmt(o['bytes'])}")
    for t in sec.get("advice", []):
        lines.append(f"  надо: {t}")
    return lines


WARM_EVERY = 20 * 60      # прогрев проверок воркtree не чаще (PROBE_TTL — 30 мин)
WARM_BUDGET = 90
APP_PLAN_MARK = os.path.join(STATE_DIR, "app-plan-used")   # plan --trigger app трогает его


def app_in_use(now=None):
    """DiskPulse открыт или им недавно пользовались (план по кнопке за сутки)."""
    now = now or time.time()
    if is_diskpulse_running():
        return True
    try:
        return now - os.stat(APP_PLAN_MARK).st_mtime < DAY
    except OSError:
        return False


def maybe_warm_plan(state, level, now):
    """Места мало, а пользуются DiskPulse: заранее (в фоне, по одному воркtree,
    с низким приоритетом) заполнить кэш проверок воркtree — тогда план по кнопке
    берёт ответы git из кэша и идёт секунды. Ничего не удаляет и не решает:
    удаление всё равно перепроверяет git заново. True — прогрев был."""
    if level == "ok" or not app_in_use(now):
        return False
    if now - state.get("warm_epoch", 0) < WARM_EVERY:
        return False
    state["warm_epoch"] = now
    background_priority()
    ctx = Ctx("warm", deep=True, ask=True, budget=WARM_BUDGET)
    collect(ctx, only={"worktree_caches", "worktree_ask"}, quiet=True)
    MEASURED_IDENTITIES.clear()
    return True


# --- Слои диска: «Куда ушло место» ------------------------------------------
#
# Главный экран DiskPulse делит занятое место тома Data на пять слоёв по цене
# удаления: пересобираемые выходы агентов, общие кэши, репозитории и воркtree,
# данные, окружение (macOS, рантаймы, приложения — остаток). Замер — du по
# десяткам папок, поэтому он идёт не в тике, а отдельным процессом раз в 3 ч
# (и при первом запуске) с бюджетом времени и на фоновом приоритете; тик
# только кладёт последний результат в status.json → "layers". Вложенные папки
# вычитаются из объемлющих: каждый байт попадает ровно в один слой.
#
# Только чтение (du, scandir, git rev-list, diskutil, simctl, ps, lsof); пишет
# layers.json и ключ "layers" в status.json. Ничего не удаляет.

LAYERS_FILE = os.path.join(STATE_DIR, "layers.json")
LAYERS_LOCK = os.path.join(STATE_DIR, "layers.lock")
LAYERS_EVERY = 3 * HOUR          # пересчёт не чаще; первый — сразу
LAYERS_BUDGET = 300              # с на один пересчёт
LAYERS_KEEP_GOOD = DAY           # неполный пересчёт не заменяет полный моложе суток
LAYERS_SIZE_TTL = 7 * DAY        # старый замер папки годится вместо недомеренного/охраняемого
LAYERS_PLACES = 6
LAYERS_THREADS = 6
LAYER_IDS = ("agent_builds", "shared_caches", "worktrees", "data", "environment")
LAYER_HOT = {"agent": "agent_builds", "cache": "shared_caches", "keep": "shared_caches",
             "context": "data", "data": "data"}   # work — это DEV_ROOTS, system — остаток
# Всегда выход сборки; «build» — только если git его игнорирует, DD* — если по содержимому DerivedData/SwiftPM.
LAYER_BUILD_NAMES = {".build", "DerivedData", "spm-build", "xcode-build"}
LAYER_SCAN_DEPTH = 4
LAYER_APPS = "/Applications"
LAYER_ASSETS = DATA_VOLUME + "/System/Library/AssetsV2"   # ассеты macOS: обновления, модели, рантаймы симулятора
LAYER_TMP_LABEL = "Временные папки сессий"
LAYER_SIMS_LABEL = "Симуляторы iPhone"
LAYER_XCODE_LABEL = "Xcode: общие кэши сборки"


LAYER_LIBRARY_DATA = ("Application Support", "Containers", "Group Containers", "Mobile Documents", "Mail", "Messages")


def layer_protected(path):
    """Читается только по действию человека: TCC-папки, данные чужих программ, Корзина.
    Из фона (launchd, DiskPulse) du по ним вызвал бы запрос доступа macOS (как
    discover и уборки с флагом containers)."""
    p = os.path.normpath(path)
    guarded = TCC_FOLDERS + [H(".Trash")] + [H("Library", n) for n in LAYER_LIBRARY_DATA]
    return any(p == g or p.startswith(g + "/") for g in guarded)


def _du_tree(root, targets, deadline):
    """{путь: байты} для root и вложенных targets одним проходом du. None — не успели
    (бюджет); {} — не прочитать (нет доступа, исчезло)."""
    remaining = deadline - time.monotonic()
    if remaining <= 1:
        return None
    depth = max((t[len(root):].count("/") for t in targets), default=0)
    args = ["du", "-kx"] + (["-d", str(depth)] if depth else ["-s"]) + [root]
    try:
        out = subprocess.run(args, capture_output=True, text=True, timeout=remaining, check=False).stdout
    except subprocess.TimeoutExpired:
        return None
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}
    sizes = {}
    for line in out.splitlines():
        kb, sep, path = line.partition("\t")
        if sep:
            try:
                sizes[path] = int(kb) * 1024
            except ValueError:
                pass
    if root not in sizes:
        return {}
    return {p: sizes.get(p, 0) for p in [root] + list(targets)}


def _is_checkout(path):
    return os.path.lexists(os.path.join(path, ".git"))


def layer_checkouts():
    """Git-чекауты и воркtree: дети DEV_ROOTS (и их дети, если сами не чекауты),
    их .claude/worktrees/*, воркtree Codex. [(путь, подпись)]."""
    found = []

    def dirs(parent):
        try:
            return sorted(e.path for e in os.scandir(parent) if e.is_dir(follow_symlinks=False))
        except OSError:
            return []

    for root in DEV_ROOTS:
        for d in dirs(root):
            if _is_checkout(d):
                found.append(d)
            else:
                found += [c for c in dirs(d) if _is_checkout(c)]
    for d in list(found):
        found += [w for w in worktrees(d) if _is_checkout(w)]
    for d in dirs(CODEX_WT):
        found += [c for c in dirs(d) if _is_checkout(c)]
    seen, out = set(), []
    for d in found:
        real = os.path.realpath(d)
        if real not in seen:
            seen.add(real)
            out.append((real, checkout_label(real)))
    return out


def checkout_label(path):
    """«<репо> · <воркtree>» или имя репозитория."""
    if path.startswith(os.path.realpath(CODEX_WT) + "/"):
        wid, _, repo = path[len(os.path.realpath(CODEX_WT)) + 1:].partition("/")
        return f"{repo.split('/')[0] or wid} · {wid}"
    m = _WORKTREE_RX.match(path)
    if m:
        return f"{os.path.basename(m.group(1))} · {m.group(2)}"
    dotgit = os.path.join(path, ".git")
    if os.path.isfile(dotgit):
        g = git_dir(path) or ""
        if "/.git/worktrees/" in g:
            return f"{os.path.basename(g.split('/.git/worktrees/')[0])} · {os.path.basename(path)}"
    return os.path.basename(path)


def checkout_build_dirs(root, deadline, depth=LAYER_SCAN_DEPTH):
    """Выходы сборки внутри чекаута ([пути], успели ли). Без node_modules и .git,
    без вложенных чекаутов и .claude (его воркtree обходятся отдельно)."""
    found, stack = [], [(root, 0)]
    while stack:
        if time.monotonic() > deadline:
            return found, False
        cur, level = stack.pop()
        try:
            entries = list(os.scandir(cur))
        except OSError:
            continue
        for e in entries:
            try:
                if not e.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue
            n = e.name
            if n in LAYER_BUILD_NAMES or (ARTIFACT_DD_RE.match(n) and job_tmp_cache(e.path)) or \
                    (n == "build" and (job_tmp_cache(e.path) or
                                       run(["git", "-C", cur, "check-ignore", "-q", n], timeout=10) is not None)):
                found.append(e.path)
                continue
            if n.startswith(".") or n == "node_modules" or _is_checkout(e.path):
                continue
            if level + 1 < depth:
                stack.append((e.path, level + 1))
    return sorted(found), True


def _ancestor_in(path, entries):
    p = os.path.dirname(path)
    while p and p != "/":
        if p in entries:
            return p
        p = os.path.dirname(p)
    return None


def apfs_other_volumes():
    """Байты томов контейнера тома Data, кроме него самого (System, Preboot, VM, Recovery, Update)."""
    out = run(["diskutil", "apfs", "list", "-plist"], timeout=30)
    try:
        data = plistlib.loads(out.encode()) if out else None
    except (ValueError, plistlib.InvalidFileException):
        data = None
    for c in (data or {}).get("Containers") or []:
        vols = c.get("Volumes") or []
        if any("Data" in (v.get("Roles") or []) for v in vols):
            return sum(int(v.get("CapacityInUse") or 0) for v in vols if "Data" not in (v.get("Roles") or []))
    return None


def sim_runtime_bytes():
    """Рантаймы симулятора (simctl runtime list): образы в AssetsV2 / CoreSimulator."""
    out = run(["xcrun", "simctl", "runtime", "list", "-j"], timeout=30)
    try:
        data = json.loads(out) if out else None
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return None
    return sum(int(r.get("sizeBytes") or 0) for r in data.values() if isinstance(r, dict))


def layer_disk_totals():
    """(всего, свободно) тома Data — как free_bytes()."""
    try:
        u = shutil.disk_usage(DATA_VOLUME if os.path.isdir(DATA_VOLUME) else HOME)
        return u.total, u.free
    except OSError:
        return None, None


def _arm_waiting_paths(now):
    """Папки заявок, ждущих в очереди ARM (чтение без уборки устаревших файлов)."""
    try:
        import arm
        names = os.listdir(arm.QUEUE)
    except Exception:
        return []
    out = []
    for name in names:
        if not name.endswith(".json"):
            continue
        t = arm._read_json(os.path.join(arm.QUEUE, name))
        if not isinstance(t, dict) or not _ticket_waiting(t, os.path.join(arm.QUEUE, name), now):
            continue
        out.append([os.path.realpath(p) for p in [t.get("cwd"), *(t.get("paths") or [])]
                    if isinstance(p, str) and os.path.isabs(p)])
    return out


def _ticket_waiting(t, path, now):
    """Как arm.tickets(): отложенная — до parked_until; иначе жив ждущий и файл свежий."""
    import arm
    if t.get("parked_until"):
        return now < t["parked_until"]
    if not arm._pid_alive(t.get("pid")):
        return False
    try:
        return now - os.stat(path).st_mtime <= arm.TICKET_STALE
    except OSError:
        return False


def _running_build_paths(now):
    """[[пути]] каждой идущей сборки: её cwd и абсолютные пути в команде, плюс аренды ARM build/test."""
    out = []
    roots = build_roots(throttle_procs() or [])
    cwds = process_cwds([r["pid"] for r in roots]) if roots else {}
    for r in roots:
        ps = [cwds.get(r["pid"])] + re.findall(r"(?:^|\s)[\"']?(/[^\s\"']+)", r["cmd"])
        out.append([os.path.realpath(p) for p in ps if p])
    try:
        import arm
        for lease in arm.leases(now):
            if lease.get("class") in ("build", "test"):
                out.append([os.path.realpath(p) for p in [lease.get("cwd"), *(lease.get("paths") or [])]
                            if isinstance(p, str) and os.path.isabs(p)])
    except Exception:
        pass
    return out


def _owner(path, checkouts):
    """Самый глубокий чекаут, внутри которого лежит path (checkouts — от длинных к коротким)."""
    return next((c for c in checkouts if _inside(path, c)), None)


def layer_place_state(place, live, building, waiting, checkouts=()):
    """building — идёт сборка в этом месте; queued — ждёт очереди ARM; live — место держит
    процесс (lsof, cwd, аренда или сессия ARM); иначе idle. Для чекаута вложенные воркtree
    не в счёт: сборка в .claude/worktrees/x — это место x, а не основного чекаута."""
    root, members = place.get("root"), list(place["paths"])
    git = bool(place.get("git") and root)

    def mine(p):
        if any(_inside(p, m) for m in members):
            return True
        if git:
            return _owner(p, checkouts) == root
        return bool(root) and _inside(p, root)

    if any(mine(bp) for g in building for bp in g):
        return "building"
    if any(mine(q) for g in waiting for q in g):
        return "queued"
    if live is None:
        return "idle"
    if any(mine(r) or (root and _inside(root, r)) for r in getattr(live, "arm_roots", ())):
        return "live"
    if not live.lsof_ok:
        return "live" if any(live.cmd_mentions(p) for p in members + ([root] if root else [])) else "idle"
    if any(live.busy(m) for m in members):
        return "live"
    if root:
        if not git:
            return "live" if live.busy(root) else "idle"
        if root in live.open_set:
            return "live"
        prefix = root + "/"
        i = bisect.bisect_left(live.open_sorted, prefix)
        while i < len(live.open_sorted) and live.open_sorted[i].startswith(prefix):
            o = live.open_sorted[i]
            if "/.git/worktrees/" not in o[len(root):] and _owner(o, checkouts) == root:
                return "live"
            i += 1
    return "idle"


def _unpushed(root):
    out = run(["git", "-C", root, "rev-list", "--count", "HEAD", "--not", "--remotes"], timeout=10)
    try:
        return int(out.strip()) if out else None
    except ValueError:
        return None


def _layers_sources(deadline):
    """Что мерить: {путь: {"layer", "place"}}, описание мест, список чекаутов, успели ли обойти."""
    entries, places, complete = {}, {}, True

    def add(path, layer, place=None):
        if not path:
            return
        real = os.path.realpath(path)
        if real in entries or not os.path.lexists(real):
            return
        entries[real] = {"layer": layer, "place": place}
        if place:
            places[place]["paths"].append(real)

    def place(key, label, root=None, git=False, show=None):
        places.setdefault(key, {"label": label, "root": root, "git": git, "paths": [], "show": show or root or key})
        return key

    # 1. Выходы сборок агентов
    checkouts = layer_checkouts()
    by_root = sorted(checkouts, key=lambda c: -len(c[0]))
    add(DERIVED, "agent_builds", place("xcode", LAYER_XCODE_LABEL, show=DERIVED))
    for d in derived_projects() or []:
        ws = os.path.realpath(d["ws"]) if d["ws"] else None
        owner = next((c for c in by_root if ws and _inside(ws, c[0])), None)
        if owner:
            key = place(owner[0], owner[1], root=owner[0], git=True)
        else:
            key = place(d["path"], derived_label(ws) if ws else d["name"].rsplit("-", 1)[0])
        add(d["path"], "agent_builds", key)
    add(SIM_DEVICES, "agent_builds", place("sims", LAYER_SIMS_LABEL, root=SIM_DEVICES))
    tmp = place("tmp", LAYER_TMP_LABEL, show=SHARED_TMP)
    for jdir in sorted(glob.glob(os.path.join(glob.escape(JOBS), "*", "tmp"))):
        add(jdir, "agent_builds", tmp)
    add(os.path.join(SHARED_TMP, f"claude-{os.getuid()}"), "agent_builds", tmp)
    try:
        shared = sorted(e.path for e in os.scandir(SHARED_TMP) if e.is_dir(follow_symlinks=False))
    except OSError:
        shared = []
    for p in shared:
        if job_tmp_cache(p):
            add(p, "agent_builds", tmp)
    for root, label in checkouts:
        builds, done = checkout_build_dirs(root, deadline)
        complete &= done
        for b in builds:
            add(b, "agent_builds", place(root, label, root=root, git=True))
    # 2. Общие кэши
    for _label, path, cat in HOTSPOTS:
        if LAYER_HOT.get(cat) == "shared_caches":
            add(path, "shared_caches")
    # 3. Репозитории и воркtree: всё в DEV_ROOTS и воркtree Codex
    def own_volume(parent):
        """Дети parent на томе дома, без ссылок: ссылка или точка монтирования увели бы du
        на другой том или в уже измеренное."""
        try:
            dev = os.lstat(HOME).st_dev
            return sorted(e.path for e in os.scandir(parent)
                          if not e.is_symlink() and e.stat(follow_symlinks=False).st_dev == dev)
        except OSError:
            return []

    for root in DEV_ROOTS:
        for p in own_volume(root):
            add(p, "worktrees")
    add(CODEX_WT, "worktrees")
    # 4. Данные: контекст сессий и данные человека и программ — HOTSPOTS, всё
    # остальное в доме (кроме Library и DEV_ROOTS) и данные программ в Library
    for _label, path, cat in HOTSPOTS:
        if LAYER_HOT.get(cat) == "data":
            add(path, "data")
    for p in own_volume(HOME):
        real = os.path.realpath(p)
        if os.path.basename(p) != "Library" and not any(_inside(r, real) for r in DEV_ROOTS):
            add(p, "data")
    for n in LAYER_LIBRARY_DATA:
        add(H("Library", n), "data")
    # 5. Окружение — остаток; приложения и ассеты меряются только для подсказки (parts)
    add(LAYER_APPS, "apps")
    add(LAYER_ASSETS, "assets")
    return entries, places, checkouts, complete


def compute_layers(budget_s=LAYERS_BUDGET, interactive=True, prev=None, now=None):
    """(слои, замеры папок {путь: [байты, когда]}). Только читает."""
    t0 = time.monotonic()
    deadline = t0 + budget_s
    now = now or time.time()
    prev_sizes = (prev or {}).get("sizes") or {}
    pool = ThreadPoolExecutor(max_workers=LAYERS_THREADS)
    live_f = pool.submit(lambda: Live())   # lsof — пока идёт du
    try:
        entries, places, checkouts, complete = _layers_sources(deadline)
        parent = {p: _ancestor_in(p, entries) for p in entries}

        def top(p):
            while parent[p]:
                p = parent[p]
            return p

        groups = {}
        for p in entries:
            groups.setdefault(top(p), []).append(p)
        sizes, measured = {}, {}

        def fallback(paths):
            for p in paths:
                old = prev_sizes.get(p)
                if isinstance(old, list) and len(old) == 2 and now - old[1] <= LAYERS_SIZE_TTL:
                    sizes[p] = old[0]
                    measured[p] = old
        roots = sorted(groups, key=lambda r: -((prev_sizes.get(r) or [0])[0] or 0))
        todo = [r for r in roots if interactive or not layer_protected(r)]
        skipped = []
        for r in roots:
            if r not in todo:
                fallback(groups[r])   # охраняемое из фона не читаем: последний замер человека
                if r not in sizes:
                    skipped.append(short(r))

        def measure(r):
            if not os.path.isdir(r):
                try:
                    return r, {r: os.lstat(r).st_blocks * 512}
                except OSError:
                    return r, {r: 0}
            return r, _du_tree(r, [p for p in groups[r] if p != r], deadline)

        unreadable = []
        for r, got in pool.map(measure, todo):
            if not got:
                complete &= got is not None   # не успели — неполный; нет доступа — нет
                fallback(groups[r])
                if r not in sizes:
                    unreadable.append(short(r))
                continue
            for p, b in got.items():
                sizes[p] = b
                measured[p] = [b, int(now)]
        kids = {}
        for c, par in parent.items():
            if par:
                kids.setdefault(par, []).append(c)
        excl = {p: max(0, (sizes.get(p) or 0) - sum(sizes.get(c) or 0 for c in kids.get(p, ())))
                for p in entries}
        total, free = layer_disk_totals()
        used = max(0, total - free) if total is not None and free is not None else None
        sums = {lid: 0 for lid in LAYER_IDS}
        for p, e in entries.items():
            if e["layer"] in sums:
                sums[e["layer"]] += excl[p]
        by_place = {}
        for p, e in entries.items():
            if e["layer"] == "agent_builds" and e["place"]:
                by_place[e["place"]] = by_place.get(e["place"], 0) + excl[p]
        top_places = sorted((k for k, b in by_place.items() if b > 0), key=lambda k: -by_place[k])[:LAYERS_PLACES]
        try:
            live = live_f.result(timeout=max(1, deadline - time.monotonic()))
        except Exception:
            live = None
        building, waiting = _running_build_paths(now), _arm_waiting_paths(now)
        deep_first = sorted((c for c, _ in checkouts), key=len, reverse=True)
        place_rows = []
        for k in top_places:
            pl = places[k]
            st = layer_place_state(pl, live, building, waiting, deep_first)
            idle = None
            if st == "idle":
                stamps = [newest_mtime(p) for p in pl["paths"]]
                if pl.get("git"):
                    stamps.append(worktree_last_activity(pl["root"]) or 0)
                idle = int(max(0, now - max(stamps))) if any(stamps) else None
            place_rows.append({"label": pl["label"], "path": short(pl["show"]),
                               "bytes": by_place[k], "state": st, "idle_s": idle,
                               "unpushed": _unpushed(pl["root"]) if pl.get("git") else None})
        apps = sizes.get(os.path.realpath(LAYER_APPS))
        assets = sizes.get(os.path.realpath(LAYER_ASSETS))
        volumes, sim = apfs_other_volumes(), sim_runtime_bytes()
        # macOS: свои тома (System, Preboot, VM, Recovery, Update) и ассеты в Data без рантайма симулятора
        macos = volumes + max(0, (assets or 0) - (sim or 0)) if volumes is not None else None
        env = max(0, used - sum(sums[lid] for lid in LAYER_IDS[:4])) if used is not None else None
        payload = {
            "v": 1, "updated_epoch": int(now), "complete": bool(complete),
            "total_bytes": total, "used_bytes": used, "free_bytes": free,
            "took_s": round(time.monotonic() - t0, 1),
            # Не измерено и прежнего замера нет: их байты — в остатке (environment)
            "unreadable": sorted(unreadable + skipped),
            "layers": [
                {"id": "agent_builds", "bytes": sums["agent_builds"], "places": place_rows},
                {"id": "shared_caches", "bytes": sums["shared_caches"]},
                {"id": "worktrees", "bytes": sums["worktrees"], "count": len(checkouts)},
                {"id": "data", "bytes": sums["data"]},
                {"id": "environment", "bytes": env,
                 "parts": {"macos": macos, "sim_runtime": sim, "apps": apps}},
            ],
        }
        return payload, measured
    finally:
        pool.shutdown(wait=False)


def load_layers():
    return _read_json(LAYERS_FILE, {})


def layers_section(cache=None):
    """Последний результат для status.json (None — ещё не считали)."""
    res = (cache if cache is not None else load_layers()).get("result")
    return res if isinstance(res, dict) and res.get("v") == 1 else None


def save_layers(payload, measured, now=None):
    """Сохранить замер. Неполный не заменяет полный моложе LAYERS_KEEP_GOOD.
    Возвращает то, что теперь лежит в "result"."""
    now = now or time.time()
    cache = load_layers()
    old = layers_section(cache)
    keep = (not payload.get("complete") and old and old.get("complete")
            and now - old.get("updated_epoch", 0) < LAYERS_KEEP_GOOD)
    sizes = dict(cache.get("sizes") or {})
    sizes.update(measured)
    sizes = {p: v for p, v in sizes.items()
             if isinstance(v, list) and len(v) == 2 and now - v[1] <= LAYERS_SIZE_TTL}
    cache.update({"sizes": sizes, "result": old if keep else payload,
                  "last_run": {"epoch": int(now), "complete": bool(payload.get("complete")),
                               "took_s": payload.get("took_s")},
                  "attempt_epoch": max(int(cache.get("attempt_epoch") or 0), int(payload["updated_epoch"]))})
    _write_atomic(LAYERS_FILE, json.dumps(cache, ensure_ascii=False))
    return cache["result"]


def disk_layers(budget_s=LAYERS_BUDGET, interactive=True, low_priority=True):
    """Пересчитать слои сейчас, сохранить и положить в status.json. None — уже считает другой процесс."""
    fh = _flock(LAYERS_LOCK, blocking=False)
    if fh is None:
        return None
    try:
        if low_priority:
            background_priority()
        cache = load_layers()
        cache["attempt_epoch"] = int(time.time())
        _write_atomic(LAYERS_FILE, json.dumps(cache, ensure_ascii=False))
        payload, measured = compute_layers(budget_s, interactive=interactive, prev=cache)
        result = save_layers(payload, measured)
        _patch_status(result, key="layers")
        return payload
    finally:
        fh.close()


def layers_due(cache, now):
    return now - (cache.get("attempt_epoch") or 0) >= LAYERS_EVERY


def _spawn_layers():
    """Пересчёт — отдельным процессом в своей сессии: тик не ждёт du, launchd его не убьёт."""
    subprocess.Popen([sys.executable, os.path.realpath(__file__), "layers", "--refresh", "--background", "--quiet"],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     cwd="/", close_fds=True, start_new_session=True)


def maybe_refresh_layers(now=None, spawn=None):
    """Из тика watch: пора (раз в LAYERS_EVERY, первый раз — сразу) и никто не считает —
    запустить пересчёт в фоне. True — запущен."""
    now = now or time.time()
    cache = load_layers()
    if not layers_due(cache, now):
        return False
    fh = _flock(LAYERS_LOCK, blocking=False)
    if fh is None:
        return False   # уже считает
    try:
        cache["attempt_epoch"] = int(now)
        _write_atomic(LAYERS_FILE, json.dumps(cache, ensure_ascii=False))
    finally:
        fh.close()
    (spawn or _spawn_layers)()
    return True


def typical_build_need(cfg, arm_mod):
    """(байты, почему) — сколько ARM обычно держит под xcodebuild: p90 истории всех
    репозиториев с запасом, но не меньше значения по умолчанию (агенты чаще собирают
    в свежих воркtree, где ARM и берёт значение по умолчанию)."""
    dq = arm_mod.disk_cfg(cfg)
    defaults = dq["default_need_gb"]
    base = float(defaults.get("xcodebuild") or defaults.get("build") or defaults.get("default", 1)) * GB
    hist = arm_mod._read_json(arm_mod.NEED_HISTORY) or {}
    vals = sorted(v for k, xs in hist.items() if isinstance(k, str) and k.endswith("|xcodebuild")
                  and isinstance(xs, list) for v in xs if isinstance(v, (int, float)) and not isinstance(v, bool))
    if len(vals) >= 3:
        p90 = vals[min(len(vals) - 1, int(len(vals) * 0.9))]
        need = max(p90 * float(dq["margin"]), float(dq["min_need_gb"]) * GB)
        if need > base:
            return int(need), f"история xcodebuild: {len(vals)} замеров, p90 с запасом"
    return int(base), "значение ARM по умолчанию для xcodebuild"


def build_capacity(free=None, now=None, arm_mod=None):
    """Сколько ещё сборок Xcode помещается: (свободно − пол ARM − резервы идущих) // need.
    Дёшево: файлы ARM и один ps (общий кэш ARM), без du."""
    if arm_mod is None:
        import arm as arm_mod
    now = now or time.time()
    free = free_bytes() if free is None else free
    cfg = arm_mod.load_config()
    dq = arm_mod.disk_cfg(cfg)
    live = arm_mod.leases(now)
    managed = sorted(lease.get("child_pid") for lease in live if lease.get("child_pid"))
    _items, reserved = arm_mod.reserves(cfg, now, arm_mod.observed(managed))
    queued = 0
    try:
        names = os.listdir(arm_mod.QUEUE)
    except OSError:
        names = []
    for name in names:
        path = os.path.join(arm_mod.QUEUE, name)
        t = arm_mod._read_json(path) if name.endswith(".json") else None
        if isinstance(t, dict) and t.get("pool") == "compile" and _ticket_waiting(t, path, now):
            queued += 1
    need, why = typical_build_need(cfg, arm_mod)
    floor = float(dq["floor_gb"]) * GB
    if not reserved and not queued:   # как disk_gate: одной сборке на пустой машине — пол простоя
        floor = min(floor, float(dq.get("floor_idle_gb", dq["floor_gb"])) * GB)
    fits = max(0, int((free - floor - reserved) // need)) if free is not None and need > 0 else 0
    return {"free_bytes": free, "floor_bytes": int(floor), "need_bytes": need, "fits": fits,
            "queued": queued, "reserved_bytes": int(reserved), "need_why": why}


def build_capacity_safe(free=None, now=None):
    try:
        return build_capacity(free, now)
    except Exception:
        return None   # ARM недоступен — статус без этой строки


LAYER_TITLES = {"agent_builds": "Сборки агентов", "shared_caches": "Общие кэши", "worktrees": "Репозитории и воркtree",
                "data": "Данные", "environment": "Окружение"}
PLACE_STATES = {"building": "идёт сборка", "queued": "ждёт очереди", "live": "занято", "idle": "простаивает"}


def layers_lines(res):
    if not res:
        return ["Слои ещё не посчитаны — `diskcare.py layers --refresh`"]
    when = dt.datetime.fromtimestamp(res["updated_epoch"]).strftime("%d.%m %H:%M")
    out = [f"Занято {fmt(res.get('used_bytes'))} из {fmt(res.get('total_bytes'))}, свободно {fmt(res.get('free_bytes'))}"
           f" (замер {when}{'' if res.get('complete') else ', неполный'})"]
    for layer in res["layers"]:
        extra = f", {layer['count']} чекаутов" if "count" in layer else ""
        out.append(f"  {fmt(layer['bytes']):>9}  {LAYER_TITLES.get(layer['id'], layer['id'])}{extra}")
        for p in layer.get("places") or []:
            idle = f", тишина {age(p['idle_s'])}" if p.get("idle_s") is not None else ""
            ahead = f", невыгружено {p['unpushed']}" if p.get("unpushed") else ""
            out.append(f"             {fmt(p['bytes']):>9}  {p['label']} — {PLACE_STATES.get(p['state'], p['state'])}"
                       f"{idle}{ahead}  ({p['path']})")
        if layer.get("parts"):
            parts = layer["parts"]
            out.append("             " + ", ".join(f"{k} {fmt(v)}" for k, v in
                                                  (("macOS", parts.get("macos")), ("рантайм симулятора", parts.get("sim_runtime")),
                                                   ("приложения", parts.get("apps"))) if v is not None))
    return out


def capacity_lines(cap):
    if not cap:
        return ["Очередь ARM недоступна"]
    return [f"Сборок Xcode помещается: {cap['fits']} (свободно {fmt(cap['free_bytes'])}, пол {fmt(cap['floor_bytes'])},"
            f" идущие держат {fmt(cap['reserved_bytes'])}, на сборку ~{fmt(cap['need_bytes'])}; ждут {cap['queued']})"]


def watch():
    """Один тик launchd. Дёшево, когда чистить не нужно."""
    # Память — первой и мимо блокировки уборки: давление растёт за секунды, а
    # чистка диска может идти минутами. Без DiskPulse только этот тик и следит.
    try:
        memory_tick(act=True, trigger="watch")
    except Exception:
        pass   # проверка памяти не должна ронять тик диска
    throttle_safe()   # очередь сборок — тоже мимо блокировки уборки
    crisis_explain_safe()
    lock = Lock()
    if not lock.acquire():
        return   # чистит кто-то другой; его статус и так свежий
    if CFG.get("auto_idle_build_cache") is True:
        clear_live_build_questions()
    state = load_state()   # только под блокировкой: иначе читаем состояние до чужой записи
    now = time.time()
    free = free_bytes()
    probe = dict(state)   # замер в сам state положит refresh_status
    add_sample(probe, now, free)
    rate = fill_rate(probe, now)
    level, eta_h = assess(probe, free, rate, now)
    mem = memory_section()   # только что записал memory_tick выше
    if CFG.get("invalid"):
        refresh_status(state, note="Настройки повреждены — очистка запрещена")
        return
    if attribution_due(state, level, rate, now):
        run_attribution(state, now)
    link = heuristic_mode("memory_link")
    mode, why = decide(state, level, free, eta_h, now, rate, mem if link == "on" else None)
    if link == "shadow":
        alt_mode, alt_why = decide(state, level, free, eta_h, now, rate, mem)
        if alt_mode != mode:
            shadow_log("memory_link", now, would=alt_mode, actual=mode, why=alt_why,
                       free_bytes=free, memory=(mem or {}).get("level"))
    if not os.environ.get("DISKCARE_NO_LAYERS"):
        try:
            maybe_refresh_layers(now)   # «Куда ушло место»: du — отдельным процессом, раз в 3 ч
        except Exception:
            pass   # слои не должны ронять тик
    if mode is None:
        maybe_discover(state, level, now)   # статус ниже подхватит находку
        try:
            maybe_warm_plan(state, level, now)
        except Exception:
            pass   # прогрев — только ускорение кнопки
        try:
            maybe_scan_sessions(state, now)   # неактивные сессии агентов — заранее, не только в аварии
        except Exception:
            pass   # инвентарь сессий не должен ронять тик
        refresh_status(state, note=why)
        return
    trigger = {"emergency": "watch:emergency", "clean": "watch", "forecast": "watch:forecast",
               "routine": "routine"}[mode]
    print(f"{dt.datetime.now().isoformat(timespec='seconds')} {trigger}: {why}", flush=True)
    budget = 300 if mode == "emergency" else 600
    # Прогноз: до порога меньше часа — deep (если разрешён auto_deep) уже сейчас,
    # не дожидаясь, пока место упадёт ниже 20 ГБ.
    soon_deep = mode == "forecast" and config().get("auto_deep") is True
    _, results, free_after, status = run_clean(
        state, trigger, "watch", deep=soon_deep, emergency=(mode == "emergency"), budget=budget)
    print(f"  {fmt(status['last_clean']['free_before'])} → {fmt(free_after)}, "
          f"найдено {fmt(sum(results.values()))}; уровень {status['level']}", flush=True)
    disc = maybe_discover(state, status["level"], time.time(), force=(mode == "routine"))
    if mode in ("routine", "clean"):
        try:
            if maybe_scan_sessions(state, time.time()):
                refresh_status(state)
        except Exception:
            pass
    target = IDLE_BUILD_START_GB * GB
    if mode != "routine" and not status["last_clean"].get("failed"):
        notify_space(free_after, target)
    if disc:
        refresh_status(state)
        for line in discovery_lines(disc, limit=3):
            print("  неучтённое: " + line, flush=True)


# --- guard: не пускать тяжёлое, когда места нет ---------------------------
#
# PreToolUse-хук для Bash (`diskcare.py guard`): стоит один statfs. Чистка не
# спасает от живой работы — в аварии 2026-10 мусора было 1,2 ГБ, а сборки
# съели 18 ГБ за 40 минут. Поэтому ниже guard_gb новые сборки, установки
# зависимостей и симуляторы не запускаются: хук выходит с кодом 2, и агент
# получает объяснение вместо ENOSPC посреди сборки. Остальные команды идут.

# Разбор команд — в маленьком cmdclass.py (его же зовёт хук ARM). Имена
# остаются атрибутами движка: guard и тесты пользуются ими как раньше.
# realpath: движок зовут и через симлинк (скилл disk-cleanup) — соседи лежат у оригинала.
_ENGINE_DIR = os.path.dirname(os.path.realpath(__file__))
if _ENGINE_DIR not in sys.path:
    sys.path.insert(0, _ENGINE_DIR)
from cmdclass import (_ASSIGN_RX, _WRAPPERS, _FLAG_WITH_VALUE, _SHELLS, _LEADING,  # noqa: E402,F401
                      _XCODEBUILD_LIGHT, _JS_INSTALL, _JS_OTHER, _command_segments, _heavy_argv,
                      heavy_command, command_class)


# Сборки, которые пишут гигабайты. Ниже THRESHOLD_GB третья параллельная не
# стартует: 2026-10 две сборки и три симулятора съели 16 ГБ за два часа.
# Что из найденного heavy_command — сборка (а не установка зависимостей).
BUILD_COMMANDS = {"xcodebuild", "swift build", "swift test", "cargo build", "cargo test", "gradlew", "gradle"}
MAX_PARALLEL_BUILDS = 2


def running_builds():
    return sum(1 for p in (ps_procs() or []) if BUILD_RX.search(p[3]))


def guard_verdict(command, free, cfg, builds=running_builds):
    """Текст отказа или None (пропустить). builds() зовётся, только когда
    команда — сборка и места меньше THRESHOLD_GB: обычный вызов стоит один statfs."""
    try:
        limit_gb = float(cfg.get("guard_gb", GUARD_GB))
    except (TypeError, ValueError):
        limit_gb = GUARD_GB
    if not command or free is None or limit_gb <= 0:
        return None
    what = heavy_command(command)   # позиция команды, а не любое упоминание в тексте
    if free >= limit_gb * GB:
        if what not in BUILD_COMMANDS or free >= THRESHOLD_GB * GB:
            return None
        n = builds() if builds else 0
        if n < MAX_PARALLEL_BUILDS:
            return None
        return (f"diskcare guard: свободно {fmt(free)} (меньше {THRESHOLD_GB} ГБ), и уже идут {n} сборки."
                f" «{what}» не запускаю: третья параллельная сборка съест место у всех. Дождаться,"
                f" пока одна закончится (`diskcare.py status` — кто ест место), и повторить.")
    if not what:
        return None
    return (f"diskcare guard: свободно {fmt(free)} — меньше {limit_gb:g} ГБ. "
            f"«{what}» не запускаю: тяжёлая команда съест последнее место, и упадут "
            f"все сборки и сессии. Посмотреть, кто ест место: `diskcare.py status` "
            f"(сборки, симуляторы, сессии); освободить — кнопкой в DiskPulse, где человек "
            f"видит план. Самому чистку не запускать: она заденет кэши соседних агентов. "
            f"Повторить, когда свободно ≥ {limit_gb:g} ГБ.")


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


# --- throttle: очередь сборок ---------------------------------------------
#
# guard режет только старт. 2026-10-25 три сборки приложения и swift test уже
# шли, когда место упало до 2 ГБ (своп 10 ГБ): новые не стартовали, а живые
# доели диск. Очередь приостанавливает (SIGSTOP) самую молодую из параллельных
# сборок целиком — корень и потомков, — когда свободно меньше throttle_pause_gb,
# и продолжает (SIGCONT, старейшую первой), когда свободно ≥ throttle_resume_gb
# или работающих сборок не осталось. Одно действие за проход, одна сборка
# всегда работает. Трогаются только процессы сборки этого пользователя;
# приложения (.app/Contents/MacOS) и сборки, остановленные не нами, — никогда.

THROTTLE_FILE = os.path.join(STATE_DIR, "throttle.json")
THROTTLE_LOCK = os.path.join(STATE_DIR, "throttle.lock")
THROTTLE_PAUSE_GB = 4
THROTTLE_RESUME_GB = 8
# Корень сборки — по первому слову команды (путь к инструменту), а не по любому
# упоминанию: «zsh -c 'xcodebuild …'» корнем не считается, его потомок xcodebuild — да.
THROTTLE_ROOT_RX = re.compile(
    r"^(?:/Applications/[^/]+\.app/\S*/|[^\s]*/)?(?:(xcodebuild|swift-build|swift-test)(?:\s|$)"
    r"|(cargo)\s+(?:build|test)\b|(swift)\s+(?:build|test)(?:\s|$))")
# По прогнозу: до нуля меньше 10 мин при запасе ниже 12 ГБ — не ждать порога 4 ГБ.
THROTTLE_ETA_S = 10 * 60
THROTTLE_ETA_GB = 12
THROTTLE_RESUME_ETA_S = 30 * 60    # продолжать, только если при падении до нуля дальше этого
THROTTLE_MIN_HOLD = 60             # с: меньше не держим — иначе пауза и продолжение дёргаются
# Последнюю работающую сборку — только у самого нуля: остановка лучше ENOSPC посреди
# сборки. Держим не дольше THROTTLE_MAX_HOLD_LAST: дальше решает сам человек.
THROTTLE_LAST_GB = 1
THROTTLE_LAST_ETA_S = 5 * 60
THROTTLE_MAX_HOLD_LAST = 20 * 60
THROTTLE_SPARE_S = 15 * 60         # «Продолжить» человека: столько очередь эту сборку сама не трогает
THROTTLE_NOTICES = 10
_APP_RX = re.compile(r"\.app/Contents/MacOS/")


def proc_start(pid):
    """Время старта процесса из ядра («сек.мкс») или None: чужой uid, нет процесса.
    Пара pid + старт защищает от переиспользования pid."""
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
        if info.pid != pid or info.uid != os.getuid():
            return None
        return f"{info.start_sec}.{info.start_usec:06d}"
    except (OSError, AttributeError, ValueError):
        return None


def throttle_procs(timeout=20):
    """[{pid, ppid, uid, stopped, etime, cmd}] или None, если ps не ответил."""
    out = run(["ps", "-Ao", "pid=,ppid=,uid=,stat=,etime=,command="], timeout=timeout)
    if out is None:
        return None
    procs = []
    for line in out.splitlines():
        parts = line.split(None, 5)
        if len(parts) < 6:
            continue
        try:
            procs.append({"pid": int(parts[0]), "ppid": int(parts[1]), "uid": int(parts[2]),
                          "stopped": "T" in parts[3], "etime": etime_seconds(parts[4]), "cmd": parts[5]})
        except ValueError:
            continue
    return procs


def _throttle_signal(pid, sig):
    try:
        os.kill(pid, sig)
        return True
    except OSError:
        return False


def _build_name(cmd):
    m = THROTTLE_ROOT_RX.match(cmd)
    tool = (m.group(1) or m.group(2) or "swift") if m else cmd.split()[0].rsplit("/", 1)[-1]
    sch = re.search(r"\s-scheme\s+(\"[^\"]+\"|'[^']+'|\S+)", cmd)
    return tool + (" " + sch.group(1).strip("\"'") if sch else "")


def build_roots(procs):
    """Корни сборок этого пользователя: процесс сборки без предка-сборки."""
    me = os.getuid()
    by_pid = {p["pid"]: p for p in procs}
    is_build = {p["pid"] for p in procs if p["uid"] == me and THROTTLE_ROOT_RX.match(p["cmd"])}
    roots = []
    for pid in is_build:
        cur, seen, nested = by_pid[pid]["ppid"], set(), False
        while cur in by_pid and cur not in seen and cur > 1:
            if cur in is_build:
                nested = True
                break
            seen.add(cur)
            cur = by_pid[cur]["ppid"]
        if not nested:
            roots.append(by_pid[pid])
    return roots


# Пауза по решению человека или агента (arm.py task, docs/ACTIVE_TASKS.md): кроме корней
# сборок — рендер и установка пакетов, а дочерние процессы аренд ARM передаёт сам arm.py
# (их pid и старт он сверил с арендой). Сами сессии агентов и приложения — никогда.
CONTROL_ROOT_RX = re.compile(
    r"^(?:\S*/)?(?:ffmpeg(?:\s|$)|blender\s(?:.*\s)?(?:-b|--background)(?:\s|$)"
    r"|(?:npm|pnpm|yarn|bun)\s+(?:i|install|ci|add)(?:\s|$)|pod\s+install\b|brew\s+(?:install|upgrade)\b)"
    r"|^(?:\S*/)?(?:node|npx|bunx|bun|pnpm|yarn|npm)\s.*?(?:^|[\s/])remotion(?:-cli(?:\.js)?)?\s+render\b")
_AGENT_PROC_RX = re.compile(r"(^|/)(claude|codex)(\s|$)")
_PY_APP_RX = re.compile(r"/Python\.app/Contents/MacOS/Python(\s|$)")


def control_roots(procs, extra_pids=()):
    """Корни задач, которые человек или агент может приостановить: корни сборок, рендер,
    установка пакетов и extra_pids (дочерние процессы аренд ARM). Только этого пользователя,
    не приложения (.app/Contents/MacOS), не сами сессии claude/codex; вложенные в другой
    такой корень не считаются отдельно."""
    me = os.getuid()
    by_pid = {p["pid"]: p for p in procs}

    def allowed(p, app_ok=False):
        return (p["uid"] == me and p["pid"] > 1 and p["pid"] != os.getpid()
                and (app_ok or not _APP_RX.search(p["cmd"])) and not _AGENT_PROC_RX.search(p["cmd"]))
    hits = {p["pid"] for p in procs if allowed(p)
            and (THROTTLE_ROOT_RX.match(p["cmd"]) or CONTROL_ROOT_RX.search(p["cmd"]))}
    # A lease child is what ARM itself started (`arm run -- python3 render.py` is Xcode's Python.app here).
    hits |= {pid for pid in extra_pids if pid in by_pid and allowed(by_pid[pid], app_ok=True)}
    roots = []
    for pid in hits:
        cur, seen, nested = by_pid[pid]["ppid"], set(), False
        while cur in by_pid and cur not in seen and cur > 1:
            if cur in hits:
                nested = True
                break
            seen.add(cur)
            cur = by_pid[cur]["ppid"]
        if not nested:
            roots.append(by_pid[pid])
    return roots


def build_descendants(procs, root_pid, interpreters=False):
    """Потомки корня сборки (свои, не приложения), от ближних к дальним. interpreters=True
    (пауза из arm.py task) — заглушка Python.app интерпретатором считается, не приложением."""
    me = os.getuid()
    kids = {}
    for p in procs:
        kids.setdefault(p["ppid"], []).append(p)
    out, queue, seen = [], [root_pid], {root_pid}
    while queue:
        for p in kids.get(queue.pop(0), []):
            if p["pid"] in seen:
                continue
            seen.add(p["pid"])
            queue.append(p["pid"])
            app = _APP_RX.search(p["cmd"]) and not (interpreters and _PY_APP_RX.search(p["cmd"]))
            if p["uid"] == me and not app and p["pid"] != os.getpid():
                out.append(p)
    return out


def _throttle_limits(cfg):
    def num(key, default):
        v = cfg.get(key, default)
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else float(default)
    pause = num("throttle_pause_gb", THROTTLE_PAUSE_GB)
    resume = max(num("throttle_resume_gb", THROTTLE_RESUME_GB), pause)
    return pause, resume


def load_throttle():
    data = _read_json(THROTTLE_FILE, {})
    paused = data.get("paused") if isinstance(data, dict) else None
    return [e for e in paused if isinstance(e, dict) and isinstance(e.get("pid"), int)] \
        if isinstance(paused, list) else []


def _throttle_extra(now=None):
    """Кроме очереди в throttle.json: spared — «Продолжить» человека (такую сборку очередь
    THROTTLE_SPARE_S сама не останавливает), notices — что очередь сделала и почему."""
    now = now if now is not None else time.time()
    data = _read_json(THROTTLE_FILE, {})
    data = data if isinstance(data, dict) else {}
    spared = [x for x in data.get("spared") or [] if isinstance(x, dict) and isinstance(x.get("pid"), int)
              and (x.get("until") or 0) > now]
    notices = [x for x in data.get("notices") or [] if isinstance(x, dict)][-THROTTLE_NOTICES:]
    return {"spared": spared, "notices": notices}


def _save_throttle(entries, extra):
    return _write_atomic(THROTTLE_FILE, json.dumps({"paused": entries, "spared": extra.get("spared") or [],
                                             "notices": (extra.get("notices") or [])[-THROTTLE_NOTICES:]},
                                            ensure_ascii=False))


def _throttle_lock(report):
    """Блокировка очереди (до 2 с) или None — тогда в report busy/error."""
    import fcntl
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        lock_file = open(THROTTLE_LOCK, "a+")
    except OSError as exc:
        report["error"] = str(exc)
        return None
    deadline = time.monotonic() + 2
    while True:
        try:
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return lock_file
        except OSError:
            if time.monotonic() > deadline:
                report["busy"] = True
                lock_file.close()
                return None
            time.sleep(0.05)


def _pause_texts(free, eta_s, pause_gb, resume_gb, running, last_one, force):
    """(почему, когда продолжу) — по-русски, для уведомления и строки статуса."""
    left = f", до заполнения ~{max(1, round(eta_s / 60))} мин" if eta_s is not None else ""
    if last_one:
        why = (f"свободно {fmt(free)}{left} — остановил даже последнюю сборку: иначе она упала бы"
               f" с «нет места на диске»")
        when = (f"Продолжу сам, когда свободно станет больше {THROTTLE_LAST_GB:g} ГБ, но не позже чем через"
                f" {THROTTLE_MAX_HOLD_LAST // 60} мин.")
    else:
        others = max(0, running - 1)
        why = (f"свободно {fmt(free)}{left}, а параллельно идут ещё {others} сб." if others
               else f"свободно {fmt(free)}{left}")
        if force:
            why = "кризис диска: " + why
        when = f"Продолжу сам, когда свободно станет {resume_gb:g} ГБ или закончатся остальные сборки."
    return why, when


def throttle_summary(cfg=None):
    """Для статуса: что приостановлено очередью сборок (без ps и сигналов)."""
    cfg = cfg if cfg is not None else config()
    pause, resume = _throttle_limits(cfg)
    now = time.time()
    notices = [n for n in _throttle_extra(now)["notices"] if now - (n.get("ts") or 0) <= 30 * 60]
    return {"enabled": cfg.get("throttle", True) is not False, "pause_gb": pause, "resume_gb": resume,
            "paused": [{"pid": e["pid"], "name": e.get("name"), "since": e.get("ts"),
                        "free_at_pause": e.get("free"), "children": len(e.get("children") or []),
                        "by": e.get("by") or "engine", "why": e.get("why"), "when": e.get("when"),
                        "text": throttle_entry_text(e, resume, now)}
                       for e in load_throttle()],
            "notice": notices[-1] if notices else None}


def throttle_entry_text(e, resume_gb, now=None):
    """Строка статуса: что стоит на паузе, кто поставил, почему, когда продолжится."""
    now = now if now is not None else time.time()
    by = str(e.get("by") or "")
    who = "по вашему решению" if by == "human" else "по просьбе агента" if by.startswith("agent") else "DiskPulse"
    since = dt.datetime.fromtimestamp(e.get("ts") or now).strftime("%H:%M")
    when = e.get("when") or f"Продолжу сам от {float(e.get('resume_gb') or resume_gb):g} ГБ свободного."
    why = f" Почему: {e['why']}." if e.get("why") else ""
    return f"На паузе с {since} ({who}): сборка {e.get('name')}.{why} {when}"


def _resume_entry(e, act):
    """SIGCONT потомкам, потом корню — только тем, чей старт совпал с записанным."""
    done = []
    for c in (e.get("children") or []) + [{"pid": e["pid"], "start": e.get("start")}]:
        if c.get("start") and proc_start(c["pid"]) == c["start"]:
            if not act or _throttle_signal(c["pid"], signal.SIGCONT):
                done.append(c["pid"])
    return done


def managed_build_roots(roots, procs):
    """Require a live ARM lease, a matching executable, and a verified ancestor."""
    import arm
    import cmdclass
    parents = {p["pid"]: p["ppid"] for p in procs}
    bindings = [(l.get("child_pid"), l.get("child_start"), None) if l.get("source") == "run"
                else (l.get("agent_pid"), l.get("agent_start"), l.get("label"))
                for l in arm.leases(include_expired=True)
                if l.get("class") in ("build", "test")]
    verified = [(pid, start, label) for pid, start, label in bindings
                if start and pid in parents and proc_start(pid) == start]
    for root in roots:
        chain = set()
        pid = root["pid"]
        while pid in parents and pid not in chain:
            chain.add(pid)
            pid = parents[pid]
        command = root["cmd"]
        tool = os.path.basename(command.split()[0])
        label = {"swift-build": "swift build", "swift-test": "swift test"}.get(tool)
        label = label or cmdclass.heavy_command(command)
        if any(pid in chain and (expected is None or expected == label)
               for pid, _, expected in verified):
            yield root


def throttle_tick(act=True, free=None, procs=None, cfg=None, now=None, eta_s=None, want_paused=None, resume_at_gb=None, managed=False):
    """Один проход очереди сборок. act=False — только сказать, что было бы сделано.
    eta_s — секунд до нуля по скорости падения (None — не падает или неизвестно).
    want_paused — кризисный сценарий: сколько сборок должно стоять (-1 — все, кроме самой
    старой), не дожидаясь порогов. resume_at_gb — порог продолжения вместо настроек.
    Возвращает {"action": None|"pause"|"resume", "skip": почему не приостановили, ...}."""
    cfg = cfg if cfg is not None else config()
    now = now if now is not None else time.time()
    enabled = cfg.get("throttle", True) is not False
    pause_gb, resume_gb = _throttle_limits(cfg)
    if managed:
        resume_gb = max(resume_gb, pause_gb + 2)
    if resume_at_gb is not None:
        resume_gb = max(float(resume_at_gb), pause_gb)
    free = free if free is not None else free_bytes()
    report = {"act": bool(act), "enabled": enabled, "pause_gb": pause_gb, "resume_gb": resume_gb,
              "free_bytes": free, "action": None, "builds": [], "paused": [], "dropped": []}
    lock_file = _throttle_lock(report)
    if lock_file is None:
        return report
    with lock_file:
        entries = load_throttle()
        extra = _throttle_extra(now)
        if not enabled and not entries:
            report["skip"] = "выключено"
            return report
        procs = procs if procs is not None else throttle_procs(timeout=1) if managed else throttle_procs()
        if procs is None:
            report["error"] = "ps не ответил"
            return report
        by_pid = {p["pid"]: p for p in procs}
        # Мёртвые и чужие записи вычистить; у ушедшего корня продолжить уцелевших потомков.
        kept = []
        for e in entries:
            root = by_pid.get(e["pid"])
            alive = root is not None and e.get("start") and proc_start(e["pid"]) == e["start"]
            if alive and root["stopped"]:
                if act and managed and free is not None and free < resume_gb * GB:
                    for child in e.get("children", []):
                        proc = by_pid.get(child["pid"])
                        if proc and not proc["stopped"] and proc_start(proc["pid"]) == child["start"]:
                            _throttle_signal(proc["pid"], signal.SIGSTOP)
                kept.append(e)
                continue
            # корня нет или его продолжил кто-то другой — потомков не держать замороженными
            # (у ушедшего корня проверка старта не пройдёт, сигнал получат только потомки)
            _resume_entry(e, act)
            report["dropped"].append({"pid": e["pid"], "name": e.get("name"),
                                      "why": "завершилась" if not alive else "продолжена извне"})
        entries = kept
        mine = {e["pid"] for e in entries}
        roots = build_roots(procs)
        if managed:
            roots = list(managed_build_roots(roots, procs))
        running = [r for r in roots if r["pid"] not in mine and not r["stopped"]]
        # «Продолжить» человека: эту сборку очередь сама не останавливает THROTTLE_SPARE_S.
        spared = {x["pid"] for x in extra["spared"] if x.get("start") and proc_start(x["pid"]) == x["start"]}
        extra["spared"] = [x for x in extra["spared"] if x["pid"] in spared]
        pausable = [r for r in running if r["pid"] not in spared]
        report["builds"] = [{"pid": r["pid"], "name": _build_name(r["cmd"]), "etime": r["etime"],
                             "stopped": r["stopped"], "queued": r["pid"] in mine} for r in roots]
        title = None
        falling_fast = eta_s is not None and eta_s < THROTTLE_RESUME_ETA_S
        # Минимальная выдержка — только в режиме прогноза (постоянный процесс, частые проходы).
        held = eta_s is None or any(now - e.get("ts", 0) >= THROTTLE_MIN_HOLD for e in entries)
        near_zero = free is not None and free < THROTTLE_LAST_GB * GB
        overdue = any(now - e.get("ts", 0) >= THROTTLE_MAX_HOLD_LAST for e in entries)
        if want_paused == -1:
            force = max(0, len(running) - 1)
        else:
            force = max(0, (want_paused or 0) - len(entries)) if len(running) >= 2 else 0
        force = force if enabled else 0
        may_resume = not force and (not enabled
                      or (free is not None and free >= resume_gb * GB and not falling_fast and held)
                      # других сборок нет: продолжать, когда место вернулось хотя бы до порога паузы,
                      # а без места — только после долгого ожидания и не у самого нуля
                      or (not running and ((free is not None and free >= pause_gb * GB and not falling_fast)
                                           or (overdue and not near_zero))))
        if managed:
            may_resume = free is not None and free >= resume_gb * GB and not falling_fast
        if want_paused and free is not None and free < resume_gb * GB and running:
            may_resume = False   # идёт сценарий: стоящие ждут порога, даже если других нет
        by_level = free is not None and free < pause_gb * GB
        by_eta = free is not None and eta_s is not None and eta_s < THROTTLE_ETA_S and free < THROTTLE_ETA_GB * GB
        last_one = free is not None and eta_s is not None and free < THROTTLE_LAST_GB * GB and eta_s < THROTTLE_LAST_ETA_S
        if managed:
            last_one = by_level
            by_eta = False
        need_pause = enabled and (by_level or by_eta)
        if not enabled:
            report["skip"] = "выключено"
        elif not need_pause and not last_one and not force:
            report["skip"] = "места хватает"
        elif not running:
            report["skip"] = "работающих сборок нет"
        elif len(running) < 2 and not last_one and not force:
            report["skip"] = "одна сборка: последнюю не останавливаем"
        elif not pausable:
            report["skip"] = "человек попросил не останавливать"
        # Пауза по решению человека (manual) продолжается только от порога продолжения:
        # «нет других сборок» её не снимает — человек остановил и последнюю.
        # Пауза из arm.py task (hold) — не дело очереди: её снимает только сам контроль
        # (resume, конец приоритетной задачи, priority_max_s) или человек.
        resumable = [e for e in entries if not e.get("hold") and (not e.get("manual")
                     or (free is not None and free >= float(e.get("resume_gb") or resume_gb) * GB))]
        if resumable and may_resume:
            e = min(resumable, key=lambda x: float(x.get("start") or 0))
            pids = _resume_entry(e, act)
            entries = [x for x in entries if x is not e]
            report.update(action="resume", target={"pid": e["pid"], "name": e.get("name"), "pids": pids})
            title = (f"Сборка {e.get('name')} продолжена",
                     f"свободно {fmt(free)}" if running else f"свободно {fmt(free)}, других сборок нет")
        elif enabled and pausable and ((need_pause and len(running) >= 2) or last_one or force):
            why, when = _pause_texts(free, eta_s, pause_gb, resume_gb, len(running),
                                     last_one and len(running) < 2, force)
            # Самые молодые первыми; force — сколько просит сценарий, иначе одну за проход.
            for r in sorted(pausable, key=lambda x: (x["etime"], -x["pid"]))[:max(1, force)]:
                start = proc_start(r["pid"])
                if not start:
                    continue
                kids = [{"pid": k["pid"], "start": s} for k in build_descendants(procs, r["pid"])
                        for s in [proc_start(k["pid"])] if s and not k["stopped"]]
                name = _build_name(r["cmd"])
                entry = {"pid": r["pid"], "start": start, "name": name, "cmd": r["cmd"][:300],
                         "ts": int(now), "free": free, "children": kids, "by": "engine",
                         "why": why, "when": when, "resume_gb": resume_gb}
                if managed:
                    entry.update(why=f"свободно {fmt(free)}",
                                 when=f"Продолжу от {resume_gb:g} ГБ свободного места.")
                ok = True
                if act:
                    # Persist the intent before stopping anything so a restart can recover it.
                    if not _save_throttle(entries + [entry], extra):
                        report["error"] = "could not persist pause intent"
                        break
                    ok = proc_start(r["pid"]) == start and _throttle_signal(r["pid"], signal.SIGSTOP)
                    if ok:
                        for k in kids:
                            if proc_start(k["pid"]) == k["start"]:
                                _throttle_signal(k["pid"], signal.SIGSTOP)
                if ok:
                    entries.append(entry)
                    report.setdefault("targets", []).append(r["pid"])
                    report.update(action="pause", target={"pid": r["pid"], "name": name,
                                                          "pids": [r["pid"]] + [k["pid"] for k in kids]})
            if report["action"] == "pause":
                names = ", ".join(e["name"] for e in entries if e["pid"] in report["targets"])
                label = names if len(report["targets"]) == 1 else f"{len(report['targets'])} сб. ({names})"
                text = f"Почему: {why}. {when} Ничего не удалено и не завершено."
                report["notice"] = {"ts": int(now), "action": "pause", "pids": report["targets"],
                                    "name": label, "why": why, "when": when, "text": text}
                title = (f"Сборка {label} приостановлена, чтобы не кончилось место", text)
        if report["action"] == "resume":
            report["notice"] = {"ts": int(now), "action": "resume", "pids": [report["target"]["pid"]],
                                "name": report["target"]["name"], "text": title[1] if title else ""}
        report["paused"] = [{"pid": e["pid"], "name": e.get("name"), "since": e.get("ts")} for e in entries]
        if act:
            if report.get("notice"):
                extra["notices"].append(report["notice"])
            _save_throttle(entries, extra)
            if (report["action"] == "resume"
                    and report["target"]["pid"] in report["target"]["pids"]
                    and config().get("notify_build_ready", False)):
                notify("Сборка продолжилась", "DiskPulse снял её с паузы.", kind="ready")
            if report["action"]:
                print(f"{dt.datetime.now().isoformat(timespec='seconds')} throttle: {report['action']} "
                      f"{report['target']['name']} pid {report['target']['pid']}, свободно {fmt(free)}", flush=True)
    return report


def throttle_safe():
    """Проход очереди из watch/scheduled: ошибки не роняют тик. Тесты движка
    (DISKCARE_NO_THROTTLE) живым сборкам сигналов не шлют."""
    if os.environ.get("DISKCARE_NO_THROTTLE"):
        return None
    try:
        # Без демона: заодно продолжить то, что arm.py task приостановил ради задачи, которая
        # уже закончилась или пробыла первой дольше priority_max_s.
        import arm
        arm.control_tick()
    except Exception:
        pass
    if heuristic_mode("arm_disk_queue", config()) == "on":
        return None
    # Постоянный процесс жив и действует сам: у него есть прогноз, у этого тика нет —
    # иначе тик раз в 5 мин продолжал бы то, что процесс приостановил по прогнозу.
    p = pressure_section()
    if p and not p.get("stale") and p.get("mode") == "on":
        return None
    try:
        return throttle_tick(act=True)
    except Exception:
        return None


def crisis_explain_safe():
    """Объяснение кризиса из watch — только когда постоянного процесса нет или он молчит:
    у него есть скорость за минуты, у watch — за 45 мин."""
    if os.environ.get("DISKCARE_NO_THROTTLE"):
        return None
    p = pressure_section()
    if p and not p.get("stale"):
        return None
    try:
        state = load_state()
        now = time.time()
        free = free_bytes()
        probe = dict(state)
        add_sample(probe, now, free)
        return crisis_explain_tick(free, fill_rate(probe, now), now=now, state=state)
    except Exception:
        return None


def throttle_lines(rep):
    lines = [f"очередь сборок: {'вкл' if rep.get('enabled') else 'выкл'}, пауза ниже {rep.get('pause_gb'):g} ГБ, "
             f"продолжение от {rep.get('resume_gb'):g} ГБ; свободно {fmt(rep.get('free_bytes'))}"
             f"{'' if rep.get('act') else ' (без действий)'}"]
    for b in rep.get("builds") or []:
        lines.append(f"  сборка pid {b['pid']} {b['name']}, идёт {b['etime']} с"
                     f"{' — в очереди' if b['queued'] else (' — остановлена не очередью' if b['stopped'] else '')}")
    for d in rep.get("dropped") or []:
        lines.append(f"  запись pid {d['pid']} {d['name']}: {d['why']}")
    if rep.get("action"):
        t = rep["target"]
        verb = {"pause": "приостановить", "resume": "продолжить"}[rep["action"]]
        lines.append(f"  {'сделано' if rep.get('act') else 'было бы'}: {verb} {t['name']} (pid {', '.join(map(str, t['pids']))})")
    else:
        lines.append("  действий нет")
    if rep.get("busy"):
        lines.append("  занято другим проходом очереди")
    return lines


# --- crisis_explain: объяснение человеку и вопросы о паузе сборок -------------------
#
# 2026-11-02 место упало на 8 ГБ за 10 мин до 150 МБ: три параллельные сборки и своп
# ~9 ГБ. Очередь молча остановила одну сборку, последнюю она не трогает, а человек узнал
# всё из другой сессии агента. Теперь ниже CRISIS_EXPLAIN_GB (или в кризисном эпизоде),
# пока место тает, движок пишет одну понятную сводку: сколько свободно, как быстро тает,
# когда кончится, кто пишет (каждая сборка: проект, воркtree или задача, сколько идёт, на
# паузе ли), своп и кто ест память, что движок уже сделал. Сводка — в status.json
# (crisis_explain) и в DiskPulse, одно уведомление на ступень. И вопросы через
# decisions.json: «Поставить на паузу сборку …» для каждой идущей (и для последней),
# «Продолжить» для стоящих. «Да» исполняет та же очередь (SIGSTOP/SIGCONT дерева
# процессов сборки), перепроверив, что pid — та же сборка. Ничего не завершается;
# программы (ChatGPT, Chrome) — только совет, DiskPulse их не закрывает.
# Режим heuristics.crisis_explain: on (по умолчанию: только говорит и спрашивает),
# shadow — строка в журнал shadow, off — молчит.

CRISIS_EXPLAIN_FILE = os.path.join(STATE_DIR, "crisis-explain.json")
CRISIS_EXPLAIN_GB = 4               # объяснять ниже этого, пока место тает (или в кризисе)
CRISIS_EXPLAIN_LOW_GB = 1           # ниже — объяснять, даже если скорость ещё не посчитана
CRISIS_EXPLAIN_FALL = 20 * MB / 60  # байт/с (20 МБ/мин): медленнее — «не тает»
CRISIS_EXPLAIN_TTL = 3 * 60         # с: секция старше — в статус не попадает
BUILD_DECISION_TTL = 15 * 60
BUILD_DECLINE_TTL = 30 * 60
CRISIS_APPS = 3
_WORKTREE_RX = re.compile(r"^(.*?)/\.(?:claude|codex)/worktrees/([^/]+)")


def build_place(cmd, cwd, jobs=None):
    """{"project", "worktree", "job", "where"} сборки — по аргументам и рабочей папке."""
    project = worktree = job = None
    m = re.search(r"\s-(?:project|workspace)\s+(\"[^\"]+\"|'[^']+'|\S+)", cmd or "")
    if m:
        project = os.path.splitext(os.path.basename(m.group(1).strip("\"'").rstrip("/")))[0]
    if not project:
        m = re.search(r"\s--package-path\s+(\S+)", cmd or "")
        if m:
            project = os.path.basename(m.group(1).rstrip("/"))
    if cwd:
        w = _WORKTREE_RX.match(cwd)
        if w:
            worktree = w.group(2)
            project = project or os.path.basename(w.group(1))
        project = project or os.path.basename(cwd.rstrip("/")) or None
        real = os.path.realpath(cwd)
        for jid, j in sorted((jobs or {}).items()):
            homes = [os.path.realpath(h) for h in (j.get("worktree"), j.get("cwd")) if h]
            if j.get("terminal") or not any(real == h or real.startswith(h.rstrip("/") + "/") for h in homes):
                continue
            job = {"id": jid, "title": j.get("name") or j.get("intent") or ""}
            break
    parts = [f"проект {project}"] if project else []
    if worktree:
        parts.append(f"воркtree {worktree}")
    if job:
        parts.append(f"задача «{job['title']}»" if job["title"] else f"задача {job['id']}")
    if not worktree and cwd:
        parts.append(short(cwd))
    return {"project": project, "worktree": worktree, "job": job, "where": ", ".join(parts)}


def crisis_builds(procs, jobs=None, cwds=None):
    """Каждая сборка этого пользователя: что, где, сколько идёт, на паузе ли и кем.
    paused_by: engine (очередь), human (по решению), other (остановлена не DiskPulse)."""
    entries = {e["pid"]: e for e in load_throttle()}
    roots = build_roots(procs or [])
    if cwds is None:
        try:
            cwds = process_cwds([r["pid"] for r in roots]) if roots else {}
        except Exception:
            cwds = {}
    out = []
    for r in sorted(roots, key=lambda x: (-x["etime"], x["pid"])):
        e = entries.get(r["pid"])
        if e and e.get("start") and proc_start(r["pid"]) != e["start"]:
            e = None
        place = build_place(r["cmd"], cwds.get(r["pid"]), jobs)
        name = _build_name(r["cmd"])
        by = (e.get("by") or "engine") if e else ("other" if r["stopped"] else None)
        out.append({"pid": r["pid"], "start": proc_start(r["pid"]), "name": name, "cwd": cwds.get(r["pid"]),
                    "label": name + (f" ({place['where']})" if place["where"] else ""), **place,
                    "etime": r["etime"], "paused": bool(e) or r["stopped"], "paused_by": by,
                    "since": e.get("ts") if e else None, "why": e.get("why") if e else None})
    return out


def _build_line(b, now):
    state = ""
    if b["paused_by"] in ("engine", "human"):
        since = dt.datetime.fromtimestamp(b.get("since") or now).strftime("%H:%M")
        state = f" — на паузе с {since}" + (" (по вашему решению)" if b["paused_by"] == "human" else " (DiskPulse)")
    elif b["paused_by"] == "other":
        state = " — остановлена не DiskPulse"
    return f"{b['label']} — идёт {age(b['etime'])}{state}"


def crisis_did(now, builds, state=None, pressure=None):
    """Что движок уже сделал в этом эпизоде — по фактам, без «освобождаю место»."""
    did = []
    mine = [b for b in builds if b["paused_by"] == "engine"]
    if mine:
        did.append("поставил на паузу " + ", ".join(b["label"] for b in mine))
    asked = [b for b in builds if b["paused_by"] == "human"]
    if asked:
        did.append("по вашему решению стоит " + ", ".join(b["label"] for b in asked))
    state = state if state is not None else load_state()
    lc = state.get("last_clean") or {}
    if lc and now - (lc.get("ts_epoch") or 0) <= 30 * 60:
        freed = lc.get("freed_engine") if lc.get("freed_engine") is not None else lc.get("freed_estimate") or 0
        if freed >= USELESS_FREED:
            top = sorted((lc.get("by_sweep") or {}).items(), key=lambda kv: -kv[1])[:3]
            what = ", ".join(SWEEP_LABELS.get(k, k) for k, _ in top)
            did.append(f"удалил {fmt(freed)} мусора" + (f" ({what})" if what else ""))
        elif (lc.get("blocked_bytes") or 0) >= USELESS_FREED:
            did.append(f"нашёл {fmt(lc['blocked_bytes'])}, но проверки не дали удалить — это занято работой")
        else:
            did.append("уборка прошла, удалять было нечего")
    pr = pressure if pressure is not None else pressure_section(now)
    removed = sum(r.get("bytes") or 0 for r in ((pr or {}).get("last_pass") or {}).get("removed") or []
                  if isinstance(r, dict))
    if removed:
        did.append(f"убрал простаивающие сборки на {fmt(removed)}")
    return did


def _memory_hogs(mem):
    top = [t for t in (mem or {}).get("top") or [] if isinstance(t, dict)
           and t.get("kind") not in ("system", "service", "vm", "claude") and t.get("bytes")]
    return [{"name": t["name"], "bytes": t["bytes"]} for t in top[:CRISIS_APPS]]


def crisis_summary(free, rate, now=None, builds=None, swap=None, mem=None, did=None, resume_gb=None):
    """Сводка для человека: {"headline", "lines", ...}. rate — байт/с, минус — место тает."""
    now = now if now is not None else time.time()
    builds = builds or []
    resume_gb = resume_gb if resume_gb is not None else _throttle_limits(config())[1]
    per_min = -rate * 60 / GB if rate is not None and rate < 0 else None
    eta_min = free / (-rate) / 60 if rate is not None and rate < 0 and free is not None else None
    if per_min is not None:
        head = (f"Свободно {fmt(free)}, место тает {per_min:.1f} ГБ/мин".replace(".", ",")
                + f" — диск заполнится примерно через {max(1, round(eta_min))} мин.")
    else:
        head = f"Свободно {fmt(free)} — диск почти заполнен."
    lines = [head]
    running = [b for b in builds if not b["paused"]]
    paused = [b for b in builds if b["paused"]]
    if builds:
        lines.append(f"Пишут на диск сборки: {len(builds)} (идут {len(running)}, на паузе {len(paused)}).")
        lines += ["• " + _build_line(b, now) for b in builds]
    else:
        lines.append("Сборок не видно — место ест что-то другое (своп, загрузки, программы).")
    hogs = _memory_hogs(mem)
    if swap:
        text = f"Своп на диске: {fmt(swap)} — память программ, которая не влезла в оперативную."
        if hogs:
            text += " Больше всех памяти у: " + ", ".join(f"{h['name']} {fmt(h['bytes'])}" for h in hogs) + "."
            text += " Если что-то из них не нужно, закройте сами — DiskPulse программы не закрывает."
        lines.append(text)
    elif hogs:
        lines.append("Больше всех памяти у: " + ", ".join(f"{h['name']} {fmt(h['bytes'])}" for h in hogs) + ".")
    did = did if did is not None else []
    lines.append("DiskPulse уже: " + ("; ".join(did) if did else "ничего — удалить само было нечего") + ".")
    if running:
        lines.append(f"Можно поставить сборку на паузу: ничего не удаляется и не завершается, продолжу сам,"
                     f" когда свободно станет {resume_gb:g} ГБ. Кнопки — в DiskPulse.")
    return {"active": True, "updated_epoch": int(now), "headline": head, "lines": lines, "free_bytes": free,
            "rate_gb_per_min": round(per_min, 2) if per_min is not None else None,
            "eta_minutes": round(eta_min, 1) if eta_min is not None else None,
            "builds": [{k: b.get(k) for k in ("pid", "name", "label", "project", "worktree", "job", "etime",
                                              "paused", "paused_by", "since", "why")} for b in builds],
            "swap_bytes": swap, "apps": hogs, "did": did, "resume_gb": resume_gb}


def is_build_decision(x):
    return str(x.get("sweep", "")).startswith("build_")


def _build_decision(b, sec, now, prev):
    pause = not b["paused"]
    sweep = "build_pause" if pause else "build_resume"
    ident = [b["pid"], b["start"], b["name"]]
    same = bool(prev and prev.get("sweep") == sweep and prev.get("identity") == ident)
    rgb = sec["resume_gb"]
    others = len([x for x in sec["builds"] if not x["paused"] and x["pid"] != b["pid"]])
    if pause:
        title = f"Поставить на паузу сборку {b['name']}?"
        explain = (f"{sec['headline']} Эта сборка: {_build_line(b, now)}."
                   + (f" Других идущих сборок: {others}." if others else " Это последняя идущая сборка."))
        safe = (f"Процессы сборки замрут (SIGSTOP): ничего не удаляется и не завершается. Продолжу сам,"
                f" когда свободно станет {rgb:g} ГБ, или нажмите «Продолжить». Перед паузой проверю,"
                f" что это та же сборка.")
        verb = "Поставить на паузу"
    else:
        title = f"Продолжить сборку {b['name']}?"
        explain = f"{sec['headline']} Эта сборка: {_build_line(b, now)}." + (f" Почему: {b['why']}." if b.get("why") else "")
        safe = (f"Сборка снова начнёт писать на диск; при {fmt(sec['free_bytes'])} свободного место может"
                f" кончиться. Сам продолжу от {rgb:g} ГБ. 15 мин после «Продолжить» очередь её не остановит.")
        verb = "Продолжить"
    key = f"build:{b['pid']}:{b['start']}"
    return {"id": prev["id"] if same else hashlib.sha1(f"{key}:{sweep}".encode()).hexdigest()[:12],
            "sweep": sweep, "key": key, "path": b.get("cwd") or HOME, "short": b["label"], "bytes": 0,
            "idle_s": int(b["etime"]), "title": title, "explain": explain, "safe": safe, "verb": verb,
            "target": {"pid": b["pid"], "start": b["start"], "name": b["name"]}, "identity": ident,
            "created": prev["created"] if same else int(now), "expires": int(now + BUILD_DECISION_TTL)}, same


def build_sync_decisions(sec, builds, now=None):
    """Вопросы о паузе сборок → decisions.json (впереди остальных). sec None — снять все."""
    now = now if now is not None else time.time()
    new = []

    def apply(d):
        keep = [x for x in d["pending"] if not is_build_decision(x)]
        old = {x.get("key"): x for x in d["pending"] if is_build_decision(x)}
        mine = []
        for b in builds if sec else []:
            if not b.get("start") or b["paused_by"] == "other":
                continue   # остановлена не нами — не наша
            sweep = "build_resume" if b["paused"] else "build_pause"
            if decline_active(d["declined"].get(f"build:{b['pid']}:{b['start']}:{sweep}"), now):
                continue   # «Не трогать» — не спрашивать полчаса
            entry, same = _build_decision(b, sec, now, old.get(f"build:{b['pid']}:{b['start']}"))
            mine.append(entry)
            if not same:
                new.append(entry)
        d["pending"] = mine + keep
    update_decisions(apply)
    return new


def crisis_explain_section(now=None):
    """Свежая активная сводка для status.json или None."""
    now = now if now is not None else time.time()
    st = _read_json(CRISIS_EXPLAIN_FILE, {})
    sec = st.get("section") if isinstance(st, dict) and st.get("active") else None
    if not isinstance(sec, dict) or now - (sec.get("updated_epoch") or 0) > CRISIS_EXPLAIN_TTL:
        return None
    return sec


def crisis_explain_tick(free, rate, crisis=False, now=None, procs=None, jobs=None, cwds=None,
                        mem=None, swap=None, state=None, pressure=None):
    """Один проход объяснения. Зовут постоянный процесс (раз в 20 с, пока мало места) и watch
    (без него). Ничего не удаляет и не останавливает: пишет сводку и вопросы для приложения."""
    now = now if now is not None else time.time()
    cfg = config()
    mode = heuristic_mode("crisis_explain", cfg)
    st = _read_json(CRISIS_EXPLAIN_FILE, {})
    st = st if isinstance(st, dict) else {}
    was = bool(st.get("active"))
    resume_gb = _throttle_limits(cfg)[1]
    falling = rate is not None and rate < -CRISIS_EXPLAIN_FALL
    low = free is not None and free < CRISIS_EXPLAIN_GB * GB
    start = free is not None and ((low or crisis) and falling or free < CRISIS_EXPLAIN_LOW_GB * GB)
    keep = was and free is not None and free < resume_gb * GB
    if mode == "off" or not (start or keep):
        if was:
            _write_atomic(CRISIS_EXPLAIN_FILE, json.dumps({"active": False, "ended": int(now)}, ensure_ascii=False))
            build_sync_decisions(None, [], now)
            _patch_status(None, key="crisis_explain")
        return None
    if procs is None:
        procs = throttle_procs() or []
    jobs = jobs if jobs is not None else load_jobs()
    builds = crisis_builds(procs, jobs=jobs, cwds=cwds)
    if mem is None:
        mem = memory_section()
    if swap is None:
        swap = (mem or {}).get("swap_used_bytes")
        if swap is None:
            try:
                swap = swap_used()
            except Exception:
                swap = None
    did = crisis_did(now, builds, state=state, pressure=pressure)
    sec = crisis_summary(free, rate, now=now, builds=builds, swap=swap, mem=mem, did=did, resume_gb=resume_gb)
    sec["space_checklist"] = heuristic_mode("space_checklist", cfg) == "on"
    if sec["space_checklist"]:
        sec["lines"].append("Что можно удалить прямо сейчас — один список с галочками в DiskPulse"
                            " («Что удалить…»); удаляется только отмеченное.")
    if mode == "shadow":
        shadow_log("crisis_explain", now, would="explain", actual="none", free_bytes=free,
                   builds=len(builds), text=sec["headline"])
        return sec
    sec["since"] = st.get("since") if was and st.get("since") else int(now)
    _write_atomic(CRISIS_EXPLAIN_FILE, json.dumps({"active": True, "since": sec["since"],
                                                   "section": sec}, ensure_ascii=False))
    _patch_status(sec, key="crisis_explain")
    build_sync_decisions(sec, builds, now)
    return sec


def answer_build_decision(x, approve, by=None, now=None):
    """«Поставить на паузу» / «Продолжить» — через очередь сборок, после перепроверки pid."""
    now = now if now is not None else time.time()
    who = decline_source(by)
    sweep = x.get("sweep")

    def drop(d):
        d["pending"] = [p for p in d["pending"] if p.get("id") != x["id"]]
        if not approve:
            ttl = DECLINE_AGENT_TTL if who == "agent" else BUILD_DECLINE_TTL
            d["declined"][f"{x.get('key')}:{sweep}"] = {"ts": int(now), "bytes": 0, "identity": x.get("identity"),
                                                         "by": who, "expires": int(now + min(ttl, BUILD_DECLINE_TTL))}
    update_decisions(drop)
    if not approve:
        return {"ok": True, "kept": x.get("short")}
    if now > x.get("expires", 0):
        raise Refused("Вопрос устарел — проверю сборки и спрошу заново")
    assert_config()
    t = x.get("target") or {}
    if not isinstance(t.get("pid"), int) or not t.get("start") or not t.get("name"):
        raise Refused("Непонятная цель")
    if sweep == "build_pause":
        return throttle_manual("pause", t["pid"], t["start"], t["name"], now=now)
    if sweep == "build_resume":
        return throttle_manual("resume", t["pid"], t["start"], t["name"], now=now)
    raise Refused("Неизвестный вопрос о сборке")


def throttle_manual(action, pid, start, name, procs=None, now=None, free=None, cfg=None,
                    by="human", why=None, when=None, hold=False, extra_roots=None):
    """Пауза или продолжение по решению человека — тем же кодом очереди. Перед сигналом:
    pid — корень сборки этого пользователя, тот же старт (не переиспользованный pid), та же
    команда. Никогда не завершает. Refused — ничего не сделано.
    extra_roots не None — пауза из arm.py task: кроме корней сборок годятся рендер, установка
    и эти pid (дочерние процессы аренд ARM, см. control_roots); hold=True — очередь сборок
    такую паузу сама не снимает; by/why/when — кто, почему и когда продолжится."""
    now = now if now is not None else time.time()
    cfg = cfg if cfg is not None else config()
    _, resume_gb = _throttle_limits(cfg)
    report = {}
    lock_file = _throttle_lock(report)
    if lock_file is None:
        raise Refused(report.get("error") or "Очередь сборок занята — попробуйте через минуту")
    with lock_file:
        procs = procs if procs is not None else throttle_procs()
        if procs is None:
            raise Refused("ps не ответил")
        roots = build_roots(procs) if extra_roots is None else control_roots(procs, extra_roots)
        root = next((r for r in roots if r["pid"] == pid), None)
        if root is None or proc_start(pid) != start or _build_name(root["cmd"]) != name:
            raise Refused("Сборка уже завершилась или pid занят другим процессом — ничего не сделано")
        entries = load_throttle()
        extra = _throttle_extra(now)
        mine = next((e for e in entries if e["pid"] == pid and e.get("start") == start), None)
        free = free if free is not None else free_bytes()
        if action == "pause":
            if mine or root["stopped"]:
                raise Refused("Сборка уже стоит на паузе")
            kids = [{"pid": k["pid"], "start": s}
                    for k in build_descendants(procs, pid, interpreters=extra_roots is not None)
                    for s in [proc_start(k["pid"])] if s and not k["stopped"]]
            if not _throttle_signal(pid, signal.SIGSTOP):
                raise Refused("Сигнал не прошёл — сборка не остановлена")
            for k in kids:
                _throttle_signal(k["pid"], signal.SIGSTOP)
            when = when or f"Продолжу сам, когда свободно станет {resume_gb:g} ГБ, или нажмите «Продолжить»."
            entry = {"pid": pid, "start": start, "name": name, "cmd": root["cmd"][:300], "ts": int(now),
                     "free": free, "children": kids, "by": by, "manual": True,
                     "why": why or "по вашему решению", "when": when, "resume_gb": resume_gb}
            if hold:
                entry["hold"] = True
            entries.append(entry)
            extra["spared"] = [x for x in extra["spared"] if x["pid"] != pid]
            text = f"Сборка {name} на паузе. Ничего не удалено и не завершено. {when}"
            pids = [pid] + [k["pid"] for k in kids]
            children = kids
        else:
            if mine is None:
                raise Refused("Эту сборку остановил не DiskPulse — не трогаю" if root["stopped"]
                              else "Сборка уже идёт")
            pids = _resume_entry(mine, True)
            children = mine.get("children") or []
            entries = [e for e in entries if e is not mine]
            extra["spared"] = [x for x in extra["spared"] if x["pid"] != pid]
            if not mine.get("hold"):   # конец паузы из arm.py task не освобождает от очереди по месту
                extra["spared"].append({"pid": pid, "start": start, "until": int(now + THROTTLE_SPARE_S)})
            text = (f"Сборка {name} продолжена. {THROTTLE_SPARE_S // 60} мин очередь её сама не остановит;"
                    f" свободно {fmt(free)}.")
        extra["notices"].append({"ts": int(now), "action": action, "pids": [pid], "name": name, "by": by,
                                 "text": text})
        _save_throttle(entries, extra)
    return {"ok": True, "freed": 0, "path": name, "reason": text, "pids": pids, "start": start, "children": children}


def crisis_lines(sec):
    if not sec:
        return ["Объяснять нечего: места хватает или оно не тает."]
    return list(sec.get("lines") or [sec.get("headline", "")])


# --- space_checklist: одно окно «что удалить прямо сейчас» --------------------------
#
# 2026-11-02 человек получил из сессии агента один понятный список: свободно столько, нужно
# столько, и строки с галочками — Docker, остатки установщика, общие пакеты в /tmp, старые
# сборки выпуска — у каждой размер и что пропадёт. DiskPulse такого не умел: вопросы шли по
# одному. Теперь `space-options` собирает всё в одно окно (вопросы о сборках живых сессий,
# паузу сборок, Docker без томов, остатки установщика Docker, общие папки в /tmp, старые
# сборки dist/release* в воркtree, открытые вопросы decisions.json), а `space-apply --ids`
# перед каждым пунктом проверяет всё заново (свежесть, кто держит, тот же inode, тот же pid)
# и отчитывается по пункту: сделано или отказ с причиной, сколько вернулось по df.
# Само окно ничего не удаляет; режим heuristics.space_checklist: on — окно показывается само
# при кризисе (crisis_explain), shadow — только по кнопке, off — пустое.

SPACE_FILE = os.path.join(STATE_DIR, "space-options.json")
SPACE_TTL = 10 * 60                 # с: список старше — `space-apply` его не исполняет
SPACE_TARGET_GB = 8                 # «сколько нужно», если ждущей сборки не видно
SPACE_MIN = 100 * MB                # мельче в окно не попадает
SPACE_IDLE = HOUR                   # тишина остатков установщика и старых сборок выпуска
DOCKER_INSTALL_DIR = H("Library/Application Support/com.docker.install")
DOCKER_INSTALLING_RX = r"com\.docker\.install|DockerDesktopUpdates|Docker\.app/Contents/MacOS/(install|com\.docker\.update)"
VERSION_RX = re.compile(r"(?<![\d.])(\d+\.\d+(?:\.\d+){0,2})(?!\d)")
SPACE_KIND_TITLE = {"tmp_pkgs": "Общие Swift-пакеты во временной папке", "tmp_build": "Сборка во временной папке",
                    "worktree_build": "Сборка .build воркtree", "checkout_build": "Части сборки .build",
                    "job_build": "Кэш сборки в tmp задачи", "job_pkgs": "Пакеты SwiftPM в tmp задачи",
                    "derived": "Сборка Xcode (DerivedData)"}
SPACE_DECISION_TITLE = {"derived_ask": "Сборка Xcode", "sims_ask": "Симулятор", "worktree_ask": "Воркtree",
                        "tmp_builds_ask": "Временная сборка", "jobs_cache_ask": "Кэш сборки задачи",
                        "jobs_tmp_ask": "Файлы задачи", "codex_refs_ask": "Снимки Codex", "caches_ask": "Кэш приложения",
                        "tmp_ask": "Временная папка", "live_build_ask": "Сборка живой сессии"}
# Что движок не трогает никогда — строка внизу окна, как в ручном списке агента.
SPACE_UNTOUCHED = [
    (H(".cache/huggingface"), "кэш моделей Hugging Face", "без него модели скачиваются заново, гигабайтами"),
    (H(".ollama/models"), "модели Ollama", "их ставили вручную, без них Ollama не ответит"),
    (H("Library/Containers/com.docker.docker"), "тома и диск Docker", "в томах лежат данные баз и контейнеров"),
    (H(".claude/projects"), "сессии агентов", "в них контекст, к ним возвращаются"),
]


def _gb(b):
    return fmt(b).replace(".", ",")


def docker_exe():
    exe = _find_bin("docker") or "/Applications/Docker.app/Contents/Resources/bin/docker"
    return exe if os.path.exists(exe) else None


def docker_cmd(args, timeout=30):
    """Только локальный CLI docker. Тесты подменяют эту функцию."""
    exe = docker_exe()
    return run([exe] + list(args), timeout=timeout) if exe else None


def docker_prune_args():
    """Ровно эта команда: неиспользуемые образы, остановленные контейнеры, кэш сборки. Тома — никогда."""
    args = ["system", "prune", "-a", "-f"]
    assert not any(a.startswith("--volumes") for a in args)
    return args


_DOCKER_UNITS = {"B": 1, "kB": 1000, "KB": 1000, "MB": 1000 ** 2, "GB": 1000 ** 3, "TB": 1000 ** 4}


def docker_size(text):
    m = re.match(r"\s*([\d.]+)\s*([kKMGT]?B)", text or "")
    if not m:
        return 0
    try:
        return int(float(m.group(1)) * _DOCKER_UNITS.get(m.group(2), 1))
    except ValueError:
        return 0


def docker_reclaimable():
    """{тип: байт} того, что уберёт prune без томов, или None — нет CLI или демон не отвечает."""
    if not docker_exe():
        return None
    if not (docker_cmd(["info", "--format", "{{.ServerVersion}}"], timeout=15) or "").strip():
        return None   # демон не отвечает: Docker не запущен
    out = docker_cmd(["system", "df", "--format", "{{json .}}"], timeout=60)
    if out is None:
        return None
    sizes = {}
    for line in out.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        kind = row.get("Type") if isinstance(row, dict) else None
        if kind in ("Images", "Containers", "Build Cache"):   # тома (Local Volumes) — нет
            sizes[kind] = docker_size(row.get("Reclaimable"))
    return sizes


def _space_docker():
    total = sum((docker_reclaimable() or {}).values())
    if total < SPACE_MIN:
        return []
    return [{"kind": "docker", "title": "Docker: неиспользуемые образы и контейнеры", "bytes": total,
             "explain": "Команда docker system prune -a: удаляет образы, которые не нужны ни одному контейнеру,"
                        " остановленные контейнеры и кэш сборки образов. Тома не трогаю.",
             "lost": "Docker скачает образы заново, когда понадобятся (нужна сеть). Данные в томах остаются."
                     " Место на Mac возвращается, когда Docker ужмёт свой диск, обычно за минуту.",
             "safety": "redownload", "action": {"type": "command", "argv": ["docker"] + docker_prune_args()},
             "check": {}}]


def _space_paths_check(paths):
    out = {}
    for p in paths:
        try:
            out[canonical(p)] = list(identity(os.lstat(p)))
        except OSError:
            return None
    return out


def _space_docker_installer(live, now):
    """Содержимое ~/Library/Application Support/com.docker.install (сама папка остаётся)."""
    p = DOCKER_INSTALL_DIR
    if not os.path.isdir(p) or os.path.islink(p):
        return []
    if live.busy(p) or live.cmd_mentions(p) or live.cmd_matches(DOCKER_INSTALLING_RX):
        return []   # открыта или идёт установка/обновление Docker
    if recently_written(p, window=SPACE_IDLE) is not False:
        return []
    try:
        parts = sorted(os.path.join(p, n) for n in os.listdir(p))
    except OSError:
        return []
    parts = [x for x in parts if not os.path.islink(x) and permitted(x) and second_key(x)]
    if any(img.get("mount") and img["mount"].startswith(p + "/") for img in attached_images()):
        return []   # внутри подключён образ обновления: его отключает уборка docker
    size = sum(du(x, timeout=30) for x in parts)
    ident = _space_paths_check(parts)
    if not parts or size < SPACE_MIN or not ident:
        return []
    idle = now - newest_mtime(p)
    return [{"kind": "docker_installer", "title": "Остатки установщика Docker", "bytes": size,
             "explain": f"{short(p)}: файлы, которые установщик Docker скачал и не убрал; не открывалась {age(idle)}.",
             "lost": "Установленный Docker не трогается. Если обновление ещё не поставлено, Docker скачает его заново.",
             "safety": "redownload", "action": {"type": "remove", "paths": [short(x) for x in parts]},
             "check": {"paths": ident, "root": p}}]


def _space_builds(live, now):
    """Сборки и общие папки /tmp по правилам ask_live_builds: с живым владельцем и без него."""
    import pressure
    me = _ModuleView()
    out = []
    for cand, data, why in pressure.ask_candidates(me, live, now):
        if why and not why.startswith("живого владельца не видно"):
            continue   # занято, свежая запись или задача закончена (уйдёт по обычным правилам)
        size = sum(du(p, timeout=30) for p in cand.paths)
        if size < SPACE_MIN:
            continue
        ident = _space_paths_check(list(cand.paths) + [cand.root])
        if not ident:
            continue
        idle = data["idle"] if data else int(now - max(newest_mtime(p) for p in cand.paths))
        owner = (f"Владелец: {pressure.owner_text(me, data['owner'])}." if data else "Живого владельца не видно.")
        mins = pressure.rebuild_minutes(cand, size)
        pkgs = cand.kind in ("tmp_pkgs", "job_pkgs")
        what = "скачанные Swift-пакеты (checkouts, repositories)" if pkgs else "пересобираемый кэш сборки"
        lost = (f"Пакеты скачаются заново при следующей сборке (нужна сеть), ≈{mins} мин." if pkgs
                else f"Исходники и коммиты остаются; сессия, если продолжит, пересоберёт за ≈{mins} мин.")
        out.append({"kind": cand.kind, "title": SPACE_KIND_TITLE.get(cand.kind, "Сборка") + f" «{os.path.basename(cand.root)}»",
                    "bytes": size, "explain": f"{short(cand.root)}: {what}, записи нет {age(idle)}. {owner}",
                    "lost": lost, "safety": "redownload" if pkgs else "rebuild",
                    "action": {"type": "remove", "paths": [short(p) for p in cand.paths]},
                    "check": {"paths": ident, "cand": {"kind": cand.kind, "root": cand.root, "paths": list(cand.paths),
                                                       "checkout": cand.checkout, "tier": cand.tier, "job": cand.job}}})
    return out


def _release_checkouts():
    """[(репозиторий, папка, воркtree ли)]: основные чекауты с воркtree, их воркtree, воркtree Codex."""
    out = []
    for repo in repo_roots():
        out.append((repo, repo, False))
        out += [(repo, wt, True) for wt in worktrees(repo)]
    for wt in sorted(glob.glob(os.path.join(glob.escape(CODEX_WT), "*", "*"))):
        out.append((os.path.basename(wt), os.path.realpath(wt), True))
    return out


def _version_key(v):
    return tuple(int(x) for x in v.split("."))


def release_artifacts():
    """{репозиторий: [{"path", "version", "mtime", "worktree", "where"}]} — файлы выпуска в dist/release*.
    Папка с версией в имени (dist/release-1.0.0) — один файл выпуска; иначе — её записи с версией."""
    out = {}
    for repo, root, is_wt in _release_checkouts():
        for rel in sorted(glob.glob(os.path.join(glob.escape(root), "dist", "release*"))):
            if os.path.islink(rel) or not os.path.isdir(rel):
                continue
            m = VERSION_RX.search(os.path.basename(rel))
            entries = [(rel, m.group(1))] if m else []
            if not m:
                try:
                    names = sorted(os.listdir(rel))
                except OSError:
                    names = []
                for n in names:
                    v = VERSION_RX.search(n)
                    if v and not os.path.islink(os.path.join(rel, n)):
                        entries.append((os.path.join(rel, n), v.group(1)))
            for path, version in entries:
                try:
                    mt = write_time(os.lstat(path))
                except OSError:
                    continue
                out.setdefault(repo, []).append({"path": path, "version": version, "mtime": mt, "worktree": is_wt,
                                                 "where": root})
    return out


def release_offers(arts):
    """{репозиторий: (что предложить, что остаётся)}: всё в воркtree, кроме самой новой копии самой
    новой версии. Её не предлагаем никогда — даже если она лежит только в воркtree."""
    picks = {}
    for repo, items in arts.items():
        if not items:
            continue
        top = max(_version_key(a["version"]) for a in items)
        newest = max((a for a in items if _version_key(a["version"]) == top), key=lambda a: a["mtime"])
        old = [a for a in items if a is not newest and a["worktree"]]
        if old:
            picks[repo] = (old, newest)
    return picks


def _space_releases(live, now):
    out = []
    for repo, (old, keep) in sorted(release_offers(release_artifacts()).items(), key=lambda kv: str(kv[0])):
        old = [a for a in old if now - a["mtime"] >= SPACE_IDLE and not live.busy(a["path"])
               and permitted(a["path"]) and second_key(a["path"])]
        if not old:
            continue
        size = sum(du(a["path"], timeout=30) for a in old)
        ident = _space_paths_check([a["path"] for a in old])
        if size < SPACE_MIN or not ident:
            continue
        versions = sorted({a["version"] for a in old}, key=_version_key)
        names = sorted({os.path.basename(a["where"]) for a in old})
        vtext = ", ".join(versions[:-1]) + " и " + versions[-1] if len(versions) > 1 else versions[0]
        out.append({"kind": "release", "title": f"Старые сборки {vtext} ({os.path.basename(str(repo))})", "bytes": size,
                    "explain": f"dist/release в воркtree {', '.join(names[:4])}{' и др.' if len(names) > 4 else ''}:"
                               f" готовые файлы выпуска (.dmg, .zip) и их копии.",
                    "lost": f"Опубликованная {keep['version']} остаётся: {short(keep['path'])}. Старые при нужде"
                            f" пересобираются из тега.",
                    "safety": "gone", "action": {"type": "remove", "paths": [short(a["path"]) for a in old]},
                    "check": {"paths": ident, "keep": keep["path"]}})
    return out


def _space_pauses(free, now, cfg):
    """Идущие сборки — «поставить на паузу»: место не освобождается, но перестаёт таять."""
    resume_gb = _throttle_limits(cfg)[1]
    if free is None or free >= resume_gb * GB:
        return []
    out = []
    for b in crisis_builds(throttle_procs() or [], jobs=load_jobs()):
        if b["paused"] or not b.get("start"):
            continue
        out.append({"kind": "pause", "title": f"Пауза сборки {b['label']}", "bytes": 0,
                    "explain": f"Пишет на диск, идёт {age(b['etime'])}. Места не освобождает, но оно перестанет таять.",
                    "lost": f"Ничего не удаляется и не завершается: процессы замрут (SIGSTOP). Продолжу сам, когда"
                            f" свободно станет {resume_gb:g} ГБ, или нажмите «Продолжить».",
                    "safety": "pause", "action": {"type": "pause", "pid": b["pid"], "name": b["name"]},
                    "check": {"pid": b["pid"], "start": b["start"], "name": b["name"]}})
    return out


def _space_decisions(now, seen):
    """Открытые вопросы decisions.json об удалении: строки того же окна, «да» — тем же путём (decide)."""
    out = []
    for x in load_decisions()["pending"]:
        if x.get("expires", 0) <= now or is_memory_decision(x) or is_build_decision(x):
            continue
        if not x.get("bytes") or not x.get("id") or canonical(x.get("path") or "/") in seen:
            continue
        label = SPACE_DECISION_TITLE.get(x.get("sweep"), "Папка")
        out.append({"kind": "decision", "title": f"{label} «{os.path.basename(str(x.get('path')).rstrip('/'))}»",
                    "bytes": x["bytes"], "explain": x.get("explain") or "", "lost": x.get("safe") or "",
                    "safety": "ask", "action": {"type": "decision", "id": x["id"], "paths": [x.get("short")]},
                    "check": {"decision": x["id"]}})
    return out


def _space_target(cfg):
    """(сколько нужно свободного, кто ждёт): сборки на паузе ждут resume_gb, иначе SPACE_TARGET_GB."""
    waiting = [e.get("name") for e in load_throttle() if e.get("name")]
    if waiting:
        return int(_throttle_limits(cfg)[1] * GB), "сборки " + ", ".join(waiting[:2]) + " (на паузе)"
    return int(SPACE_TARGET_GB * GB), None


def space_header(free, target, who):
    need = max(0, target - (free or 0))
    if need <= 0:
        return f"Свободно {_gb(free)} — запаса хватает. Что из этого удалить?"
    if who:
        return (f"Для {who} нужно освободить {_gb(need)}: сейчас свободно {_gb(free)}, продолжу от {_gb(target)}."
                f" Что из этого удалить?")
    return (f"Чтобы было хотя бы {_gb(target)} свободного, нужно освободить {_gb(need)}: сейчас свободно"
            f" {_gb(free)}. Что из этого удалить?")


def space_untouched():
    out = [{"label": label, "why": why} for path, label, why in SPACE_UNTOUCHED if os.path.exists(path)]
    if any(glob.glob(os.path.join(glob.escape(r), "*", "node_modules")) for r in DEV_ROOTS):
        out.append({"label": "node_modules проектов", "why": "без них проект не запустится до npm install"})
    return out


def space_options(now=None, free=None, live=None, cfg=None):
    """Собрать окно. Только читает (du, lsof, ps, docker system df) и пишет SPACE_FILE."""
    now = now if now is not None else time.time()
    cfg = cfg if cfg is not None else config()
    free = free if free is not None else free_bytes()
    mode = heuristic_mode("space_checklist", cfg)
    items = []
    if mode != "off":
        live = live or guard_live(fresh=True)
        for part in (lambda: _space_builds(live, now), lambda: _space_docker_installer(live, now),
                     lambda: _space_releases(live, now), _space_docker, lambda: _space_pauses(free, now, cfg)):
            try:
                items += part()
            except Exception:
                pass   # один источник не роняет окно
        seen = {p for it in items for p in (it.get("check") or {}).get("paths", {})}
        items += _space_decisions(now, seen)
    items.sort(key=lambda it: (it["kind"] == "pause", -it["bytes"]))
    for it in items:
        it["id"] = hashlib.sha1(json.dumps([it["kind"], it["action"]], sort_keys=True, ensure_ascii=False)
                                .encode()).hexdigest()[:10]
    target, who = _space_target(cfg)
    untouched = space_untouched()
    offers = fresh_offers(load_state(), now) or {}
    manual = [f"{o['label']} {_gb(o['bytes'])} — {o['how']}" for o in offers.get("items") or []]
    rep = {"mode": mode, "plan_id": uuid.uuid4().hex, "updated_epoch": int(now),
           "free_bytes": free, "target_bytes": target,
           "need_bytes": max(0, target - (free or 0)), "waiting": who, "header": space_header(free, target, who),
           "items": items, "untouched": untouched, "manual": manual,
           "footer": ("Не трогаю: " + "; ".join(f"{u['label']} — {u['why']}" for u in untouched) + ".")
           if untouched else None}
    _write_atomic(SPACE_FILE, json.dumps(rep, ensure_ascii=False))
    return rep


def space_public(rep):
    """То, что видят человек и DiskPulse: без внутренних отпечатков проверки."""
    out = dict(rep)
    out["items"] = [{k: v for k, v in it.items() if k != "check"} for it in rep.get("items") or []]
    return out


def space_lines(rep):
    lines = [rep["header"], ""]
    for it in rep["items"]:
        size = f" ({_gb(it['bytes'])})" if it["bytes"] else ""
        lines.append(f"[ ] {it['title']}{size} — {it['explain']} {it['lost']}  [{it['id']}]")
    if not rep["items"]:
        lines.append("Удалять сейчас нечего: всё найденное занято работой или свежее.")
    lines += ["Вручную: " + m for m in rep.get("manual") or []]
    if rep.get("footer"):
        lines += ["", rep["footer"]]
    return lines


def _space_journal(it, freed, ok, why):
    paths = (it.get("action") or {}).get("paths") or []
    append_json_record(REMOVED_LOG, {"ts": dt.datetime.now().isoformat(timespec="seconds"), "trigger": "space",
                           "sweep": "space_" + it["kind"], "tier": "ask",
                           "why": it["title"] + (f" — {why}" if why else ""), "bytes": freed if ok else 0,
                           "approximate": False, "approved": True, "kept": not ok, "n_paths": len(paths),
                           "paths": paths[:40]})


def _space_remove(it, now):
    """Удалить пути пункта после перепроверки. (сделано, почему нет / примечание)."""
    global APPROVED_IDENTITIES, DRY_RUN
    import pressure
    chk = it.get("check") or {}
    idents = {p: tuple(v) for p, v in (chk.get("paths") or {}).items()}
    if not idents:
        return False, "непонятная цель"
    for p, ident in idents.items():
        try:
            if identity(os.lstat(p)) != ident:
                return False, "объект заменён после показа — не тронут"
        except OSError:
            return False, "уже нет на месте"
    live = guard_live(fresh=True)
    cand = chk.get("cand")
    if it["kind"] == "docker_installer":
        p = chk.get("root") or DOCKER_INSTALL_DIR
        if live.cmd_matches(DOCKER_INSTALLING_RX) or live.busy(p) or live.cmd_mentions(p):
            return False, "идёт установка Docker — не тронуто"
        if recently_written(p, window=SPACE_IDLE) is not False:
            return False, "в папку писали меньше часа назад — не тронута"
    elif it["kind"] == "release":
        if not os.path.exists(chk.get("keep") or "/nonexistent"):
            return False, "самой новой копии выпуска больше нет — старые оставлены"
        for p in idents:
            if recently_written(p, window=SPACE_IDLE) is not False:
                return False, "в файлы выпуска писали меньше часа назад — не тронуты"
    elif cand:
        c = pressure.Candidate(cand["kind"], cand["root"], list(cand["paths"]), cand.get("checkout"),
                               cand.get("tier", 1), cand.get("job"))
        why = pressure.ask_recheck(_ModuleView(), c, now)
        if why:
            return False, why
    else:
        return False, "непонятная цель"
    paths = [p for p in idents if not (cand and p == canonical(cand["root"]) and len(idents) > 1)]
    MEASURED_IDENTITIES.clear()
    MEASURED_IDENTITIES.update(idents)
    APPROVED_IDENTITIES = dict(idents)
    DRY_RUN = False
    done, why = 0, None
    try:
        for p in paths:
            try:
                remove(p)   # единственный путь удаления: два ключа, тот же inode, последний взгляд
                done += 1
            except (Skipped, Refused) as exc:
                why = why or str(exc)
    finally:
        APPROVED_IDENTITIES = None
        DRY_RUN = True
    if not done:
        return False, (why or "ничего не удалось") + " — не тронуто"
    return True, (f"оставлено {len(paths) - done} из {len(paths)}: {why}" if done < len(paths) else None)


def _space_docker_apply():
    if docker_reclaimable() is None:
        return False, "Docker не запущен — ничего не сделано"
    out = docker_cmd(docker_prune_args(), timeout=900)
    if out is None:
        return False, "docker system prune не прошёл"
    m = re.search(r"Total reclaimed space:\s*(\S+)", out)
    return True, (f"Docker сообщил: освобождено {m.group(1)}" if m else None)


def space_apply(ids, now=None, wait=60, plan_id=None):
    """Исполнить выбранное человеком. Каждый пункт перепроверяется прямо перед действием, отказ
    одного не останавливает остальные. {"ok", "results": [...], "free_before", "free_after", "freed"}."""
    now = now if now is not None else time.time()
    rep = _read_json(SPACE_FILE, {})
    rep = rep if isinstance(rep, dict) else {}
    items = {it.get("id"): it for it in (rep.get("items") or []) if isinstance(it, dict)}
    stale = (not rep or not 0 <= now - (rep.get("updated_epoch") or 0) <= SPACE_TTL
             or (plan_id is not None and rep.get("plan_id") != plan_id))
    want = [i for i in dict.fromkeys(ids) if i]
    # Сначала паузы (место перестаёт таять), потом удаление, вопросы decisions — своим путём в конце.
    order = sorted(want, key=lambda i: ((items.get(i) or {}).get("kind") != "pause",
                                        (items.get(i) or {}).get("kind") == "decision"))
    free_before = free_bytes()
    results, lock = [], None
    try:
        for iid in order:
            it = items.get(iid)
            row = {"id": iid, "title": (it or {}).get("title") or iid, "ok": False, "freed": 0, "reason": None}
            results.append(row)
            if it is None:
                row["reason"] = "нет в списке — откройте его заново"
                continue
            if stale:
                row["reason"] = "список устарел — откройте его заново, проверю всё ещё раз"
                continue
            if it["kind"] == "decision" and lock is not None:
                lock.release()   # decide берёт ту же блокировку сам
                lock = None
            before = free_bytes()
            try:
                kind = it["kind"]
                if kind == "pause":
                    c = it["check"]
                    res = throttle_manual("pause", c["pid"], c["start"], c["name"], now=now)
                    ok, why = True, res.get("reason")
                elif kind == "decision":
                    res = answer_decision(it["check"]["decision"], True, by="human")
                    ok, why = bool(res.get("ok")), res.get("reason") or res.get("note")
                else:
                    if lock is None:
                        assert_config()
                        lock = Lock()
                        deadline = time.time() + wait
                        while not lock.acquire():
                            if lock.error or time.time() > deadline:
                                msg = lock.error or "идёт другая уборка — попробуйте через минуту"
                                lock = None
                                raise Refused(msg)
                            time.sleep(3)
                    ok, why = _space_docker_apply() if kind == "docker" else _space_remove(it, now)
            except Refused as exc:
                ok, why = False, str(exc)
            except Exception as exc:   # один пункт не роняет остальные
                ok, why = False, f"ошибка: {exc}"
            after = free_bytes()
            row["ok"], row["reason"] = bool(ok), why
            if ok and before is not None and after is not None:
                row["freed"] = max(0, after - before)
            if it["kind"] != "decision":
                _space_journal(it, row["freed"], ok, why)
    finally:
        if lock is not None:
            lock.release()
    if any(r["ok"] for r in results):
        def gone(d):   # вопросы о том, чего больше нет, снять
            d["pending"] = [x for x in d["pending"] if is_build_decision(x) or is_memory_decision(x)
                            or os.path.lexists(x.get("path") or "/")]
        update_decisions(gone)
    free_after = free_bytes()
    return {"ok": any(r["ok"] for r in results), "results": results, "free_before": free_before,
            "free_after": free_after,
            "freed": max(0, free_after - free_before) if free_before is not None and free_after is not None else 0}


def space_apply_lines(res):
    lines = []
    for r in res["results"]:
        lines.append(("✓ " if r["ok"] else "✗ ") + r["title"]
                     + (f" — освобождено {_gb(r['freed'])}" if r["ok"] and r["freed"] else "")
                     + (f" ({r['reason']})" if r.get("reason") else ""))
    lines.append(f"Свободно было {_gb(res['free_before'])}, стало {_gb(res['free_after'])}.")
    return lines


# --- main ------------------------------------------------------------------

def main():
    global DRY_RUN, ASK_PATHS
    ap = argparse.ArgumentParser(description="Аудит и безопасная чистка диска.")
    ap.add_argument("--by", choices=["human", "agent"], help="decide: кто отвечает (иначе по окружению)")
    ap.add_argument("--daemon", action="store_true", help="pressure: постоянный процесс (его запускает launchd)")
    ap.add_argument("--once", action="store_true", help="pressure: один проход решений и выход")
    ap.add_argument("--shadow-report", action="store_true", help="pressure: сводка теневого журнала")
    ap.add_argument("--task-end", action="store_true", help="pressure: хук конца задачи (JSON на stdin)")
    ap.add_argument("--snippet", action="store_true", help="pressure: фрагмент настроек для хука конца задачи")
    ap.add_argument("--crisis-forecast", action="store_true", help="pressure: только чтение — что сделал бы кризисный сценарий")
    ap.add_argument("cmd", choices=["pressure", "audit", "plan", "clean", "hook", "scheduled", "watch", "status",
                                    "configure", "terminate", "guard", "discover", "history",
                                    "decisions", "decide", "memory", "throttle", "sessions", "session",
                                    "restore", "crisis", "space-options", "space-apply", "layers"])
    ap.add_argument("--deep", action="store_true", help="включить deep независимо от свободного места")
    ap.add_argument("--ask", action="store_true",
                    help="plan/clean: включить пункты «с согласия» (человек уже подтвердил их)")
    ap.add_argument("--ask-path", action="append", default=None,
                    help="clean --ask без плана DiskPulse: ровно эти папки, подтверждённые человеком")
    ap.add_argument("--days", type=int, default=7, help="history: за сколько дней")
    ap.add_argument("--id", help="decide: id решения из decisions")
    ap.add_argument("--ids", default="", help="space-apply: id отмеченных строк окна через запятую")
    ap.add_argument("--approve", action="store_true", help="decide: удалить (человек сказал «да»)")
    ap.add_argument("--decline", action="store_true", help="decide: оставить и больше не спрашивать")
    ap.add_argument("--scan", action="store_true", help="decisions: найти кандидатов заново (lsof, до минуты)")
    ap.add_argument("--emergency", action="store_true", help="короткие отстойки, deep, крупное первым")
    ap.add_argument("--only", default="", help="только эти уборки через запятую (procs — сироты карантинных копий)")
    ap.add_argument("--skip", default="", help="пропустить эти уборки")
    ap.add_argument("--budget", type=int, default=None, help="предел времени на удаление, сек")
    ap.add_argument("--big", action="store_true", help="audit: искать файлы > 1 ГБ")
    ap.add_argument("--json", action="store_true", help="clean/status/memory: вывести JSON")
    ap.add_argument("--act", action="store_true",
                    help="memory: завершить строгих сирот и задать вопросы; throttle: подать сигналы (без него — только отчёт)")
    ap.add_argument("--trigger", default=None, help="clean: кто позвал (app — кнопка DiskPulse)")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--refresh", action="store_true", help="layers: пересчитать сейчас (du, минуты), а не взять последний")
    ap.add_argument("--background", action="store_true",
                    help="layers --refresh из тика watch: охраняемые macOS папки не читать, взять их последний замер")
    ap.add_argument("--cache-path", action="append", default=None)
    ap.add_argument("--auto-deep", choices=["on", "off"])
    ap.add_argument("--auto-idle-build-cache", choices=["on", "off"])
    ap.add_argument("--notify", choices=["on", "off"])
    ap.add_argument("--notify-build-ready", choices=["on", "off"])
    ap.add_argument("--pin", help="configure: закрепить путь или id задачи (не трогать никогда)")
    ap.add_argument("--unpin", help="configure: снять закрепление")
    ap.add_argument("--pid", type=int)
    ap.add_argument("--identity")
    ap.add_argument("--plan-id")
    ap.add_argument("--plan-selection", help="Индексы выбранных пунктов плана через запятую, начиная с 0")
    ap.add_argument("--dry-run", action="store_true",
                    help="sessions/session/restore: только показать, ничего не менять")
    ap.add_argument("--all", action="store_true", help="sessions: показать и активные")
    ap.add_argument("--session", help="restore: id сессии; session: то же, что --id")
    ap.add_argument("--action", choices=["cache", "whole", "keep", "pin"],
                    help="session: cache — кэш сборки, whole — сессию целиком, keep — оставить, pin — не спрашивать")
    ap.add_argument("--token", help="session: отпечаток показанной сессии (для --id all — scan_id)")
    ap.add_argument("--agent", help="sessions: показать сессии только этого агента (claude, codex, antigravity…; "
                                    "'' — ничьи); session --id all: кэш только у них")
    args = ap.parse_args()
    if args.plan_selection is not None and (args.cmd != "clean" or not args.plan_id):
        ap.error("--plan-selection requires clean --plan-id")
    only = {s for s in args.only.split(",") if s}
    skip = {s for s in args.skip.split(",") if s}
    # Пункты «с согласия»: явный --ask или план «Глубже…» в DiskPulse — человек
    # видит их первыми в окне подтверждения и подтверждает планом с plan_id.
    ask = bool(args.ask or (args.trigger == "app" and args.deep))

    if args.cmd == "guard":
        guard()
        return
    if args.cmd == "sessions":
        if not args.dry_run:
            assert_config()
        sessions_command(scan=args.scan, dry_run=args.dry_run, as_json=args.json, show_all=args.all, agent=args.agent)
        return
    if args.cmd == "session":
        sid = args.id or args.session
        if not sid or not args.action:
            ap.error("session needs --id (или all) и --action cache|whole|keep|pin")
        try:
            result = session_action(sid, args.action, args.token, approve=args.approve and not args.dry_run,
                                    dry_run=args.dry_run, agent=args.agent)
        except Refused as exc:
            result = {"ok": False, "reason": str(exc)}
        print(json.dumps(result, ensure_ascii=False, indent=None if args.json else 1))
        return
    if args.cmd == "restore":
        sid = args.session or args.id
        if not sid:
            ap.error("restore needs --session ID")
        try:
            result = restore_session(sid, dry_run=args.dry_run)
        except Refused as exc:
            result = {"ok": False, "reason": str(exc)}
        print(json.dumps(result, ensure_ascii=False, indent=None if args.json else 1))
        return
    if args.cmd == "throttle":
        rep = throttle_tick(act=args.act)
        if args.json:
            print(json.dumps(rep, ensure_ascii=False, indent=1))
        else:
            print("\n".join(throttle_lines(rep)))
        return
    if args.cmd == "memory":
        if args.act:
            assert_config()
        sec = memory_tick(act=args.act, trigger=args.trigger or ("app" if args.json else "manual"))
        if args.json:
            print(json.dumps(sec if sec is not None else {"busy": True}, ensure_ascii=False, indent=1))
        else:
            print("\n".join(memory_lines(sec)))
        return
    if args.cmd == "discover":
        state = load_state()
        disc = discover(budget=args.budget or 60, interactive=True, prev=state.get("discovery"),
                        min_bytes=500 * MB)
        if args.json:
            print(json.dumps(disc, ensure_ascii=False, indent=1))
        else:
            print("\n".join(discovery_lines(disc, limit=12)) or "крупного неучтённого нет")
        return
    if args.cmd == "decisions":
        if args.scan:
            scan_decisions(free_bytes())
        pending = [x for x in load_decisions()["pending"] if x.get("expires", 0) > time.time()]
        if args.json:
            print(json.dumps(pending, ensure_ascii=False, indent=1))
        else:
            for x in pending:
                print(f"[{x['id']}] {x['title']} {x['short']} — {fmt(x['bytes'])}\n    {x['explain']}\n    {x['safe']}")
            if not pending:
                print("решений не ждёт ничего")
        return
    if args.cmd == "pressure":
        import pressure as _pressure
        sys.exit(_pressure.cli(sys.modules[__name__], args))
    if args.cmd == "crisis":
        sec = crisis_explain_section()
        print(json.dumps(sec, ensure_ascii=False, indent=1) if args.json else "\n".join(crisis_lines(sec)))
        return
    if args.cmd == "layers":
        res = None
        if args.refresh:
            # Из фона и из DiskPulse охраняемое macOS не читаем (как уборки с флагом containers)
            res = disk_layers(budget_s=args.budget or LAYERS_BUDGET,
                              interactive=not (args.background or args.trigger == "app"))
            if res is None and not args.quiet:
                print("слои уже считает другой процесс — показан последний замер", file=sys.stderr)
        if args.quiet:
            return
        res = res or layers_section()
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=1))
        else:
            print("\n".join(layers_lines(res) + capacity_lines(build_capacity_safe())))
        return
    if args.cmd == "space-options":
        rep = space_public(space_options())
        print(json.dumps(rep, ensure_ascii=False, indent=1) if args.json else "\n".join(space_lines(rep)))
        return
    if args.cmd == "space-apply":
        ids = [i.strip() for i in args.ids.split(",") if i.strip()]
        if not ids:
            ap.error("space-apply needs --ids a,b,c (из space-options)")
        res = space_apply(ids, plan_id=args.plan_id)
        print(json.dumps(res, ensure_ascii=False) if args.json else "\n".join(space_apply_lines(res)))
        return
    if args.cmd == "decide":
        if not args.id or args.approve == args.decline:
            ap.error("decide needs --id and exactly one of --approve / --decline")
        try:
            result = answer_decision(args.id, args.approve, by=args.by)
        except Refused as exc:
            result = {"ok": False, "reason": str(exc)}
        print(json.dumps(result, ensure_ascii=False))
        return
    if args.cmd == "history":
        rows = read_journal(days=args.days)
        if args.json:
            print(json.dumps(rows, ensure_ascii=False, indent=1))
        else:
            print("\n".join(journal_line(r) for r in rows) or f"за {args.days} дн. ничего не удалено")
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
                  budget=args.budget or 45, ask=ask)
        items = list(cache_items(ctx, args.cache_path)) if args.cache_path is not None else collect(ctx, only=only, skip=skip, quiet=args.json)
        if args.json:
            plan = plan_summary(ctx, items)
            plan["id"] = uuid.uuid4().hex
            # Stored only locally; the app echoes the opaque ID on execution.
            stored = dict(plan, identities=MEASURED_IDENTITIES, config=CFG,
                          request={"deep": bool(args.deep), "only": sorted(only), "skip": sorted(skip),
                                   "cache_paths": args.cache_path, "ask": ask})
            lock = Lock()
            if not lock.acquire():
                raise Refused(lock.error or "Уже идёт уборка; повторите проверку позже")
            if args.trigger == "app":
                try:   # прогрев проверок в фоне (maybe_warm_plan) — только когда кнопкой пользуются
                    with open(APP_PLAN_MARK, "a"):
                        pass
                    os.utime(APP_PLAN_MARK, None)
                except OSError:
                    pass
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
        # Не чаще раза в HOOK_MIN_GAP: сессии стартуют и кончаются пачками
        # (2026-10: 35 пустых полных проходов за два часа). При аварии — всегда.
        last = (load_state().get("last_clean") or {}).get("ts_epoch", 0)
        free = free_bytes()
        if time.time() - last < HOOK_MIN_GAP and free is not None and free >= EMERGENCY_GB * GB:
            if free < THRESHOLD_GB * GB:
                print(json.dumps({"systemMessage": f"свободно всего {fmt(free)} — посмотри `diskcare.py status`."},
                                 ensure_ascii=False))
            return
        budget = args.budget or 30   # таймаут хука в settings.json — 120 с, старт сессии ждёт
    elif args.cmd == "scheduled":
        throttle_safe()   # до блокировки уборки: чистка может идти минутами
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
        if args.auto_deep is None and args.auto_idle_build_cache is None and args.notify is None and args.notify_build_ready is None and not args.pin and not args.unpin:
            ap.error("configure needs --auto-deep, --auto-idle-build-cache, --notify, --pin or --unpin")
        lock = _flock(os.path.join(STATE_DIR, "config.lock"), blocking=True)
        if lock is None:
            raise Refused("Не удалось заблокировать настройки")
        with lock:
            cfg = load_config()
            if cfg.get("invalid"):
                raise Refused("Настройки повреждены")
            for key in ("auto_deep", "auto_idle_build_cache", "notify", "notify_build_ready"):
                value = getattr(args, key)
                if value is not None:
                    cfg[key] = value == "on"
            if args.pin or args.unpin:
                pins = list(cfg.get("pin") or [])
                if args.pin:
                    if pin_kind(args.pin)[0] is None:
                        raise Refused("pin: нужен абсолютный путь (или ~/...) либо id задачи")
                    if args.pin.strip() not in pins:
                        pins.append(args.pin.strip())
                if args.unpin:
                    pins = [p for p in pins if p != args.unpin.strip()]
                cfg["pin"] = pins
            if not _write_atomic(CONFIG, json.dumps(cfg, ensure_ascii=False)):
                raise Refused("Не удалось сохранить настройки")
        print(json.dumps(status_snapshot(), ensure_ascii=False))
        return
    if args.cmd == "terminate":
        if args.pid is None or not args.identity:
            ap.error("terminate needs --pid and --identity")
        terminate_orphan(args.pid, args.identity)
        print(json.dumps({"terminated": args.pid}))
        return
    if args.trigger == "app" and (not args.plan_id or args.plan_selection is None):
        raise Refused("Для очистки из приложения нужен план с выбранными пунктами")
    if args.ask and args.cmd == "clean" and not args.plan_id and not args.ask_path:
        raise Refused("clean --ask без плана DiskPulse — только с --ask-path: ровно то, что подтвердил человек")
    ASK_PATHS = {os.path.realpath(p) for p in args.ask_path} if args.ask_path else None
    approved_plan = None
    if args.plan_id:
        expected = {"deep": bool(args.deep), "only": sorted(only), "skip": sorted(skip),
                    "cache_paths": args.cache_path, "ask": ask}
        approved_plan = consume_plan(args.plan_id, expected, args.plan_selection)
    trigger = args.trigger or ("manual" if args.cmd == "clean" else args.cmd)
    mode = "app" if trigger == "app" else args.cmd
    ctx, results, free_after, status = run_clean(
        load_state(), trigger, mode, deep=args.deep, emergency=args.emergency,
        budget=budget, only=only, skip=skip, quiet=quiet, cache_paths=args.cache_path,
        approved_plan=approved_plan, ask=ask and args.cmd == "clean")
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
    no_cloud_downloads()   # до любого git/du: движок не качает файлы из iCloud
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception as exc:
        if mode in ("hook", "watch", "guard"):
            sys.exit(0)   # хук не имеет права уронить сессию, watch — засорять launchd
        raise
    sys.exit(0)
