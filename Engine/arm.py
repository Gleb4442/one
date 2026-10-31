#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ARM, the Agent Resource Manager in DiskPulse.

It decides when heavy development work (builds, tests, dependency installs,
simulators) may start, so that parallel agents finish more tasks per hour
instead of fighting over CPU, RAM, swap and disk.

Design (docs/ARCHITECTURE_GAP_ANALYSIS.md section 3): there is no daemon.
Every decision is made when work asks to start, under a short flock:
  * a lease is a JSON file plus a flock held by the `arm run` process. The
    kernel drops the flock when that process dies, so leases never go stale,
    even after a crash or a reboot;
  * a queue ticket is a JSON file with the waiter's pid. Dead pids are ignored;
  * a hook reservation is a lease that has an expiry instead of a holder, which
    covers the gap until the build shows up in `ps`.
Work that ARM did not start (Xcode GUI, a terminal) is observed through `ps`
and counted, but never throttled, stopped or killed.

Nothing here uses an LLM, the network or root. Standard library only, Python 3.9.
Any internal error fails open: the command runs and the error is logged.
"""
import ctypes
import fcntl
import json
import os
import random
import re
import signal
import subprocess
import sys
import time
import uuid

_HERE = os.path.dirname(os.path.realpath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
import cmdclass  # noqa: E402

V = 1
GB = 1024 ** 3
HOME = os.path.realpath(os.path.expanduser("~"))
STATE_DIR = os.path.realpath(os.path.expanduser(
    os.environ.get("DISKCARE_STATE_DIR") or os.path.join(HOME, "Library/Application Support/diskcare")))
ARM_DIR = os.path.join(STATE_DIR, "arm")
LEASES = os.path.join(ARM_DIR, "leases")
QUEUE = os.path.join(ARM_DIR, "queue")
SESSIONS = os.path.join(ARM_DIR, "sessions")
SCHED_LOCK = os.path.join(ARM_DIR, "sched.lock")
OBSERVED_CACHE = os.path.join(ARM_DIR, "observed.json")
ADAPTIVE_FILE = os.path.join(ARM_DIR, "adaptive.json")
TASK_LOG = os.path.join(ARM_DIR, "tasks.jsonl")
ERROR_LOG = os.path.join(ARM_DIR, "errors.log")
BYPASS_FILE = os.path.join(ARM_DIR, "BYPASS")
CONFIG_FILE = os.path.join(STATE_DIR, "arm.json")
ENGINE_CONFIG = os.path.join(STATE_DIR, "config.json")
DATA_VOLUME = os.environ.get("ARM_DATA_VOLUME") or "/System/Volumes/Data"

TASK_LOG_MAX = 1024 * 1024        # then rotated to tasks.jsonl.1 (one old copy)
ERROR_LOG_MAX = 256 * 1024
RESERVATION_TTL = 45              # s: hook grant until the process shows up in ps
RESERVATION_KEEP = 6 * 3600       # s: an unanswered reservation file is dropped after this
OBSERVED_TTL = 2.0                # s: waiters share one ps scan
SCHED_LOCK_WAIT = 10.0
TICKET_STALE = 30.0               # s without a waiter heartbeat: skipped for queue order            # s: longer means a bug, so fail open
EX_TEMPFAIL = 75                  # exit code for rejected or cancelled `arm run`


def _hw():
    ncpu = os.cpu_count() or 4
    mem = _sysctl("hw.memsize", ctypes.c_uint64) or 16 * GB
    return ncpu, mem


def default_config():
    """Conservative defaults scaled to the machine: about one compile per 8 GB
    of RAM and per 4 cores (two on a 10-core, 16 GB M4), the same number the
    guard already allowed in parallel (MAX_PARALLEL_BUILDS = 2)."""
    ncpu, mem = _hw()
    mem_gb = mem / GB
    compile_n = max(1, min(4, ncpu // 4, int(mem_gb // 8)))
    return {
        "v": V,
        "enabled": True,
        "max_wait_s": 1800,           # arm run: longest wait in the queue
        "hook_max_wait_s": 540,       # PreToolUse hook (Claude's default hook timeout is 600 s)
        "on_timeout": "run",          # run | fail: what to do when the wait runs out
        "reserve_cores": 2,           # left for macOS and the agents themselves
        "aging_s": 300,               # +1 priority per 5 minutes of waiting
        "poll_s": 1.0,
        "guard_gb": None,             # None: take guard_gb from the engine config (5 GB)
        "adaptive": {"enabled": True, "eval_s": 120, "window_s": 1800, "up_cooldown_s": 900,
                     "down_cooldown_s": 300, "freeze_s": 1800, "demand_wait_s": 30},
        "pools": {
            "compile": {"limit": compile_n, "min": 1, "max": max(compile_n, min(6, ncpu // 2)),
                        "cpu": True, "mem": True, "disk": True, "mem_gb": 3},
            "install": {"limit": 2, "min": 1, "max": 4, "cpu": False, "mem": False, "disk": True, "mem_gb": 1},
            # Simulators are long-lived: they count against their own pool, but never make a
            # build wait for them to finish (they will not), see decide().
            "sim": {"limit": max(1, min(3, int(mem_gb // 8))), "min": 1, "max": 4,
                    "cpu": False, "mem": True, "disk": True, "mem_gb": 2, "long_lived": True},
            # Unknown work: as many as there are cores left for it. Measured (IMPLEMENTATION_REPORT):
            # capping single-threaded CPU work at ncpu/2 cost 43% throughput with no gain.
            "default": {"limit": max(2, ncpu - 2), "min": 1, "max": 2 * ncpu, "cpu": True, "mem": False,
                        "disk": False, "mem_gb": 0},
        },
        "classes": {
            "build": {"pool": "compile", "priority": 0},
            "test": {"pool": "compile", "priority": 0},
            "install": {"pool": "install", "priority": 0},
            "sim": {"pool": "sim", "priority": 0},
            "default": {"pool": "default", "priority": 0},
        },
    }


def _merge(base, over):
    out = dict(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config():
    """arm.json is optional. If it is broken, ARM uses the defaults and says so;
    a broken config must never block a build."""
    cfg = default_config()
    problems = []
    try:
        with open(CONFIG_FILE, encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            raise ValueError("arm.json must be an object")
        cfg = _merge(cfg, data)
        for name, cls in cfg["classes"].items():
            if not isinstance(cls, dict) or cls.get("pool") not in cfg["pools"]:
                raise ValueError(f"class {name}: unknown pool")
        for name, pool in cfg["pools"].items():
            lim, lo, hi = pool.get("limit"), pool.get("min", 1), pool.get("max", pool.get("limit"))
            if not all(isinstance(x, int) and not isinstance(x, bool) and x >= 1 for x in (lim, lo, hi)) \
                    or not lo <= lim <= hi:
                raise ValueError(f"pool {name}: need integers 1 <= min <= limit <= max")
        if cfg.get("on_timeout") not in ("run", "fail"):
            raise ValueError("on_timeout must be run or fail")
    except FileNotFoundError:
        pass
    except (OSError, ValueError, TypeError, KeyError) as exc:
        problems.append(f"arm.json ignored: {exc}")
        cfg = default_config()
    if cfg.get("guard_gb") is None:
        cfg["guard_gb"] = 5
        try:
            with open(ENGINE_CONFIG, encoding="utf-8") as fh:
                g = json.load(fh).get("guard_gb")
            if isinstance(g, (int, float)) and not isinstance(g, bool) and g >= 0:
                cfg["guard_gb"] = g
        except (OSError, ValueError, AttributeError):
            pass
    cfg["problems"] = problems
    return cfg


# --- small utilities -------------------------------------------------------

def _ensure_dirs():
    for d in (ARM_DIR, LEASES, QUEUE, SESSIONS):
        os.makedirs(d, mode=0o700, exist_ok=True)


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _write_json(path, data):
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False)
    os.replace(tmp, path)


def _unlink(*paths):
    for p in paths:
        try:
            os.unlink(p)
        except OSError:
            pass


def _pid_alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _append_capped(path, line, cap):
    try:
        if os.path.getsize(path) > cap:
            os.replace(path, path + ".1")
    except OSError:
        pass
    try:
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, (line + "\n").encode("utf-8"))
        finally:
            os.close(fd)
    except OSError:
        pass


def log_error(where, exc):
    try:
        _ensure_dirs()
        _append_capped(ERROR_LOG, f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {where}: {exc!r}", ERROR_LOG_MAX)
    except Exception:
        pass


def _label(argv):
    """Short label of a command for logs: the program and the first word only.
    Arguments can hold tokens or paths, so they are never stored."""
    if not argv:
        return ""
    words = [os.path.basename(argv[0])]
    if len(argv) > 1 and re.match(r"^[a-z][a-z0-9-]{0,30}$", argv[1]):
        words.append(argv[1])
    return " ".join(words)


def bypassed():
    return os.environ.get("ARM_BYPASS") == "1" or os.path.exists(BYPASS_FILE)


# --- A. Resource monitor ---------------------------------------------------
#
# All of it is sysctl / Mach host statistics / libnotify through ctypes. One
# snapshot takes about 0.3 ms, starts no processes and writes nothing. Only the
# observed-process count runs `ps` (shared between waiters for OBSERVED_TTL).

try:
    _libc = ctypes.CDLL("/usr/lib/libSystem.dylib")
except OSError:   # not macOS: the snapshot degrades to os.getloadavg/statvfs
    _libc = None


def _sysctl(name, ctype=ctypes.c_int):
    if _libc is None:
        return None
    v = ctype()
    size = ctypes.c_size_t(ctypes.sizeof(v))
    if _libc.sysctlbyname(name.encode(), ctypes.byref(v), ctypes.byref(size), None, 0) != 0:
        return None
    return v.value


class _XswUsage(ctypes.Structure):
    _fields_ = [("total", ctypes.c_uint64), ("avail", ctypes.c_uint64), ("used", ctypes.c_uint64),
                ("pagesize", ctypes.c_uint32), ("encrypted", ctypes.c_bool)]


class _VmStats64(ctypes.Structure):
    _fields_ = [("free_count", ctypes.c_uint32), ("active_count", ctypes.c_uint32),
                ("inactive_count", ctypes.c_uint32), ("wire_count", ctypes.c_uint32),
                ("zero_fill_count", ctypes.c_uint64), ("reactivations", ctypes.c_uint64),
                ("pageins", ctypes.c_uint64), ("pageouts", ctypes.c_uint64),
                ("faults", ctypes.c_uint64), ("cow_faults", ctypes.c_uint64),
                ("lookups", ctypes.c_uint64), ("hits", ctypes.c_uint64),
                ("purges", ctypes.c_uint64), ("purgeable_count", ctypes.c_uint32),
                ("speculative_count", ctypes.c_uint32), ("decompressions", ctypes.c_uint64),
                ("compressions", ctypes.c_uint64), ("swapins", ctypes.c_uint64),
                ("swapouts", ctypes.c_uint64), ("compressor_page_count", ctypes.c_uint32),
                ("throttled_count", ctypes.c_uint32), ("external_page_count", ctypes.c_uint32),
                ("internal_page_count", ctypes.c_uint32),
                ("total_uncompressed_pages_in_compressor", ctypes.c_uint64)]


THERMAL_NAMES = {0: "nominal", 1: "moderate", 2: "heavy", 3: "trapping", 4: "sleeping"}
_thermal_token = None


def _thermal_level():
    """OSThermalPressureLevel from libnotify (no process, no permission)."""
    global _thermal_token
    if _libc is None:
        return None
    try:
        if _thermal_token is None:
            tok = ctypes.c_int()
            if _libc.notify_register_check(b"com.apple.system.thermalpressurelevel", ctypes.byref(tok)) != 0:
                return None
            _thermal_token = tok
        state = ctypes.c_uint64()
        if _libc.notify_get_state(_thermal_token, ctypes.byref(state)) != 0:
            return None
        return int(state.value)
    except Exception:
        return None


def _vm_stats():
    if _libc is None:
        return None
    try:
        host = _libc.mach_host_self
        host.restype = ctypes.c_uint
        st = _VmStats64()
        count = ctypes.c_uint(ctypes.sizeof(st) // 4)
        if _libc.host_statistics64(host(), 4, ctypes.byref(st), ctypes.byref(count)) != 0:   # HOST_VM_INFO64
            return None
        return st
    except Exception:
        return None


def _cpu_ticks():
    if _libc is None:
        return None
    try:
        host = _libc.mach_host_self
        host.restype = ctypes.c_uint
        arr = (ctypes.c_uint * 4)()
        count = ctypes.c_uint(4)
        if _libc.host_statistics(host(), 3, arr, ctypes.byref(count)) != 0:   # HOST_CPU_LOAD_INFO
            return None
        return list(arr)   # user, system, idle, nice
    except Exception:
        return None


def volume_of(path):
    """Mount point of the volume that holds path, or None if the path is gone."""
    try:
        p = os.path.realpath(path)
        dev = os.stat(p).st_dev
    except OSError:
        return None
    while p != "/":
        parent = os.path.dirname(p)
        try:
            if os.stat(parent).st_dev != dev:
                return p
        except OSError:
            return p
        p = parent
    return "/"


def _volume_info(path):
    try:
        s = os.statvfs(path)
        return {"path": path, "free": s.f_bavail * s.f_frsize, "total": s.f_blocks * s.f_frsize}
    except OSError:
        return None


def volumes():
    """The internal Data volume plus every user-visible mounted volume in /Volumes."""
    out = []
    internal = _volume_info(DATA_VOLUME)
    if internal:
        internal["internal"] = True
        out.append(internal)
    try:
        names = sorted(os.listdir("/Volumes"))
    except OSError:
        names = []
    data_dev = None
    try:
        data_dev = os.stat(DATA_VOLUME).st_dev
    except OSError:
        pass
    for name in names:
        p = os.path.join("/Volumes", name)
        try:
            if not os.path.ismount(p) or os.stat(p).st_dev in (data_dev, os.stat("/").st_dev):
                continue
        except OSError:
            continue
        info = _volume_info(p)
        if info:
            info["internal"] = False
            out.append(info)
    return out


def snapshot(with_volumes=True):
    """Read-only system snapshot (contract v1, see IMPLEMENTATION_PLAN.md)."""
    ncpu, memsize = _hw()
    try:
        load1, load5, _ = os.getloadavg()
    except OSError:
        load1 = load5 = None
    swap = {"used": None, "total": None}
    if _libc is not None:
        x = _XswUsage()
        size = ctypes.c_size_t(ctypes.sizeof(x))
        if _libc.sysctlbyname(b"vm.swapusage", ctypes.byref(x), ctypes.byref(size), None, 0) == 0:
            swap = {"used": int(x.used), "total": int(x.total)}
    vm = _vm_stats()
    page = 16384 if (os.uname().machine == "arm64") else 4096
    page = _sysctl("hw.pagesize", ctypes.c_uint64) or page
    mem = {"total": memsize, "pressure_level": _sysctl("kern.memorystatus_vm_pressure_level"),
           "free_pct": _sysctl("kern.memorystatus_level"), "swap_used": swap["used"],
           "swap_total": swap["total"]}
    if vm is not None:
        mem.update(
            available=(vm.free_count + vm.inactive_count + vm.speculative_count + vm.purgeable_count) * page,
            compressed=vm.compressor_page_count * page,
            swapins=int(vm.swapins), swapouts=int(vm.swapouts))
    level = _thermal_level()
    snap = {"v": V, "ts": round(time.time(), 3),
            "cpu": {"ncpu": ncpu, "load1": load1, "load5": load5, "ticks": _cpu_ticks()},
            "mem": mem,
            "thermal": {"level": level, "name": THERMAL_NAMES.get(level, "unknown")}}
    if with_volumes:
        snap["volumes"] = volumes()
    return snap


def _swap_frac(snap):
    m = snap.get("mem") or {}
    if m.get("swap_total"):
        return (m.get("swap_used") or 0) / m["swap_total"]
    return 0.0


# --- observed (unmanaged) heavy work -----------------------------------------

OBSERVED_RX = {
    "compile": re.compile(r"(^|/)(xcodebuild|swift-build|swift-test)(\s|$)|(^|/)cargo (build|test)\b"
                          r"|(^|/)gradlew?(\s|$)"),
    "install": re.compile(r"(^|/)(npm|pnpm|yarn|bun) (i|install|ci|add)(\s|$)|(^|/)pod install\b"
                          r"|(^|/)brew (install|upgrade)\b"),
    "sim": re.compile(r"(^|/)launchd_sim(\s|$)"),
}
_ETIME_RX = re.compile(r"^(?:(\d+)-)?(?:(\d+):)?(\d+):(\d+)$")


def _etime(s):
    m = _ETIME_RX.match(s.strip())
    if not m:
        return None
    d, h, mi, se = (int(x) if x else 0 for x in m.groups())
    return ((d * 24 + h) * 60 + mi) * 60 + se


def ps_table():
    """[(pid, ppid, age_s, command)] of this user's processes, or None."""
    try:
        out = subprocess.run(["ps", "-U", str(os.getuid()), "-o", "pid=,ppid=,etime=,command="],
                             capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    rows = []
    for line in out.splitlines():
        parts = line.split(None, 3)
        if len(parts) < 4:
            continue
        try:
            rows.append((int(parts[0]), int(parts[1]), _etime(parts[2]) or 0, parts[3]))
        except ValueError:
            continue
    return rows


def observe(rows, managed_pids=()):
    """Heavy processes per pool that ARM did not start: {pool: [(pid, age_s)]}.
    Processes inside a managed task's tree, and children of another match in the
    same pool (xcodebuild under xcodebuild), are not counted twice."""
    by_pid = {r[0]: r for r in rows}
    managed = set(managed_pids)

    def ancestors(pid):
        seen = 0
        while pid in by_pid and seen < 64:
            pid = by_pid[pid][1]
            seen += 1
            if pid <= 1:
                return
            yield pid

    out = {}
    for pool, rx in OBSERVED_RX.items():
        hits = {r[0] for r in rows if rx.search(r[3])}
        keep = []
        for pid in hits:
            chain = set(ancestors(pid))
            if pid in managed or chain & managed or chain & hits:
                continue
            keep.append((pid, by_pid[pid][2]))
        out[pool] = sorted(keep)
    return out


def observed(managed_pids=(), fresh=False):
    """observe() with a short shared cache so that waiters do not all run ps."""
    now = time.time()
    if not fresh:
        cached = _read_json(OBSERVED_CACHE)
        if cached and now - cached.get("ts", 0) < OBSERVED_TTL and \
                cached.get("managed") == sorted(managed_pids):
            return {k: [tuple(x) for x in v] for k, v in cached["pools"].items()}
    rows = ps_table()
    if rows is None:
        return None
    pools = observe(rows, managed_pids)
    try:
        _write_json(OBSERVED_CACHE, {"ts": now, "managed": sorted(managed_pids), "pools": pools})
    except OSError:
        pass
    return pools


# --- leases, tickets, sessions ----------------------------------------------

class SchedLock:
    """Short global lock around "read the queue, decide, write the lease"."""

    def __init__(self, wait=SCHED_LOCK_WAIT):
        self.wait = wait
        self.fd = None

    def __enter__(self):
        _ensure_dirs()
        self.fd = os.open(SCHED_LOCK, os.O_RDWR | os.O_CREAT, 0o600)
        deadline = time.monotonic() + self.wait
        while True:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except BlockingIOError:
                if time.monotonic() > deadline:
                    os.close(self.fd)
                    self.fd = None
                    raise TimeoutError("ARM scheduler lock is busy")
                time.sleep(0.02)

    def __exit__(self, *exc):
        if self.fd is not None:
            os.close(self.fd)   # closing drops the flock
            self.fd = None


def _lease_alive(lease_path, now):
    """True if the lease is held, False if it is stale (files removed)."""
    data = _read_json(lease_path)
    if data is None:
        try:
            if now - os.stat(lease_path).st_mtime < 5:
                return True   # being written right now
        except OSError:
            return False
        _unlink(lease_path)
        return False
    if data.get("expires") is not None:   # hook reservation
        if now - data.get("started", now) > RESERVATION_KEEP:
            _unlink(lease_path)
        return now < data["expires"]
    lock_path = lease_path[:-5] + ".lock"
    try:
        fd = os.open(lock_path, os.O_RDWR)
    except OSError:
        _unlink(lease_path)
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)   # if we got the flock, closing releases it again
    _unlink(lease_path, lock_path)
    return False


