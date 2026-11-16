# -*- coding: utf-8 -*-
"""Live snapshot of the heavy work on this Mac: `arm.py active [--json] [--fresh]`.

Which builds, tests, renders, installs, simulators and agent sessions are alive
right now, how much disk each one holds and how fast it writes. Specification:
docs/ACTIVE_TASKS.md, phase 1 (JSON shape v1 is the contract with the panel).

Read-only: it never signals, stops or deletes anything, and never takes the ARM
scheduler lock. The panel polls it every 2 s, so it is cheap:
  * processes come from libproc through ctypes (pid list, ppid, state, start
    time); the full command line is read only for processes whose name can be a
    heavy tool or an agent. `ps` is the fallback when libproc is unavailable;
  * write rates are deltas of `proc_pid_rusage` byte counters between two
    snapshots (kept in the 2 s cache), the whole-machine rate is the IOKit block
    storage counter;
  * footprints are measured incrementally: at most SIZE_BUDGET seconds of
    os.scandir per call, carried over in active-sizes.json, each path refreshed
    at most every SIZE_REFRESH seconds. Never `du`, never $TMPDIR as a whole;
  * agent sessions come from the cached diskcare `sessions.json` (never a scan)
    and the ARM session registry.
Standard library only, Python 3.9. Imports cmdclass.py, never diskcare.py.
"""
import ctypes
import json
import os
import plistlib
import re
import shlex
import stat as statmod
import struct
import subprocess
import sys
import time

sys.dont_write_bytecode = True
_HERE = os.path.dirname(os.path.realpath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
import cmdclass  # noqa: E402

V = 1
MB = 1024 ** 2
HOME = os.path.realpath(os.path.expanduser("~"))
STATE_DIR = os.path.realpath(os.path.expanduser(
    os.environ.get("DISKCARE_STATE_DIR") or os.path.join(HOME, "Library/Application Support/diskcare")))
ARM_DIR = os.path.join(STATE_DIR, "arm")
LEASES = os.path.join(ARM_DIR, "leases")
QUEUE = os.path.join(ARM_DIR, "queue")
REGISTRY = os.path.join(ARM_DIR, "sessions")
CONTROL_FILE = os.path.join(ARM_DIR, "control.json")
CACHE_FILE = os.path.join(ARM_DIR, "active.json")
SIZES_FILE = os.path.join(ARM_DIR, "active-sizes.json")
SESSION_INDEX = os.path.join(ARM_DIR, "active-sessions.json")
SESSIONS_FILE = os.path.join(STATE_DIR, "sessions.json")
THROTTLE_FILE = os.path.join(STATE_DIR, "throttle.json")
ENGINE_CONFIG = os.path.join(STATE_DIR, "config.json")
DATA_VOLUME = os.environ.get("ARM_DATA_VOLUME") or "/System/Volumes/Data"
DERIVED_DATA = os.path.join(HOME, "Library/Developer/Xcode/DerivedData")
SIM_DEVICES = os.path.join(HOME, "Library/Developer/CoreSimulator/Devices")

CACHE_TTL = 2.0              # s: callers within this share one scan
RATE_MAX_GAP = 120.0         # s: an older previous snapshot gives no write rate
SIZE_REFRESH = 60.0          # s: a measured path is re-measured at most this often
SIZE_REFRESH_MTIME = 10.0    # s: …or this often when the top folder's mtime changed
SIZE_BUDGET = 0.15           # s of os.scandir work per call, the rest carries over
SIZE_FORGET = 600.0          # s: paths nobody asked for this long leave the cache
SESSION_MIN_BYTES = 500 * MB
WRITE_MIN_BPS = 1 * MB       # a session or an idle simulator counts as writing from here
SIM_FRESH_S = 15 * 60        # a simulator booted this recently is shown even when quiet
IDENT_TTL = 30.0             # s: who an agent process is, cached between calls
MAX_TASKS = 50
TITLE_MAX = 40
SUBTITLE_MAX = 60
RESERVATION_TTL = 45         # s, as in arm.py: hook grant until the build shows in ps

SHELLS = {"bash", "sh", "zsh", "dash", "ksh", "fish", "tcsh", "csh"}
INTERPRETERS = {"node", "ruby", "python", "python3", "Python", "perl"}
# Processes whose command line is worth reading (libproc names, 32 chars max).
CANDIDATES = {"xcodebuild", "swift", "swift-build", "swift-test", "swift-package", "npm", "npx", "pnpm",
              "yarn", "bun", "node", "pod", "ruby", "cargo", "gradle", "gradlew", "java", "fastlane", "brew",
              "simctl", "xcrun", "docker", "docker-compose", "ffmpeg", "blender", "remotion",
              "chrome-headless-shell", "chrome-headless-", "launchd_sim", "env", "nice", "timeout",
              "gtimeout", "caffeinate", "time", "arch", "stdbuf", "claude", "codex"}
_VERSION_NAME = re.compile(r"^\d+\.\d+\.\d+")          # ~/.local/share/claude/versions/2.1.325
_REMOTION_HELPER = re.compile(r"/\.remotion/chrome-headless-shell/|/@remotion/compositor-[^/]+/remotion$")
_JOB_RX = re.compile(r"/\.claude/jobs/([0-9a-f]{8})(?=[/\s'\"]|$)")
_SCRATCH_RX = re.compile(r"(/(?:private/)?tmp/claude-\d+/[^/\s'\"]+/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-"
                         r"[0-9a-f]{12}))(?=[/\s'\"]|$)")
_UUID_RX = re.compile(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})")
_UDID_RX = re.compile(r"\b([0-9A-F]{8}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{12})\b")
_DEVICE_DIR_RX = re.compile(r"^(.*/Devices/[0-9A-F-]{36})/data/")

AGENT_SUBTITLE = {"claude": "Сессия Claude Code", "codex": "Сессия Codex", "antigravity": "Сессия Antigravity"}
CLASS_KIND = {"build": "build", "test": "test", "install": "install", "dependencies": "install", "sim": "sim",
              "render": "render", "download": "download"}
CLASS_SUBTITLE = {"build": "Сборка", "test": "Тесты", "install": "Установка пакетов",
                  "dependencies": "Установка пакетов", "sim": "Симулятор", "render": "Рендер",
                  "download": "Загрузка", "generate": "Генерация файлов", "unpack": "Распаковка"}


# --- small helpers ---------------------------------------------------------------------------------

def _read_json(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _read_dict(path, errors=None, name=None):
    """dict from a JSON file, or None. A missing file is silent; a broken one is an error line."""
    try:
        data = _read_json(path)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        if errors is not None:
            errors.append(f"{name or os.path.basename(path)}: {type(exc).__name__}")
        return None
    if not isinstance(data, dict):
        if errors is not None:
            errors.append(f"{name or os.path.basename(path)}: not an object")
        return None
    return data


def _write_json(path, data):
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)


def short_path(path):
    if not isinstance(path, str):
        return path
    if path == HOME or path.startswith(HOME + "/"):
        return "~" + path[len(HOME):]
    return path


def clip(text, limit):
    text = (text or "").strip()
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _under(path, root):
    return bool(path and root) and (path == root or path.startswith(root.rstrip("/") + "/"))


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


# --- libproc through ctypes --------------------------------------------------------------------------

