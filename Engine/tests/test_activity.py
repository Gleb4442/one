# -*- coding: utf-8 -*-
"""activity.py: the live snapshot `arm.py active --json` (docs/ACTIVE_TASKS.md, phase 1).

Sandbox: its own DISKCARE_STATE_DIR. Process tables are fake `ps` rows with fake
cwds and write counters; leases, queue tickets, sessions.json, control.json and
throttle.json are fixtures in the sandbox. Nothing is signalled, stopped or deleted.
The smoke test runs the real `arm.py active --json` (read-only) against this Mac.
"""
import json, os, subprocess, sys, tempfile, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _engine import Checks

ENGINE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ARM = os.path.join(ENGINE, "arm.py")
STATE = os.path.realpath(tempfile.mkdtemp(prefix="activity-test-"))
os.environ["DISKCARE_STATE_DIR"] = STATE
sys.path.insert(0, ENGINE)
import activity  # noqa: E402

check = Checks()
WORK = os.path.join(STATE, "work")
NOW = time.time()
MB = 1024 * 1024
activity.SIM_DEVICES = os.path.join(WORK, "Devices")
activity.DERIVED_DATA = os.path.join(WORK, "DerivedData")
os.makedirs(activity.ARM_DIR, exist_ok=True)
for d in ("leases", "queue", "sessions"):
    os.makedirs(os.path.join(activity.ARM_DIR, d), exist_ok=True)

KINDS = {"build", "test", "render", "install", "sim", "session", "download", "other"}
TASK_KEYS = {"id", "kind", "title", "subtitle", "agent", "session_id", "session_title", "pid", "start", "cwd",
             "started", "state", "bytes", "bytes_known", "write_bps", "progress", "paused_by", "pause_reason",
             "resumes", "priority_for", "actions"}


def shape_problems(result):
    """Everything in a snapshot that does not match the v1 contract."""
    bad = []
    if set(result) != {"v", "ts", "free_bytes", "disk_write_bps", "tasks", "hidden", "errors"}:
        bad.append(f"top keys {sorted(result)}")
    if result.get("v") != 1 or not isinstance(result.get("ts"), int):
        bad.append("v/ts")
    for k in ("free_bytes", "disk_write_bps"):
        if result.get(k) is not None and not isinstance(result[k], int):
            bad.append(k)
    if not isinstance(result.get("hidden"), int) or not isinstance(result.get("errors"), list) \
            or not all(isinstance(e, str) for e in result.get("errors") or []):
        bad.append("hidden/errors")
    for t in result.get("tasks") or []:
        if set(t) != TASK_KEYS:
            bad.append(f"task keys {sorted(set(t) ^ TASK_KEYS)}")
            continue
        ok = (isinstance(t["id"], str) and t["id"].split(":")[0] in ("lease", "proc", "session")
              and t["kind"] in KINDS and isinstance(t["title"], str) and 0 < len(t["title"]) <= 40
              and isinstance(t["subtitle"], str) and t["agent"] in ("claude", "codex", "antigravity", None)
              and all(t[k] is None or isinstance(t[k], str) for k in
                      ("session_id", "session_title", "cwd", "pause_reason", "resumes", "priority_for"))
              and all(t[k] is None or isinstance(t[k], int) for k in ("pid", "start", "started", "write_bps"))
              and t["state"] in ("running", "paused", "queued")
              and isinstance(t["bytes"], int) and isinstance(t["bytes_known"], bool)
              and (t["progress"] is None or 0 <= t["progress"] <= 1)
              and (t["paused_by"] in (None, "human", "queue") or str(t["paused_by"]).startswith("agent:"))
              and isinstance(t["actions"], list) and set(t["actions"]) <= {"pause", "resume", "prioritize"})
        if not ok:
            bad.append(f"task {t.get('id')}")
    return bad


def lstart(epoch):
    return time.strftime("%a %b %d %H:%M:%S %Y", time.localtime(epoch))


def ps(rows):
    """rows: (pid, ppid, stat, age_s, command) → `ps -o pid=,ppid=,stat=,lstart=,command=` text."""
    return "\n".join(f"{pid:>6} {ppid:>6} {stat:<4} {lstart(int(NOW - age))} {cmd}"
                     for pid, ppid, stat, age, cmd in rows)


def start_of(age):
    return int(time.mktime(time.strptime(lstart(int(NOW - age)), "%a %b %d %H:%M:%S %Y")))