def leases(now=None, include_expired=False, base=None):
    """Live leases (managed and reservations). Stale ones are removed on the way."""
    now = now or time.time()
    out = []
    folder = os.path.join(base, "leases") if base else LEASES
    try:
        names = os.listdir(folder)
    except OSError:
        return out
    for name in sorted(names):
        if not name.endswith(".json"):
            continue
        path = os.path.join(folder, name)
        alive = _lease_alive(path, now)
        data = _read_json(path)
        if data is None:
            continue
        if alive or (include_expired and data.get("expires") is not None):
            data["alive"] = alive
            out.append(data)
    return out


def tickets(now=None):
    now = now or time.time()
    out = []
    try:
        names = os.listdir(QUEUE)
    except OSError:
        return out
    for name in sorted(names):
        if not name.endswith(".json"):
            continue
        path = os.path.join(QUEUE, name)
        data = _read_json(path)
        if data is None:
            try:
                if now - os.stat(path).st_mtime > 5:
                    _unlink(path)
            except OSError:
                pass
            continue
        if not _pid_alive(data.get("pid")):
            _unlink(path)
            continue
        try:
            if now - os.stat(path).st_mtime > TICKET_STALE:
                continue   # waiter is stopped (Ctrl-Z) or hung: skip it, do not block others
        except OSError:
            continue
        out.append(data)
    return out


