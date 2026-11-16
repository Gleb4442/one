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
Enforced disk admission rejects a command if it cannot verify a reservation.
"""
import ctypes
import fcntl
import hashlib
import json
import math
import os
import random
import re
import select
import shlex
import signal
import subprocess
import sys
import threading
import time
import uuid

# The installed engine lives inside a signed app bundle.
sys.dont_write_bytecode = True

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
SPACE_WAKE = os.path.join(ARM_DIR, "space-wake")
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
ACQUIRE_LOCK_WAIT = 2.0           # s: one try for the lock in acquire(); busy means "still queued"
SCHED_BUSY_REASON = "the ARM scheduler is busy"
HOOK_MAX_WAIT = 5                 # s: briefly wait for a slot before returning to the agent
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
        "hook_max_wait_s": HOOK_MAX_WAIT,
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


class ObservedPools(dict):
    """Process counts plus ancestry; cached without command arguments."""

    def __init__(self, pools=(), parents=None, labels=None):
        super().__init__(pools)
        self.parents = parents or {}
        self.labels = labels or {}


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

    def process_label(command):
        tool = os.path.basename(command.split()[0]) if command.split() else ""
        return {"swift-build": "swift build", "swift-test": "swift test"}.get(tool) or cmdclass.heavy_command(command)

    # Labels only for matches: observed_lease() looks up no other pid, and running the
    # classifier over all ~800 processes took 0.4–9 s on a loaded Mac (16.11).
    out = ObservedPools(parents={str(r[0]): r[1] for r in rows})
    for pool, rx in OBSERVED_RX.items():
        hits = {r[0] for r in rows if rx.search(r[3])}
        for pid in hits:
            if str(pid) not in out.labels:
                out.labels[str(pid)] = process_label(by_pid[pid][3])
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
            return ObservedPools({k: [tuple(x) for x in v] for k, v in cached["pools"].items()},
                                 cached.get("parents"), cached.get("labels"))
    rows = ps_table()
    if rows is None:
        return None
    pools = observe(rows, managed_pids)
    # Stamped when the scan is done: stamped at the start, a scan slower than OBSERVED_TTL
    # (ps alone takes 2–4 s on a loaded Mac) was never shared and every waiter ran its own.
    now = time.time()
    try:
        _write_json(OBSERVED_CACHE, {"ts": now, "managed": sorted(managed_pids), "pools": pools,
                                   "parents": pools.parents, "labels": pools.labels})
    except OSError:
        pass
    return pools


# --- leases, tickets, sessions ----------------------------------------------

class SchedBusy(TimeoutError):
    """SchedLock stayed busy for its whole wait. acquire() treats it as "still queued"."""


class SchedLock:
    """Short global lock around "read the queue, decide, write the lease".
    Only small file reads and writes belong under it: ps, the classifier, the system
    snapshot and module imports are taken before (_admission_inputs). Holding it across
    ps (2–4 s on a loaded Mac) made the other waiters give up (16.11)."""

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
                    raise SchedBusy("ARM scheduler lock is busy")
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
        if data.get("parked_until"):
            # The hook's wait ended; the place is kept for the agent's retry, not for ever.
            if now >= data["parked_until"]:
                _unlink(path)
                continue
            out.append(data)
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
    # Whoever waits in the queue will need its build too: freeing it would raise its need.
    if base is None or os.path.realpath(base) == os.path.realpath(ARM_DIR):
        for t in tickets(now):
            for p in [t.get("cwd"), *(t.get("paths") or [])]:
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


class QueueWake:
    """Wake managed waiters on queue, lease or cleanup changes. Polling is the fallback."""

    def __init__(self):
        self.fds = []
        self.events = None
        try:
            self.events = select.kqueue()
            os.makedirs(SPACE_WAKE, mode=0o700, exist_ok=True)
            changes = []
            for path in (QUEUE, LEASES, SPACE_WAKE):
                fd = os.open(path, os.O_RDONLY)
                self.fds.append(fd)
                changes.append(select.kevent(fd, filter=select.KQ_FILTER_VNODE,
                                             flags=select.KQ_EV_ADD | select.KQ_EV_CLEAR,
                                             fflags=select.KQ_NOTE_WRITE | select.KQ_NOTE_ATTRIB))
            self.events.control(changes, 0)
        except (AttributeError, OSError):
            self.close()

    def wait(self, timeout):
        if self.events is not None:
            try:
                self.events.control(None, len(self.fds), timeout)
                return
            except OSError:
                self.close()
        time.sleep(timeout)

    def close(self):
        if self.events is not None:
            self.events.close()
            self.events = None
        for fd in self.fds:
            os.close(fd)
        self.fds.clear()


def _admission_inputs():
    """The slow reads of one decision, taken before SchedLock: ps and its classification
    (2–14 s on a loaded Mac), the system snapshot and the adaptive limits. Under the lock
    acquire() re-reads leases and tickets and checks the managed set still matches."""
    live = leases()
    managed = sorted(l.get("child_pid") for l in live if l.get("child_pid"))
    snap = snapshot()
    return {"snap": snap, "obs": observed(managed), "managed": managed,
            "adaptive": load_adaptive(), "ts": time.time()}


def _lock_wait(deadline):
    return min(ACQUIRE_LOCK_WAIT, max(0.05, deadline - time.time()))


def acquire(cfg, cls, cwd=None, label="", priority=None, paths=None, source="run", max_wait=None,
            reservation_ttl=None, extra=None, on_wait=None, sleep=time.sleep, task_id=None, queue_key=None, retry_ticket=None, argv_hash=None, backfill=False):
    """Wait for permission to start a task of class cls.

    Returns (outcome, lease_or_None, decision, info). outcome is one of
    granted | rejected | timeout | cancelled | bypass. Never raises for policy
    reasons; the caller decides what to do on timeout (cfg on_timeout).
    A busy scheduler lock is not an error: the waiter stays queued and tries again."""
    if (cfg["pools"].get(pool_of(cfg, cls)) or {}).get("disk") and "diskcare" not in sys.modules:
        try:   # reserves() needs proc_start: never import under the lock, nor on max_wait's clock
            import diskcare  # noqa: F401
        except Exception:
            pass
    t_cpu0, t0 = time.process_time(), time.time()
    if not retry_ticket and bypassed() and not disk_enforced(cfg, cls):
        return "bypass", None, {"decision": GRANTED, "reason": "ARM bypass is on"}, {"wait_s": 0.0}
    _ensure_dirs()
    pool = pool_of(cfg, cls)
    cls_cfg = cfg["classes"].get(cls) or cfg["classes"]["default"]
    ticket = {"v": V, "id": task_id or uuid.uuid4().hex[:12], "class": cls if cls in cfg["classes"] else "default",
              "pool": pool, "priority": cls_cfg.get("priority", 0) if priority is None else priority,
              "pid": os.getpid(), "cwd": cwd, "paths": paths or [], "label": label, "source": source,
              "enqueued": t0}
    max_wait = cfg.get("max_wait_s", 1800) if max_wait is None else max_wait
    deadline = t0 + max_wait
    busy = {"decision": QUEUED, "pool": pool, "class": ticket["class"], "reason": SCHED_BUSY_REASON, "busy": True}
    disk_mode = queue_mode() if (cfg["pools"].get(pool) or {}).get("disk") else "off"
    if disk_mode != "off":
        try:
            ticket["queue_id"] = queue_key or ticket["id"]
            ticket["agent"], ticket["session"] = (extra or {}).get("agent"), (extra or {}).get("session")
            ticket["need"], ticket["need_why"] = predict_need(cfg, ticket["class"], label, cwd)
            if argv_hash:
                ticket["argv_hash"] = argv_hash
        except Exception as exc:   # fail open: the queue must never break a build
            log_error("disk queue", exc)
            if disk_mode == "on":
                raise
            disk_mode = "off"
    # With the queue on, low disk means waiting for space, not the old instant refusal.
    decide_cfg = dict(cfg, guard_gb=0) if disk_mode == "on" else cfg
    tpath = os.path.join(QUEUE, ticket["id"] + ".json")
    if retry_ticket and disk_mode != "on":
        return "rejected", None, {"reason": "the disk queue is off"}, _info(t0, t_cpu0)
    parked_key = retry_ticket or queue_key
    if disk_mode != "off" and (retry_ticket or (parked_key and any(
            t.get("parked_until") and t.get("queue_id") == parked_key for t in tickets(t0)))):
        # Claim a parked ticket and replace it atomically for other admissions.
        while True:
            try:
                with SchedLock(wait=_lock_wait(deadline)):
                    parked = next((t for t in tickets()
                                   if t.get("parked_until") and t.get("queue_id") == parked_key), None)
                    if retry_ticket and (not parked or not argv_hash or argv_hash != parked.get("argv_hash")
                                         or not cwd or os.path.realpath(parked.get("cwd") or "") != cwd
                                         or parked.get("class") != ticket["class"]):
                        return "rejected", None, {"reason": "ticket expired, already claimed, or for a different command or folder"}, _info(t0, t_cpu0)
                    if parked:
                        ticket["queue_id"] = parked["queue_id"]
                        ticket["enqueued"] = parked.get("enqueued", t0)
                        ticket["agent"] = parked.get("agent")
                        ticket["session"] = parked.get("session")
                    _write_json(tpath, ticket)
                    if parked and parked["id"] != ticket["id"]:
                        _unlink(os.path.join(QUEUE, parked["id"] + ".json"))
                break
            except SchedBusy:
                if time.time() >= deadline:   # the parked ticket, if any, keeps its place
                    return "timeout", None, dict(busy), dict(_info(t0, t_cpu0), ticket=ticket)
                sleep(random.uniform(0.05, 0.25))
    else:
        _write_json(tpath, ticket)
    logged = None
    backfill_logged = None
    wake = None
    gate = None
    poll = float(cfg.get("poll_s", 1.0))
    last = None
    inputs = None
    refreshes = 0
    try:
        while True:
            if not os.path.exists(tpath):
                return "cancelled", None, {"decision": REJECTED, "reason": "cancelled"}, \
                    dict(_info(t0, t_cpu0), ticket=ticket)
            now = time.time()
            try:
                os.utime(tpath, None)   # heartbeat: a stopped waiter must not block the queue
            except OSError:
                pass
            if wake is not None:
                wake.wait(0)  # discard changes already covered by the next decision
            # Slow reads first, outside the lock, and only for the likely head of the pool
            # (the others decide nothing but their place). Re-validated under the lock.
            guess = queue_head(cfg, pool, [t for t in tickets(now) if not t.get("parked_until")], now)
            likely_head = guess is None or guess["id"] == ticket["id"] or refreshes
            inputs = _admission_inputs() if likely_head else None
            logs = []         # queue log lines: written after the lock is released
            result = None
            retry_now = False
            try:
                with SchedLock(wait=_lock_wait(deadline)):
                    if not os.path.exists(tpath):
                        return "cancelled", None, {"decision": REJECTED, "reason": "cancelled"}, dict(_info(t0, t_cpu0), ticket=ticket)
                    live = leases(now)
                    everyone = tickets(now)
                    waiting = [t for t in everyone if not t.get("parked_until")]   # nobody there to grant
                    head = queue_head(cfg, pool, waiting, now)
                    managed = sorted(l.get("child_pid") for l in live if l.get("child_pid"))
                    if head is not None and head["id"] != ticket["id"]:
                        ahead = sum(1 for t in waiting if t.get("pool") == pool and t["id"] != ticket["id"]
                                    and _effective_priority(cfg, t, now) >= _effective_priority(cfg, ticket, now))
                        d = {"decision": QUEUED, "pool": pool, "class": ticket["class"],
                             "reason": f"{ahead} task(s) ahead in the {pool} queue"}
                        refreshes = 0
                    elif inputs is None or (inputs["managed"] != managed and refreshes < 2):
                        # Became the head since the last look, or a managed task started or
                        # ended after ps ran: read again outside the lock, then decide.
                        retry_now = True
                        refreshes += 1
                    else:
                        refreshes = 0
                        snap, obs = inputs["snap"], inputs["obs"]
                        d = decide(decide_cfg, ticket["class"], snap, live, obs, cwd=cwd, now=now,
                                   adaptive_state=inputs["adaptive"])
                        if obs is None and d["decision"] == QUEUED:
                            d = dict(d, decision=GRANTED, reason="ps unavailable: failing open")
                        if disk_mode != "off" and d["decision"] != REJECTED:
                            gate = disk_gate(cfg, ticket, everyone, obs, now)
                            red = gate.get("light") == RED
                            if d["decision"] == GRANTED and red and disk_mode == "on" and backfill_logged is not True:
                                opportunity = backfill_shadow(cfg, ticket, everyone, now, gate)
                                if opportunity and opportunity["head_protected"] != backfill_logged:
                                    logs.append((ticket, gate, "backfill_shadow", opportunity))
                                    backfill_logged = opportunity["head_protected"]
                            if d["decision"] == GRANTED and red and disk_mode == "on" and backfill:
                                gate = backfill_gate(cfg, ticket, everyone, gate, now)
                                red = gate.get("light") == RED
                            if d["decision"] == GRANTED and red and disk_mode == "on":
                                d = dict(d, decision=QUEUED, reason=gate["reason"], disk_red=True, gate=gate)
                                if logged != gate.get("position"):
                                    logged = gate.get("position")
                                    logs.append((ticket, gate, "red", None))
                            elif d["decision"] == GRANTED and red and logged != "shadow":
                                logged = "shadow"
                                logs.append((ticket, gate, "would_red", None))
                        if d["decision"] == GRANTED:
                            info = _info(t0, t_cpu0)
                            grant_extra = {}
                            if disk_mode != "off" and gate:
                                grant_extra = {"need": ticket.get("need"), "free0": gate.get("free"),
                                               "others_at_grant": 1 if gate.get("reserves") else 0,
                                               "queue_id": ticket.get("queue_id"), "typical_s": 900,
                                               "agent": ticket.get("agent"), "session": ticket.get("session")}
                                if gate.get("light") == GREEN:
                                    logs.append((ticket, gate, "grant" if disk_mode == "on" else "would_grant",
                                                 {"wait_s": info["wait_s"], "backfilled": bool(gate.get("backfilled"))}))
                            lease = _grant_lease(cfg, ticket, d, reservation_ttl,
                                                 dict(extra or {}, snap0=_brief(snap), wait_s=info["wait_s"],
                                                      sched_cpu_s=info["sched_cpu_s"], **grant_extra))
                            _unlink(tpath)
                            result = ("granted", lease, d, info)
                        elif d["decision"] == REJECTED:
                            _unlink(tpath)
                            result = ("rejected", None, d, dict(_info(t0, t_cpu0), ticket=ticket))
                    if result is None and not retry_now:
                        # Still queued. Say what holds this waiter back, for everyone else's disk gate:
                        # space is not kept for one that waits for a slot (see disk_gate).
                        wait_on = "disk" if d.get("disk_red") else "slot"
                        if ticket.get("wait_on") != wait_on:
                            ticket["wait_on"] = wait_on
                            _write_json(tpath, ticket)
            except SchedBusy:
                # Someone holds the lock past our try: still queued, the place is kept. Never
                # an error and never a start without a lease (16.11: 278 such errors in a day).
                d = dict(busy)
            for rec in logs:
                _log_decision(*rec)
            if result is not None:
                return result
            if retry_now:
                continue
            if on_wait and (last is None or last.get("reason") != d.get("reason")):
                on_wait(d, now - t0)
            last = d
            if now >= deadline:
                _unlink(tpath)
                info = _info(t0, t_cpu0)
                info["ticket"] = ticket
                if disk_mode == "on" and not d.get("disk_red"):
                    # No timeout path may start without an atomic disk reservation.
                    g = disk_gate(cfg, ticket, tickets(now) + [ticket], None, now)
                    d = dict(d, disk_red=g["light"] == RED, gate=g,
                             reason=g["reason"] if g["light"] == RED else d["reason"])
                elif source == "hook" and disk_mode != "on" and cfg["pools"][pool].get("disk"):
                    # A hook behind another ticket might never have checked its volume.
                    why = disk_check(cfg, cwd, snapshot())
                    if why:
                        return "rejected", None, dict(d, decision=REJECTED, reason=why), info
                return "timeout", None, d, info
            if d.get("busy"):
                step = random.uniform(0.05, 0.25)   # the lock frees within moments: no backoff
            else:
                # Back off to 3 s while waiting long; jitter so waiters don't align.
                step = min(3.0, poll * (1 + (now - t0) / 60.0)) * random.uniform(0.8, 1.2)
            delay = max(0.05, min(step, deadline - now))
            if source == "run" and disk_mode == "on" and sleep is time.sleep:
                if wake is None:
                    wake = QueueWake()
                    continue  # recheck after subscribing, before blocking on events
                wake.wait(delay)
            else:
                sleep(delay)
    except BaseException:
        _unlink(tpath)
        raise
    finally:
        if wake is not None:
            wake.close()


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
                "not_started": sum(r.get("outcome") in ("not_started", "rejected") for r in rs),
                "ok_per_hour": round(len(ok) / span_h, 2) if rs else 0.0,
                "wait_p50_s": _pct([r.get("wait_s", 0) for r in rs], 0.5),
                "wait_p90_s": _pct([r.get("wait_s", 0) for r in rs], 0.9),
                "run_p50_s": _pct([r.get("run_s", 0) for r in ok], 0.5),
                "scratch_growth_p50_bytes": _pct([r["scratch_growth_bytes"] for r in ok
                                                  if "scratch_growth_bytes" in r], 0.5),
                "latency_p50_s": _pct([r.get("wait_s", 0) + r.get("run_s", 0) for r in rs], 0.5),
                "latency_p90_s": _pct([r.get("wait_s", 0) + r.get("run_s", 0) for r in rs], 0.9),
                "bypassed": sum(1 for r in rs if r.get("outcome", "").endswith("bypass")
                                or r.get("admission") in ("timeout", "bypass")),
                "sched_cpu_s": round(sum(r.get("sched_cpu_s", 0) for r in rs), 3)}

    by_class, by_source = {}, {}
    for r in recs:
        by_class.setdefault(r.get("class", "default"), []).append(r)
        by_source.setdefault(r.get("source", "unknown"), []).append(r)
    return {"v": V, "hours": hours, "all": summary(recs),
            "classes": {k: summary(v) for k, v in sorted(by_class.items())},
            "sources": {k: summary(v) for k, v in sorted(by_source.items())}}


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
        demand = sum(1 for r in recs if r.get("wait_s", 0) >= a.get("demand_wait_s", 30)
                     or (r.get("source") == "hook" and r.get("admission") == "timeout"))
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


def adapt_unlocked(cfg, pool):
    """adapt() under SchedLock, with the task log (up to 1 MB of JSON) read before the lock
    and only when an evaluation is due: parsing it under the lock held it for seconds."""
    a = cfg.get("adaptive") or {}
    if not a.get("enabled"):
        return
    now = time.time()
    if now - ((load_adaptive().get("pools") or {}).get(pool) or {}).get("last_eval", 0) < a.get("eval_s", 120):
        return
    recs = read_tasks(now - a.get("window_s", 1800))
    with SchedLock(wait=2):
        adapt(cfg, pool, now=now, records=recs)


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
    if lease and lease.data.get("agent"):
        rec["agent"] = lease.data["agent"]
    if lease and lease.data.get("queue_id"):
        rec["queue_id"] = lease.data["queue_id"]
    rec.update(extra or {})
    record_task(rec)
    if lease is not None:
        lease.release()
    try:
        adapt_unlocked(cfg, pool_of(cfg, cls))
    except Exception as exc:
        log_error("adapt", exc)


def git_head(cwd):
    """Best-effort commit ID. Never read or log the working tree contents."""
    try:
        result = subprocess.run(["/usr/bin/git", "-C", cwd, "rev-parse", "--verify", "HEAD"],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=1, text=True, errors="replace")
    except (OSError, subprocess.TimeoutExpired):
        return None
    head = result.stdout.strip()
    return head if result.returncode == 0 and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", head) else None


# --- Hung builds (13.11) -----------------------------------------------------------------------------
# A build that hangs holds a pool slot, and the agent who started it sits blocked in its tool call:
# nothing can be said to it until the command returns. So the wrapper is the one place that can act.
# Hung = far longer than this label usually takes AND its process tree has spent no CPU for a while.
# If others are queued, the wrapper warns, waits a grace period, then stops the command and leaves a
# plain explanation in its output; the agent's tool call returns and it reads why. If nobody waits,
# it only warns. heuristics in arm.json → watchdog.mode: off / shadow (warn only) / on.
WATCHDOG_DEFAULTS = {"mode": "on", "factor": 3, "min_s": 900, "no_history_s": 1800, "idle_s": 300,
                     "idle_cpu_s": 2.0, "grace_s": 90, "tick_s": 20, "history_days": 30, "min_samples": 5}


def watchdog_cfg(cfg):
    return _merge(WATCHDOG_DEFAULTS, (cfg or {}).get("watchdog") or {})


def typical_run_s(label, now=None, days=30, min_samples=5):
    """p90 of how long this label ran when it finished on its own; None without enough history."""
    now = now or time.time()
    runs = sorted(float(t["run_s"]) for t in read_tasks(now - days * 86400)
                  if t.get("label") == label and t.get("outcome") in ("ok", "fail") and (t.get("run_s") or 0) > 0)
    if len(runs) < min_samples:
        return None
    return runs[min(len(runs) - 1, int(len(runs) * 0.9))]


def parse_cputime(text):
    """ps TIME: [[dd-]hh:]mm:ss[.xx] → seconds."""
    text = text.strip()
    days = 0
    if "-" in text:
        d, text = text.split("-", 1)
        days = int(d)
    parts = [float(x) for x in text.split(":")]
    secs = 0.0
    for x in parts:
        secs = secs * 60 + x
    return days * 86400 + secs


def tree_cpu_s(root):
    """CPU seconds spent by a process and all its descendants, or None."""
    try:
        out = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,time="], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    kids, cpu = {}, {}
    for line in out.splitlines():
        f = line.split()
        if len(f) < 3:
            continue
        try:
            pid, ppid = int(f[0]), int(f[1])
            cpu[pid] = parse_cputime(f[2])
        except ValueError:
            continue
        kids.setdefault(ppid, []).append(pid)
    if root not in cpu:
        return None
    total, stack = 0.0, [root]
    while stack:
        pid = stack.pop()
        total += cpu.get(pid, 0.0)
        stack.extend(kids.get(pid, []))
    return total


def tree_pids(root):
    try:
        out = subprocess.run(["ps", "-A", "-o", "pid=,ppid="], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return [root]
    kids = {}
    for line in out.splitlines():
        f = line.split()
        if len(f) == 2 and f[0].isdigit() and f[1].isdigit():
            kids.setdefault(int(f[1]), []).append(int(f[0]))
    seen, stack = [], [root]
    while stack:
        pid = stack.pop()
        seen.append(pid)
        stack.extend(kids.get(pid, []))
    return seen


def hang_limit_s(wd, typical):
    return max(wd["min_s"], wd["factor"] * typical) if typical else max(wd["min_s"], wd["no_history_s"])


def hang_verdict(wd, elapsed, typical, samples, waiting):
    """None, "warn" (looks hung, nobody waits or shadow mode) or "stop".
    samples: [(t, cpu_s)] oldest first, the last one now."""
    if wd["mode"] == "off" or elapsed < hang_limit_s(wd, typical) or len(samples) < 2:
        return None
    now_t, now_cpu = samples[-1]
    window = [s for s in samples if now_t - s[0] >= wd["idle_s"]]
    if not window:
        return None   # not watched long enough to call it idle
    then_t, then_cpu = window[-1]
    if now_cpu - then_cpu > wd["idle_cpu_s"]:
        return None
    return "stop" if waiting and wd["mode"] == "on" else "warn"


def _minutes(s):
    return f"{max(1, round(s / 60))} мин"


class HangWatch:
    """Watches one managed command from the wrapper. Never touches anything but that command's tree."""

    def __init__(self, cfg, child, label, t_start, quiet=False, clock=time.time, cpu=tree_cpu_s,
                 waiting=None, say=None):
        self.wd = watchdog_cfg(cfg)
        self.child, self.label, self.t_start, self.quiet = child, label, t_start, quiet
        self.clock, self.cpu = clock, cpu
        self.waiting = waiting or (lambda: len(disk_order(cfg, tickets(self.clock()), self.clock())))
        self.say = say or _say
        self.typical = typical_run_s(label, days=self.wd["history_days"], min_samples=self.wd["min_samples"])
        self.samples, self.warned_at, self.stopped = [], None, False
        self.stop_event = threading.Event()
        self.thread = None

    def tick(self):
        """One check; returns the verdict acted on."""
        now = self.clock()
        cpu = self.cpu(self.child.pid)
        if cpu is None:
            return None
        self.samples.append((now, cpu))
        # Keep the newest sample at least idle_s old (the comparison point) and everything after it.
        older = [i for i, s in enumerate(self.samples) if now - s[0] >= self.wd["idle_s"]]
        if older:
            self.samples = self.samples[older[-1]:]
        elapsed = now - self.t_start
        waiting = self.waiting()
        verdict = hang_verdict(self.wd, elapsed, self.typical, self.samples, waiting)
        if verdict is None:
            self.warned_at = None
            return None
        usual = f"обычно ~{_minutes(self.typical)}" if self.typical else "истории ещё нет"
        idle = _minutes(self.wd["idle_s"])
        if self.warned_at is None:
            self.warned_at = now
            queue_log({"event": "hang_suspected", "label": self.label, "elapsed_s": int(elapsed),
                       "typical_s": self.typical, "waiting": waiting, "verdict": verdict})
            tail = (f"в очереди ждут {waiting}; если за {int(self.wd['grace_s'])} с ничего не изменится, ARM её прервёт"
                    if verdict == "stop" else "никто не ждёт, ARM её не трогает")
            self.say(f"«{self.label}» идёт {_minutes(elapsed)} ({usual}) и {idle} не тратит процессор — "
                     f"похоже, зависла; {tail}.")
            return verdict
        if verdict == "stop" and now - self.warned_at >= self.wd["grace_s"] and not self.stopped:
            self.stopped = True
            queue_log({"event": "hang_stopped", "label": self.label, "elapsed_s": int(elapsed),
                       "typical_s": self.typical, "waiting": waiting})
            self.terminate()
        return verdict

    def terminate(self):
        pids = tree_pids(self.child.pid)
        for sig in (signal.SIGTERM, signal.SIGKILL):
            for pid in reversed(pids):
                try:
                    os.kill(pid, sig)
                except OSError:
                    pass
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline and self.child.poll() is None:
                time.sleep(0.5)
            if self.child.poll() is not None:
                return

    def report(self, elapsed):
        usual = f"обычно такая команда идёт ~{_minutes(self.typical)}" if self.typical else "истории у этой команды ещё нет"
        return (f"ARM прервал «{self.label}»: она шла {_minutes(elapsed)} ({usual}), {_minutes(self.wd['idle_s'])} "
                f"не тратила процессор и держала место в очереди, где ждали другие сборки. Скорее всего, завис тест "
                f"или процесс ждёт ввода. Посмотри вывод выше: на каком тесте или шаге встало; почини причину и "
                f"запусти снова. Повторить как есть без проверки — скорее всего, зависнет опять.")

    def start(self):
        if self.wd["mode"] == "off":
            return

        def loop():
            while not self.stop_event.wait(self.wd["tick_s"]):
                if self.child.poll() is not None:
                    return
                try:
                    self.tick()
                except Exception as exc:   # the watch must never break the build
                    log_error("hang watch", exc)
                    return
                if self.stopped:
                    return

        self.thread = threading.Thread(target=loop, daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        if self.thread is not None:
            self.thread.join(timeout=5)


def run(argv, cls=None, cwd=None, priority=None, nice=None, max_wait=None, paths=None, quiet=False, retry_ticket=None):
    """Admission + managed execution. Returns the command's exit code."""
    if not argv:
        _say("nothing to run")
        return 2
    cwd = os.path.realpath(cwd or os.getcwd())
    cfg = None
    lease = None
    admission, info, decision = "bypass", {"wait_s": 0.0}, {}
    label = _label(argv)
    swift = swift_argv(argv)
    if retry_ticket and not swift:
        _say("--ticket requires a direct swift build or swift test command")
        return EX_TEMPFAIL
    try:
        cfg = load_config()
        for p in cfg.get("problems", []):
            _say(p)
        if cls is None:
            cls = cmdclass.command_class(" ".join(_shellquote(a) for a in argv)) or "default"
        if not retry_ticket and not cfg.get("enabled", True) and not disk_enforced(cfg, cls):
            admission = "disabled"
        else:
            def on_wait(d, waited):
                if not quiet:
                    _say(f"waiting ({d.get('reason')})")
            session = os.environ.get("CODEX_THREAD_ID") or os.environ.get("CLAUDE_SESSION_ID") or ""
            admission, lease, decision, info = acquire(cfg, cls, cwd=cwd, label=label, priority=priority,
                                                       paths=paths, max_wait=max_wait, on_wait=on_wait,
                                                       retry_ticket=retry_ticket, argv_hash=argv_digest(swift),
                                                       backfill=bool(swift and swift[1] == "test" and "--skip-build" in swift),
                                                       queue_key=_queue_key({"session_id": session}, cwd,
                                                                            "run:" + repr(argv)))
    except SchedBusy as exc:   # acquire() waits through a busy lock; never a start without a lease
        log_error("run/acquire", exc)
        _say("not started: the ARM scheduler stayed busy, retry the command")
        return EX_TEMPFAIL
    except Exception as exc:   # ARM itself failed: run the command anyway
        log_error("run/acquire", exc)
        if retry_ticket or disk_enforced(cfg or default_config(), cls):
            _say("not started: ARM could not verify disk admission")
            return EX_TEMPFAIL
        _say(f"internal error, running without a lease: {exc}")
        admission, lease = "error", None
        cls = cls or "default"
    if admission in ("rejected", "cancelled") or (admission == "timeout" and (
            decision.get("disk_red") or (cfg and (cfg.get("on_timeout") == "fail" or disk_enforced(cfg, cls))))):
        ended = time.time()
        if cfg:
            ticket = info.get("ticket") or {}
            record_task({"id": ticket.get("id") or uuid.uuid4().hex[:12],
                         "queue_id": ticket.get("queue_id") or retry_ticket, "reason": decision.get("reason"),
                         "class": cls, "pool": pool_of(cfg, cls), "source": "run", "label": label,
                         "enqueued": ended - info.get("wait_s", 0), "ended": ended,
                         "wait_s": info.get("wait_s", 0), "run_s": 0, "exit": EX_TEMPFAIL,
                         "outcome": "not_started", "admission": admission})
        if admission == "timeout" and decision.get("disk_red"):
            ticket = park_ticket(info["ticket"], decision["gate"], cfg)
            _say(red_text(ticket, decision["gate"], info["wait_s"]))
        else:
            _say(f"not started: {decision.get('reason')}")
        return EX_TEMPFAIL
    if admission == "timeout":
        _say(f"waited {info.get('wait_s', 0):.0f} s ({decision.get('reason')}); running anyway")
    elif admission == "granted" and not quiet and info.get("wait_s", 0) >= 1:
        _say(f"started after {info['wait_s']:.0f} s in the queue")

    scratch = swift_scratch(swift, cwd)
    allocated_before = allocated_bytes(scratch)
    head_before = git_head(cwd) if swift else None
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
    stop_sampling = sampler = None
    if lease is not None:
        from diskcare import proc_start
        lease.update(child_pid=child.pid, child_start=proc_start(child.pid))
        if allocated_before is not None:
            stop_sampling = threading.Event()

            def sample_scratch():
                while not stop_sampling.wait(5):
                    publish_scratch_growth(lease, scratch, allocated_before)

            sampler = threading.Thread(target=sample_scratch, daemon=True)
            sampler.start()

    # Ctrl-C reaches the child directly (same process group); the wrapper waits for
    # it. SIGTERM/SIGHUP sent to the wrapper (an agent cancelling the command, or
    # `arm cancel`) are forwarded to the child.
    def forward(signum, _frame):
        try:
            child.send_signal(signum)
        except OSError:
            pass

    watch = None
    if lease is not None and cfg:
        try:
            watch = HangWatch(cfg, child, label, t_start, quiet=quiet)
            watch.start()
        except Exception as exc:
            log_error("hang watch start", exc)
            watch = None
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
        if watch is not None:
            watch.stop()
        if sampler is not None:
            stop_sampling.set()
            sampler.join()
        for s, h in old.items():
            signal.signal(s, h)
    code = rc if rc >= 0 else 128 + (-rc)
    outcome = "ok" if rc == 0 else ("cancelled" if rc < 0 else "fail")
    if watch is not None and watch.stopped:
        outcome = "hung"
        _say(watch.report(time.time() - t_start))
    if cfg:
        allocated_after = allocated_bytes(scratch) if allocated_before is not None else None
        extra = ({"scratch_growth_bytes": allocated_after - allocated_before}
                 if allocated_after is not None else None)
        if head_before:
            head_after = git_head(cwd)
            extra = dict(extra or {}, git_head_start=head_before, git_head_end=head_after)
        finish(cfg, lease, outcome, code, admission, info, t_start, cls, label, "run", extra=extra)
    elif lease:
        lease.release()
    return code


def swift_argv(argv):
    if len(argv) >= 2 and os.path.basename(argv[0]) == "swift" and argv[1] in ("build", "test"):
        return [os.path.normpath(argv[0]), *argv[1:]]
    return None


def hook_swift_argv(command):
    # Only suggest a managed retry for a direct argv. A shell expression may
    # have side effects, expansions or a different meaning when run as argv.
    if re.search(r"[;&|()`$<>*?\[\]{}~#\n\r]", command):
        return None
    try:
        return swift_argv(shlex.split(command))
    except ValueError:
        return None


def argv_digest(argv):
    return hashlib.sha256(json.dumps(argv).encode()).hexdigest() if argv else None


def swift_scratch(argv, cwd):
    if not argv or "--scratch-path" not in argv:
        return None
    index = argv.index("--scratch-path") + 1
    if index >= len(argv) or not argv[index]:
        return None
    path = os.path.realpath(os.path.join(cwd, argv[index]))
    return path if path.startswith(cwd + os.sep) else None


def allocated_bytes(path):
    """Bounded telemetry for explicit scratch paths. APFS shares blocks, so this is advisory."""
    if not path:
        return None
    if not os.path.exists(path):
        return 0
    pending = [path]
    blocks = count = 0
    deadline = time.monotonic() + 0.025
    try:
        device = os.stat(path).st_dev
        while pending:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    count += 1
                    if count > 8000 or time.monotonic() >= deadline:
                        return None
                    st = entry.stat(follow_symlinks=False)
                    if st.st_dev != device:
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        pending.append(entry.path)
                    elif st.st_nlink == 1 and entry.is_file(follow_symlinks=False):
                        blocks += st.st_blocks
    except OSError:
        return None
    return blocks * 512


def publish_scratch_growth(lease, path, baseline):
    current = allocated_bytes(path)
    # An incomplete scan must invalidate the previous estimate.
    growth = current - baseline if current is not None else None
    if growth != lease.data.get("scratch_growth_bytes"):
        lease.update(scratch_growth_bytes=growth)


def _shellquote(s):
    return s if re.match(r"^[A-Za-z0-9_./=:@%+-]+$", s) else "'" + s.replace("'", "'\\''") + "'"


# --- Disk queue: green / red light by disk space ----------------------------------------
#
# Extends the scheduler above; it is not a second one. New heavy work waits for permission in
# the hook. Running work is never touched: no signals, no rewriting, no cwd change, nothing
# written to an agent's chat beyond the hook's own answer.
# heuristics.arm_disk_queue (engine config.json): off / shadow (default: writes what it would
# decide, delays nothing) / on.

DISK_DEFAULTS = {"floor_gb": 8, "floor_idle_gb": 6, "backfill": "shadow", "cleanup": "shadow", "park_ttl_s": 900, "margin": 1.25, "min_need_gb": 0.3,
                 # Without history: about the p90–max of 578 finished tasks on the development
                 # Mac (swift test p90 1.5, max 7.4 GB; xcodebuild p90 1.8, max 5.4 GB). A build in
                 # a folder with no build output yet is taken at this value or more.
                 "default_need_gb": {"xcodebuild": 4, "swift build": 3, "swift test": 3, "build": 3, "test": 3,
                                     "install": 1.5, "sim": 1.5, "default": 1}}
NEED_HISTORY = os.path.join(ARM_DIR, "need-history.json")
LAST_CLEAR = os.path.join(ARM_DIR, "last-clear.json")
RESERVE_MAX_S = 2 * 3600        # a reservation nobody closed stops counting after this
OBSERVED_RESERVE = 0.5          # builds without a lease: half the default, age unknown
NEED_SAMPLES = 20
_LOG_DEFAULT = os.path.join(STATE_DIR, "queue.jsonl") if os.environ.get("DISKCARE_STATE_DIR") \
    else os.path.join(HOME, "Library", "Logs", "diskcare-queue.jsonl")
QUEUE_LOG = os.environ.get("ARM_QUEUE_LOG") or _LOG_DEFAULT
GREEN, RED = "green", "red"


def queue_mode():
    try:
        with open(ENGINE_CONFIG, encoding="utf-8") as fh:
            mode = ((json.load(fh) or {}).get("heuristics") or {}).get("arm_disk_queue", "shadow")
    except FileNotFoundError:
        return "shadow"
    except (OSError, ValueError, AttributeError):
        return "shadow"   # delays nothing
    return mode if mode in ("off", "shadow", "on") else "shadow"


def disk_enforced(cfg, cls):
    return queue_mode() == "on" and cfg["pools"][pool_of(cfg, cls)].get("disk", False)


def disk_cfg(cfg):
    return _merge(DISK_DEFAULTS, (cfg or {}).get("disk_queue") or {})


def _free_now():
    v = _volume_info(DATA_VOLUME)
    return v["free"] if v else None


def _short(path):
    return path.replace(HOME, "~", 1) if isinstance(path, str) else path


def _gb(b):
    return f"{(b or 0) / GB:.1f}".replace(".", ",") + " ГБ"


def _repo_key(cwd):
    if not cwd:
        return "?"
    real = os.path.realpath(cwd)
    return real.split("/.claude/worktrees/", 1)[0] if "/.claude/worktrees/" in real else real


def predict_need(cfg, cls, label, cwd):
    """(bytes, why). History of this repository and command, with a margin; else a default.
    A folder with no build output yet is a full build: history of incremental ones is too low."""
    dq = disk_cfg(cfg)
    defaults = dq["default_need_gb"]
    base = float(defaults.get(label) or defaults.get(cls) or defaults.get("default", 1)) * GB
    hist = (_read_json(NEED_HISTORY) or {}).get(f"{_repo_key(cwd)}|{label}") or []
    fresh = bool(cwd) and cls in ("build", "test") and not any(
        os.path.isdir(os.path.join(cwd, d)) for d in (".build", "DerivedData", "build"))
    if len(hist) >= 3:
        vals = sorted(hist)
        p90 = vals[min(len(vals) - 1, int(len(vals) * 0.9))]
        need = max(p90 * float(dq["margin"]), float(dq["min_need_gb"]) * GB)
        why = f"история этого репозитория: {len(hist)} замеров, с запасом"
        if fresh and need < base:
            return int(base), "первая сборка в этой папке: значение по умолчанию"
        return int(need), why
    return int(base), "истории нет: значение по умолчанию"


def learn_need(lease, free_now, others):
    """Measured growth goes into history only when nothing else was running: otherwise the
    difference in free space belongs to everyone."""
    f0 = lease.get("free0")
    if f0 is None or free_now is None or others or lease.get("others_at_grant"):
        return None
    growth = max(0, f0 - free_now)
    key = f"{_repo_key(lease.get('cwd'))}|{lease.get('label') or lease.get('class')}"
    data = _read_json(NEED_HISTORY) or {}
    data[key] = (data.get(key) or [])[-(NEED_SAMPLES - 1):] + [growth]
    _write_json(NEED_HISTORY, data)
    return growth


def _holder_alive(lease):
    pid = lease.get("agent_pid")
    return not isinstance(pid, int) or _pid_alive(pid)


def observed_lease(pid, pool, obs, live):
    """Match an observed root to a verified lease, never by subtracting counts."""
    chain = {pid}
    parents = getattr(obs, "parents", {})
    parent = parents.get(str(pid))
    while parent and parent > 1 and parent not in chain:
        chain.add(parent)
        parent = parents.get(str(parent))
    for lease in live:
        if lease.get("pool") != pool:
            continue
        hook = lease.get("expires") is not None
        bound = lease.get("agent_pid" if hook else "child_pid")
        start = lease.get("agent_start" if hook else "child_start")
        if not start or bound not in chain:
            continue
        if hook and getattr(obs, "labels", {}).get(str(pid)) != lease.get("label"):
            continue
        from diskcare import proc_start
        if proc_start(bound) == start:
            return lease.get("id")
    return None


def reserves(cfg, now=None, obs=None, skip=None):
    """Hold each live task’s full estimate until completion."""
    now = now or time.time()
    items = []
    live = leases(now, include_expired=True)
    covered = []
    for l in live:
        pool = l.get("pool")
        need = l.get("need")
        if need is None or l.get("id") == skip:
            continue
        if not _holder_alive(l) or (not l.get("alive") and now - l.get("started", now) > RESERVE_MAX_S):
            continue
        item = {"id": l.get("id"), "label": l.get("label"), "bytes": int(need)}
        growth = l.get("scratch_growth_bytes")
        if isinstance(growth, int):
            item["scratch_growth_bytes"] = growth
            item["estimated_remaining_bytes"] = max(0, int(need) - max(0, growth))
        items.append(item)
        covered.append(l)
    defaults = disk_cfg(cfg)["default_need_gb"]
    for pool, seen in (obs or {}).items():
        q = cfg["pools"].get(pool) or {}
        if not q.get("disk") or q.get("long_lived"):
            continue
        for pid, _age in seen:
            if observed_lease(pid, pool, obs, covered):
                continue
            items.append({"id": f"observed-{pool}-{pid}", "label": "вне очереди", "observed": True,
                          "bytes": int(float(defaults.get("default", 1) if pool == "default" else defaults.get("build", 3))
                                       * OBSERVED_RESERVE * GB)})
    return items, sum(i["bytes"] for i in items)


def disk_order(cfg, all_tickets, now):
    """Disk-using tickets in one order, parked ones keep their place."""
    mine = [t for t in all_tickets if (cfg["pools"].get(t.get("pool")) or {}).get("disk")]
    return sorted(mine, key=lambda t: (-_effective_priority(cfg, t, now), t.get("enqueued", 0), t["id"]))


def disk_gate(cfg, ticket, all_tickets, obs, now, free=None):
    """Green only if free − reserves − what the head of the line needs − own need stays above the floor.
    Only the head is held for (13.11): summing every waiter ahead asked the fourth in line for
    floor + 3 × 3 GB + its own, so on a Mac hovering at 9–12 GB free nothing ever started and the
    queue stood for hours with no build running. The head still cannot be overtaken by anyone who
    would delay it, and each waiter becomes the head in its turn (aging).
    With no build running or reserved, the lower idle floor applies: a lone build may start.
    Space is held only for a waiter the disk is holding back (15.11). One that waits for a slot
    of its own pool (wait_on "slot": the pool is full, it is not its pool's head, memory or CPU)
    could not use the space anyway: a sim script stood first for 3.7 h behind a booted simulator
    and its 1.5 GB kept five builds red with the compile pool empty. It is held for again as soon
    as its slot frees and the disk becomes what it waits for.
    Missing measurements and errors deny admission in enforced mode."""
    try:
        floor = float(disk_cfg(cfg)["floor_gb"]) * GB
        idle_floor = float(disk_cfg(cfg).get("floor_idle_gb", disk_cfg(cfg)["floor_gb"])) * GB
        free = _free_now() if free is None else free
        order = disk_order(cfg, all_tickets, now)
        ids = [t["id"] for t in order]
        pos = ids.index(ticket["id"]) + 1 if ticket["id"] in ids else len(ids) + 1
        ahead = order[:pos - 1]
        contenders = [t for t in ahead if t.get("wait_on") != "slot"]
        ahead_need = int(contenders[0].get("need") or 0) if contenders else 0
        res_items, res = reserves(cfg, now, obs)
        if not res and not contenders:
            floor = min(floor, idle_floor)
        need = int(ticket.get("need") or 0)
        out = {"position": pos, "waiting": len(order), "free": free, "reserves": res, "need": need,
               "ahead_need": ahead_need, "ahead_on_slot": len(ahead) - len(contenders),
               "floor": int(floor), "need_why": ticket.get("need_why"),
               "observed_reserved": sum(i["bytes"] for i in res_items if i.get("observed"))}
        if free is None:
            return dict(out, light=RED, reason="не удалось измерить диск")
        left = free - res - ahead_need - need
        out["left"] = left
        if left >= floor:
            return dict(out, light=GREEN, reason=f"после сборки останется {_gb(left)}, пол {_gb(floor)}")
        parts = [f"свободно {_gb(free)}"]
        if res:
            parts.append(f"идущие сборки держат {_gb(res)}")
        if ahead_need:
            parts.append(f"первому в очереди нужно {_gb(ahead_need)}")
        parts.append(f"вам нужно ~{_gb(need)}")
        parts.append(f"пол {_gb(floor)}")
        return dict(out, light=RED, reason=", ".join(parts))
    except Exception as exc:
        log_error("disk gate", exc)
        return {"light": RED, "reason": "ошибка проверки диска", "position": 0, "error": True}


def backfill_shadow(cfg, ticket, all_tickets, now, gate):
    """Observe which disk-blocked candidates fit, with or without protecting the head."""
    if gate.get("error") or gate.get("free") is None or gate.get("position", 0) < 2:
        return None
    available = gate["free"] - gate["reserves"] - gate["floor"]
    if available < gate["need"]:
        return None
    head = disk_order(cfg, all_tickets, now)[0]
    head_need = int(head.get("need") or 0)
    return {"head_id": head.get("queue_id") or head["id"], "head_need": head_need,
            "head_protected": head_need > 0 and available - gate["need"] >= head_need}


def backfill_gate(cfg, ticket, all_tickets, gate, now):
    """Opt-in managed test lane. Preserve the head and every live earlier waiter."""
    if disk_cfg(cfg).get("backfill") != "on" or gate.get("error") or gate.get("free") is None:
        return gate
    order = disk_order(cfg, all_tickets, now)
    ahead = order[:gate["position"] - 1]
    protected = [t for i, t in enumerate(ahead) if i == 0 or not t.get("parked_until")]
    if len(protected) == len(ahead) or any(t["pool"] == ticket["pool"] for t in protected):
        return gate
    required = sum(int(t.get("need") or 0) for t in protected)
    left = gate["free"] - gate["reserves"] - required - gate["need"]
    if left < gate["floor"]:
        return gate
    return dict(gate, light=GREEN, backfilled=True, left=left,
                reason="сохранён резерв для первой заявки и активных заявок впереди")


def queue_log(rec):
    """One line per decision. Commands only in classified form: no arguments, no secrets."""
    try:
        rec = dict(rec, ts=time.strftime("%Y-%m-%dT%H:%M:%S"), epoch=int(time.time()), mode=queue_mode())
        clear = _read_json(LAST_CLEAR)
        if clear and time.time() - clear.get("epoch", 0) < 900:
            rec.setdefault("clear", {k: clear.get(k) for k in ("id", "acted", "freed", "would", "target", "stage")})
        os.makedirs(os.path.dirname(QUEUE_LOG), exist_ok=True)
        _append_capped(QUEUE_LOG, json.dumps(rec, ensure_ascii=False), 4 * 1024 * 1024)
    except Exception as exc:
        log_error("queue log", exc)


def _log_decision(ticket, gate, event, extra=None):
    rec = {"event": event, "id": ticket.get("queue_id") or ticket.get("id"), "ticket": ticket.get("id"),
           "who": ticket.get("agent") or ticket.get("source"), "session": ticket.get("session"),
           "cwd": _short(ticket.get("cwd")), "command": ticket.get("label"), "class": ticket.get("class"),
           "light": gate.get("light"), "position": gate.get("position"), "waiting": gate.get("waiting"),
           "free": gate.get("free"), "reserves": gate.get("reserves"), "need": gate.get("need"),
           "need_why": gate.get("need_why"), "ahead_need": gate.get("ahead_need"), "floor": gate.get("floor"),
           "reason": gate.get("reason")}
    rec.update(extra or {})
    queue_log(rec)


def park_ticket(ticket, gate, cfg, now=None):
    """The hook's wait ended, red. The place stays for park_ttl_s without a live waiter, so the
    agent's retry of the same command finds it (see acquire)."""
    now = now or time.time()
    data = dict(ticket, pid=None, parked_until=now + float(disk_cfg(cfg)["park_ttl_s"]))
    _ensure_dirs()
    _write_json(os.path.join(QUEUE, ticket["id"] + ".json"), data)
    return data


def engine_modes():
    """Режимы движка, от которых зависит, освобождает ли кто-то место, пока агент ждёт."""
    defaults = {"pressure_evict": "shadow", "pressure_crisis": "shadow", "ask_live_builds": "on"}
    try:
        with open(ENGINE_CONFIG, encoding="utf-8") as fh:
            h = (json.load(fh) or {}).get("heuristics") or {}
    except (OSError, ValueError, AttributeError):
        h = {}
    return {k: (h.get(k) if h.get(k) in ("off", "shadow", "on") else v) for k, v in defaults.items()}


def clearing_text(modes=None):
    """Что на самом деле происходит с местом, пока агент ждёт. В shadow движок ничего не удаляет —
    так и говорим, а не «место расчищается»."""
    m = modes or engine_modes()
    if "on" in (m["pressure_evict"], m["pressure_crisis"]):
        return "движок освобождает место от простаивающих сборок"
    if modes is None and disk_cfg(load_config()).get("cleanup") == "on":
        return "движок может освободить место от кэшей завершённых задач"
    if m["ask_live_builds"] == "on":
        return ("сам движок место не освобождает (режим наблюдения); место появится, когда закончатся"
                " другие сборки или человек разрешит удалить простаивающие сборки — вопрос ему задаётся")
    return ("сам движок место не освобождает (режим наблюдения); место появится, когда закончатся"
            " другие сборки или его освободит человек")


def red_text(ticket, gate, wait_s, modes=None):
    wait_command = f"/usr/bin/python3 {_shellquote(os.path.abspath(__file__))} wait-space"
    return (f"ARM: красный свет, «{ticket.get('label')}» не запущена. Вы {gate.get('position')}-й в очереди на диск. "
            f"Причина: {gate.get('reason')}. Подождали {wait_s:.0f} с; {clearing_text(modes)}. "
            f"Место в очереди сохранено на {int(max(0, ticket.get('parked_for', 900)) // 60)} мин. "
            f"Дождитесь места через {wait_command} --ticket {ticket.get('queue_id') or ticket.get('id')}, "
            f"затем повторите исходную команду.")


def wait_space(cwd, timeout=600, ticket_id=None, sleep=time.sleep):
    """Wait for disk admission. A fresh hook check is still required when retrying."""
    headroom = GB // 2
    deadline = time.monotonic() + timeout
    while True:
        cfg = load_config()
        free = _free_now()
        if free is None:
            reason = "free space could not be measured"
        elif queue_mode() == "on":
            now = time.time()
            waiting = tickets(now)
            ticket = next((t for t in waiting if t.get("queue_id") == ticket_id), None) if ticket_id else None
            if ticket is None:
                return {"ready": False, "reason": "disk queue ticket missing or expired; retry the original command"}
            gate = disk_gate(cfg, ticket, waiting, observed(), now, free=free)
            reason = None if gate["light"] == GREEN and not gate.get("error") else gate["reason"]
            if reason is None:
                minimum = free - gate["left"] + gate["floor"] + headroom
                if free < minimum:
                    reason = "waiting for 0.5 GB of headroom above the disk queue floor"
        else:
            retry_cfg = dict(cfg, guard_gb=float(cfg["guard_gb"]) + headroom / GB)
            minimum = math.ceil(retry_cfg["guard_gb"] * GB)
            reason = disk_check(retry_cfg, cwd, {"volumes": [{"path": DATA_VOLUME, "free": free}]})
        if not reason:
            return {"ready": True, "free_bytes": free, "minimum_free_bytes": minimum}
        left = deadline - time.monotonic()
        if left <= 0:
            return {"ready": False, "free_bytes": free, "reason": reason}
        sleep(min(2, left))


def clear_demand(cfg, free, now=None):
    """How much the evictor should free ahead of time, or None. The daemon in pressure.py asks."""
    now = now or time.time()
    dq = disk_cfg(cfg)
    floor = float(dq["floor_gb"]) * GB
    # Clear for the first waiter the disk is holding back, as disk_gate holds space for: one that
    # waits for a slot of its own pool could not use what is cleared for it (15.11).
    order = [t for t in disk_order(cfg, tickets(now), now) if t.get("wait_on") != "slot"]
    if order:
        _, res = reserves(cfg, now, observed() or {})
        first = order[0]
        target = int(floor + res + int(first.get("need") or 0))
        if free < target:
            return {"target": target, "reason": f"в очереди {len(order)}: не хватает для первой заявки",
                    "waiting": len(order), "queue_id": first.get("queue_id") or first["id"]}
    return None


def record_clear(demand, result, acted):
    cid = "c-" + uuid.uuid4().hex[:8]
    taken = result.get("taken") or []
    freed = sum(t.get("bytes") or 0 for t in taken)
    now = int(time.time())
    previous = _read_json(LAST_CLEAR) or {}
    empty = not taken and "failed" not in result
    same = empty and previous.get("empty") and all(
        previous.get(k) == demand.get(k) for k in ("queue_id", "target", "reason")
    ) and previous.get("acted") == bool(acted)
    if not same and previous.get("empty_checks", 0) > previous.get("logged_checks", 0):
        queue_log({"event": "clear_summary", "id": previous["id"], "queue_id": previous.get("queue_id"),
                   "reason": previous.get("reason"), "target": previous.get("target"),
                   "first_epoch": previous.get("first_epoch"), "last_epoch": previous.get("epoch"),
                   "empty_checks": previous["empty_checks"]})
    rec = {"id": previous["id"] if same else cid, "epoch": now, "acted": bool(acted), "target": demand.get("target"),
           "queue_id": demand.get("queue_id"),
           "freed": freed if acted else 0, "would": 0 if acted else freed, "stage": "3",
           "reason": demand.get("reason"), "empty": empty,
           "empty_checks": previous.get("empty_checks", 0) + 1 if same else int(empty),
           "first_epoch": previous["first_epoch"] if same else now,
           "logged_epoch": previous["logged_epoch"] if same else now,
           "logged_checks": previous.get("logged_checks", 0) if same else 0}
    should_log = not same or now - rec["logged_epoch"] >= 300
    if should_log:
        rec["logged_epoch"] = now
        rec["logged_checks"] = rec["empty_checks"]
    _ensure_dirs()
    _write_json(LAST_CLEAR, rec)
    if not should_log:
        return rec
    if acted and freed > 0:
        try:
            os.utime(SPACE_WAKE, None)
        except OSError:  # no waiter yet, or the next poll will see the space
            pass
    queue_log({"event": "clear" if acted else "would_clear", "id": rec["id"], "light": None, "target": demand.get("target"),
               "queue_id": demand.get("queue_id"), "reason": demand.get("reason"), "bytes": freed,
               "failed": result.get("failed"), "empty_checks": rec["empty_checks"],
               "first_epoch": rec["first_epoch"], "items": [{"path": t.get("path"), "bytes": t.get("bytes")} for t in taken][:20]})
    return rec


# --- audit / why / queue / report ---------------------------------------------------------

_WAIT_LOOP_RX = re.compile(r"(until|while)\b[^\n]{0,200}\b(df|statvfs|disk_usage)\b")
_AGENT_RX = re.compile(r"(^|/)(claude|codex)(\s|$)")
REFUSAL_RX = re.compile(r"ARM: «([^»]*)» not started: only ([\d.]+) GB free")


def _dir_size(path, deadline):
    """Budgeted du: None means unknown, not zero."""
    left = deadline - time.time()
    if left <= 0.2 or not os.path.isdir(path):
        return None
    try:
        out = subprocess.run(["du", "-sk", "-x", path], capture_output=True, text=True, timeout=min(left, 3))
        return int(out.stdout.split()[0]) * 1024 if out.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None


def _proc_cwds(pids):
    if not pids:
        return {}
    try:
        out = subprocess.run(["lsof", "-a", "-d", "cwd", "-p", ",".join(map(str, pids)), "-Fpn"],
                             capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    res, pid = {}, None
    for line in out.splitlines():
        if line.startswith("p"):
            pid = int(line[1:])
        elif line.startswith("n") and pid:
            res[pid] = line[1:]
    return res


def _recent_refusals(seconds=7200, budget=3.0):
    """Guard refusals the agents received, read from the end of recent transcripts."""
    found, deadline, cut = [], time.monotonic() + budget, time.time() - seconds
    root = os.path.join(HOME, ".claude", "projects")
    complete = True
    for cur, _dirs, names in os.walk(root):
        for n in names:
            if time.monotonic() > deadline:
                complete = False
                return found, complete
            if not n.endswith(".jsonl"):
                continue
            p = os.path.join(cur, n)
            try:
                st = os.stat(p)
                if st.st_mtime < cut:
                    continue
                with open(p, "rb") as fh:
                    fh.seek(max(0, st.st_size - 262144))
                    tail = fh.read().decode("utf-8", "replace")
            except OSError:
                continue
            hits = REFUSAL_RX.findall(tail)
            if hits:
                found.append({"transcript": n[:-6][:12], "count": len(hits), "last_command": hits[-1][0],
                              "last_free_gb": float(hits[-1][1]), "cwd_project": os.path.basename(os.path.dirname(p))[:60]})
    return found, complete


def _job_states(window=86400):
    """Background jobs touched in the last day, by the state they report about themselves."""
    counts, base = {}, os.path.join(HOME, ".claude", "jobs")
    try:
        names = os.listdir(base)
    except OSError:
        return counts
    cut = time.time() - window
    for n in names:
        path = os.path.join(base, n, "state.json")
        try:
            if os.stat(path).st_mtime < cut:
                continue
        except OSError:
            continue
        state = (_read_json(path) or {}).get("state") or "неизвестно"
        counts[state] = counts.get(state, 0) + 1
    return counts


def audit(cfg=None):
    """Who works, who builds, who waits, and how we know. "unknown" is a real answer."""
    cfg = cfg or load_config()
    now = time.time()
    rows = ps_table() or []
    deadline = now + 8
    sources = ["ps", "lsof cwd", "arm/queue", "arm/leases", "state.json задач за сутки", "хвосты транскриптов за 2 ч"]
    waiting = tickets(now)
    live = leases(now, include_expired=True)
    agents = [(pid, age, cmd) for pid, _ppid, age, cmd in rows if _AGENT_RX.search(cmd)] if rows and len(rows[0]) == 4 else []
    cwds = _proc_cwds([a[0] for a in agents][:60])
    builds = []
    loops = []
    for row in rows:
        pid, age, cmd = row[0], row[-2], row[-1]
        if OBSERVED_RX["compile"].search(cmd) or OBSERVED_RX["install"].search(cmd):
            builds.append({"pid": pid, "since_s": age, "what": cmd.split(" ", 1)[0].rsplit("/", 1)[-1]})
        elif _WAIT_LOOP_RX.search(cmd):
            loops.append({"pid": pid, "since_s": age})
    build_cwds = _proc_cwds([b["pid"] for b in builds][:40])
    loop_cwds = _proc_cwds([l["pid"] for l in loops][:40])
    for b in builds:
        b["cwd"] = _short(build_cwds.get(b["pid"]))
    for l in loops:
        l["cwd"] = _short(loop_cwds.get(l["pid"]))
    building_at = {build_cwds.get(b["pid"]) for b in builds}
    loop_at = {loop_cwds.get(l["pid"]) for l in loops}
    queued_at = {t.get("cwd") for t in waiting}
    refusals, complete = _recent_refusals()
    sessions_out = []
    for pid, age, _cmd in agents:
        cwd = cwds.get(pid)
        state = ("в сборке" if cwd in building_at else "ждёт в очереди" if cwd in queued_at
                 else "ждёт места в своём цикле df" if cwd in loop_at else "неизвестно")
        size = None
        if cwd and "/.claude/worktrees/" in cwd:
            size = _dir_size(os.path.join(cwd, ".build"), deadline)
        sessions_out.append({"pid": pid, "cwd": _short(cwd), "since_s": age, "state": state, "build_bytes": size})
    counts = {}
    for s in sessions_out:
        counts[s["state"]] = counts.get(s["state"], 0) + 1
    need_q = [{"id": t.get("queue_id") or t.get("id"), "command": t.get("label"), "cwd": _short(t.get("cwd")),
               "since": t.get("enqueued"), "need": t.get("need"), "parked": bool(t.get("parked_until"))} for t in waiting]
    return {"free": _free_now(), "mode": queue_mode(), "sessions_total": len(sessions_out), "by_state": counts,
            "jobs_by_state": _job_states(),
            "builds_running": builds, "wait_loops": loops, "queue": need_q,
            "leases": [{"id": l.get("id"), "command": l.get("label"), "cwd": _short(l.get("cwd")), "need": l.get("need"),
                        "since": l.get("started")} for l in live],
            "guard_refusals_2h": refusals, "guard_refusals_complete": complete, "sessions": sessions_out,
            "reserved": reserves(cfg, now, observed() or {})[1], "sources": sources,
            "note": "«неизвестно» — процесс агента жив, но по ps и lsof нельзя сказать, работает он или думает."}


def read_queue_log(hours=None):
    out = []
    cut = time.time() - hours * 3600 if hours else 0
    for path in (QUEUE_LOG + ".1", QUEUE_LOG):
        try:
            with open(path, encoding="utf-8") as fh:
                for line in fh:
                    try:
                        r = json.loads(line)
                    except ValueError:
                        continue
                    if r.get("epoch", 0) >= cut:
                        out.append(r)
        except OSError:
            continue
    return out


def why(qid):
    recs = [r for r in read_queue_log() if qid in (r.get("id"), r.get("ticket"), r.get("queue_id"))]
    latest_clear = _read_json(LAST_CLEAR) or {}
    if latest_clear.get("queue_id") != qid:
        latest_clear = None
    task_ids = {r.get("ticket") for r in recs} - {None}
    task_ids.add(qid)
    results = [r for r in read_tasks() if r.get("id") in task_ids or r.get("queue_id") == qid]
    if not recs and not results and not latest_clear:
        return {"found": False, "text": f"Записей о {qid} нет."}
    text = []
    if recs:
        text.extend(render_queue_reason(qid, recs))
    for clear in [r for r in recs if r.get("queue_id") == qid and r.get("items")][-10:]:
        freed = clear.get("bytes")
        action = "освобождено" if clear.get("event") == "clear" else "можно было освободить"
        text.append(f"Расчистка по заявке {clear['id']}: {action} {_gb(freed)}.")
    if latest_clear and latest_clear.get("empty_checks"):
        text.append(f"Последняя серия расчистки: {latest_clear['empty_checks']} проверок без выбранных файлов.")
    for result in results[-10:]:
        text.append(f"Итог {result['id']}: {result.get('outcome')}, код {result.get('exit')}, "
                    f"ожидание {result.get('wait_s')} с, выполнение {result.get('run_s')} с.")
        if result.get("reason"):
            text.append(f"Причина: {result['reason']}.")
        before, after = result.get("git_head_start"), result.get("git_head_end")
        if before and after:
            text.append(f"Git HEAD: {before} → {after}" + (" (изменился)" if before != after else ""))
    return {"found": True, "text": "\n".join(text), "records": recs[-10:], "results": results[-10:], "latest_clear": latest_clear}


def render_queue_reason(qid, recs):
    last = next((r for r in reversed(recs) if r.get("id") == qid or r.get("ticket") == qid), recs[-1])
    verb = {"grant": "зелёный", "would_grant": "был бы зелёный (shadow, ничего не задержано)", "red": "красный",
            "would_red": "был бы красный (shadow, ничего не задержано)", "timeout_red": "красный: ожидание хука закончилось",
            "clear": "расчистка", "would_clear": "расчистил бы"}.get(last.get("event"), last.get("event"))
    text = [f"{qid}: {verb}. Команда: {last.get('command')}. Папка: {last.get('cwd')}.",
            f"Причина: {last.get('reason')}.",
            f"Свободно {_gb(last.get('free'))}, резервы {_gb(last.get('reserves'))}, впереди {_gb(last.get('ahead_need'))}, "
            f"потребность {_gb(last.get('need'))} ({last.get('need_why')}), пол {_gb(last.get('floor'))}, номер {last.get('position')}."]
    if last.get("clear"):
        c = last["clear"]
        text.append(f"Расчистка {c.get('id')}: " + (f"освобождено {_gb(c.get('freed'))}" if c.get("acted")
                                                    else f"освободила бы {_gb(c.get('would'))} (не включена)") + ".")
    first = recs[0].get("epoch", 0)
    text.append(f"Решений по этой записи: {len(recs)}, первое {int(time.time() - first)} с назад.")
    return text


def queue_view(cfg=None):
    cfg = cfg or load_config()
    now = time.time()
    order = disk_order(cfg, tickets(now), now)
    res_items, res = reserves(cfg, now, observed() or {})
    return {"mode": queue_mode(), "free": _free_now(), "floor": int(float(disk_cfg(cfg)["floor_gb"]) * GB), "reserves": res,
            "reserve_items": res_items,
            "queue": [{"n": i + 1, "id": t.get("queue_id") or t.get("id"), "command": t.get("label"), "cwd": _short(t.get("cwd")),
                       "need": t.get("need"), "waits_s": int(now - t.get("enqueued", now)), "parked": bool(t.get("parked_until")),
                       "wait_on": t.get("wait_on")}
                      for i, t in enumerate(order)]}


def queue_report(hours=24.0):
    recs = read_queue_log(hours)
    grants = [r for r in recs if r.get("event") in ("grant", "would_grant")]
    reds = [r for r in recs if r.get("event") in ("red", "would_red", "timeout_red")]
    backfill = [r for r in recs if r.get("event") == "backfill_shadow"]
    waits = sorted(r.get("wait_s") or 0 for r in grants)
    frees = [r["free"] for r in recs if isinstance(r.get("free"), int)]
    enospc = [r for r in read_tasks(time.time() - hours * 3600) if r.get("outcome") == "fail" and r.get("enospc")]
    return {"hours": hours, "mode": queue_mode(), "admitted": len(grants), "red": len(reds),
            "timed_out": sum(1 for r in reds if r.get("event") == "timeout_red"),
            "wait_p50_s": waits[len(waits) // 2] if waits else None, "wait_max_s": waits[-1] if waits else None,
            "backfilled": sum(bool(r.get("backfilled")) for r in grants),
            "backfill_candidates": len({r["id"] for r in backfill}),
            "backfill_head_protected": len({r["id"] for r in backfill if r.get("head_protected")}),
            "min_free": min(frees) if frees else None,
            "failed_no_space": len(enospc), "cleared": sum(r.get("items") is not None for r in recs),
            "clear_actions": sum(r.get("event") == "clear" and bool(r.get("items")) for r in recs),
            "clear_shadow": sum(r.get("event") == "would_clear" and bool(r.get("items")) for r in recs),
            "note": "«упало по нехватке места» считается только по задачам, где хук видел ответ с No space left."}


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
    if event == "PreToolUse":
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
    if (not cfg.get("enabled", True) or bypassed()) and not disk_enforced(cfg, cls):
        why = disk_check(cfg, cwd, snapshot()) if cfg["pools"][pool_of(cfg, cls)].get("disk") else None
        return (2, "", _refusal(why, command)) if why else (0, "", "")
    from diskcare import proc_start
    agent_pid = os.getppid()
    use_id = str(data.get("tool_use_id") or uuid.uuid4().hex)
    # The reservation is named after tool_use_id so that PostToolUse finds it.
    swift = hook_swift_argv(command)
    outcome, lease, d, info = acquire(cfg, cls, cwd=cwd, label=cmdclass.heavy_command(command) or cls,
                                      argv_hash=argv_digest(swift),
                                      source="hook", max_wait=cfg.get("hook_max_wait_s", HOOK_MAX_WAIT),
                                      reservation_ttl=RESERVATION_TTL, task_id=_hook_id(use_id),
                                      queue_key=_queue_key(data, cwd, command),
                                      extra={"session": str(data.get("session_id") or ""),
                                             "agent_pid": agent_pid, "agent_start": proc_start(agent_pid),
                                             "agent": "codex" if "turn_id" in data else "claude"}, sleep=sleep)
    if outcome == "rejected":
        queue_log({"event": "guard_refused", "id": _queue_key(data, cwd, cmdclass.heavy_command(command) or cls),
                   "command": cmdclass.heavy_command(command) or cls, "cwd": _short(cwd), "light": RED,
                   "reason": d.get("reason"), "free": _free_now()})
        return 2, "", _refusal(d.get("reason"), command)
    if outcome == "timeout" and d.get("disk_red"):
        # Red, and said plainly: never a silent permission. Exit 2 with text on stderr is the
        # hook's "deny"; the command does not start, and the retry finds its place.
        ticket = info.get("ticket") or {}
        gate = d.get("gate") or {}
        park_ticket(ticket, gate, cfg)
        _log_decision(ticket, gate, "timeout_red", {"wait_s": info.get("wait_s", 0)})
        ticket["parked_for"] = float(disk_cfg(cfg)["park_ttl_s"])
        message = red_text(ticket, gate, info.get("wait_s", 0))
        if swift:
            prefix = f"/usr/bin/python3 {_shellquote(os.path.abspath(__file__))} run --ticket {ticket['queue_id']} --"
            message += (f" Для одного автоматического запуска отправьте в фоновом shell-вызове: "
                        f"{prefix} и добавьте исходную команду с её аргументами. Пока она ждёт, можно продолжить независимую работу. "
                        f"Результат и код выхода доступны по ID этого фонового вызова.")
        return 2, "", message
    if outcome in ("timeout", "cancelled") and disk_enforced(cfg, cls):
        return 2, "", f"ARM: команда не запущена ({d.get('reason')}). Повторите исходную команду."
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


def _queue_key(data, cwd, label):
    """Stable across retries: tool_use_id changes on each attempt, the session and command do not."""
    raw = f"{data.get('session_id') or ''}|{cwd or ''}|{label}"
    return "q-" + hashlib.sha1(raw.encode("utf-8", "replace")).hexdigest()[:10]


def _hook_id(use_id):
    return "h-" + (re.sub(r"[^A-Za-z0-9_-]", "", use_id)[:40] or uuid.uuid4().hex[:12])


def _refusal(why, command):
    what = cmdclass.heavy_command(command) or "heavy command"
    return (f"ARM: «{what}» not started: {why}. See who is using the space: `diskcare.py status`; "
            f"free it with the DiskPulse button, where a person sees the plan. Do not run cleanup yourself: "
            f"it would hit other agents' caches. Run arm.py wait-space in the same folder, then retry when ready.")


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
        growth = None
        if res.get("need") is not None:
            try:
                growth = learn_need(res, _free_now(), len(reserves(cfg, now)[0]))
            except Exception as exc:
                log_error("learn need", exc)
        run_s = data.get("duration_ms")
        run_s = run_s / 1000.0 if isinstance(run_s, (int, float)) else now - res.get("started", now)
        outcome = "fail" if event == "PostToolUseFailure" else "ok"
        resp = data.get("tool_response")
        code = None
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
                     "queue_id": res.get("queue_id"), "wait_s": res.get("wait_s", 0), "run_s": round(run_s, 3),
                     "exit": code if type(code) is int else None, "outcome": outcome,
                     "admission": res.get("admission", "granted"), "sched_cpu_s": res.get("sched_cpu_s", 0),
                     "snap0": res.get("snap0"), "snap1": snap1, "need": res.get("need"), "growth": growth,
                     "enospc": "No space left" in json.dumps(resp, ensure_ascii=False)[:200000] if resp else False})
        adapt_unlocked(cfg, res.get("pool") or "default")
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
    if data.get("agent") == "artifact":
        return None
    data["beat"] = time.time()
    _write_json(path, data)
    return data


def session_end(sid):
    _unlink(os.path.join(SESSIONS, sid + ".json"))


def artifact_reserve(path, ttl=3600):
    """Protect an existing file or directory between shell calls, independently of a PID."""
    if not path.strip():
        raise ValueError("artifact path is required")
    if not 1 <= ttl <= 86400:
        raise ValueError("TTL must be between 1 and 86400 seconds")
    path = os.path.realpath(os.path.expanduser(path))
    if _too_broad(path):
        raise ValueError("reserve a concrete artifact or build directory")
    _ensure_dirs()
    # Register between cleanup passes. A failed registration must be retried by the caller.
    with open(os.path.join(STATE_DIR, "lock"), "a+") as cleanup, \
            open(os.path.join(STATE_DIR, "pressure-pass.lock"), "a+") as pressure:
        for fh in (cleanup, pressure):
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError("cleanup is in progress; retry the reservation") from exc
        if not os.path.exists(path):
            raise ValueError("artifact does not exist")
        now = time.time()
        token = "artifact-" + uuid.uuid4().hex
        data = {"v": V, "id": token, "agent": "artifact", "paths": [path],
                "ttl": ttl, "started": now, "beat": now, "expires": now + ttl}
        _write_json(os.path.join(SESSIONS, token + ".json"), data)
    return data


def artifact_release(token):
    if not re.fullmatch(r"artifact-[a-f0-9]{32}", token):
        raise ValueError("invalid artifact reservation ID")
    session_end(token)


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
    with SchedLock():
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
    t = int(cfg.get("hook_max_wait_s", HOOK_MAX_WAIT)) + 60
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
        path = os.path.join(ARM_DIR, f"seen-pre-{agent}")
        with open(path, "a"):
            pass
        os.utime(path, None)
    except OSError:
        pass


def agents_status(paths=None):
    """For the app's onboarding: is each agent installed, connected, actually running
    the hooks, and does Codex still wait for the user's approval (/hooks)?"""
    paths = paths or {}
    now = time.time()
    records = _read_json(INTEGRATIONS) or {}
    out = {"v": V}
    for tool in AGENTS:
        path = _agent_file(tool, paths.get(tool))
        data, err = _load_hooks_file(path)
        hooks = (data or {}).get("hooks") or {}
        if not isinstance(hooks, dict):
            hooks, err = {}, "invalid hooks configuration"

        def commands(event):
            groups = hooks.get(event)
            return [c for g in groups if isinstance(g, dict) and g.get("matcher") == "Bash"
                    for c in _commands(g)] if isinstance(groups, list) else []

        pre = commands("PreToolUse")
        post = commands("PostToolUse")
        arm_cmds = [c for c in pre + post if _is_arm_cmd(c)]
        engines = []
        for command in arm_cmds:
            try:
                parts = shlex.split(command)
            except ValueError:
                continue
            if len(parts) == 3 and parts[2] == "hook":
                engines.append(parts[1])
        connected = bool(arm_cmds)
        complete = any(map(_is_arm_cmd, pre)) and any(map(_is_arm_cmd, post))
        path_ok = bool(len(engines) == len(arm_cmds) and all(os.path.isfile(e) for e in engines))
        try:
            seen = os.stat(os.path.join(ARM_DIR, f"seen-pre-{tool}")).st_mtime
        except OSError:
            seen = None
        since = (records.get(tool) or {}).get("connected_at", 0)
        verified = bool(seen and seen >= since)
        try:
            previously_seen = os.stat(os.path.join(ARM_DIR, f"seen-{tool}")).st_mtime >= since
        except OSError:
            previously_seen = False
        working = bool(complete and path_ok and verified and 0 <= now - seen <= 86400)
        out[tool] = {
            "present": os.path.isdir(os.path.dirname(path)),
            "connected": connected,
            "working": working,
            "needs_approval": tool == "codex" and complete and path_ok and not (verified or previously_seen),
            "path_ok": path_ok,
            "complete": complete,
            "legacy_guard": any(_is_guard_cmd(c) for c in pre),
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

  run [--ticket ID] [--class C] [--priority N] [--nice N] [--max-wait S] [--path P]... [--quiet] -- CMD...
                         wait for capacity, run CMD, pass through its output and exit code
  status [--json]        resources, pools, leases, queue
  snapshot [--json]      raw system snapshot (read-only, no processes started)
  policy --class C [--cwd D] [--json]   would a task start now?
  wait-space [--cwd D] [--ticket ID] [--timeout SECONDS] [--notify]  wait for disk before retrying a blocked command
  metrics [--hours H] [--json]          completed tasks/hour, waits, failures
  cancel ID              cancel a queued task, or SIGTERM a running managed task
  session register --agent NAME [--cwd D] [--pid P] [--ttl S] [--path P]... | heartbeat ID | end ID
  artifact reserve PATH [--ttl SECONDS] | list | release ID
  hook                   Claude Code / Codex hook handler (JSON on stdin)
  task-end-snippet       print a settings fragment: drop a worktree's build when its task ends
  mcp                    MCP server on stdio
  integrate claude|codex [--print|--apply|--disconnect]
  agents [--json]        is each agent connected, working, or (Codex) waiting for approval
  bench --mode A|B|C [--tasks N] [--work N] [--mb N] [--limit N]
  bypass on|off          emergency bypass: never wait (file arm/BYPASS)
  audit [--json]         who works, builds, waits (queue, guard, own df loop), and how we know
  queue [--json]         the disk queue now: order, need, reserves
  why ID                 why this task got green or red
  report [--hours N] [--json]   waits, admitted, red, minimum free, failures from no space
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
        retry_ticket = _opt(opts, "--ticket")
        cls = _opt(opts, "--class")
        prio = _opt(opts, "--priority", None, int)
        nice = _opt(opts, "--nice", None, int)
        max_wait = _opt(opts, "--max-wait", None, float)
        paths = _opt(opts, "--path", multi=True)
        quiet = _flag(opts, "--quiet")
        if opts:
            raise SystemExit(f"unknown option {opts[0]}")
        return run(command, cls=cls, priority=prio, nice=nice, max_wait=max_wait, paths=paths, quiet=quiet,
                   retry_ticket=retry_ticket)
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
    if cmd == "wait-space":
        cwd = _opt(args, "--cwd", os.getcwd())
        ticket_id = _opt(args, "--ticket")
        timeout = _opt(args, "--timeout", 600, int)
        notify = _flag(args, "--notify")
        if args or not 0 <= timeout <= 3600:
            raise SystemExit("wait-space [--cwd DIR] [--ticket ID] [--timeout 0..3600] [--notify]")
        started = time.monotonic()
        result = wait_space(cwd, timeout, ticket_id)
        if result["ready"] and (notify or time.monotonic() - started >= 1):
            try:
                import diskcare
                if notify or diskcare.config().get("notify_build_ready", False):
                    diskcare.notify("Места для сборки достаточно", "Можно повторить запуск.",
                                    kind="ready-once" if notify else "ready", limit=result["minimum_free_bytes"])
            except Exception:
                pass  # notification delivery must not change the agent's result
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result["ready"] else EX_TEMPFAIL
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
    if cmd == "artifact":
        try:
            if args[:1] == ["reserve"] and (len(args) == 2 or (len(args) == 4 and args[2] == "--ttl")):
                result = artifact_reserve(args[1], int(args[3]) if len(args) == 4 else 3600)
            elif len(args) == 2 and args[0] == "release":
                artifact_release(args[1])
                result = {"id": args[1]}
            elif args == ["list"]:
                result = {"reservations": [s for s in sessions() if s.get("agent") == "artifact"]}
            else:
                raise ValueError("artifact reserve PATH [--ttl SECONDS] | list | release ID")
        except (OSError, ValueError) as exc:
            print(json.dumps({"ok": False, "reason": str(exc)}, ensure_ascii=False))
            return 1
        print(json.dumps(dict(result, ok=True), ensure_ascii=False))
        return 0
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
        payload = sys.stdin.read()
        try:
            code, out, err = hook(payload)
        except Exception as exc:   # a hook must never break the agent
            log_error("hook", exc)
            if queue_mode() == "on":
                print("ARM: команда не запущена: проверка допуска завершилась ошибкой.", file=sys.stderr)
                return 2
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
    if cmd == "audit":
        a = audit()
        if as_json:
            print(json.dumps(a, ensure_ascii=False, indent=1))
        else:
            print(f"свободно {_gb(a['free'])}, очередь: режим {a['mode']}; сессий {a['sessions_total']}: "
                  + ", ".join(f"{k} {v}" for k, v in a["by_state"].items()))
            print("задачи: " + (", ".join(f"{k} {v}" for k, v in a["jobs_by_state"].items()) or "нет"))
            print(f"сборок идёт {len(a['builds_running'])}, в очереди {len(a['queue'])}, циклов ожидания df {len(a['wait_loops'])}, "
                  f"отказов guard за 2 ч в {len(a['guard_refusals_2h'])} транскриптах, зарезервировано {_gb(a['reserved'])}")
            for s in a["sessions"]:
                print(f"  {s['state']}: {s['cwd']} ({s['since_s'] // 60} мин)"
                      + (f", сборка {_gb(s['build_bytes'])}" if s.get("build_bytes") is not None else ""))
            print("источники: " + ", ".join(a["sources"]))
        return 0
    if cmd == "queue":
        q = queue_view()
        if as_json:
            print(json.dumps(q, ensure_ascii=False, indent=1))
        else:
            print(f"режим {q['mode']}: свободно {_gb(q['free'])}, резервы {_gb(q['reserves'])}, пол {_gb(q['floor'])}")
            for t in q["queue"]:
                print(f"  {t['n']}. {t['command']} {t['cwd']} нужно {_gb(t['need'])}, ждёт {t['waits_s']} с"
                      + (" (ждёт повтора)" if t["parked"] else "")
                      + (" — ждёт слота, место за ним не держится" if t.get("wait_on") == "slot" else ""))
            if not q["queue"]:
                print("  очередь пуста")
        return 0
    if cmd == "why":
        if not args:
            raise SystemExit("why needs an id")
        w = why(args[0])
        print(json.dumps(w, ensure_ascii=False, indent=1) if as_json else w["text"])
        return 0 if w["found"] else 1
    if cmd == "report":
        r = queue_report(_opt(args, "--hours", 24.0, float))
        print(json.dumps(r, ensure_ascii=False, indent=1) if as_json else
              f"за {r['hours']:g} ч (режим {r['mode']}): допущено {r['admitted']}, красных {r['red']}, закончилось ожиданием {r['timed_out']}; "
              f"ждали p50 {r['wait_p50_s']} с, максимум {r['wait_max_s']} с; минимум свободного {_gb(r['min_free'])}; "
              f"упало по нехватке места {r['failed_no_space']}; расчисток с удалением {r['clear_actions']}, "
              f"в наблюдении {r['clear_shadow']}; "
              f"backfill: запущено {r['backfilled']}, кандидатов {r['backfill_candidates']}, "
              f"с резервом для первой {r['backfill_head_protected']}")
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