def mkfile(path, size):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"\1" * size)   # real blocks, not a sparse file


def write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh)


def clear_state():
    for folder in ("leases", "queue", "sessions"):
        d = os.path.join(activity.ARM_DIR, folder)
        for n in os.listdir(d):
            os.unlink(os.path.join(d, n))
    for p in (activity.CONTROL_FILE, activity.CACHE_FILE, activity.SIZES_FILE, activity.SESSION_INDEX,
              activity.SESSIONS_FILE, activity.THROTTLE_FILE):
        try:
            os.unlink(p)
        except OSError:
            pass


def snap(rows, cwds=None, written=None, now=NOW, prev=None, io_total=None, budget=5.0):
    procs = activity.Procs.from_ps(ps(rows), cwds=cwds or {}, written=written or {})
    sizes = activity.Sizes({}, now)
    result, samples, idents = activity.build(procs, now=now, prev=prev, io_total=io_total, sizes=sizes,
                                             errors=[], budget=budget)
    cache = {"ts": now, "result": result, "samples": samples, "idents": idents}
    return result, cache


def by_id(result):
    return {t["id"]: t for t in result["tasks"]}


# --- fixtures on disk -------------------------------------------------------------------------------------
REPO = os.path.join(WORK, "Developer", "Acme-iOS")
WT = os.path.join(REPO, ".claude", "worktrees", "map-fix")
WT2 = os.path.join(WORK, "Developer", "any", ".claude", "worktrees", "release-integrate")
PLAIN = os.path.join(WORK, "Developer", "DiskPulse")
os.makedirs(os.path.join(PLAIN, ".git"), exist_ok=True)
os.makedirs(os.path.join(PLAIN, "Engine"), exist_ok=True)
mkfile(os.path.join(WT, "build", "DD", "Build", "Products", "App.o"), 3 * MB)
mkfile(os.path.join(WT2, ".build", "debug", "x.o"), 1 * MB)
mkfile(os.path.join(WT2, "video", "out", "film.mp4"), 2 * MB)
mkfile(os.path.join(PLAIN, "node_modules", "pkg", "index.js"), 64 * 1024)
JOB_TMP = os.path.join(WORK, ".claude", "jobs", "aaaaaaaa", "tmp")
mkfile(os.path.join(JOB_TMP, "frames", "f1.png"), 2 * MB)
UDID = "6034A367-4104-4612-98C8-99A874C8E577"
DEVICE = os.path.join(activity.SIM_DEVICES, UDID)
os.makedirs(os.path.join(DEVICE, "data", "var", "run"), exist_ok=True)
mkfile(os.path.join(DEVICE, "data", "Containers", "app.bin"), 1 * MB)
import plistlib  # noqa: E402
with open(os.path.join(DEVICE, "device.plist"), "wb") as fh:
    plistlib.dump({"name": "iPhone 17 Pro", "UDID": UDID}, fh)

SID = "aaaaaaaa-1111-2222-3333-444444444444"
SESSIONS = {"sessions": [
    {"id": "cj-aaaaaaaa", "kind": "claude_job", "agent": "Claude", "agent_id": "claude", "name": "map-fix-job",
     "title": "Починить карту", "root": os.path.join(WORK, ".claude", "jobs", "aaaaaaaa"), "job": "aaaaaaaa",
     "parts": [{"path": JOB_TMP, "cat": "data", "bytes": 2 * MB}], "context": {"title": "Починить карту"},
     "inactive": False, "last_activity": NOW},
    {"id": "cw-2222222222", "kind": "claude_worktree", "agent": "Claude", "agent_id": "claude",
     "name": "release-integrate", "title": "", "root": WT2, "parts": [],
     "context": {"title": "Собрать релиз 2.1"}, "inactive": False, "last_activity": NOW},
    {"id": "ag-1", "kind": "antigravity", "agent_id": "antigravity", "name": "x", "root": "/nowhere"},
]}