def sessions(now=None, base=None):
    """Registered agent sessions that are still alive (pid alive, heartbeat within ttl)."""
    now = now or time.time()
    out = []
    folder = os.path.join(base, "sessions") if base else SESSIONS
    try:
        names = os.listdir(folder)
    except OSError:
        return out
    for name in sorted(names):
        path = os.path.join(folder, name)
        data = _read_json(path)
        if data is None:
            continue
        dead = now - data.get("beat", 0) > data.get("ttl", 3600)
        if data.get("pid") and not _pid_alive(data["pid"]):
            dead = True
        if dead:
            _unlink(path)
            continue
        out.append(data)
    return out


def _too_broad(path):
    """Roots that would make the cleanup engine keep everything (home, ~/Developer)."""
    p = os.path.realpath(path)
    if p == "/" or HOME == p or HOME.startswith(p + "/"):
        return True
    if p.startswith(HOME + "/"):
        return len(p[len(HOME) + 1:].split("/")) < 2
    return len([x for x in p.split("/") if x]) < 3


def active_paths(now=None, state_dir=None):
    """Folders the cleanup engine must treat as busy: the cwd and declared paths of
    live managed tasks, recent hook grants (until PostToolUse or 2 h) and
    registered sessions. Roots that are too broad are left out (see _too_broad)."""
    now = now or time.time()
    base = os.path.join(os.path.realpath(state_dir), "arm") if state_dir else None
    roots = set()
    for lease in leases(now, include_expired=True, base=base):
        if lease.get("expires") is not None and not lease.get("alive") and now - lease.get("started", 0) > 7200:
            continue
        for p in [lease.get("cwd")] + list(lease.get("paths") or []):
            if isinstance(p, str) and os.path.isabs(p) and not _too_broad(p):
                roots.add(os.path.realpath(p))
    for s in sessions(now, base=base):
        for p in [s.get("cwd")] + list(s.get("paths") or []):
            if isinstance(p, str) and os.path.isabs(p) and not _too_broad(p):
                roots.add(os.path.realpath(p))
    return sorted(roots)


# --- B. Policy engine ----------------------------------------------------------

GRANTED, QUEUED, REJECTED = "granted", "queued", "rejected"


def pool_of(cfg, cls):
    c = cfg["classes"].get(cls) or cfg["classes"]["default"]
    return c["pool"]


def effective_limit(cfg, pool, snap, adaptive_state=None):
    p = cfg["pools"][pool]
    limit = p["limit"]
    if cfg.get("adaptive", {}).get("enabled") and adaptive_state:
        limit = adaptive_state.get("pools", {}).get(pool, {}).get("limit", limit)
        limit = max(p.get("min", 1), min(p.get("max", limit), limit))
    level = (snap.get("thermal") or {}).get("level")
    if p.get("cpu") and isinstance(level, int) and level >= 2:
        limit = 1   # thermal pressure heavy or worse: one CPU-heavy task per pool
    return limit


def occupancy(cfg, pool, live_leases, obs, now):
    """How many tasks of this pool are running: managed leases + reservations not yet
    matched by a process in ps + observed processes."""
    managed = [l for l in live_leases if l.get("pool") == pool and l.get("expires") is None]
    reservations = sorted((l for l in live_leases if l.get("pool") == pool and l.get("expires") is not None),
                          key=lambda l: l.get("started", 0))
    seen = list((obs or {}).get(pool, []))
    # A reservation is "claimed" by an observed process that started after it.
    starts = sorted(now - age for _pid, age in seen)
    unclaimed = 0
    for r in reservations:
        t0 = r.get("started", now) - 2
        hit = next((i for i, s in enumerate(starts) if s >= t0), None)
        if hit is None:
            unclaimed += 1
        else:
            starts.pop(hit)
    return {"managed": len(managed), "reserved": unclaimed, "observed": len(seen),
            "total": len(managed) + unclaimed + len(seen)}


def disk_check(cfg, cwd, snap):
    """REJECTED reason when the internal disk, or the volume the task runs on, is
    below guard_gb (the guard's rule), else None. A missing volume is rejected too."""
    limit = float(cfg.get("guard_gb") or 0) * GB
    if cwd and not os.path.exists(cwd):
        return f"the task folder is unavailable (unplugged volume?): {cwd}"
    if limit <= 0:
        return None
    vols = {v["path"]: v for v in snap.get("volumes") or []}
    checks = [vols.get(DATA_VOLUME) or _volume_info(DATA_VOLUME)]
    mount = volume_of(cwd) if cwd else None
    if mount and mount not in ("/", DATA_VOLUME) and mount.startswith("/Volumes/"):
        checks.append(vols.get(mount) or _volume_info(mount))
    for v in checks:
        if v and v["free"] < limit:
            return (f"only {v['free'] / GB:.1f} GB free on {v['path']} (below {limit / GB:g} GB): "
                    f"a heavy task now would take the last space from every build and session")
    return None


def decide(cfg, cls, snap, live_leases, obs, cwd=None, now=None, adaptive_state=None):
    """GRANTED / QUEUED / REJECTED for one task. Pure function of its inputs."""
    now = now or time.time()
    pool = pool_of(cfg, cls)
    p = cfg["pools"][pool]
    limit = effective_limit(cfg, pool, snap, adaptive_state)
    occ = occupancy(cfg, pool, live_leases, obs, now)
    base = {"class": cls, "pool": pool, "limit": limit, "running": occ}

    if p.get("disk"):
        why = disk_check(cfg, cwd, snap)
        if why:
            return dict(base, decision=REJECTED, reason=why)
    elif cwd and not os.path.exists(cwd):
        return dict(base, decision=REJECTED, reason=f"the task folder is unavailable: {cwd}")

    # Only work that will finish counts here: waiting for a booted simulator (or other
    # long-lived pool) to end would just stall the queue until max_wait.
    heavy_running = sum(occupancy(cfg, name, live_leases, obs, now)["total"]
                        for name, q in cfg["pools"].items()
                        if (q.get("cpu") or q.get("mem")) and not q.get("long_lived"))
    if occ["total"] == 0 and heavy_running == 0:
        return dict(base, decision=GRANTED, reason="nothing heavy is running")
    if occ["total"] >= limit:
        return dict(base, decision=QUEUED, reason=f"{occ['total']} of {limit} {pool} slots busy")

    m = snap.get("mem") or {}
    if p.get("mem") and heavy_running > 0:
        pressure = m.get("pressure_level") or 0
        avail = m.get("available")
        if pressure >= 2:
            return dict(base, decision=QUEUED, reason="memory pressure (kernel level warn or worse)")
        if avail is not None and avail < p.get("mem_gb", 0) * GB and _swap_frac(snap) >= 0.75:
            return dict(base, decision=QUEUED,
                        reason=f"only {avail / GB:.1f} GB memory available and swap is "
                               f"{_swap_frac(snap) * 100:.0f}% full")
    c = snap.get("cpu") or {}
    if p.get("cpu") and occ["total"] > 0 and c.get("load1") is not None:
        room = (c.get("ncpu") or 1) - cfg.get("reserve_cores", 2)
        if c["load1"] > max(1, room):
            return dict(base, decision=QUEUED,
                        reason=f"CPU busy (load {c['load1']:.1f} on {c.get('ncpu')} cores)")
    return dict(base, decision=GRANTED, reason="capacity available")


# --- C. Scheduler ----------------------------------------------------------------

def _effective_priority(cfg, t, now):
    return t.get("priority", 0) + (now - t.get("enqueued", now)) / max(1, cfg.get("aging_s", 300))


def queue_head(cfg, pool, all_tickets, now):
    mine = [t for t in all_tickets if t.get("pool") == pool]
    if not mine:
        return None
    return sorted(mine, key=lambda t: (-_effective_priority(cfg, t, now), t.get("enqueued", 0), t["id"]))[0]


def load_adaptive():
    return _read_json(ADAPTIVE_FILE) or {"pools": {}}


class Lease:
    """A granted managed task. Holding the object holds the flock."""

    def __init__(self, data, fd):
        self.data = data
        self.fd = fd
        self.path = os.path.join(LEASES, data["id"] + ".json")

    def update(self, **kw):
        self.data.update(kw)
        try:
            _write_json(self.path, self.data)
        except OSError:
            pass

    def release(self):
        _unlink(self.path, self.path[:-5] + ".lock")
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None