class _LibProc:
    """The few libproc / sysctl / IOKit calls this module needs. Any failure leaves `ok` False."""

    PROC_UID_ONLY = 4
    PROC_PIDTBSDINFO = 3
    PROC_PIDVNODEPATHINFO = 9
    BSD_SIZE = 136
    VNODE_SIZE = 2352            # proc_vnodepathinfo: 2 × (vnode_info 152 + path 1024)
    RUSAGE_INFO_V2 = 2
    SSTOP = 4

    def __init__(self):
        self.ok = False
        try:
            lib = ctypes.CDLL("/usr/lib/libSystem.dylib", use_errno=True)
            self._list = lib.proc_listpids
            self._list.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_int]
            self._list.restype = ctypes.c_int
            self._info = lib.proc_pidinfo
            self._info.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
            self._info.restype = ctypes.c_int
            self._rusage = lib.proc_pid_rusage
            self._rusage.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
            self._rusage.restype = ctypes.c_int
            self._sysctl = lib.sysctl
            self._sysctl.argtypes = [ctypes.POINTER(ctypes.c_int), ctypes.c_uint, ctypes.c_void_p,
                                     ctypes.POINTER(ctypes.c_size_t), ctypes.c_void_p, ctypes.c_size_t]
            self._bsd = ctypes.create_string_buffer(self.BSD_SIZE)
            self._vnode = ctypes.create_string_buffer(self.VNODE_SIZE)
            self._rbuf = ctypes.create_string_buffer(512)
            self._args = ctypes.create_string_buffer(16384)   # argv beyond 16 KB is not needed
            self._mib = (ctypes.c_int * 3)(1, 49, 0)          # CTL_KERN, KERN_PROCARGS2
            self.ok = True
        except (OSError, AttributeError):
            pass

    def pids(self):
        buf = (ctypes.c_int * 16384)()
        n = self._list(self.PROC_UID_ONLY, os.getuid(), buf, ctypes.sizeof(buf))
        if n <= 0:
            return None
        return [p for p in buf[:n // 4] if p > 0]

    def bsdinfo(self, pid):
        """(ppid, stopped, start_sec, start_usec, name, uid) or None."""
        if self._info(pid, self.PROC_PIDTBSDINFO, 0, self._bsd, self.BSD_SIZE) != self.BSD_SIZE:
            return None
        f = struct.unpack_from("<12I16s32s5IiQQ", self._bsd)
        if f[3] != pid:
            return None
        name = (f[13].split(b"\0", 1)[0] or f[12].split(b"\0", 1)[0]).decode("utf-8", "replace")
        return f[4], f[1] == self.SSTOP, f[20], f[21], name, f[5]

    def argv(self, pid):
        """(exec path, argv) from KERN_PROCARGS2, or None."""
        self._mib[2] = pid
        size = ctypes.c_size_t(ctypes.sizeof(self._args))
        if self._sysctl(self._mib, 3, self._args, ctypes.byref(size), None, 0) != 0 or size.value < 8:
            return None
        raw = ctypes.string_at(self._args, size.value)
        argc = struct.unpack_from("<i", raw)[0]
        end = raw.find(b"\0", 4)
        if end < 0:
            return None
        exe = raw[4:end].decode("utf-8", "replace")
        parts = raw[end:].lstrip(b"\0").split(b"\0")
        argv = [p.decode("utf-8", "replace") for p in parts[:max(argc, 0)]]
        return exe, argv or [exe]

    def cwd(self, pid):
        if self._info(pid, self.PROC_PIDVNODEPATHINFO, 0, self._vnode, self.VNODE_SIZE) != self.VNODE_SIZE:
            return None
        path = ctypes.string_at(ctypes.addressof(self._vnode) + 152, 1024).split(b"\0", 1)[0]
        return path.decode("utf-8", "replace") or None

    def written(self, pid):
        if self._rusage(pid, self.RUSAGE_INFO_V2, self._rbuf) != 0:
            return None
        return struct.unpack_from("<Q", self._rbuf, 16 + 17 * 8)[0]   # ri_diskio_byteswritten


_LIB = None


def _lib():
    global _LIB
    if _LIB is None:
        _LIB = _LibProc()
    return _LIB


def io_written_total():
    """Bytes written to all block storage devices since boot (IOKit), or None."""
    try:
        from ctypes import c_void_p, c_uint32, c_char_p, c_int, c_bool, c_int64, POINTER, byref
        iokit = ctypes.CDLL("/System/Library/Frameworks/IOKit.framework/IOKit")
        cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        iokit.IOServiceMatching.restype, iokit.IOServiceMatching.argtypes = c_void_p, [c_char_p]
        iokit.IOServiceGetMatchingServices.argtypes = [c_uint32, c_void_p, POINTER(c_uint32)]
        iokit.IOServiceGetMatchingServices.restype = c_int
        iokit.IOIteratorNext.argtypes, iokit.IOIteratorNext.restype = [c_uint32], c_uint32
        iokit.IORegistryEntryCreateCFProperty.argtypes = [c_uint32, c_void_p, c_void_p, c_uint32]
        iokit.IORegistryEntryCreateCFProperty.restype = c_void_p
        iokit.IOObjectRelease.argtypes = [c_uint32]
        cf.CFStringCreateWithCString.argtypes = [c_void_p, c_char_p, c_uint32]
        cf.CFStringCreateWithCString.restype = c_void_p
        cf.CFDictionaryGetValue.argtypes, cf.CFDictionaryGetValue.restype = [c_void_p, c_void_p], c_void_p
        cf.CFNumberGetValue.argtypes, cf.CFNumberGetValue.restype = [c_void_p, c_int, c_void_p], c_bool
        cf.CFRelease.argtypes = [c_void_p]
        it = c_uint32()
        if iokit.IOServiceGetMatchingServices(0, iokit.IOServiceMatching(b"IOBlockStorageDriver"), byref(it)):
            return None
        k_stats = cf.CFStringCreateWithCString(None, b"Statistics", 0x08000100)
        k_write = cf.CFStringCreateWithCString(None, b"Bytes (Write)", 0x08000100)
        total, seen = 0, 0
        try:
            while True:
                service = iokit.IOIteratorNext(it)
                if not service:
                    break
                stats = iokit.IORegistryEntryCreateCFProperty(service, k_stats, None, 0)
                if stats:
                    value, out = cf.CFDictionaryGetValue(stats, k_write), c_int64()
                    if value and cf.CFNumberGetValue(value, 4, byref(out)):   # kCFNumberSInt64Type
                        total, seen = total + out.value, seen + 1
                    cf.CFRelease(stats)
                iokit.IOObjectRelease(service)
        finally:
            iokit.IOObjectRelease(it.value)
            cf.CFRelease(k_stats)
            cf.CFRelease(k_write)
        return total if seen else None
    except (OSError, AttributeError, ValueError):
        return None


def free_bytes():
    try:
        s = os.statvfs(DATA_VOLUME)
    except OSError:
        try:
            s = os.statvfs("/")
        except OSError:
            return None
    return s.f_bavail * s.f_frsize


# --- the process table ---------------------------------------------------------------------------------

class Procs:
    """This user's processes: {pid: row}. Command lines, cwds and write counters are
    read lazily (only for the few processes that matter); tests pass them in."""

    def __init__(self, rows, cwds=None, written=None, lib=None):
        self.rows = rows                      # pid -> {pid, ppid, stopped, start, start_us, name, argv|None}
        self.kids = {}
        for r in rows.values():
            self.kids.setdefault(r["ppid"], []).append(r["pid"])
        self._cwds = dict(cwds or {})
        self._written = written
        self._lib = lib

    # construction
    @classmethod
    def live(cls, errors):
        lib = _lib()
        if lib.ok:
            pids = lib.pids()
            if pids:
                rows, me = {}, os.getuid()
                for pid in pids:
                    info = lib.bsdinfo(pid)
                    if info is None or info[5] != me:
                        continue
                    ppid, stopped, sec, usec, name, _uid = info
                    rows[pid] = {"pid": pid, "ppid": ppid, "stopped": stopped, "start": int(sec),
                                 "start_us": f"{sec}.{usec:06d}", "name": name, "argv": None}
                if rows:
                    return cls(rows, lib=lib)
        errors.append("libproc unavailable, used ps")
        return cls.from_ps(_run_ps(errors) or "")

    @classmethod
    def from_ps(cls, text, cwds=None, written=None):
        """Rows of `ps -o pid=,ppid=,stat=,lstart=,command=` (lstart is 5 words, C locale)."""
        rows = {}
        for line in text.splitlines():
            parts = line.split(None, 8)
            if len(parts) < 9:
                continue
            try:
                pid, ppid = int(parts[0]), int(parts[1])
                start = int(time.mktime(time.strptime(" ".join(parts[3:8]), "%a %b %d %H:%M:%S %Y")))
            except (ValueError, OverflowError):
                continue
            command = parts[8]
            first = command.split()[0] if command.split() else ""
            rows[pid] = {"pid": pid, "ppid": ppid, "stopped": "T" in parts[2], "start": start,
                         "start_us": f"{start}.000000", "name": os.path.basename(first), "cmd": command,
                         "argv": None}
        return cls(rows, cwds=cwds, written=written)

    # lazy reads
    def argv(self, pid):
        r = self.rows.get(pid)
        if r is None:
            return []
        if r["argv"] is None:
            got = None
            if self._lib is not None:
                got = self._lib.argv(pid)
            if got:
                r["exe"], argv = got
                if argv and " " in argv[0] and "/" not in argv[0]:
                    argv = argv[0].split() + argv[1:]   # a process title (`npm install`)
                r["argv"] = argv
            elif r.get("cmd") is not None:
                r["argv"] = _split(r["cmd"])
            else:
                r["argv"] = [r["name"]]
        return r["argv"]

    def cmd(self, pid):
        r = self.rows.get(pid) or {}
        if r.get("cmd") is None:
            r["cmd"] = " ".join(shlex.quote(a) for a in self.argv(pid))
        return r["cmd"]

    def cwd(self, pid):
        if pid not in self._cwds:
            self._cwds[pid] = self._lib.cwd(pid) if self._lib is not None else None
        return self._cwds[pid]

    def written(self, pid):
        if self._written is not None:
            return self._written.get(pid)
        return self._lib.written(pid) if self._lib is not None else None

    # tree walks
    def tree(self, root, skip=()):
        """root and all its descendants, without the subtrees rooted at `skip`."""
        out, stack, seen = [], [root], set()
        while stack:
            pid = stack.pop()
            if pid in seen or pid not in self.rows:
                continue
            seen.add(pid)
            out.append(pid)
            stack.extend(k for k in self.kids.get(pid, ()) if k not in skip)
        return out

    def ancestors(self, pid):
        seen = 0
        cur = self.rows.get(pid, {}).get("ppid")
        while cur and cur > 1 and cur in self.rows and seen < 64:
            yield cur
            cur = self.rows[cur]["ppid"]
            seen += 1


def _split(command):
    try:
        return shlex.split(command)
    except ValueError:
        return command.split()


def _run_ps(errors):
    try:
        env = dict(os.environ, LC_ALL="C")
        return subprocess.run(["ps", "-U", str(os.getuid()), "-o", "pid=,ppid=,stat=,lstart=,command="],
                              capture_output=True, text=True, timeout=10, env=env).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        errors.append(f"ps: {type(exc).__name__}")
        return None


# --- what a process is -------------------------------------------------------------------------------

def _is_candidate(row):
    if row.get("cmd") is not None:
        return True   # ps rows: the command line is already there
    name = row["name"]
    return name in CANDIDATES or bool(_VERSION_NAME.match(name)) or name.startswith("chrome-headless")


def _unwrap_interpreter(argv):
    """`node /…/pnpm.cjs install` → `pnpm install`; `ruby /…/brew.rb install` → `brew install`."""
    if len(argv) > 1 and os.path.basename(argv[0]) in INTERPRETERS:
        tool = re.sub(r"\.(c?js|mjs|rb|py)$", "", os.path.basename(argv[1]))
        if tool in ("npm", "npx", "pnpm", "yarn", "bun", "brew", "pod", "remotion", "fastlane", "codex"):
            return [tool] + argv[2:]
    return argv


def agent_of(argv):
    """'claude' / 'codex' for an agent's own process, else None. Helpers do not count."""
    if not argv:
        return None
    argv = _unwrap_interpreter(argv)
    if " " in argv[0] and "/" not in argv[0]:   # a process title: `claude bg-spare --bg-spare …`
        argv = argv[0].split() + argv[1:]
    exe, base = argv[0], os.path.basename(argv[0])
    rest = argv[1:4]
    if base == "claude" or "/claude/versions/" in exe:
        if any(a in ("--chrome-native-host", "--bg-pty-host", "bg-pty-host", "daemon", "mcp") for a in rest):
            return None
        return "claude"
    if base == "codex":
        if any(a in ("mcp", "mcp-server", "login") for a in rest):
            return None
        return "codex"
    return None


def classify(argv):
    """(kind, tool) for a heavy process, ('render-helper', 'remotion') for Remotion's
    browser and compositor, or None. The command's own program decides, never a mention."""
    if not argv:
        return None
    argv = _unwrap_interpreter(argv)
    exe, base = argv[0], os.path.basename(argv[0])
    if base in SHELLS or base == "eval" or agent_of(argv):
        return None
    words = argv[1:]
    if base == "ffmpeg":
        return "render", "ffmpeg"
    if base == "blender" and any(a in ("-b", "--background") for a in words):
        return "render", "blender"
    if base in ("remotion", "npx") and "render" in words and (base == "remotion" or "remotion" in words):
        return "render", "remotion"
    if _REMOTION_HELPER.search(exe):
        return "render-helper", "remotion"
    if base == "launchd_sim":
        return "sim", "launchd_sim"
    if base == "swift-build":
        return "build", "swift build"
    if base == "swift-test":
        return "test", "swift test"
    command = " ".join(shlex.quote(a) for a in argv)
    cls = cmdclass.command_class(command)
    if not cls:
        return None
    tool = cmdclass.heavy_command(command) or base
    if cls == "sim":
        return "sim", tool
    return cls, tool


def subtitle_for(kind, tool, device=None):
    tool = tool or ""
    if kind == "sim":
        return "Симулятор " + device if device else "Симулятор"
    if kind == "render":
        return {"ffmpeg": "Рендер видео (ffmpeg)", "remotion": "Рендер видео (Remotion)",
                "blender": "Рендер (Blender)"}.get(tool, "Рендер видео")
    if tool == "xcodebuild":
        return "Тесты Xcode" if kind == "test" else "Сборка Xcode"
    if tool in ("swift build", "swift test"):
        return "Тесты Swift" if kind == "test" else "Сборка Swift"
    if tool.startswith("swift package"):
        return "Загрузка пакетов Swift"
    if tool.startswith("cargo"):
        return {"test": "Тесты Rust", "install": "Установка Rust"}.get(kind, "Сборка Rust")
    if tool in ("gradle", "gradlew"):
        return "Сборка Gradle"
    if tool == "fastlane":
        return "Сборка fastlane"
    if tool.startswith("docker"):
        return "Загрузка образа Docker" if kind == "install" else "Сборка Docker"
    if tool == "pod install":
        return "Установка CocoaPods"
    if tool.startswith("brew"):
        return "Установка Homebrew"
    for js in ("npm", "pnpm", "yarn", "bun"):
        if tool.startswith(js + " "):
            return "Установка пакетов " + js
    return CLASS_SUBTITLE.get(kind, "Тяжёлая задача")


_DEVICE_NAMES = {}


def device_name(device_dir):
    if device_dir in _DEVICE_NAMES:
        return _DEVICE_NAMES[device_dir]
    _DEVICE_NAMES[device_dir] = name = _read_device_name(device_dir)
    return name


def _read_device_name(device_dir):
    try:
        with open(os.path.join(device_dir, "device.plist"), "rb") as fh:
            name = plistlib.load(fh).get("name")
        return name if isinstance(name, str) else None
    except (OSError, ValueError, plistlib.InvalidFileException):
        return None


def _sim_device(procs, pids):
    """Device folder and name of the simulator a task drives (launchd_sim path or a simctl UDID)."""
    for pid in pids:
        argv = procs.argv(pid) if _is_candidate(procs.rows[pid]) else []
        for a in argv[1:]:
            m = _DEVICE_DIR_RX.match(a)
            if m:
                return m.group(1), device_name(m.group(1))
        if argv and os.path.basename(argv[0]) in ("simctl", "xcrun"):
            for a in argv[1:]:
                m = _UDID_RX.search(a)
                if m:
                    d = os.path.join(SIM_DEVICES, m.group(1))
                    return d, device_name(d)
    return None, None


# --- where a task lives, what it is called -------------------------------------------------------------

_PLACE_CACHE = {}


def place(cwd):
    """(project, worktree or folder or None, repository root or None) for a working directory."""
    if not cwd:
        return None, None, None
    if cwd in _PLACE_CACHE:
        return _PLACE_CACHE[cwd]
    out = None
    m = re.match(r"^(.*)/\.claude/worktrees/([^/]+)", cwd)
    if m:
        out = (os.path.basename(m.group(1)), m.group(2), m.group(0))
    m = None if out else re.match(r"^(.*/\.codex/worktrees/([^/]+)/([^/]+))", cwd)
    if m:
        out = (m.group(3), m.group(2), m.group(1))
    if out is None:
        d, depth = cwd, 0
        while d not in ("/", "") and d != HOME and depth < 12:
            git = os.path.join(d, ".git")
            if os.path.isdir(git):
                rel = os.path.relpath(cwd, d)
                out = (os.path.basename(d), None if rel == "." else rel.split("/")[0], d)
                break
            if os.path.isfile(git):
                main = None
                try:
                    with open(git, encoding="utf-8") as fh:
                        line = fh.read(4096).strip()
                    if line.startswith("gitdir:") and "/.git/worktrees/" in line:
                        main = line[7:].strip().split("/.git/worktrees/")[0]
                except OSError:
                    pass
                out = (os.path.basename(main), os.path.basename(d), d) if main else (os.path.basename(d), None, d)
                break
            d, depth = os.path.dirname(d), depth + 1
    if out is None:
        out = (None, None, None)
    _PLACE_CACHE[cwd] = out
    return out


def title_for(cwd, fallback=None):
    project, sub, _root = place(cwd)
    if project:
        return clip(f"{project} · {sub}" if sub else project, TITLE_MAX)
    if fallback:
        return clip(fallback, TITLE_MAX)
    if cwd and cwd not in ("/", HOME):
        return clip(os.path.basename(cwd.rstrip("/")), TITLE_MAX)
    return "—"


def _abs(path, cwd):
    if not path:
        return None
    path = os.path.expanduser(path)
    return os.path.normpath(path if os.path.isabs(path) or not cwd else os.path.join(cwd, path))


def _opt_value(argv, *names):
    for i, a in enumerate(argv):
        for n in names:
            if a == n and i + 1 < len(argv):
                return argv[i + 1]
            if a.startswith(n + "="):
                return a.split("=", 1)[1]
    return None


def _derived_data_for(project_dir, dd_index):
    """The DerivedData folder whose workspace lives in project_dir (Xcode's default location)."""
    best = None
    for folder, workspace in dd_index.items():
        if workspace and _under(os.path.dirname(workspace), project_dir):
            best = folder if best is None or len(workspace) > len(dd_index[best]) else best
    return best


def output_paths(kind, tool, argv, cwd, dd_index):
    """Folders (or files) whose size is the task's footprint: its build products or output."""
    argv = _unwrap_interpreter(argv or [])
    tool = tool or ""
    _project, _sub, root = place(cwd)
    base = cwd or root
    out = []

    def add(p):
        if p and p not in out and os.path.lexists(p):
            out.append(p)

    if tool == "xcodebuild":
        dd = _opt_value(argv, "-derivedDataPath")
        if dd:
            add(_abs(dd, cwd))
        else:
            container = _opt_value(argv, "-workspace", "-project")
            pdir = os.path.dirname(_abs(container, cwd)) if container else base
            add(_derived_data_for(pdir, dd_index) if pdir else None)
            add(os.path.join(base, "build") if base else None)
        add(_abs(_opt_value(argv, "-resultBundlePath"), cwd))
    elif tool.startswith("swift"):
        scratch = _opt_value(argv, "--scratch-path", "--build-path")
        add(_abs(scratch, cwd) if scratch else (os.path.join(base, ".build") if base else None))
    elif tool.startswith("cargo"):
        add(os.path.join(base, "target") if base else None)
    elif tool in ("gradle", "gradlew"):
        add(os.path.join(base, "build") if base else None)
    elif tool == "pod install":
        add(os.path.join(base, "Pods") if base else None)
    elif kind == "install" and tool.split(" ")[0] in ("npm", "pnpm", "yarn", "bun"):
        add(os.path.join(base, "node_modules") if base else None)
    elif kind == "render":
        if tool == "ffmpeg":
            target = next((a for a in reversed(argv[1:]) if not a.startswith("-")), None)
            add(_abs(target, cwd))
        elif tool == "blender":
            add(_abs((_opt_value(argv, "-o", "--render-output") or "").split("#")[0].rstrip("/") or None, cwd))
        else:
            for d in ("out", "../out"):
                add(_abs(d, base) if base else None)
    return out


# --- incremental footprint ----------------------------------------------------------------------------

class Sizes:
    """Allocated bytes per path, measured a slice at a time and carried over between calls."""

    def __init__(self, data, now):
        data = data if isinstance(data, dict) else {}
        self.paths = data.get("paths") if isinstance(data.get("paths"), dict) else {}
        self.dd = data.get("dd") if isinstance(data.get("dd"), dict) else {}
        devices = data.get("devices") if isinstance(data.get("devices"), dict) else {}
        for k, v in devices.items():
            _DEVICE_NAMES.setdefault(k, v)
        self.now = now
        self.wanted = []

    def want(self, path):
        if not path:
            return
        e = self.paths.get(path)
        if e is None:
            e = self.paths[path] = {"bytes": None, "done": 0, "mtime": None, "scan": None}
        e["seen"] = self.now
        if path not in self.wanted:
            self.wanted.append(path)

    def get(self, path):
        e = self.paths.get(path) or {}
        if e.get("bytes") is not None:
            return int(e["bytes"]), True
        scan = e.get("scan") or {}
        return int(scan.get("sum") or 0), False

    def _top_mtime(self, path):
        try:
            return os.stat(path).st_mtime
        except OSError:
            return None

    def run(self, budget=None):
        deadline = time.monotonic() + (SIZE_BUDGET if budget is None else budget)
        due = []
        for path in self.wanted:
            e = self.paths[path]
            if e.get("scan"):
                due.append(path)
                continue
            age = self.now - (e.get("done") or 0)
            if e.get("bytes") is None or age >= SIZE_REFRESH or (
                    age >= SIZE_REFRESH_MTIME and self._top_mtime(path) != e.get("mtime")):
                e["scan"] = {"stack": [path], "sum": 0, "started": self.now}
                due.append(path)
        due.sort(key=lambda p: (self.paths[p].get("bytes") is not None, self.paths[p].get("done") or 0))
        for i, path in enumerate(due):   # an equal share of what is left for each path
            left = max(0.0, deadline - time.monotonic())
            if left <= 0 and i > 0:
                break   # the first path always moves on by at least one folder
            self._step(path, time.monotonic() + left / (len(due) - i))
        for path in [p for p, e in self.paths.items() if self.now - (e.get("seen") or 0) > SIZE_FORGET]:
            del self.paths[path]

    def _step(self, path, deadline):
        """Measure folders from the carried-over stack until the deadline. A folder is
        counted whole or not at all, so a slice that runs out puts it back for next time;
        the first folder of a call is always finished, so progress never stalls."""
        e = self.paths[path]
        scan = e["scan"]
        stack, total, first = scan["stack"], scan["sum"], True
        while stack:
            if not first and time.monotonic() >= deadline:
                break
            d = stack.pop()
            try:
                st = os.lstat(d)
            except OSError:
                continue
            if not statmod.S_ISDIR(st.st_mode):
                total += st.st_blocks * 512
                continue
            sub, found, cut = st.st_blocks * 512, [], False
            try:
                with os.scandir(d) as it:
                    for n, entry in enumerate(it):
                        if not first and n % 32 == 31 and time.monotonic() >= deadline:
                            cut = True
                            break
                        try:
                            if entry.is_dir(follow_symlinks=False):
                                found.append(entry.path)
                            else:
                                sub += entry.stat(follow_symlinks=False).st_blocks * 512
                        except OSError:
                            continue
            except OSError:
                pass
            if cut:
                stack.append(d)
                break
            total += sub
            stack.extend(found)
            first = False
        scan["sum"] = total
        if not stack:
            e.update(bytes=total, done=self.now, mtime=self._top_mtime(path), scan=None)

    def dd_index(self):
        """{DerivedData folder: WorkspacePath}, re-listed at most every SIZE_REFRESH seconds."""
        if self.now - (self.dd.get("ts") or 0) < SIZE_REFRESH and isinstance(self.dd.get("map"), dict):
            return self.dd["map"]
        index = {}
        try:
            names = os.listdir(DERIVED_DATA)
        except OSError:
            names = []
        for name in names:
            folder = os.path.join(DERIVED_DATA, name)
            try:
                with open(os.path.join(folder, "info.plist"), "rb") as fh:
                    ws = plistlib.load(fh).get("WorkspacePath")
            except (OSError, ValueError, plistlib.InvalidFileException):
                continue
            if isinstance(ws, str):
                index[folder] = ws
        self.dd = {"ts": self.now, "map": index}
        return index

    def dump(self):
        return {"v": V, "paths": self.paths, "dd": self.dd,
                "devices": {k: v for k, v in _DEVICE_NAMES.items() if v}}


# --- agent sessions --------------------------------------------------------------------------------------

def session_index(errors):
    """Condensed live-ish Claude / Codex sessions from diskcare's cached sessions.json.
    Re-read only when that file changes; the condensed copy lives in active-sessions.json."""
    try:
        st = os.stat(SESSIONS_FILE)
    except FileNotFoundError:
        return []
    except OSError as exc:
        errors.append(f"sessions.json: {type(exc).__name__}")
        return []
    key = [st.st_mtime_ns, st.st_size]
    try:
        cached = _read_json(SESSION_INDEX)
        if isinstance(cached, dict) and cached.get("key") == key and isinstance(cached.get("sessions"), list):
            return cached["sessions"]
    except (OSError, ValueError):
        pass
    data = _read_dict(SESSIONS_FILE, errors, "sessions.json")
    if data is None:
        return []
    raw = data.get("sessions")
    if not isinstance(raw, list):
        errors.append("sessions.json: no sessions list")
        return []
    out = []
    for s in raw:
        if not isinstance(s, dict) or s.get("kind") not in ("claude_worktree", "codex_worktree", "claude_job"):
            continue
        ctx = s.get("context") if isinstance(s.get("context"), dict) else {}
        task = (s.get("title") or ctx.get("title") or "").strip()
        tmp = [p.get("path") for p in s.get("parts") or [] if isinstance(p, dict)
               and isinstance(p.get("path"), str) and p["path"].endswith("/tmp")]
        out.append({"id": s.get("id"), "kind": s.get("kind"), "agent": s.get("agent_id") or None,
                    "root": s.get("root"), "job": s.get("job"), "thread": s.get("thread"),
                    "name": s.get("name") or "", "task": task, "inactive": bool(s.get("inactive")),
                    "last": _num(s.get("last_activity")) or 0, "tmp": tmp})
    try:
        _write_json(SESSION_INDEX, {"key": key, "sessions": out})
    except OSError:
        pass
    return out


def registry_sessions(procs, now):
    """ARM's session registry (arm.py session register), read-only: live entries only."""
    out = []
    try:
        names = sorted(os.listdir(REGISTRY))
    except OSError:
        return out
    for name in names:
        if not name.endswith(".json"):
            continue
        data = _read_dict(os.path.join(REGISTRY, name))
        if not data or data.get("agent") == "artifact":
            continue
        if now - (_num(data.get("beat")) or 0) > (_num(data.get("ttl")) or 3600):
            continue
        if data.get("pid") and data["pid"] not in procs.rows:
            continue
        out.append(data)
    return out


class Sessions:
    """Resolves who a task belongs to: agent, session id, title and task name."""

    def __init__(self, index, registry):
        self.index = index
        self.registry = registry
        self.by_job = {s["job"]: s for s in index if s.get("job")}

    def by_cwd(self, cwd):
        """The session whose worktree (or registered folder) contains cwd; live and recent first."""
        if not cwd:
            return None
        best = None
        for s in self.index:
            if s["kind"] == "claude_job" or not _under(cwd, s.get("root")):
                continue
            rank = (len(s["root"]), not s["inactive"], s["last"])
            if best is None or rank > best[0]:
                best = (rank, s)
        return best[1] if best else None

    def by_uuid(self, uuid):
        if not uuid:
            return None
        return self.by_job.get(uuid[:8]) or next((s for s in self.index if s.get("thread") == uuid), None)

    def registry_for(self, sid=None, cwd=None, pid=None):
        for r in self.registry:
            if (sid and r.get("id") == sid) or (pid and r.get("pid") == pid):
                return r
        if cwd:
            hits = [r for r in self.registry if _under(cwd, r.get("cwd"))]
            if hits:
                return max(hits, key=lambda r: len(r.get("cwd") or ""))
        return None


def owner_record(entry=None, agent=None, sid=None, reg=None):
    """{agent, session_id, session_title, task} from a sessions.json entry and/or registry entry."""
    if entry:
        return {"agent": agent or entry.get("agent"), "session_id": entry.get("id"),
                "session_title": entry.get("task") or entry.get("name") or None,
                "task": entry.get("task") or None, "dirs": list(entry.get("tmp") or []),
                "root": entry.get("root") if entry.get("kind") != "claude_job" else None}
    if reg:
        return {"agent": agent or reg.get("agent"), "session_id": reg.get("id"), "session_title": None,
                "task": None, "dirs": [], "root": reg.get("cwd")}
    if agent or sid:
        return {"agent": agent, "session_id": sid, "session_title": None, "task": None, "dirs": [], "root": None}
    return None


def identify_agent(procs, pid, sessions, ident_cache, now):
    """Who an agent process is. Looks at its own argv (--resume / --session-id), its shells'
    command lines (scratchpad and job folders name the session) and their working folders."""
    row = procs.rows[pid]
    key = f"{pid}-{row['start']}"
    hit = ident_cache.get(key)
    if hit and now - hit.get("ts", 0) < IDENT_TTL:
        return hit
    argv = procs.argv(pid)
    agent = agent_of(argv)
    uuid = job = scratch = None
    value = _opt_value(argv, "--resume", "--session-id", "-r")
    if value:
        m = _UUID_RX.search(value)
        uuid = m.group(1) if m else None
    cwds = []
    own = procs.cwd(pid)
    looked = 0
    queue = list(procs.kids.get(pid, ()))
    while queue and looked < 40:
        k = queue.pop(0)
        r = procs.rows.get(k)
        if r is None:
            continue
        looked += 1
        if r["name"] in SHELLS or r.get("cmd") is not None:
            text = procs.cmd(k)
            m = _JOB_RX.search(text)
            if m and not job:
                job = m.group(1)
            m = _SCRATCH_RX.search(text)
            if m and not scratch:
                scratch, uuid = m.group(1), uuid or m.group(2)
            c = procs.cwd(k)
            if c:
                cwds.append(c)
            queue.extend(procs.kids.get(k, ()))
    entry = sessions.by_job.get(job) if job else None
    entry = entry or sessions.by_uuid(uuid)
    if entry is None:
        for c in sorted(cwds, key=len, reverse=True) + ([own] if own else []):
            entry = sessions.by_cwd(c)
            if entry:
                break
    reg = sessions.registry_for(pid=pid)
    sid = (entry or {}).get("id") or (reg or {}).get("id") or uuid or key
    rec = {"ts": now, "agent": agent, "sid": sid, "entry": (entry or {}).get("id"), "reg": (reg or {}).get("id"),
           "scratch": scratch, "cwd": own, "cwds": cwds[:4]}
    ident_cache[key] = rec
    return rec


# --- control and throttle state ---------------------------------------------------------------------------

def load_control(errors):
    data = _read_dict(CONTROL_FILE, errors, "control.json")
    if data is None:
        return {}, []
    paused = data.get("paused")
    if paused is not None and not isinstance(paused, dict):
        errors.append("control.json: paused is not an object")
        paused = {}
    priority = data.get("priority") if isinstance(data.get("priority"), list) else []
    return {k: v for k, v in (paused or {}).items() if isinstance(v, dict)}, priority


def load_throttle(errors):
    data = _read_dict(THROTTLE_FILE, errors, "throttle.json")
    paused = (data or {}).get("paused")
    entries = [e for e in paused if isinstance(e, dict) and isinstance(e.get("pid"), int)] \
        if isinstance(paused, list) else []
    resume_gb = 8.0
    cfg = _read_dict(ENGINE_CONFIG) or {}
    if _num(cfg.get("throttle_resume_gb")):
        resume_gb = float(cfg["throttle_resume_gb"])
    return {e["pid"]: e for e in entries}, resume_gb


def _paused_by(entry):
    by = str(entry.get("by") or "").strip()
    if by in ("human", "queue"):
        return by
    if by.startswith("agent:"):
        return by
    if by == "agent":
        return "agent:" + str(entry.get("session") or "")
    if by in ("engine", ""):
        return "queue"
    return by


def _gb(value):
    return f"{value:g}".replace(".", ",")


# --- the snapshot ---------------------------------------------------------------------------------------

def _rate(pids, procs, now, prev, fresh_samples):
    """Write rate of a set of processes from the previous snapshot's counters, or None."""
    if prev is None:
        for pid in pids:
            w = procs.written(pid)
            if w is not None:
                fresh_samples[str(pid)] = [procs.rows[pid]["start"], w]
        return None
    prev_ts, prev_samples = prev
    dt = now - prev_ts
    total, seen = 0, False
    for pid in pids:
        w = procs.written(pid)
        if w is None:
            continue
        start = procs.rows[pid]["start"]
        fresh_samples[str(pid)] = [start, w]
        seen = True
        old = prev_samples.get(str(pid))
        if old and old[0] == start:
            total += max(0, w - old[1])
        elif start >= prev_ts - 1:
            total += w   # started since the previous snapshot: all of it is new
    if not seen or dt <= 0:
        return None
    return int(total / dt)


def build(procs, now=None, prev=None, io_total=None, sizes=None, errors=None, budget=None):
    """The v1 snapshot from a process table. `prev` is the previous cache (for rates),
    `sizes` a Sizes object (footprints). Returns (result, samples, ident_cache)."""
    now = time.time() if now is None else now
    errors = [] if errors is None else errors
    sizes = sizes if sizes is not None else Sizes({}, now)
    prev = prev if isinstance(prev, dict) else {}
    prev_samples = None
    if prev.get("ts") and 0 < now - prev["ts"] <= RATE_MAX_GAP and isinstance(prev.get("samples"), dict):
        prev_samples = (prev["ts"], prev["samples"])
    ident_cache = {k: v for k, v in (prev.get("idents") or {}).items() if isinstance(v, dict)}
    samples = {}

    sessions = Sessions(session_index(errors), registry_sessions(procs, now))
    control, _priority = load_control(errors)
    throttle, resume_gb = load_throttle(errors)
    dd_index = sizes.dd_index()

    # 1. ARM leases and queue tickets
    lease_rows, reservations = [], []
    for folder, state in ((LEASES, "running"), (QUEUE, "queued")):
        try:
            names = sorted(os.listdir(folder))
        except OSError:
            continue
        for name in names:
            if not name.endswith(".json"):
                continue
            data = _read_dict(os.path.join(folder, name))
            if not data or not data.get("id"):
                continue
            if state == "running" and data.get("expires") is not None:
                if now < (_num(data.get("expires")) or 0):
                    reservations.append(data)
                continue
            if state == "queued" and data.get("parked_until"):
                if now >= (_num(data.get("parked_until")) or 0):
                    continue
            elif data.get("pid") not in procs.rows:
                continue   # holder or waiter is gone
            lease_rows.append((state, data))

    managed = set()
    for state, data in lease_rows:
        if data.get("pid") in procs.rows:
            managed.update(procs.tree(data["pid"]))

    # 2. heavy processes outside ARM, grouped under the topmost heavy process
    heavy = {}
    for pid, row in procs.rows.items():
        if pid in managed or not _is_candidate(row):
            continue
        what = classify(procs.argv(pid))
        if what:
            heavy[pid] = what
    for pid, (kind, tool) in list(heavy.items()):
        if kind != "render-helper":
            continue
        del heavy[pid]
        top = pid
        for anc in list(procs.ancestors(pid))[:3]:
            name = os.path.basename((procs.argv(anc) or [""])[0])
            if name in ("node", "npx", "bun") or procs.rows[anc]["name"] in ("node", "bun"):
                top = anc
        if top not in managed:
            heavy.setdefault(top, ("render", "remotion"))
    roots = [pid for pid in heavy if not any(a in heavy for a in procs.ancestors(pid))]

    # agents: top-level agent processes
    agents = {}
    for pid, row in procs.rows.items():
        if _is_candidate(row) and agent_of(procs.argv(pid)):
            agents[pid] = None
    agents = {pid: None for pid in agents if not any(a in agents for a in procs.ancestors(pid))}

    def agent_ancestor(pid):
        for a in procs.ancestors(pid):
            if a in agents:
                return a
        return None

    def owner_of(pid, cwd, lease=None):
        a = agent_ancestor(pid) if pid else None
        if a is not None:
            ident = identify_agent(procs, a, sessions, ident_cache, now)
            entry = next((s for s in sessions.index if s["id"] == ident.get("entry")), None)
            if entry is None:
                entry = sessions.by_cwd(cwd)
            reg = sessions.registry_for(sid=ident.get("reg")) if ident.get("reg") else None
            return owner_record(entry, ident["agent"], ident["sid"], reg), a
        sid = (lease or {}).get("session") or None
        agent = (lease or {}).get("agent") or None
        entry = sessions.by_uuid(sid) or sessions.by_cwd(cwd)
        reg = sessions.registry_for(sid=sid, cwd=cwd)
        return owner_record(entry, agent, sid, reg), None

    tasks = []

    def task_state(tree_pids, task_id, root_pid):
        """paused / running and who paused it, from control.json, throttle.json and ps."""
        stopped = bool(tree_pids) and procs.rows[root_pid]["stopped"]
        info = {"state": "running", "paused_by": None, "pause_reason": None, "resumes": None,
                "priority_for": None}
        if not stopped:
            return info, False
        info["state"] = "paused"
        c = control.get(task_id)
        if c:
            info.update(paused_by=_paused_by(c), pause_reason=clip(c.get("reason") or "", 80) or None,
                        resumes=c.get("resumes") or None, priority_for=c.get("priority_for") or None)
            return info, True
        for pid in tree_pids:
            e = throttle.get(pid)
            if e and (not e.get("start") or e["start"] == procs.rows[pid]["start_us"]
                      or str(e["start"]).split(".")[0] == str(procs.rows[pid]["start"])):
                human = e.get("by") == "human" or e.get("manual")
                info.update(paused_by="human" if human else "queue",
                            pause_reason=clip(e.get("why") or ("по вашему решению" if human else "мало места на диске"), 80),
                            resumes="вручную" if human else
                            f"когда свободно {_gb(float(_num(e.get('resume_gb')) or resume_gb))} ГБ")
                return info, True
        info.update(pause_reason="остановлена не DiskPulse")
        return info, False

    def make(task_id, kind, title, subtitle, owner, pid, cwd, started, state_info, out_paths, rate, ours):
        sub = subtitle
        if owner and owner.get("task"):
            task_name = owner["task"]
            if task_name and task_name not in title:
                sub = f"{subtitle} · {task_name}"
        state = state_info["state"]
        if kind == "session":
            actions = []
        elif state == "queued":
            actions = ["prioritize"]
        elif state == "paused":
            actions = ["resume"] if ours else []
        else:
            actions = ["pause", "prioritize"]
        for p in out_paths:
            sizes.want(p)
        row = procs.rows.get(pid) or {}
        t = {"id": task_id, "kind": kind, "title": title, "subtitle": clip(sub, SUBTITLE_MAX),
             "agent": (owner or {}).get("agent"), "session_id": (owner or {}).get("session_id"),
             "session_title": (owner or {}).get("session_title"),
             "pid": pid if pid in procs.rows else None, "start": row.get("start"),
             "cwd": short_path(cwd), "started": int(started) if started else row.get("start"),
             "state": state, "bytes": 0, "bytes_known": not out_paths, "write_bps": rate, "progress": None,
             "paused_by": state_info["paused_by"], "pause_reason": state_info["pause_reason"],
             "resumes": state_info["resumes"], "priority_for": state_info["priority_for"], "actions": actions}
        tasks.append((t, out_paths))
        return t

    claimed_by_task = set()

    # leases and tickets
    for state, data in lease_rows:
        cls = data.get("class") or "default"
        label = data.get("label") or ""
        holder = data.get("pid")
        child = data.get("child_pid") if data.get("child_pid") in procs.rows else None
        root = child or (holder if holder in procs.rows else None)
        tree = procs.tree(holder) if holder in procs.rows else []
        claimed_by_task.update(tree)
        cwd = data.get("cwd")
        kind = CLASS_KIND.get(cls, "other")
        tool = label
        argv = procs.argv(child) if child else _split(label)
        inner = None
        for pid in tree:
            if pid != holder and _is_candidate(procs.rows[pid]):
                inner = classify(procs.argv(pid))
                if inner and inner[0] == "render-helper":
                    inner = ("render", "remotion")
                    if kind in ("other", "render"):
                        tool = "remotion"
                    break
                if inner:
                    tool, argv = inner[1], procs.argv(pid)
                    break
        if kind == "other" and inner:
            kind = inner[0] if inner[0] in CLASS_KIND.values() else kind
        device = None
        paths = []
        if kind == "sim":
            ddir, device = _sim_device(procs, tree)
            if ddir:
                paths.append(os.path.join(ddir, "data"))
        if state == "queued":
            subtitle = subtitle_for(kind, tool, device)
            state_info = {"state": "queued", "paused_by": None, "pause_reason": None, "resumes": None,
                          "priority_for": None}
            c = control.get("lease:" + data["id"])
            if c and c.get("priority_for"):
                state_info["priority_for"] = c["priority_for"]
            ours, rate = True, None
            paths = []
        else:
            subtitle = subtitle_for(kind, tool, device) if kind != "other" else \
                CLASS_SUBTITLE.get(cls, "Тяжёлая задача")
            state_info, ours = task_state(tree, "lease:" + data["id"], root) if root else (
                {"state": "running", "paused_by": None, "pause_reason": None, "resumes": None,
                 "priority_for": None}, False)
            rate = _rate(tree, procs, now, prev_samples, samples)
            paths += [p for p in data.get("paths") or [] if isinstance(p, str) and os.path.lexists(p)]
            paths += output_paths(kind, tool, argv, cwd, dd_index)
        owner, _a = owner_of(holder if holder in procs.rows else None, cwd, data)
        title = title_for(cwd, (owner or {}).get("session_title"))
        t = make("lease:" + data["id"], kind, title, subtitle, owner, root, cwd,
                 data.get("started") if state == "running" else data.get("enqueued"), state_info,
                 sorted(set(paths)), rate, ours)
        if child is None and holder in procs.rows:
            t["pid"], t["start"] = holder, procs.rows[holder]["start"]
        elif child and data.get("child_start"):
            try:
                t["start"] = int(float(data["child_start"]))
            except (TypeError, ValueError):
                pass

    # heavy processes outside ARM
    for pid in sorted(roots):
        kind, tool = heavy[pid]
        argv = procs.argv(pid)
        tree = procs.tree(pid)
        claimed_by_task.update(tree)
        row = procs.rows[pid]
        cwd = procs.cwd(pid)
        device, paths = None, []
        if kind == "sim":
            ddir, device = _sim_device(procs, [pid])
            if ddir:
                paths.append(os.path.join(ddir, "data"))
        paths += output_paths(kind, tool, argv, cwd, dd_index)
        task_id = f"proc:{pid}-{row['start']}"
        rate = _rate(tree, procs, now, prev_samples, samples)
        res = None
        for r in reservations:
            if r.get("cwd") and cwd and _under(cwd, r["cwd"]):
                res = r
                break
        owner, _a = owner_of(pid, cwd, res)
        state_info, ours = task_state(tree, task_id, pid)
        if kind == "sim" and state_info["state"] == "running" and owner is None:
            quiet = rate is None or rate < WRITE_MIN_BPS
            if quiet and now - row["start"] > SIM_FRESH_S:
                continue   # a long-booted idle simulator is not heavy work right now
        where = cwd if cwd not in (None, "/") else (os.path.dirname(paths[0]) if paths and kind != "sim" else None)
        title = title_for(where, (owner or {}).get("session_title")) if where else \
            (clip(device, TITLE_MAX) if device else title_for(None, (owner or {}).get("session_title")))
        make(task_id, kind, title, subtitle_for(kind, tool, device), owner, pid, cwd, row["start"],
             state_info, sorted(set(paths)), rate, ours)

    # agent sessions: listed only when they hold ≥ 500 MB or write
    for pid in sorted(agents):
        ident = identify_agent(procs, pid, sessions, ident_cache, now)
        entry = next((s for s in sessions.index if s["id"] == ident.get("entry")), None)
        reg = sessions.registry_for(sid=ident.get("reg")) if ident.get("reg") else None
        owner = owner_record(entry, ident["agent"], ident["sid"], reg) or {}
        dirs = [d for d in owner.get("dirs") or [] if os.path.isdir(d)]
        if ident.get("scratch") and os.path.isdir(ident["scratch"]):
            dirs.append(ident["scratch"])
        residue = procs.tree(pid, skip=claimed_by_task)
        rate = _rate(residue, procs, now, prev_samples, samples)
        cwd = owner.get("root") or ident.get("cwd")
        title = clip(owner.get("session_title") or title_for(cwd, AGENT_SUBTITLE.get(ident["agent"])), TITLE_MAX)
        info = {"state": "running", "paused_by": None, "pause_reason": None, "resumes": None, "priority_for": None}
        owner_no_task = dict(owner, task=None)
        t = make(f"session:{ident['agent']}:{ident['sid']}", "session", title,
                 AGENT_SUBTITLE.get(ident["agent"], "Сессия агента"), owner_no_task, pid,
                 cwd, procs.rows[pid]["start"], info, sorted(set(dirs)), rate, False)
        t["_session_rate"] = rate

    # footprints
    sizes.run(budget)
    out = []
    for t, paths in tasks:
        total, known = 0, True
        for p in paths:
            b, k = sizes.get(p)
            total += b
            known &= k
        if not paths:   # nothing to measure: known only for a waiter, which holds nothing yet
            known = t["state"] == "queued"
        t["bytes"], t["bytes_known"] = int(total), bool(known)
        if t["kind"] == "session":
            rate = t.pop("_session_rate", None)
            if t["bytes"] < SESSION_MIN_BYTES and (rate is None or rate < WRITE_MIN_BPS):
                continue
        out.append(t)
    out.sort(key=lambda t: (-t["bytes"], -(t["write_bps"] or 0), t["state"] == "queued", t["id"]))
    hidden = max(0, len(out) - MAX_TASKS)

    disk_rate = None
    if io_total is not None:
        samples["_io"] = [now, io_total]
        old = (prev.get("samples") or {}).get("_io") if prev_samples else None
        if old and now - old[0] > 0 and io_total >= old[1]:
            disk_rate = int((io_total - old[1]) / (now - old[0]))
    result = {"v": V, "ts": int(now), "free_bytes": free_bytes(), "disk_write_bps": disk_rate,
              "tasks": out[:MAX_TASKS], "hidden": hidden, "errors": errors}
    return result, samples, ident_cache


def active(fresh=False, now=None, procs=None, io_total=None, budget=None):
    """The cached snapshot (2 s), or a new one. Never raises for missing or broken state files."""
    now = time.time() if now is None else now
    began = time.monotonic()
    cached = None
    try:
        cached = _read_json(CACHE_FILE)
        cached = cached if isinstance(cached, dict) else None
    except (OSError, ValueError):
        cached = None
    if not fresh and cached and isinstance(cached.get("result"), dict) \
            and (_num(cached.get("ts")) or 0) <= now \
            and now - (_num(cached.get("done")) or cached.get("ts", 0)) < CACHE_TTL:
        # "done", not "ts": on a busy Mac a scan can take longer than the TTL itself
        return cached["result"]
    errors = []
    if procs is None:
        procs = Procs.live(errors)
        if io_total is None:
            io_total = io_written_total()
    try:
        sizes_data = _read_json(SIZES_FILE)
    except (OSError, ValueError):
        sizes_data = {}
    sizes = Sizes(sizes_data, now)
    result, samples, idents = build(procs, now=now, prev=cached, io_total=io_total, sizes=sizes,
                                    errors=errors, budget=budget)
    try:
        _write_json(SIZES_FILE, sizes.dump())
        _write_json(CACHE_FILE, {"v": V, "ts": now, "done": now + (time.monotonic() - began),
                                 "result": result, "samples": samples,
                                 "idents": {k: v for k, v in idents.items() if now - v.get("ts", 0) < 600}})
    except OSError as exc:
        result["errors"].append(f"cache: {type(exc).__name__}")
    return result


def _human_bytes(b):
    if b >= 1024 ** 3:
        return f"{b / 1024 ** 3:.1f} ГБ".replace(".", ",")
    return f"{b / MB:.0f} МБ"


def render(result):
    lines = []
    if not result["tasks"]:
        lines.append("Сейчас ничего тяжёлого не идёт.")
    for t in result["tasks"]:
        size = _human_bytes(t["bytes"]) + ("" if t["bytes_known"] else "+")
        rate = f", {t['write_bps'] / MB:.1f} МБ/с" if t.get("write_bps") else ""
        state = {"paused": " — на паузе", "queued": " — в очереди"}.get(t["state"], "")
        lines.append(f"{t['title']} — {t['subtitle']} — {size}{rate}{state}  [{t['id']}]")
    if result.get("hidden"):
        lines.append(f"ещё {result['hidden']}")
    for e in result.get("errors") or []:
        lines.append(f"! {e}")
    return "\n".join(lines)


def main(args):
    """`arm.py active [--json] [--fresh]`."""
    args = list(args)
    as_json = "--json" in args
    fresh = "--fresh" in args
    unknown = [a for a in args if a not in ("--json", "--fresh")]
    if unknown:
        print("usage: arm.py active [--json] [--fresh]", file=sys.stderr)
        return 2
    try:
        result = active(fresh=fresh)
    except Exception as exc:   # the panel always gets valid JSON
        result = {"v": V, "ts": int(time.time()), "free_bytes": free_bytes(), "disk_write_bps": None,
                  "tasks": [], "hidden": 0, "errors": [f"active: {type(exc).__name__}: {exc}"[:200]]}
    print(json.dumps(result, ensure_ascii=False) if as_json else render(result))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