AGENT = "/u/agent/.local/share/claude/versions/2.1.325"
XCB = "/Applications/Xcode.app/Contents/Developer/usr/bin/xcodebuild"
ROWS = [
    # a Claude Code session (job aaaaaaaa) and its shell
    (900, 1, "S", 3600, f"{AGENT} --resume /u/agent/.claude/projects/-Users-x/{SID}.jsonl --model opus"),
    (901, 900, "S", 120, f"/bin/zsh -c source /x/snap.sh && zsh {JOB_TMP}/render.sh"),
    # xcodebuild under the session's shell, with compiler children (one tree, one row)
    (910, 901, "R", 100, f"{XCB} -project Acme.xcodeproj -scheme Acme -derivedDataPath build/DD build"),
    (911, 910, "R", 50, "/Applications/Xcode.app/Contents/Developer/Toolchains/XcodeDefault.xctoolchain/usr/bin/clang -c a.m"),
    (912, 910, "R", 40, "/Applications/Xcode.app/Contents/Developer/usr/bin/xcodebuild -showBuildSettings"),
    # env -u X xcodebuild test outside any agent
    (920, 1, "S", 300, f"/usr/bin/env -u NSUnbufferedIO {XCB} -scheme any test"),
    # swift test with its swift-build child
    (930, 1, "S", 200, "swift test --parallel"),
    (931, 930, "R", 190, "/Applications/Xcode.app/Contents/Developer/Toolchains/XcodeDefault.xctoolchain/usr/bin/swift-build --build-tests"),
    # pnpm install through node
    (940, 1, "S", 30, "node /opt/homebrew/bin/pnpm install --frozen-lockfile"),
    # ffmpeg
    (950, 1, "R", 20, "ffmpeg -y -i in.mov -c:v libx264 out/film.mp4"),
    # Remotion: node script with headless Chrome and compositor children
    (960, 1, "S", 400, "node scripts/render-motion.mjs film"),
    (961, 960, "S", 390, "/w/node_modules/.remotion/chrome-headless-shell/mac-arm64/chrome-headless-shell-mac-arm64/chrome-headless-shell about:blank"),
    (962, 961, "S", 390, "/w/node_modules/.remotion/chrome-headless-shell/mac-arm64/chrome-headless-shell-mac-arm64/chrome-headless-shell --type=renderer"),
    (963, 960, "R", 380, "/w/node_modules/@remotion/compositor-darwin-arm64/remotion {\"nonce\":1}"),
    # a simulator being booted, and a long-booted quiet one
    (970, 1, "S", 10, f"/Library/Developer/PrivateFrameworks/CoreSimulator.framework/Versions/A/Resources/bin/simctl boot {UDID}"),
    (971, 1, "S", 86400, f"launchd_sim {DEVICE}/data/var/run/launchd_bootstrap.plist"),
    # noise: a shell that mentions xcodebuild, the agent's MCP helper, a light xcodebuild
    (980, 1, "S", 50, "zsh -c echo xcodebuild build"),
    (981, 1, "S", 50, "/u/agent/.local/bin/claude --chrome-native-host"),
    (982, 1, "S", 50, f"{XCB} -version"),
]
CWDS = {900: os.path.join(WORK, "home"), 901: WT, 910: WT, 920: PLAIN + "/Engine", 930: WT2, 940: PLAIN,
        950: os.path.join(WT2, "video"), 960: os.path.join(WT2, "video"), 970: WT2, 971: "/"}

clear_state()
write_json(activity.SESSIONS_FILE, SESSIONS)

# --- 1. discovery, kinds, tree grouping, labels -----------------------------------------------------------
r, cache = snap(ROWS, cwds=CWDS)
t = by_id(r)
ids = set(t)
P = {pid: f"proc:{pid}-{start_of(age)}" for pid, _pp, _s, age, _c in ROWS}
check("xcodebuild → one build task proc:<pid>-<start>", t.get(P[910], {}).get("kind") == "build")
check("compiler children and a light xcodebuild inside the tree are not listed",
      P[911] not in ids and P[912] not in ids)
check("env -u X xcodebuild test → test, «Тесты Xcode»",
      t.get(P[920], {}).get("kind") == "test" and t[P[920]]["subtitle"] == "Тесты Xcode")
check("swift test with swift-build child → one test task «Тесты Swift»",
      t.get(P[930], {}).get("kind") == "test" and t[P[930]]["subtitle"].startswith("Тесты Swift")
      and P[931] not in ids)
check("node …/pnpm install → install «Установка пакетов pnpm»",
      t.get(P[940], {}).get("kind") == "install" and t[P[940]]["subtitle"] == "Установка пакетов pnpm")
check("ffmpeg → render «Рендер видео (ffmpeg)»",
      t.get(P[950], {}).get("subtitle", "").startswith("Рендер видео (ffmpeg)") and t[P[950]]["kind"] == "render")