def _grant_lease(cfg, ticket, decision, reservation_ttl=None, extra=None):
    """Write the lease (under SchedLock). Managed: flock on <id>.lock held by us."""
    data = {"v": V, "id": ticket["id"], "class": ticket["class"], "pool": decision["pool"],
            "priority": ticket.get("priority", 0), "pid": os.getpid(), "cwd": ticket.get("cwd"),
            "paths": ticket.get("paths") or [], "label": ticket.get("label", ""),
            "source": ticket.get("source", "run"), "enqueued": ticket.get("enqueued"),
            "started": time.time()}
    data.update(extra or {})
    fd = None
    if reservation_ttl is not None:
        data["expires"] = data["started"] + reservation_ttl
    else:
        fd = os.open(os.path.join(LEASES, ticket["id"] + ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    _write_json(os.path.join(LEASES, ticket["id"] + ".json"), data)
    return Lease(data, fd)


def acquire(cfg, cls, cwd=None, label="", priority=None, paths=None, source="run", max_wait=None,
            reservation_ttl=None, extra=None, on_wait=None, sleep=time.sleep, task_id=None):
    """Wait for permission to start a task of class cls.

    Returns (outcome, lease_or_None, decision, info). outcome is one of
    granted | rejected | timeout | cancelled | bypass. Never raises for policy
    reasons; the caller decides what to do on timeout (cfg on_timeout)."""
    t_cpu0, t0 = time.process_time(), time.time()
    if bypassed():
        return "bypass", None, {"decision": GRANTED, "reason": "ARM bypass is on"}, {"wait_s": 0.0}
    _ensure_dirs()
    pool = pool_of(cfg, cls)
    cls_cfg = cfg["classes"].get(cls) or cfg["classes"]["default"]
    ticket = {"v": V, "id": task_id or uuid.uuid4().hex[:12], "class": cls if cls in cfg["classes"] else "default",
              "pool": pool, "priority": cls_cfg.get("priority", 0) if priority is None else priority,
              "pid": os.getpid(), "cwd": cwd, "paths": paths or [], "label": label, "source": source,
              "enqueued": t0}
    tpath = os.path.join(QUEUE, ticket["id"] + ".json")
    _write_json(tpath, ticket)
    max_wait = cfg.get("max_wait_s", 1800) if max_wait is None else max_wait
    deadline = t0 + max_wait
    poll = float(cfg.get("poll_s", 1.0))
    last = None
    try:
        while True:
            if not os.path.exists(tpath):
                return "cancelled", None, {"decision": REJECTED, "reason": "cancelled"}, \
                    _info(t0, t_cpu0)
            now = time.time()
            try:
                os.utime(tpath, None)   # heartbeat: a stopped waiter must not block the queue
            except OSError:
                pass
            with SchedLock():
                live = leases(now)
                waiting = tickets(now)
                head = queue_head(cfg, pool, waiting, now)
                if head is not None and head["id"] != ticket["id"]:
                    ahead = sum(1 for t in waiting if t.get("pool") == pool and t["id"] != ticket["id"]
                                and _effective_priority(cfg, t, now) >= _effective_priority(cfg, ticket, now))
                    d = {"decision": QUEUED, "pool": pool, "class": ticket["class"],
                         "reason": f"{ahead} task(s) ahead in the {pool} queue"}
                else:
                    snap = snapshot()
                    managed = [l.get("child_pid") for l in live if l.get("child_pid")]
                    obs = observed(managed)
                    d = decide(cfg, ticket["class"], snap, live, obs, cwd=cwd, now=now,
                               adaptive_state=load_adaptive())
                    if obs is None and d["decision"] == QUEUED:
                        d = dict(d, decision=GRANTED, reason="ps unavailable: failing open")
                    if d["decision"] == GRANTED:
                        info = _info(t0, t_cpu0)
                        lease = _grant_lease(cfg, ticket, d, reservation_ttl,
                                             dict(extra or {}, snap0=_brief(snap), wait_s=info["wait_s"],
                                                  sched_cpu_s=info["sched_cpu_s"]))
                        _unlink(tpath)
                        return "granted", lease, d, info
                    if d["decision"] == REJECTED:
                        _unlink(tpath)
                        return "rejected", None, d, _info(t0, t_cpu0)
            if on_wait and (last is None or last.get("reason") != d.get("reason")):
                on_wait(d, now - t0)
            last = d
            if now >= deadline:
                _unlink(tpath)
                return "timeout", None, d, _info(t0, t_cpu0)
            # Back off to 3 s while waiting long; jitter so waiters don't align.
            step = min(3.0, poll * (1 + (now - t0) / 60.0)) * random.uniform(0.8, 1.2)
            sleep(max(0.05, min(step, deadline - now)))
    except BaseException:
        _unlink(tpath)
        raise


def _info(t0, cpu0):
    return {"wait_s": round(time.time() - t0, 3), "sched_cpu_s": round(time.process_time() - cpu0, 4)}


def _brief(snap):
    m, c = snap.get("mem") or {}, snap.get("cpu") or {}
    vols = snap.get("volumes") or []
    internal = next((v for v in vols if v.get("internal")), None)
    return {"pressure": m.get("pressure_level"), "free_pct": m.get("free_pct"),
            "swap_used": m.get("swap_used"), "swap_frac": round(_swap_frac(snap), 3),
            "swapouts": m.get("swapouts"), "load1": c.get("load1"),
            "thermal": (snap.get("thermal") or {}).get("level"),
            "disk_free": internal["free"] if internal else None}


# --- F. Telemetry -----------------------------------------------------------------

def record_task(rec):
    """One line per finished task. Commands are reduced to a label (_label)."""
    rec = dict(rec, v=V)
    try:
        _ensure_dirs()
        _append_capped(TASK_LOG, json.dumps(rec, ensure_ascii=False), TASK_LOG_MAX)
    except Exception as exc:
        log_error("record_task", exc)


def read_tasks(since=0.0):
    out = []
    for path in (TASK_LOG + ".1", TASK_LOG):
        try:
            with open(path, encoding="utf-8") as fh:
                for line in fh:
                    try:
                        r = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(r, dict) and r.get("ended", 0) >= since:
                        out.append(r)
        except OSError:
            continue
    return out


def _pct(values, q):
    if not values:
        return None
    s = sorted(values)
    k = (len(s) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(s) - 1)
    return round(s[lo] + (s[hi] - s[lo]) * (k - lo), 3)


def metrics(hours=24.0, now=None, records=None):
    now = now or time.time()
    since = now - hours * 3600
    recs = records if records is not None else read_tasks(since)
    recs = [r for r in recs if r.get("ended", 0) >= since]

    def summary(rs):
        ok = [r for r in rs if r.get("outcome") == "ok"]
        failed = [r for r in rs if r.get("outcome") == "fail"]
        span_h = hours
        if rs:
            first = min(r.get("enqueued") or r.get("started") or r["ended"] for r in rs)
            span_h = max(1 / 60, min(hours, (now - first) / 3600))
        return {"tasks": len(rs), "ok": len(ok), "failed": len(failed),
                "failure_rate": round(len(failed) / len(rs), 3) if rs else None,
                "ok_per_hour": round(len(ok) / span_h, 2) if rs else 0.0,
                "wait_p50_s": _pct([r.get("wait_s", 0) for r in rs], 0.5),
                "wait_p90_s": _pct([r.get("wait_s", 0) for r in rs], 0.9),
                "latency_p50_s": _pct([r.get("wait_s", 0) + r.get("run_s", 0) for r in rs], 0.5),
                "latency_p90_s": _pct([r.get("wait_s", 0) + r.get("run_s", 0) for r in rs], 0.9),
                "bypassed": sum(1 for r in rs if r.get("outcome", "").endswith("bypass")
                                or r.get("admission") in ("timeout", "bypass")),
                "sched_cpu_s": round(sum(r.get("sched_cpu_s", 0) for r in rs), 3)}

    by_class = {}
    for r in recs:
        by_class.setdefault(r.get("class", "default"), []).append(r)
    return {"v": V, "hours": hours, "all": summary(recs),
            "classes": {k: summary(v) for k, v in sorted(by_class.items())}}


# --- Phase 5: adaptive concurrency ---------------------------------------------------
#
# Event-driven: evaluated when a task of the pool finishes, at most every eval_s.
# Lowers the limit by one at once on degradation (memory pressure, thermal, swap
# growth), raises it by one only after two calm evaluations with real demand
# (tasks waited), and reverts an increase that did not raise throughput. Cooldowns
# and a freeze after any decrease prevent flapping.

def _degraded(recs, now, window=600):
    recent = [r for r in recs if now - r.get("ended", 0) <= window]
    for r in recent:
        for key in ("snap0", "snap1"):
            s = r.get(key) or {}
            if (s.get("pressure") or 0) >= 2:
                return "memory pressure"
            if (s.get("thermal") or 0) >= 2:
                return "thermal pressure"
    swaps = [((r.get("snap1") or {}).get("swap_used"), r.get("ended")) for r in recent
             if (r.get("snap1") or {}).get("swap_used") is not None]
    if len(swaps) >= 2:
        swaps.sort(key=lambda x: x[1])
        if swaps[-1][0] - swaps[0][0] > 1 * GB:
            return "swap grew by more than 1 GB"
    return None


def _throughput(recs, now, window):
    ok = [r for r in recs if r.get("outcome") == "ok" and now - r.get("ended", 0) <= window]
    return len(ok) / (window / 3600.0)


def adapt(cfg, pool, now=None, records=None, state=None, save=True):
    """One evaluation for pool. Returns (state, change_or_None). Call under SchedLock."""
    now = now or time.time()
    a = cfg.get("adaptive") or {}
    if not a.get("enabled"):
        return state, None
    state = state if state is not None else load_adaptive()
    pcfg = cfg["pools"][pool]
    ps = state.setdefault("pools", {}).setdefault(pool, {"limit": pcfg["limit"], "last_change": 0,
                                                         "last_eval": 0, "good": 0, "freeze_until": 0})
    ps["limit"] = max(pcfg.get("min", 1), min(pcfg.get("max", ps["limit"]), ps["limit"]))
    if now - ps.get("last_eval", 0) < a.get("eval_s", 120):
        return state, None
    ps["last_eval"] = now
    window = a.get("window_s", 1800)
    recs = records if records is not None else read_tasks(now - window)
    recs = [r for r in recs if r.get("pool") == pool and now - r.get("ended", 0) <= window]
    change = None
    why = _degraded(recs, now, window=min(600, window))
    tput = _throughput(recs, now, window)
    if why:
        ps["good"] = 0
        if ps["limit"] > pcfg.get("min", 1) and now - ps.get("last_change", 0) >= a.get("down_cooldown_s", 300):
            ps["limit"] -= 1
            ps["last_change"] = now
            ps["freeze_until"] = now + a.get("freeze_s", 1800)
            change = {"pool": pool, "to": ps["limit"], "why": why}
    else:
        trial = ps.get("trial")
        if trial and now - trial["at"] >= a.get("up_cooldown_s", 900):
            # Did the last increase help? Compare throughput since the increase.
            since = [r for r in recs if r.get("ended", 0) >= trial["at"]]
            after = _throughput(since, now, max(60, now - trial["at"]))
            ps.pop("trial", None)
            if after < 0.9 * trial["before"] and ps["limit"] > pcfg.get("min", 1):
                ps["limit"] -= 1
                ps["last_change"] = now
                ps["freeze_until"] = now + 2 * a.get("freeze_s", 1800)
                change = {"pool": pool, "to": ps["limit"], "why": "the last increase did not raise throughput"}
        demand = sum(1 for r in recs if r.get("wait_s", 0) >= a.get("demand_wait_s", 30))
        if change is None and demand and ps["limit"] < pcfg.get("max", ps["limit"]) and not ps.get("trial") \
                and now >= ps.get("freeze_until", 0) and now - ps.get("last_change", 0) >= a.get("up_cooldown_s", 900):
            ps["good"] = ps.get("good", 0) + 1
            if ps["good"] >= 2:
                ps["good"] = 0
                ps["limit"] += 1
                ps["last_change"] = now
                ps["trial"] = {"at": now, "before": tput}
                change = {"pool": pool, "to": ps["limit"], "why": f"{demand} task(s) waited and the system is calm"}
        elif not demand:
            ps["good"] = 0
    if change:
        ps.setdefault("history", []).append(dict(change, ts=round(now)))
        ps["history"] = ps["history"][-20:]
    if save:
        try:
            _write_json(ADAPTIVE_FILE, state)
        except OSError:
            pass
    return state, change


# --- D. Process controller: arm run ------------------------------------------------

def _say(msg):
    print(f"arm: {msg}", file=sys.stderr, flush=True)


def finish(cfg, lease, outcome, rc, admission, info, t_start, cls, label, source, extra=None):
    snap1 = None
    try:
        snap1 = _brief(snapshot(with_volumes=True))
    except Exception as exc:
        log_error("finish snapshot", exc)
    rec = {"id": (lease.data["id"] if lease else uuid.uuid4().hex[:12]), "class": cls,
           "pool": pool_of(cfg, cls), "source": source, "label": label,
           "enqueued": round(t_start - info.get("wait_s", 0), 3), "started": round(t_start, 3),
           "ended": round(time.time(), 3), "wait_s": info.get("wait_s", 0),
           "run_s": round(time.time() - t_start, 3), "exit": rc, "outcome": outcome,
           "admission": admission, "sched_cpu_s": info.get("sched_cpu_s", 0),
           "snap0": lease.data.get("snap0") if lease else None, "snap1": snap1}
    rec.update(extra or {})
    record_task(rec)
    if lease is not None:
        lease.release()
    try:
        with SchedLock(wait=2):
            adapt(cfg, pool_of(cfg, cls))
    except Exception as exc:
        log_error("adapt", exc)


def run(argv, cls=None, cwd=None, priority=None, nice=None, max_wait=None, paths=None, quiet=False):
    """Admission + managed execution. Returns the command's exit code."""
    if not argv:
        _say("nothing to run")
        return 2
    cwd = os.path.realpath(cwd or os.getcwd())
    cfg = None
    lease = None
    admission, info, decision = "bypass", {"wait_s": 0.0}, {}
    label = _label(argv)
    try:
        cfg = load_config()
        for p in cfg.get("problems", []):
            _say(p)
        if cls is None:
            cls = cmdclass.command_class(" ".join(_shellquote(a) for a in argv)) or "default"
        if not cfg.get("enabled", True):
            admission = "disabled"
        else:
            def on_wait(d, waited):
                if not quiet:
                    _say(f"waiting ({d.get('reason')})")
            admission, lease, decision, info = acquire(cfg, cls, cwd=cwd, label=label, priority=priority,
                                                       paths=paths, max_wait=max_wait, on_wait=on_wait)
    except Exception as exc:   # ARM itself failed: run the command anyway
        log_error("run/acquire", exc)
        _say(f"internal error, running without a lease: {exc}")
        admission, lease = "error", None
        cls = cls or "default"
    if admission == "rejected":
        _say(f"not started: {decision.get('reason')}")
        if cfg:
            record_task({"id": uuid.uuid4().hex[:12], "class": cls, "pool": pool_of(cfg, cls), "source": "run",
                         "label": label, "started": time.time(), "ended": time.time(),
                         "wait_s": info.get("wait_s", 0), "run_s": 0, "exit": EX_TEMPFAIL,
                         "outcome": "rejected", "admission": admission})
        return EX_TEMPFAIL
    if admission == "cancelled":
        _say("cancelled while waiting")
        return EX_TEMPFAIL
    if admission == "timeout":
        if cfg and cfg.get("on_timeout") == "fail":
            _say(f"waited {info.get('wait_s', 0):.0f} s without a slot ({decision.get('reason')}); not started")
            return EX_TEMPFAIL
        _say(f"waited {info.get('wait_s', 0):.0f} s ({decision.get('reason')}); running anyway")
    elif admission == "granted" and not quiet and info.get("wait_s", 0) >= 1:
        _say(f"started after {info['wait_s']:.0f} s in the queue")

    t_start = time.time()
    pre = None
    if nice:
        def pre():
            os.nice(int(nice))
    try:
        child = subprocess.Popen(argv, cwd=cwd, preexec_fn=pre)
    except FileNotFoundError:
        _say(f"command not found: {argv[0]}")
        if cfg:
            finish(cfg, lease, "fail", 127, admission, info, t_start, cls, label, "run")
        elif lease:
            lease.release()
        return 127
    except OSError as exc:
        _say(f"cannot start {argv[0]}: {exc}")
        if cfg:
            finish(cfg, lease, "fail", 126, admission, info, t_start, cls, label, "run")
        elif lease:
            lease.release()
        return 126
    if lease is not None:
        lease.update(child_pid=child.pid)

    # Ctrl-C reaches the child directly (same process group); the wrapper waits for
    # it. SIGTERM/SIGHUP sent to the wrapper (an agent cancelling the command, or
    # `arm cancel`) are forwarded to the child.
    def forward(signum, _frame):
        try:
            child.send_signal(signum)
        except OSError:
            pass

    old = {}
    for s in (signal.SIGTERM, signal.SIGHUP):
        old[s] = signal.signal(s, forward)
    old[signal.SIGINT] = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        while True:
            try:
                rc = child.wait()
                break
            except InterruptedError:
                continue
    finally:
        for s, h in old.items():
            signal.signal(s, h)
    code = rc if rc >= 0 else 128 + (-rc)
    outcome = "ok" if rc == 0 else ("cancelled" if rc < 0 else "fail")
    if cfg:
        finish(cfg, lease, outcome, code, admission, info, t_start, cls, label, "run")
    elif lease:
        lease.release()
    return code


def _shellquote(s):
    return s if re.match(r"^[A-Za-z0-9_./=:@%+-]+$", s) else "'" + s.replace("'", "'\\''") + "'"


# --- hooks (Claude Code and Codex, PreToolUse / PostToolUse) --------------------------
#
# Both tools send JSON on stdin with hook_event_name, tool_name, tool_input.command,
# tool_use_id, session_id and cwd, and both treat exit code 2 with a reason on stderr
# as "deny". The hook never rewrites the command (that needs permissionDecision
# allow/ask, which would change the user's permission flow): it only waits for
# capacity, or refuses below guard_gb exactly like the old guard.

def hook(stdin_text, sleep=time.sleep):
    """Returns (exit_code, stdout_text, stderr_text)."""
    try:
        data = json.loads(stdin_text or "{}")
    except ValueError:
        return 0, "", ""
    if not isinstance(data, dict):
        return 0, "", ""
    event = data.get("hook_event_name") or "PreToolUse"
    tool_input = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
    command = tool_input.get("command")
    _seen("codex" if "turn_id" in data else "claude")
    if isinstance(command, list):   # some Codex shells send argv
        command = " ".join(_shellquote(str(a)) for a in command)
    if not isinstance(command, str):
        return 0, "", ""
    if event in ("PostToolUse", "PostToolUseFailure"):
        return _hook_post(data, event, command)
    if event != "PreToolUse":
        return 0, "", ""
    cls = cmdclass.command_class(command)
    if cls is None:
        return 0, "", ""   # light command: no snapshot, no ps
    cfg = load_config()
    cwd = data.get("cwd") if isinstance(data.get("cwd"), str) else None
    if not cfg.get("enabled", True) or bypassed():
        why = disk_check(cfg, cwd, snapshot()) if cfg["pools"][pool_of(cfg, cls)].get("disk") else None
        return (2, "", _refusal(why, command)) if why else (0, "", "")
    use_id = str(data.get("tool_use_id") or uuid.uuid4().hex)
    # The reservation is named after tool_use_id so that PostToolUse finds it.
    outcome, lease, d, info = acquire(cfg, cls, cwd=cwd, label=cmdclass.heavy_command(command) or cls,
                                      source="hook", max_wait=cfg.get("hook_max_wait_s", 540),
                                      reservation_ttl=RESERVATION_TTL, task_id=_hook_id(use_id),
                                      extra={"session": str(data.get("session_id") or ""),
                                             "agent": "codex" if "turn_id" in data else "claude"}, sleep=sleep)
    if outcome == "rejected":
        return 2, "", _refusal(d.get("reason"), command)
    if outcome == "timeout":
        # Still record the task: PostToolUse finds this file and logs it as admission=timeout.
        try:
            _ensure_dirs()
            now = time.time()
            _write_json(os.path.join(LEASES, _hook_id(use_id) + ".json"),
                        {"v": V, "id": _hook_id(use_id), "class": cls, "pool": pool_of(cfg, cls), "source": "hook",
                         "label": cmdclass.heavy_command(command) or cls, "cwd": cwd, "pid": os.getpid(),
                         "enqueued": now - info.get("wait_s", 0), "started": now, "expires": now + RESERVATION_TTL,
                         "wait_s": info.get("wait_s", 0), "sched_cpu_s": info.get("sched_cpu_s", 0),
                         "admission": "timeout", "agent": "codex" if "turn_id" in data else "claude",
                         "snap0": _brief(snapshot())})
        except OSError:
            pass
        msg = (f"ARM: waited {info.get('wait_s', 0):.0f} s for a free {d.get('pool')} slot "
               f"({d.get('reason')}); letting the command run.")
        return 0, json.dumps({"systemMessage": msg}, ensure_ascii=False), ""
    if outcome == "granted" and info.get("wait_s", 0) >= 5:
        msg = f"ARM: started after {info['wait_s']:.0f} s in the {d.get('pool')} queue ({d.get('reason')})."
        return 0, json.dumps({"systemMessage": msg}, ensure_ascii=False), ""
    return 0, "", ""


def _hook_id(use_id):
    return "h-" + (re.sub(r"[^A-Za-z0-9_-]", "", use_id)[:40] or uuid.uuid4().hex[:12])


def _refusal(why, command):
    what = cmdclass.heavy_command(command) or "heavy command"
    return (f"ARM: «{what}» not started: {why}. See who is using the space: `diskcare.py status`; "
            f"free it with the DiskPulse button, where a person sees the plan. Do not run cleanup yourself: "
            f"it would hit other agents' caches. Retry when there is space.")


def _hook_post(data, event, command):
    use_id = str(data.get("tool_use_id") or "")
    if not use_id:
        return 0, "", ""
    path = os.path.join(LEASES, _hook_id(use_id) + ".json")
    res = _read_json(path)
    if res is None:
        return 0, "", ""
    _unlink(path)
    try:
        cfg = load_config()
        now = time.time()
        run_s = data.get("duration_ms")
        run_s = run_s / 1000.0 if isinstance(run_s, (int, float)) else now - res.get("started", now)
        outcome = "fail" if event == "PostToolUseFailure" else "ok"
        resp = data.get("tool_response")
        if isinstance(resp, dict):
            code = resp.get("exit_code", resp.get("exitCode"))
            if isinstance(code, int) and code != 0:
                outcome = "fail"
        if data.get("is_interrupt"):
            outcome = "cancelled"
        snap1 = _brief(snapshot())
        record_task({"id": res.get("id"), "class": res.get("class"), "pool": res.get("pool"), "source": "hook",
                     "agent": res.get("agent"), "label": res.get("label", ""),
                     "enqueued": res.get("enqueued"), "started": res.get("started"), "ended": round(now, 3),
                     "wait_s": res.get("wait_s", 0), "run_s": round(run_s, 3), "exit": None, "outcome": outcome,
                     "admission": res.get("admission", "granted"), "sched_cpu_s": res.get("sched_cpu_s", 0),
                     "snap0": res.get("snap0"), "snap1": snap1})
        with SchedLock(wait=2):
            adapt(cfg, res.get("pool") or "default")
    except Exception as exc:
        log_error("hook post", exc)
    return 0, "", ""


# --- sessions registry --------------------------------------------------------------

def session_register(agent, cwd, pid=None, ttl=3600, paths=None, sid=None):
    _ensure_dirs()
    sid = sid or uuid.uuid4().hex[:12]
    if not re.match(r"^[A-Za-z0-9_.-]{1,64}$", sid):
        raise ValueError("bad session id")
    now = time.time()
    data = {"v": V, "id": sid, "agent": agent, "cwd": os.path.realpath(cwd), "pid": pid,
            "ttl": int(ttl), "started": now, "beat": now, "paths": [os.path.realpath(p) for p in paths or []]}
    _write_json(os.path.join(SESSIONS, sid + ".json"), data)
    return data


def session_heartbeat(sid):
    path = os.path.join(SESSIONS, sid + ".json")
    data = _read_json(path)
    if data is None:
        return None
    data["beat"] = time.time()
    _write_json(path, data)
    return data


def session_end(sid):
    _unlink(os.path.join(SESSIONS, sid + ".json"))


# --- status / cancel --------------------------------------------------------------------

def status(cfg=None):
    cfg = cfg or load_config()
    now = time.time()
    snap = snapshot()
    live = leases(now)
    waiting = tickets(now)
    managed = [l.get("child_pid") for l in live if l.get("child_pid")]
    obs = observed(managed) or {}
    ad = load_adaptive()
    pools = {}
    for name in cfg["pools"]:
        pools[name] = {"limit": effective_limit(cfg, name, snap, ad),
                       "configured": cfg["pools"][name]["limit"],
                       "running": occupancy(cfg, name, live, obs, now),
                       "queued": sum(1 for t in waiting if t.get("pool") == name)}
    return {"v": V, "enabled": cfg.get("enabled", True), "bypass": bypassed(), "snapshot": snap,
            "pools": pools,
            "leases": [{k: l.get(k) for k in ("id", "class", "pool", "label", "source", "cwd", "pid",
                                               "child_pid", "started", "expires", "agent")} for l in live],
            "queue": [{k: t.get(k) for k in ("id", "class", "pool", "label", "cwd", "pid", "enqueued",
                                              "priority")} for t in waiting],
            "sessions": sessions(now), "problems": cfg.get("problems", [])}


def cancel(task_id, allow_running=True):
    """Cancel a queued ticket (the waiter exits 75) or a managed running task
    (SIGTERM to its wrapper, which forwards it). Only ARM's own tasks."""
    if not re.match(r"^[A-Za-z0-9_-]{1,64}$", task_id or ""):
        return {"ok": False, "reason": "bad id"}
    tpath = os.path.join(QUEUE, task_id + ".json")
    if os.path.exists(tpath):
        _unlink(tpath)
        return {"ok": True, "cancelled": "queued"}
    if not allow_running:
        return {"ok": False, "reason": "not in the queue"}
    lpath = os.path.join(LEASES, task_id + ".json")
    data = _read_json(lpath)
    if data and data.get("expires") is None and _lease_alive(lpath, time.time()):
        pid = data.get("pid")
        if isinstance(pid, int) and pid > 1 and pid != os.getpid():
            try:
                os.kill(pid, signal.SIGTERM)
                return {"ok": True, "cancelled": "running", "pid": pid}
            except OSError as exc:
                return {"ok": False, "reason": str(exc)}
    return {"ok": False, "reason": "no such queued or running task"}


def render_status(st):
    s = st["snapshot"]
    m, c, t = s["mem"], s["cpu"], s["thermal"]
    gb = lambda b: f"{(b or 0) / GB:.1f} GB"
    lines = [f"ARM {'on' if st['enabled'] else 'OFF'}{' (BYPASS)' if st['bypass'] else ''}",
             f"cpu: load {c['load1']:.1f} / {c['ncpu']} cores · thermal {t['name']}" if c.get("load1") is not None
             else "cpu: n/a",
             f"memory: pressure level {m.get('pressure_level')} · free {m.get('free_pct')}% · "
             f"available {gb(m.get('available'))} · swap {gb(m.get('swap_used'))} of {gb(m.get('swap_total'))}"]
    for v in s.get("volumes") or []:
        lines.append(f"disk {v['path']}: {gb(v['free'])} free of {gb(v['total'])}")
    for name, p in st["pools"].items():
        r = p["running"]
        lines.append(f"pool {name}: {r['total']}/{p['limit']} running (managed {r['managed']}, hook {r['reserved']},"
                     f" observed {r['observed']}), {p['queued']} queued")
    for l in st["leases"]:
        lines.append(f"  lease {l['id']} {l['class']} {l.get('label') or ''} ({l['source']})")
    for q in st["queue"]:
        lines.append(f"  queued {q['id']} {q['class']} {q.get('label') or ''} for {time.time() - q['enqueued']:.0f} s")
    for p in st.get("problems") or []:
        lines.append("! " + p)
    return "\n".join(lines)


# --- integrate (prints or applies hook configuration) ---------------------------------

def _hook_command():
    return f"/usr/bin/python3 {_shellquote(os.path.join(_HERE, 'arm.py'))} hook"


def claude_hooks(cfg=None):
    cfg = cfg or load_config()
    t = int(cfg.get("hook_max_wait_s", 540)) + 60
    cmd = _hook_command()
    return {
        "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": cmd, "timeout": t,
                                                       "statusMessage": "ARM: checking resources"}]}],
        "PostToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": cmd, "timeout": 10}]}],
        "PostToolUseFailure": [{"matcher": "Bash", "hooks": [{"type": "command", "command": cmd, "timeout": 10}]}],
    }