check("Remotion: headless Chrome and compositor fold into the node script → one render",
      t.get(P[960], {}).get("kind") == "render" and t[P[960]]["subtitle"].startswith("Рендер видео (Remotion)")
      and not ({P[961], P[962], P[963]} & ids))
check("simctl boot <UDID> → sim «Симулятор iPhone 17 Pro»",
      t.get(P[970], {}).get("kind") == "sim" and t[P[970]]["subtitle"].startswith("Симулятор iPhone 17 Pro"))
check("a simulator booted a day ago and not writing is left out", P[971] not in ids)
check("shell mentioning xcodebuild, agent helpers and `xcodebuild -version` are not tasks",
      not ({P[980], P[981], P[982]} & ids))
check("titles: <project> · <worktree>, a plain repo with its folder",
      t[P[910]]["title"] == "Acme-iOS · map-fix" and t[P[930]]["title"] == "any · release-integrate"
      and t[P[920]]["title"] == "DiskPulse · Engine" and t[P[940]]["title"] == "DiskPulse")
check("owner from the agent ancestor: claude, job session, task name after « · »",
      t[P[910]]["agent"] == "claude" and t[P[910]]["session_id"] == "cj-aaaaaaaa"
      and t[P[910]]["subtitle"] == "Сборка Xcode · Починить карту"
      and t[P[910]]["session_title"] == "Починить карту")
check("owner from the worktree of sessions.json when no agent is an ancestor",
      t[P[930]]["session_id"] == "cw-2222222222" and t[P[930]]["subtitle"] == "Тесты Swift · Собрать релиз 2.1")
check("no owner → agent and session null", t[P[920]]["agent"] is None and t[P[920]]["session_id"] is None)
check("cwd shortened only for home; pid/start are the identity",
      t[P[910]]["cwd"] == WT and t[P[910]]["pid"] == 910 and t[P[910]]["start"] == start_of(100))
check("running non-session task: actions pause + prioritize",
      t[P[910]]["actions"] == ["pause", "prioritize"] and t[P[910]]["state"] == "running")
check("bytes: -derivedDataPath measured (3 MB+), known",
      t[P[910]]["bytes"] >= 3 * MB and t[P[910]]["bytes_known"] is True)
check("bytes: swift .build, render out/, node_modules, simulator data",
      t[P[930]]["bytes"] >= MB and t[P[960]]["bytes"] >= 2 * MB and t[P[940]]["bytes"] > 0
      and t[P[970]]["bytes"] >= MB)
check("ordering: bytes descending", [x["bytes"] for x in r["tasks"]] == sorted((x["bytes"] for x in r["tasks"]),
                                                                              reverse=True))
check("first snapshot has no rates yet", all(x["write_bps"] is None for x in r["tasks"]))
check("idle session (no write, 2 MB) is not listed", not any(x["kind"] == "session" for x in r["tasks"]))
check("shape matches v1", shape_problems(r) == [])
check("no errors with good state files", r["errors"] == [])

# --- 2. write rates and the session row -----------------------------------------------------------------
W1 = {910: 100 * MB, 911: 50 * MB, 901: 0, 900: 0, 950: 0}
W2 = {910: 104 * MB, 911: 56 * MB, 901: 30 * MB, 900: 1 * MB, 950: 2 * MB}
r1, c1 = snap(ROWS, cwds=CWDS, written=W1)
r2, c2 = snap(ROWS, cwds=CWDS, written=W2, now=NOW + 2, prev=c1, io_total=None)
t2 = by_id(r2)
check("write_bps: tree delta over the interval (10 MB / 2 s)", t2[P[910]]["write_bps"] == 5 * MB)
check("write_bps: ffmpeg 2 MB / 2 s", t2[P[950]]["write_bps"] == MB)
sess = [x for x in r2["tasks"] if x["kind"] == "session"]
check("a writing session is listed as session:<agent>:<session id>",
      len(sess) == 1 and sess[0]["id"] == "session:claude:cj-aaaaaaaa")
check("session row: title from sessions.json, «Сессия Claude Code», no actions, its tmp measured",
      sess and sess[0]["title"] == "Починить карту" and sess[0]["subtitle"] == "Сессия Claude Code"
      and sess[0]["actions"] == [] and sess[0]["bytes"] >= 2 * MB)
check("session rate excludes the build inside it (31 MB / 2 s, not 41)",
      sess and sess[0]["write_bps"] == int(31 * MB / 2))
new_rows = ROWS + [(990, 1, "R", -1, "ffmpeg -i a.mov b.mp4")]
r3, _ = snap(new_rows, cwds=CWDS, written={**W2, 990: 4 * MB}, now=NOW + 2, prev=c1)
check("a process started since the previous snapshot counts whole",
      by_id(r3).get(f"proc:990-{start_of(-1)}", {}).get("write_bps") == 2 * MB)
_, c4 = snap(ROWS, cwds=CWDS, written=W1, io_total=1000 * MB)
r4, _ = snap(ROWS, cwds=CWDS, written=W2, now=NOW + 4, prev=c4, io_total=1040 * MB)
check("disk_write_bps from the block-storage counter delta", r4["disk_write_bps"] == 10 * MB)
r5, _ = snap(ROWS, cwds=CWDS, written=W2, now=NOW + 400, prev=c1)
check("a previous snapshot older than RATE_MAX_GAP gives no rate", by_id(r5)[P[910]]["write_bps"] is None)

# --- 3. ARM leases and queue tickets -----------------------------------------------------------------------
LEASE_ROWS = [
    (700, 1, "S", 3600, f"{AGENT} --model opus"),
    (701, 700, "S", 600, "/bin/zsh -c arm"),
    (710, 701, "S", 500, "/usr/bin/python3 /Applications/DiskPulse.app/Contents/Resources/engine/arm.py run -- xcodebuild build"),
    (711, 710, "T", 499, f"{XCB} -project Acme.xcodeproj -scheme Acme build"),
    (712, 711, "T", 400, "/usr/bin/clang -c x.m"),
    (720, 701, "S", 30, "/usr/bin/python3 /Applications/DiskPulse.app/Contents/Resources/engine/arm.py run -- swift test"),
    (730, 1, "S", 60, "/usr/bin/python3 arm.py run -- zsh shoot.sh"),
    (731, 730, "S", 59, "zsh shoot.sh"),
    (732, 731, "S", 58, f"/Library/Developer/PrivateFrameworks/CoreSimulator.framework/Versions/A/Resources/bin/simctl bootstatus {UDID} -b"),
]
clear_state()
write_json(activity.SESSIONS_FILE, SESSIONS)
L = os.path.join(activity.ARM_DIR, "leases")
Q = os.path.join(activity.ARM_DIR, "queue")
write_json(os.path.join(L, "L1.json"), {"v": 1, "id": "L1", "class": "build", "pool": "compile", "pid": 710,
                                        "cwd": WT, "label": "xcodebuild", "started": NOW - 500, "child_pid": 711,
                                        "child_start": f"{start_of(499)}.123456", "session": None, "agent": None})
write_json(os.path.join(L, "L3.json"), {"v": 1, "id": "L3", "class": "sim", "pool": "sim", "pid": 730, "cwd": WT2,
                                        "label": "zsh", "started": NOW - 60, "child_pid": 731,
                                        "session": SID, "agent": "claude"})
write_json(os.path.join(L, "R1.json"), {"v": 1, "id": "R1", "class": "build", "pid": 4242, "cwd": PLAIN,
                                        "label": "xcodebuild", "started": NOW - 5, "expires": NOW + 40,
                                        "source": "hook", "session": SID, "agent": "claude"})
write_json(os.path.join(L, "GONE.json"), {"v": 1, "id": "GONE", "class": "build", "pid": 4343, "cwd": WT,
                                          "label": "xcodebuild", "started": NOW - 5})
write_json(os.path.join(Q, "Q1.json"), {"v": 1, "id": "Q1", "class": "test", "pool": "compile", "pid": 720,
                                        "cwd": WT2, "label": "swift test", "enqueued": NOW - 30})
write_json(os.path.join(Q, "Q2.json"), {"v": 1, "id": "Q2", "class": "build", "pool": "compile", "pid": 5555,
                                        "cwd": WT2, "label": "xcodebuild", "enqueued": NOW - 30,
                                        "parked_until": NOW + 600})
write_json(activity.CONTROL_FILE, {"paused": {"lease:L1": {
    "by": "agent", "session": "S9", "reason": "дать ход сборке релиза", "ts": NOW - 10,
    "resumes": "после «any · release-integrate»", "priority_for": "lease:Q1",
    "pids": [{"pid": 711, "start": start_of(499)}]}}, "priority": ["lease:Q1"]})