CLAUDE_SETTINGS = os.path.join(HOME, ".claude", "settings.json")
CODEX_HOOKS = os.path.join(HOME, ".codex", "hooks.json")
INTEGRATIONS = os.path.join(ARM_DIR, "integrations.json")
AGENTS = ("claude", "codex")


def _is_arm_cmd(cmd):
    return isinstance(cmd, str) and "arm.py" in cmd and re.search(r"\bhook\b", cmd) is not None


def _is_guard_cmd(cmd):
    return isinstance(cmd, str) and "diskcare.py guard" in cmd


def _hooks_for(tool, cfg=None):
    hooks = claude_hooks(cfg)
    if tool == "codex":
        hooks.pop("PostToolUseFailure")   # Codex has no such event
    return hooks


def _agent_file(tool, path=None):
    return path or (CODEX_HOOKS if tool == "codex" else CLAUDE_SETTINGS)


def _load_hooks_file(path):
    """(data, error). A missing file is an empty object; a broken one is an error, and
    ARM never overwrites a file it could not read."""
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return {}, None
    except (OSError, ValueError) as exc:
        return None, f"cannot read {path}: {exc}"
    if not isinstance(data, dict):
        return None, f"{path} is not a JSON object"
    return data, None


def _commands(group):
    return [h.get("command", "") for h in (group.get("hooks") or []) if isinstance(h, dict)]