rows = LEASE_ROWS + [(960, 1, "S", 400, "node scripts/render-motion.mjs film"),
                     (963, 960, "R", 380, "/w/node_modules/@remotion/compositor-darwin-arm64/remotion {}"),
                     (800, 1, "S", 100, f"{XCB} -scheme DiskPulse build")]
r, _ = snap(rows, cwds={700: WORK, 701: WT, 710: WT, 711: WT, 730: WT2, 960: WT2, 800: PLAIN})
t = by_id(r)
check("running lease → lease:<id>, its child is not listed again as proc:",
      "lease:L1" in t and not any(i.startswith("proc:711") or i.startswith("proc:712") for i in t))
check("lease pid/start are the child's (what pause stops)",
      t["lease:L1"]["pid"] == 711 and t["lease:L1"]["start"] == start_of(499))
check("lease kind and subtitle from its class and command", t["lease:L1"]["kind"] == "build"
      and t["lease:L1"]["subtitle"].startswith("Сборка Xcode"))
check("paused by an agent through control.json: paused_by, reason, resumes, priority_for, resume only",
      t["lease:L1"]["state"] == "paused" and t["lease:L1"]["paused_by"] == "agent:S9"
      and t["lease:L1"]["pause_reason"] == "дать ход сборке релиза"
      and t["lease:L1"]["resumes"] == "после «any · release-integrate»"
      and t["lease:L1"]["priority_for"] == "lease:Q1" and t["lease:L1"]["actions"] == ["resume"])
check("queued ticket → state queued, prioritize only, owner from the agent ancestor",
      t.get("lease:Q1", {}).get("state") == "queued" and t["lease:Q1"]["actions"] == ["prioritize"]
      and t["lease:Q1"]["subtitle"].startswith("Тесты Swift") and t["lease:Q1"]["agent"] == "claude"
      and t["lease:Q1"]["bytes_known"] is True)
check("parked ticket (waiter gone, place kept) stays queued with pid null",
      t.get("lease:Q2", {}).get("state") == "queued" and t["lease:Q2"]["pid"] is None)
check("lease whose holder is gone is not listed", "lease:GONE" not in t)
check("hook reservation is not a row of its own", "lease:R1" not in t)
sim = t.get("lease:L3", {})
check("sim lease: device name from simctl in its tree, session from the lease",
      sim.get("subtitle", "").startswith("Симулятор iPhone 17 Pro") and sim.get("agent") == "claude")
P800 = f"proc:800-{start_of(100)}"
check("hook-admitted build outside ARM takes its session from the reservation",
      t.get(P800, {}).get("agent") == "claude" and t[P800]["kind"] == "build")
check("queued tasks sort after running ones with the same bytes",
      [x["state"] for x in r["tasks"]].index("queued") > [x["state"] for x in r["tasks"]].index("running"))
check("shape matches v1 (leases)", shape_problems(r) == [])

# --- 4. paused by DiskPulse's queue, by a person, by someone else -------------------------------------------
clear_state()
PAUSE_ROWS = [(600, 1, "T", 300, f"{XCB} -scheme A build"), (601, 600, "T", 290, "/usr/bin/clang -c a.m"),
              (610, 1, "T", 300, "swift-build -c release"),
              (620, 1, "T", 300, "swift test"),
              (630, 1, "R", 300, "swift build")]
write_json(activity.THROTTLE_FILE, {"paused": [
    {"pid": 600, "start": f"{start_of(300)}.000000", "name": "xcodebuild A", "by": "engine",
     "why": "свободно 3,1 ГБ, до заполнения ~6 мин", "ts": NOW - 60},
    {"pid": 610, "start": f"{start_of(300)}.000000", "name": "swift-build", "by": "human", "manual": True,
     "why": "по вашему решению", "ts": NOW - 60}]})
write_json(activity.ENGINE_CONFIG, {"throttle_resume_gb": 10})
r, _ = snap(PAUSE_ROWS, cwds={600: PLAIN, 610: PLAIN, 620: PLAIN, 630: PLAIN})
t = by_id(r)
a, b, c, d = (t.get(f"proc:{p}-{start_of(300)}", {}) for p in (600, 610, 620, 630))
check("throttle pause → paused_by queue, its reason, resumes «когда свободно 10 ГБ», resume",
      a.get("paused_by") == "queue" and a.get("state") == "paused" and a["pause_reason"].startswith("свободно 3,1")
      and a["resumes"] == "когда свободно 10 ГБ" and a["actions"] == ["resume"])
check("manual pause from the panel → paused_by human, resumes «вручную»",
      b.get("paused_by") == "human" and b.get("resumes") == "вручную" and b["actions"] == ["resume"])
check("stopped outside DiskPulse → paused, paused_by null, no actions",
      c.get("state") == "paused" and c.get("paused_by") is None and c.get("actions") == []
      and c.get("pause_reason"))
check("a running process is running", d.get("state") == "running" and d.get("paused_by") is None)
os.unlink(activity.ENGINE_CONFIG)
write_json(activity.THROTTLE_FILE, {"paused": [{"pid": 600, "start": "1.000000", "by": "engine"}]})
r, _ = snap(PAUSE_ROWS, cwds={600: PLAIN})
check("a throttle entry for a reused pid (other start) is ignored",
      by_id(r)[f"proc:600-{start_of(300)}"]["paused_by"] is None)

# --- 5. broken or missing state files only add to errors -----------------------------------------------------
clear_state()
with open(activity.CONTROL_FILE, "w") as fh:
    fh.write("{not json")
with open(activity.SESSIONS_FILE, "w") as fh:
    fh.write("[1, 2")
with open(activity.THROTTLE_FILE, "w") as fh:
    fh.write("[]")
r, _ = snap(ROWS, cwds=CWDS)
check("broken control.json → an error line, tasks still listed",
      any(e.startswith("control.json") for e in r["errors"]) and len(r["tasks"]) > 3)
check("broken sessions.json → an error line", any(e.startswith("sessions.json") for e in r["errors"]))
check("throttle.json that is not an object → an error line", any(e.startswith("throttle.json") for e in r["errors"]))
write_json(activity.CONTROL_FILE, {"paused": ["x"]})
r, _ = snap(ROWS, cwds=CWDS)
check("control.json with a wrong shape → an error line", any("control.json" in e for e in r["errors"]))
clear_state()
r, _ = snap(ROWS, cwds=CWDS)
check("missing control/sessions/throttle files are not errors", r["errors"] == [])
check("errors never fatal: shape still v1", shape_problems(r) == [])

# --- 6. cache ---------------------------------------------------------------------------------------------
clear_state()
P1 = activity.Procs.from_ps(ps(ROWS), cwds=CWDS, written={})
P2 = activity.Procs.from_ps(ps(ROWS[:1]), cwds=CWDS, written={})
a1 = activity.active(now=NOW, procs=P1, io_total=0, budget=1.0)
a2 = activity.active(now=NOW + 1, procs=P2, io_total=0)
check("within 2 s the cached snapshot is returned", a2 == a1 and os.path.exists(activity.CACHE_FILE))
a3 = activity.active(now=NOW + 1, procs=P2, io_total=0, fresh=True)
check("--fresh ignores the cache", len(a3["tasks"]) < len(a1["tasks"]))
a4 = activity.active(now=NOW + 30, procs=P1, io_total=0)
check("after 2 s a new snapshot is taken", a4["ts"] == int(NOW + 30) and len(a4["tasks"]) == len(a1["tasks"]))
sizes = json.load(open(activity.SIZES_FILE))
check("footprints carried over in active-sizes.json", any(v.get("bytes") for v in sizes["paths"].values()))

# --- 7. incremental footprint: bounded slices, carried over --------------------------------------------------
big = os.path.join(WORK, "big")
for i in range(40):
    mkfile(os.path.join(big, f"d{i}", "f.bin"), 4096)
s1 = activity.Sizes({}, NOW)
s1.want(big)
s1.run(budget=0)
b1, k1 = s1.get(big)
check("a zero budget still measures one folder and reports unknown", k1 is False)
data = s1.dump()
n = 0
while True:
    s2 = activity.Sizes(json.loads(json.dumps(data)), NOW)
    s2.want(big)
    s2.run(budget=0)
    data = s2.dump()
    n += 1
    if s2.get(big)[1] or n > 100:
        break