def integrate(tool, action, path=None):
    """Connect ARM to an agent's hooks, or disconnect it.

    print: the exact change, nothing written. apply: write it (a one-time backup
    <file>.arm-backup; the old diskcare guard group is replaced and remembered).
    disconnect (alias revert): remove only ARM's hooks and put the remembered guard
    back; everything else the user changed since stays. Idempotent both ways."""
    if tool not in AGENTS:
        return {"ok": False, "reason": f"unknown agent {tool}"}
    path = _agent_file(tool, path)
    data, err = _load_hooks_file(path)
    if err:
        return {"ok": False, "reason": err}
    hooks = dict(data.get("hooks") or {})
    records = _read_json(INTEGRATIONS) or {}
    if action in ("disconnect", "revert"):
        for event in list(hooks):
            kept = []
            for g in hooks[event]:
                if not isinstance(g, dict):
                    kept.append(g)
                    continue
                handlers = [h for h in (g.get("hooks") or []) if not (isinstance(h, dict) and _is_arm_cmd(h.get("command")))]
                if handlers:
                    kept.append(dict(g, hooks=handlers))
            hooks[event] = kept
        rec = records.get(tool) or {}
        for event, group in rec.get("replaced", []):
            if not any(_commands(g) == _commands(group) for g in hooks.get(event, []) if isinstance(g, dict)):
                hooks.setdefault(event, []).append(group)
        hooks = {k: v for k, v in hooks.items() if v}
        updated = dict(data, hooks=hooks) if hooks else {k: v for k, v in data.items() if k != "hooks"}
        if tool == "codex" and not updated and os.path.exists(path):
            _unlink(path)   # the file only ever held ARM's hooks
        elif os.path.exists(path):
            _write_json(path, updated)
        records.pop(tool, None)
        _ensure_dirs()
        _write_json(INTEGRATIONS, records)
        return {"ok": True, "file": path, "disconnected": tool}
    new = _hooks_for(tool)
    replaced = []
    for event, groups in new.items():
        kept = []
        for g in hooks.get(event, []):
            cmds = _commands(g) if isinstance(g, dict) else []
            if isinstance(g, dict) and g.get("matcher") == "Bash" and any(_is_arm_cmd(c) or _is_guard_cmd(c) for c in cmds):
                if any(_is_guard_cmd(c) for c in cmds):
                    replaced.append([event, g])
                continue
            kept.append(g)
        hooks[event] = kept + groups
    updated = dict(data, hooks=hooks)
    if action == "print":
        note = ("Codex asks to review and trust new hooks once: open Codex and use /hooks."
                if tool == "codex" else "Takes effect in new Claude Code sessions.")
        return {"file": path, "hooks": {k: hooks[k] for k in new}, "content": {"hooks": new}, "note": note}
    backup = path + ".arm-backup"
    if os.path.exists(path) and not os.path.exists(backup):
        with open(path, encoding="utf-8") as src, open(backup, "w", encoding="utf-8") as dst:
            dst.write(src.read())
    os.makedirs(os.path.dirname(path), exist_ok=True)
    _write_json(path, updated)
    rec = records.get(tool) or {}
    if not rec:
        rec = {"connected_at": time.time(), "replaced": replaced}
    elif replaced:
        rec["replaced"] = replaced
    records[tool] = rec
    _ensure_dirs()
    _write_json(INTEGRATIONS, records)
    return {"ok": True, "file": path, "backup": backup}