check("the scan carries over between calls and completes", s2.get(big)[1] is True and s2.get(big)[0] >= 40 * 4096)
s3 = activity.Sizes(data, NOW + 5)
s3.want(big)
s3.run(budget=0)
check("a measured path is not re-scanned before SIZE_REFRESH", s3.paths[big].get("scan") is None)
s4 = activity.Sizes(data, NOW + 61)
s4.want(big)
s4.run(budget=0)
check("after SIZE_REFRESH it is re-measured, keeping the old value meanwhile",
      s4.get(big)[1] is True and s4.get(big)[0] >= 40 * 4096)

# --- 8. labels and small parts --------------------------------------------------------------------------------
check("title clipped to 40 chars with an ellipsis",
      len(activity.title_for(os.path.join(WORK, "Developer", "Project", ".claude", "worktrees", "x" * 60))) == 40
      and activity.title_for(os.path.join(WORK, "Developer", "Project", ".claude", "worktrees", "x" * 60)).endswith("…"))
check("codex worktree title", activity.title_for("/u/.codex/worktrees/fix-1/diskpulse") == "diskpulse · fix-1")
check("agent_of: claude CLI, version binary, process title, desktop claude; helpers excluded",
      activity.agent_of(["/u/.local/bin/claude"]) == "claude"
      and activity.agent_of([AGENT, "--resume", "x"]) == "claude"
      and activity.agent_of(["claude bg-spare", "--bg-spare", "/tmp/s"]) == "claude"
      and activity.agent_of(["/u/.local/bin/claude", "--chrome-native-host"]) is None
      and activity.agent_of(["claude", "bg-pty-host", "--bg-pty-host", "/tmp/x"]) is None
      and activity.agent_of(["/opt/homebrew/bin/codex"]) == "codex")
check("classify: blender -b render, npx remotion render, cargo test, pod install",
      activity.classify(["blender", "-b", "scene.blend", "-a"]) == ("render", "blender")
      and activity.classify(["npx", "remotion", "render", "Film"]) == ("render", "remotion")
      and activity.classify(["cargo", "test"]) == ("test", "cargo test")
      and activity.classify(["ruby", "/usr/local/bin/pod", "install"])[0] == "install")
check("subtitles in Russian for every kind",
      activity.subtitle_for("install", "npm install") == "Установка пакетов npm"
      and activity.subtitle_for("build", "swift build") == "Сборка Swift"
      and activity.subtitle_for("sim", "launchd_sim", "iPad Air") == "Симулятор iPad Air")
old_max = activity.MAX_TASKS
activity.MAX_TASKS = 2
r, _ = snap(ROWS, cwds=CWDS)
activity.MAX_TASKS = old_max
check("hidden counts tasks beyond the returned list", len(r["tasks"]) == 2 and r["hidden"] > 0)

# --- 9. the fixture the Swift panel mirrors -------------------------------------------------------------------
fixture = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "active-v1.json")))
check("fixtures/active-v1.json matches the v1 shape", shape_problems(fixture) == [])
check("fixture shows every state and the session row",
      {x["state"] for x in fixture["tasks"]} == {"running", "paused", "queued"}
      and any(x["kind"] == "session" for x in fixture["tasks"]))

# --- 10. smoke: the real CLI against this Mac, read-only, sandboxed state --------------------------------------
clear_state()
env = dict(os.environ, DISKCARE_STATE_DIR=STATE)
t0 = time.time()
p = subprocess.run([sys.executable, ARM, "active", "--json"], capture_output=True, text=True, timeout=180, env=env)
try:
    real = json.loads(p.stdout)
except ValueError:
    real = {}
check("arm.py active --json exits 0 with valid JSON", p.returncode == 0 and isinstance(real, dict))
check("real snapshot matches the v1 shape", shape_problems(real) == [] if real else False)
check("real snapshot writes its cache in the sandbox", os.path.exists(os.path.join(STATE, "arm", "active.json")))
p2 = subprocess.run([sys.executable, ARM, "active"], capture_output=True, text=True, timeout=180, env=env)
check("arm.py active prints a human summary", p2.returncode == 0 and p2.stdout.strip() != "")
p3 = subprocess.run([sys.executable, ARM, "active", "--bogus"], capture_output=True, text=True, timeout=60, env=env)
check("unknown option → usage, exit 2", p3.returncode == 2)
build = open(os.path.join(os.path.dirname(ENGINE), "build_app.sh")).read()
check("build_app.sh bundles activity.py next to arm.py", "Engine/activity.py" in build)

sys.exit(check.done())