def _seen(agent):
    """Hooks touch arm/seen-<agent> on every call (cheap): proof that the agent really runs them."""
    try:
        os.makedirs(ARM_DIR, mode=0o700, exist_ok=True)
        path = os.path.join(ARM_DIR, f"seen-{agent}")
        with open(path, "a"):
            pass
        os.utime(path, None)
    except OSError:
        pass


def agents_status(paths=None):
    """For the app's onboarding: is each agent installed, connected, actually running
    the hooks, and does Codex still wait for the user's approval (/hooks)?"""
    paths = paths or {}
    records = _read_json(INTEGRATIONS) or {}
    out = {"v": V}
    for tool in AGENTS:
        path = _agent_file(tool, paths.get(tool))
        data, err = _load_hooks_file(path)
        cmds = []
        for groups in ((data or {}).get("hooks") or {}).values():
            for g in groups if isinstance(groups, list) else []:
                if isinstance(g, dict):
                    cmds += _commands(g)
        arm_cmds = [c for c in cmds if _is_arm_cmd(c)]
        engines = [w for c in arm_cmds for w in re.findall(r"(/\S*arm\.py)", c.replace("'", ""))]
        connected = bool(arm_cmds)
        try:
            seen = os.stat(os.path.join(ARM_DIR, f"seen-{tool}")).st_mtime
        except OSError:
            seen = None
        since = (records.get(tool) or {}).get("connected_at", 0)
        working = bool(connected and seen and seen >= since)
        out[tool] = {
            "present": os.path.isdir(os.path.dirname(path)),
            "connected": connected,
            "working": working,
            "needs_approval": tool == "codex" and connected and not working,
            "path_ok": all(os.path.exists(e) for e in engines) if engines else True,
            "legacy_guard": any(_is_guard_cmd(c) for c in cmds),
            "last_seen": round(seen) if seen else None,
            "error": err,
        }
    return out


# --- MCP adapter (stdio, JSON-RPC 2.0, newline-delimited) -------------------------------

MCP_TOOLS = [
    {"name": "arm_status", "description": "Machine resources (CPU, memory pressure, swap, thermal, disks) and "
     "ARM pools: running, queued, limits. Read-only.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "arm_policy", "description": "Would a task of this class start now? Returns granted/queued/rejected "
     "with the reason. Read-only; to actually run, use `arm.py run --class C -- cmd` in the shell.",
     "inputSchema": {"type": "object", "properties": {"class": {"type": "string",
                     "enum": ["build", "test", "install", "sim", "default"]}, "cwd": {"type": "string"}},
                     "required": ["class"]}},
    {"name": "arm_metrics", "description": "Completed tasks per hour, waits, latency and failures for the last N hours.",
     "inputSchema": {"type": "object", "properties": {"hours": {"type": "number"}}}},
    {"name": "arm_cancel", "description": "Cancel one of ARM's queued (not yet started) tasks by id.",
     "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}},
]


def policy_check(cls, cwd=None, cfg=None):
    cfg = cfg or load_config()
    now = time.time()
    live = leases(now)
    snap = snapshot()
    obs = observed([l.get("child_pid") for l in live if l.get("child_pid")]) or {}
    d = decide(cfg, cls if cls in cfg["classes"] else "default", snap, live, obs, cwd=cwd, now=now,
               adaptive_state=load_adaptive())
    d["queued_ahead"] = sum(1 for t in tickets(now) if t.get("pool") == d["pool"])
    if d["decision"] == GRANTED and d["queued_ahead"]:
        d = dict(d, decision=QUEUED, reason=f"{d['queued_ahead']} task(s) already waiting")
    d["v"] = V
    return d


def mcp_handle(msg):
    """One JSON-RPC message → response dict or None (notification)."""
    mid = msg.get("id")
    method = msg.get("method")
    if mid is None:
        return None
    try:
        if method == "initialize":
            proto = (msg.get("params") or {}).get("protocolVersion") or "2024-11-05"
            result = {"protocolVersion": proto, "capabilities": {"tools": {}},
                      "serverInfo": {"name": "diskpulse-arm", "version": str(V)}}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": MCP_TOOLS}
        elif method == "tools/call":
            params = msg.get("params") or {}
            name, args = params.get("name"), params.get("arguments") or {}
            if name == "arm_status":
                out = status()
                out["snapshot"].get("cpu", {}).pop("ticks", None)
            elif name == "arm_policy":
                out = policy_check(str(args.get("class") or "default"), args.get("cwd"))
            elif name == "arm_metrics":
                out = metrics(float(args.get("hours") or 24))
            elif name == "arm_cancel":
                out = cancel(str(args.get("id") or ""), allow_running=False)
            else:
                return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": f"unknown tool {name}"}}
            result = {"content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False)}]}
        else:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"unknown method {method}"}}
        return {"jsonrpc": "2.0", "id": mid, "result": result}
    except Exception as exc:
        log_error("mcp", exc)
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": str(exc)}}


def mcp_serve(stdin=sys.stdin, stdout=sys.stdout):
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            stdout.write(json.dumps({"jsonrpc": "2.0", "id": None,
                                     "error": {"code": -32700, "message": "parse error"}}) + "\n")
            stdout.flush()
            continue
        resp = mcp_handle(msg) if isinstance(msg, dict) else None
        if resp is not None:
            stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            stdout.flush()


# --- benchmark harness (verification) ---------------------------------------------------

BENCH_WORKER = r"""
import hashlib, sys, time
n, mb = int(sys.argv[1]), int(sys.argv[2])
buf = bytearray(mb * 1024 * 1024)
for i in range(0, len(buf), 4096):
    buf[i] = 1
h = hashlib.sha256()
block = b"x" * 65536
for _ in range(n):
    h.update(block)
print(h.hexdigest()[:8])
"""


def bench(mode, tasks, work, mb, limit, concurrency_cap=None, nice_level=10, sample_s=1.0):
    """Synthetic, reproducible load: `tasks` CPU-bound jobs (sha256 over `work`
    64 KB blocks, touching `mb` MB each) submitted at once, as parallel agents do.
      A: no ARM, everything starts at once
      B: through `arm run` with a fixed pool limit
      C: through `arm run` with the adaptive controller (fast timings)
    Runs in an isolated state dir, so the real ARM state is not touched."""
    import tempfile
    import threading
    state = tempfile.mkdtemp(prefix="arm-bench-")
    worker = os.path.join(state, "worker.py")
    with open(worker, "w") as fh:
        fh.write(BENCH_WORKER)
    arm_cfg = {"pools": {"default": {"limit": limit, "min": 1, "max": max(limit, os.cpu_count() or 4)}},
               "adaptive": {"enabled": mode == "C", "eval_s": 5, "window_s": 120, "up_cooldown_s": 15,
                            "down_cooldown_s": 10, "freeze_s": 30, "demand_wait_s": 3},
               "poll_s": 0.25, "guard_gb": 0}
    with open(os.path.join(state, "arm.json"), "w") as fh:
        json.dump(arm_cfg, fh)
    env = dict(os.environ, DISKCARE_STATE_DIR=state)
    samples, stop = [], threading.Event()

    def sampler():
        while not stop.is_set():
            s = snapshot(with_volumes=False)
            samples.append(_brief(s))
            stop.wait(sample_s)

    th = threading.Thread(target=sampler, daemon=True)
    th.start()
    t0 = time.time()
    procs = []
    for i in range(tasks):
        base = [sys.executable, worker, str(work), str(mb)]
        if mode == "A":
            argv = base
        else:
            argv = [sys.executable, os.path.join(_HERE, "arm.py"), "run", "--quiet", "--class", "default", "--"] + base
        p = subprocess.Popen(["nice", "-n", str(nice_level)] + argv, env=env,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        procs.append((p, time.time()))
    done = []
    for p, ts in procs:
        rc = p.wait()
        done.append((time.time() - ts, rc))
    makespan = time.time() - t0
    stop.set()
    th.join(timeout=2)
    saved = os.environ.get("DISKCARE_STATE_DIR")
    recs = []
    try:
        with open(os.path.join(state, "arm", "tasks.jsonl"), encoding="utf-8") as fh:
            recs = [json.loads(l) for l in fh if l.strip()]
    except OSError:
        pass
    ad = _read_json(os.path.join(state, "arm", "adaptive.json")) or {}
    lat = sorted(x[0] for x in done)
    finish_times = sorted(x[0] for x in done)
    out = {"mode": mode, "tasks": tasks, "work_blocks": work, "mb": mb, "limit": limit,
           "makespan_s": round(makespan, 2), "tasks_per_hour": round(tasks / makespan * 3600, 1),
           "failures": sum(1 for x in done if x[1] != 0),
           "latency_p50_s": _pct(lat, 0.5), "latency_p90_s": _pct(lat, 0.9),
           "first_done_s": round(finish_times[0], 2) if finish_times else None,
           "wait_p50_s": _pct([r.get("wait_s", 0) for r in recs], 0.5) if recs else 0,
           "arm_sched_cpu_s": round(sum(r.get("sched_cpu_s", 0) for r in recs), 3),
           "max_load1": max((s.get("load1") or 0) for s in samples) if samples else None,
           "max_pressure": max((s.get("pressure") or 0) for s in samples) if samples else None,
           "max_thermal": max((s.get("thermal") or 0) for s in samples) if samples else None,
           "swap_delta_mb": round(((samples[-1].get("swap_used") or 0) - (samples[0].get("swap_used") or 0))
                                  / 2 ** 20, 1) if samples else None,
           "adaptive_history": (ad.get("pools", {}).get("default", {}) or {}).get("history")}
    if saved is not None:
        os.environ["DISKCARE_STATE_DIR"] = saved
    import shutil
    shutil.rmtree(state, ignore_errors=True)
    return out


# --- CLI ----------------------------------------------------------------------------------

USAGE = """usage: arm.py <command> [options]

  run [--class C] [--priority N] [--nice N] [--max-wait S] [--path P]... [--quiet] -- CMD...
                         wait for capacity, run CMD, pass through its output and exit code
  status [--json]        resources, pools, leases, queue
  snapshot [--json]      raw system snapshot (read-only, no processes started)
  policy --class C [--cwd D] [--json]   would a task start now?
  metrics [--hours H] [--json]          completed tasks/hour, waits, failures
  cancel ID              cancel a queued task, or SIGTERM a running managed task
  session register --agent NAME [--cwd D] [--pid P] [--ttl S] [--path P]... | heartbeat ID | end ID
  hook                   Claude Code / Codex hook handler (JSON on stdin)
  task-end-snippet       print a settings fragment: drop a worktree's build when its task ends
  mcp                    MCP server on stdio
  integrate claude|codex [--print|--apply|--disconnect]
  agents [--json]        is each agent connected, working, or (Codex) waiting for approval
  bench --mode A|B|C [--tasks N] [--work N] [--mb N] [--limit N]
  bypass on|off          emergency bypass: never wait (file arm/BYPASS)
classes: build, test, install, sim, default
"""


def _opt(args, name, default=None, cast=str, multi=False):
    vals = []
    while name in args:
        i = args.index(name)
        if i + 1 >= len(args):
            raise SystemExit(f"{name} needs a value")
        vals.append(cast(args[i + 1]))
        del args[i:i + 2]
    if multi:
        return vals
    return vals[-1] if vals else default


def _flag(args, name):
    if name in args:
        args.remove(name)
        return True
    return False


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(USAGE)
        return 0
    cmd, args = argv[0], argv[1:]
    if cmd == "run":
        if "--" in args:
            i = args.index("--")
            opts, command = args[:i], args[i + 1:]
        else:
            opts, command = [], args
        cls = _opt(opts, "--class")
        prio = _opt(opts, "--priority", None, int)
        nice = _opt(opts, "--nice", None, int)
        max_wait = _opt(opts, "--max-wait", None, float)
        paths = _opt(opts, "--path", multi=True)
        quiet = _flag(opts, "--quiet")
        if opts:
            raise SystemExit(f"unknown option {opts[0]}")
        return run(command, cls=cls, priority=prio, nice=nice, max_wait=max_wait, paths=paths, quiet=quiet)
    as_json = _flag(args, "--json")
    if cmd == "status":
        st = status()
        print(json.dumps(st, ensure_ascii=False, indent=1) if as_json else render_status(st))
        return 0
    if cmd == "snapshot":
        print(json.dumps(snapshot(), ensure_ascii=False, indent=1 if as_json else None))
        return 0
    if cmd == "policy":
        d = policy_check(_opt(args, "--class", "default"), _opt(args, "--cwd"))
        print(json.dumps(d, ensure_ascii=False, indent=1) if as_json else f"{d['decision']}: {d['reason']}")
        return 0
    if cmd == "metrics":
        m = metrics(_opt(args, "--hours", 24.0, float))
        if as_json:
            print(json.dumps(m, ensure_ascii=False, indent=1))
        else:
            a = m["all"]
            print(f"last {m['hours']:g} h: {a['tasks']} tasks, {a['ok']} ok ({a['ok_per_hour']}/h), "
                  f"{a['failed']} failed; wait p50 {a['wait_p50_s']} s, p90 {a['wait_p90_s']} s; "
                  f"latency p50 {a['latency_p50_s']} s; bypassed {a['bypassed']}")
            for k, v in m["classes"].items():
                print(f"  {k}: {v['tasks']} tasks, {v['ok_per_hour']}/h, wait p90 {v['wait_p90_s']} s")
        return 0
    if cmd == "cancel":
        if not args:
            raise SystemExit("cancel needs an id")
        r = cancel(args[0])
        print(json.dumps(r, ensure_ascii=False))
        return 0 if r.get("ok") else 1
    if cmd == "session":
        sub = args[0] if args else ""
        rest = args[1:]
        if sub == "register":
            d = session_register(_opt(rest, "--agent", "agent"), _opt(rest, "--cwd", os.getcwd()),
                                 _opt(rest, "--pid", None, int), _opt(rest, "--ttl", 3600, int),
                                 _opt(rest, "--path", multi=True), _opt(rest, "--id"))
            print(json.dumps(d, ensure_ascii=False))
            return 0
        if sub == "heartbeat" and rest:
            d = session_heartbeat(rest[0])
            print(json.dumps(d or {"ok": False}, ensure_ascii=False))
            return 0 if d else 1
        if sub == "end" and rest:
            session_end(rest[0])
            return 0
        raise SystemExit("session register|heartbeat ID|end ID")
    if cmd == "task-end-snippet":
        # Фрагмент для настроек агента: уборка своей сборки в конце задачи (pressure.py).
        # ARM сам настройки здесь не меняет: фрагмент вставляет человек.
        import json as _json
        command = f"/usr/bin/python3 {_shellquote(os.path.join(_HERE, 'diskcare.py'))} pressure --task-end"
        entry = [{"hooks": [{"type": "command", "command": command, "timeout": 90}]}]
        print(_json.dumps({"hooks": {"SessionEnd": entry, "SubagentStop": entry}}, indent=2))
        return 0
    if cmd == "hook":
        try:
            code, out, err = hook(sys.stdin.read())
        except Exception as exc:   # a hook must never break the agent
            log_error("hook", exc)
            return 0
        if out:
            print(out)
        if err:
            print(err, file=sys.stderr)
        return code
    if cmd == "mcp":
        mcp_serve()
        return 0
    if cmd == "integrate":
        tool = args[0] if args else "claude"
        action = ("apply" if _flag(args, "--apply") else
                  "disconnect" if (_flag(args, "--disconnect") or _flag(args, "--revert")) else "print")
        r = integrate(tool, action, _opt(args, "--settings"))
        print(json.dumps(r, ensure_ascii=False, indent=None if as_json else 1))
        return 0 if r.get("ok", True) else 1
    if cmd == "agents":
        st = agents_status()
        if as_json:
            print(json.dumps(st, ensure_ascii=False))
        else:
            for tool in AGENTS:
                a = st[tool]
                state = ("not installed" if not a["present"] else "not connected" if not a["connected"]
                         else "waiting for approval in Codex (/hooks)" if a["needs_approval"]
                         else "connected, working" if a["working"] else "connected (no agent command seen yet)")
                print(f"{tool}: {state}")
        return 0
    if cmd == "bench":
        r = bench(_opt(args, "--mode", "A"), _opt(args, "--tasks", 20, int), _opt(args, "--work", 20000, int),
                  _opt(args, "--mb", 64, int), _opt(args, "--limit", 4, int))
        print(json.dumps(r, ensure_ascii=False))
        return 0
    if cmd == "bypass":
        _ensure_dirs()
        if args and args[0] == "on":
            open(BYPASS_FILE, "a").close()
        elif args and args[0] == "off":
            _unlink(BYPASS_FILE)
        print(json.dumps({"bypass": bypassed()}))
        return 0
    print(USAGE, file=sys.stderr)
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
