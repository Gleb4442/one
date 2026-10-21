# -*- coding: utf-8 -*-
"""Оперативная память: замер, уровни, прогноз, строгие сироты, вопросы человеку.

Всё на подставных данных: ни одного сигнала настоящим процессам, ни одного
osascript/simctl. Состояние — в DISKCARE_STATE_DIR, отчёты jetsam — в песочнице.
"""
import json, os, plistlib, sys, tempfile, time
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _engine
from _engine import Checks

check = Checks()
box = tempfile.mkdtemp(prefix="diskcare-memory-")
JETSAM = os.path.join(box, "reports"); os.mkdir(JETSAM)
os.environ["DISKCARE_JETSAM_DIR"] = JETSAM
os.environ["DISKCARE_REMOVED_LOG"] = os.path.join(box, "removed.jsonl")
dc = _engine.load()
GB, MB, H = dc.GB, dc.MB, dc.HOUR
UID = os.getuid()
NOW = int(time.time())   # «сейчас»: ответы человека датируются настоящим временем


def raises(exc, fn):
    try:
        fn()
    except exc:
        return True
    return False


# --- 1. разбор выводов команд -------------------------------------------------
SYSCTL = ("kern.memorystatus_vm_pressure_level: 2\nkern.memorystatus_level: 14\n"
          "hw.memsize: 17179869184\n"
          "vm.swapusage: total = 3072,00M  used = 2024,06M  free = 1047,94M  (encrypted)\n")
VM_STAT = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                                     4990.
Pages stored in compressor:                   602713.
Pages occupied by compressor:                 244401.
Pageouts:                                     784999.
Swapins:                                     8769810.
Swapouts:                                   10552552.
"""
calls = []


def fake_run(args, timeout=60, env=None, any_code=False):
    calls.append(args[0])
    return {"sysctl": SYSCTL, "vm_stat": VM_STAT}.get(args[0])


snap = dc.read_memory(runner=fake_run, disk_free=30 * GB, now=NOW)
check("давление и % свободной памяти из sysctl", snap["pressure"] == 2 and snap["free_pct"] == 14)
check("своп с десятичной запятой", abs(snap["swap"]["used"] - 2024.06 * MB) < MB and snap["swap"]["total"] == 3072 * MB)
check("vm_stat: компрессор и сжатое в байтах",
      snap["vm"]["compressor_bytes"] == 244401 * 16384 and snap["vm"]["compressed_bytes"] == 602713 * 16384
      and snap["vm"]["swapouts"] == 10552552)
check("только чтение: sysctl и vm_stat, без sudo/purge", set(calls) == {"sysctl", "vm_stat"})
check("старая macOS: % из memory_pressure -Q",
      dc.read_memory(runner=lambda a, **k: {"sysctl": "kern.memorystatus_vm_pressure_level: 1\n",
                                           "memory_pressure": "System-wide memory free percentage: 41%\n"}.get(a[0]),
                     disk_free=GB)["free_pct"] == 41)
check("ничего не ответило — None, не ошибка",
      dc.read_memory(runner=lambda a, **k: None, disk_free=GB)["pressure"] is None)
check("top: след процесса с суффиксами +/-",
      dc.parse_top_mem("PID    MEM\n1737   669M+\n401    1,5G\n12     512K-\nxx\n") ==
      {1737: 669 * MB, 401: int(1.5 * GB), 12: 512 * 1024})
PS = (" 10     1   501  2048  1-02:00:00 /Users/me/.nvm/versions/node/v22/bin/node /Users/me/mcp/server.js\n"
      "garbage\n")
procs = dc.mem_ps(runner=lambda a, **k: PS)
check("ps: pid, ppid, uid, RSS в байтах, возраст",
      procs == [{"pid": 10, "ppid": 1, "uid": 501, "bytes": 2048 * 1024, "age": 26 * H,
                 "cmd": "/Users/me/.nvm/versions/node/v22/bin/node /Users/me/mcp/server.js"}])

# jetsam: только имена файлов
for name in ("JetsamEvent-2026-10-15-064550.000.ips", "JetsamEvent-2026-10-16-021256.000.ips", "other.ips"):
    open(os.path.join(JETSAM, name), "w").close()
last = dc.dt.datetime(2026, 10, 16, 2, 12, 56).timestamp()
j = dc.recent_jetsam(now=last + 600)
check("jetsam: последний по имени, свежий, два за сутки", j["recent"] and j["count_24h"] == 2
      and j["last"] == "2026-10-16T02:12:56")
check("jetsam: каталог не открыть — None", dc.recent_jetsam(directory=os.path.join(box, "nope")) is None)

# --- 2. уровни, гистерезис, прогноз -------------------------------------------


def S(pressure=1, pct=50, used=1 * GB, disk=30 * GB, total=16 * GB):
    return {"ts": NOW, "pressure": pressure, "free_pct": pct, "total": total,
            "swap": {"used": used, "total": 4 * GB}, "vm": {}, "disk_free": disk}


check("50 % → ok", dc.mem_raw_level(S())[0] == "ok")
check("22 % → tight", dc.mem_raw_level(S(pct=22))[0] == "tight")
check("своп больше половины памяти → tight", dc.mem_raw_level(S(used=9 * GB))[0] == "tight")
check("12 % → pressure", dc.mem_raw_level(S(pct=12))[0] == "pressure")
check("macOS: предупреждение → pressure", dc.mem_raw_level(S(pressure=2, pct=40))[0] == "pressure")
check("macOS: критично → critical", dc.mem_raw_level(S(pressure=4, pct=40))[0] == "critical")
check("6 % → critical", dc.mem_raw_level(S(pct=6))[0] == "critical")
check("память впритык и на диске 4 ГБ → pressure (своп некуда растить)",
      dc.mem_raw_level(S(pct=22, disk=4 * GB))[0] == "pressure")
check("предупреждение и на диске 1 ГБ → critical: своп упёрся в диск",
      dc.mem_raw_level(S(pressure=2, pct=30, disk=1 * GB))[0] == "critical")
check("памяти много — мало места на диске само по себе не давление",
      dc.mem_raw_level(S(pct=60, disk=1 * GB))[0] == "ok")

st = {}
check("хуже — сразу", dc.mem_hysteresis(st, "pressure", NOW) == "pressure")
check("лучше через минуту — держим pressure", dc.mem_hysteresis(st, "ok", NOW + 60) == "pressure")
check("ещё хуже — сразу", dc.mem_hysteresis(st, "critical", NOW + 90) == "critical")
check("лучше держится 3 мин — снижаем", dc.mem_hysteresis(st, "tight", NOW + 90 + dc.MEM_CALM) == "tight")

# прогноз: память тает 1 %/мин с 20 % → до 8 % ~12 мин
samples = [{"t": NOW - 600 + i * 120, "pct": 30 - 2 * i, "swap": GB, "disk": 30 * GB} for i in range(6)]
eta, why, rates = dc.mem_forecast(samples, S(pct=20), NOW)
check("прогноз по тающей памяти ≈ 12 мин", eta is not None and abs(eta - 12) < 0.5 and "тает" in why)
# своп растёт 0,5 ГБ/мин, на диске 6 ГБ → (6−2)/0,5 = 8 мин
samples = [{"t": NOW - 600 + i * 120, "pct": 30, "swap": GB + i * GB, "disk": 6 * GB} for i in range(6)]
eta, why, _ = dc.mem_forecast(samples, S(pct=30, disk=6 * GB), NOW)
check("прогноз по диску под своп ≈ 8 мин", eta is not None and abs(eta - 8) < 0.5 and "своп" in why)
samples = [{"t": NOW - 600 + i * 120, "pct": 30, "swap": GB + i * GB, "disk": 200 * GB} for i in range(6)]
check("тот же рост свопа при 200 ГБ на диске — далеко", dc.mem_forecast(samples, S(disk=200 * GB), NOW)[0] > 300)
check("мало замеров — прогноза нет", dc.mem_forecast(samples[-2:], S(), NOW)[0] is None)
check("ровно — прогноза нет",
      dc.mem_forecast([{"t": NOW - 600 + i * 120, "pct": 40, "swap": GB, "disk": 30 * GB} for i in range(6)],
                      S(pct=40), NOW)[0] is None)

# --- 3. группы ----------------------------------------------------------------
apps = os.path.join(box, "Applications")


def make_app(name, bid):
    path = os.path.join(apps, name + ".app")
    os.makedirs(os.path.join(path, "Contents", "MacOS"), exist_ok=True)
    with open(os.path.join(path, "Contents", "Info.plist"), "wb") as fh:
        plistlib.dump({"CFBundleIdentifier": bid}, fh)
    return path


CHROME = make_app("Google Chrome", "com.google.Chrome")
XCODE = make_app("Xcode", "com.apple.dt.Xcode")
TERM = make_app("Terminal", "com.apple.Terminal")
DOCKER = make_app("Docker", "com.docker.docker")
UDID = "7D4D2747-FBEF-4A82-A6E6-BD5E0E23F162"


def P(pid, ppid, cmd, size=100 * MB, uid=UID, age=5 * H):
    return {"pid": pid, "ppid": ppid, "uid": uid, "bytes": size, "age": age, "cmd": cmd}


WORLD = [
    P(100, 1, CHROME + "/Contents/MacOS/Google Chrome", 500 * MB),
    P(101, 100, CHROME + "/Contents/Frameworks/Helper.app/Contents/MacOS/Google Chrome Helper (Renderer)", 2 * GB),
    P(200, 1, TERM + "/Contents/MacOS/Terminal", 300 * MB),
    P(201, 200, "-zsh", 5 * MB),
    P(202, 201, "claude --resume", 900 * MB),
    P(203, 202, "/Users/me/.nvm/versions/node/v22/bin/node /Users/me/mcp/server.js", 200 * MB),
    P(300, 1, "launchd_sim /Users/me/Library/Developer/CoreSimulator/Devices/" + UDID + "/data/var/run/launchd_bootstrap.plist", 50 * MB),
    P(301, 300, "/Library/Developer/CoreSimulator/Volumes/iOS/RuntimeRoot/SpringBoard", 900 * MB),
    P(400, 1, "/usr/libexec/SourceKitService.xpc/Contents/MacOS/SourceKitService", 700 * MB),
    P(401, 1, "/System/Library/Frameworks/Virtualization.framework/XPCServices/"
              "com.apple.Virtualization.VirtualMachine.xpc/Contents/MacOS/com.apple.Virtualization.VirtualMachine", 2 * GB),
    P(500, 1, "/System/Library/WindowServer", 600 * MB, uid=88),
    P(600, 1, XCODE + "/Contents/MacOS/Xcode", 1500 * MB),
    P(700, 1, DOCKER + "/Contents/MacOS/Docker Desktop", 300 * MB),
]
groups = {g["key"]: g for g in dc.memory_groups(WORLD, uid=UID)}
check("помощники Chrome — в группе Chrome", groups["app:" + CHROME]["bytes"] == 2 * GB + 500 * MB
      and groups["app:" + CHROME]["main_pid"] == 100 and groups["app:" + CHROME]["count"] == 2)
check("сессия Claude и её MCP-сервер — «Claude Code»", groups["claude"]["pids"] == [202, 203])
check("терминал отдельно от сессии в нём", groups["app:" + TERM]["pids"] == [200, 201])
check("процессы симулятора — по устройству", groups["sim:" + UDID]["bytes"] == 950 * MB)
check("XPC-служба — служба, VM — отдельно",
      groups["xpc:SourceKitService"]["kind"] == "service" and groups["vm"]["kind"] == "vm")
check("чужой uid — системное", groups["other:WindowServer"]["kind"] == "system")
check("сортировка по убыванию", dc.memory_groups(WORLD, uid=UID)[0]["key"] == "app:" + CHROME)

# --- 4. ask: только вопросы ---------------------------------------------------
gl = dc.memory_groups(WORLD, uid=UID)
offers = dc.mem_offers(gl, WORLD, sims={UDID: {"name": "iPhone", "idle_s": 2 * H}}, docker=lambda: True)
kinds = {(o["sweep"], o["name"]) for o in offers}
check("предложено: закрыть Chrome, выключить симулятор, остановить Docker, закрыть Xcode",
      kinds == {("mem_quit", "Google Chrome"), ("mem_sim", "iPhone"), ("mem_docker", "Docker"),
                ("mem_quit", "Xcode")})
check("терминал с сессией Claude не предлагается", not any(o["name"] == "Terminal" for o in offers))
chrome = next(o for o in offers if o["name"] == "Google Chrome")
check("вопрос: что, сколько вернёт, что потеряется",
      chrome["bytes"] == 2 * GB + 500 * MB and "⌘Q" in chrome["safe"] and "Вкладки" in chrome["safe"]
      and chrome["target"] == {"pid": 100, "bundle": "com.google.Chrome"})
docker = next(o for o in offers if o["sweep"] == "mem_docker")
check("Docker: память VM входит в оценку", docker["bytes"] == 300 * MB + 2 * GB)
check("Docker с контейнерами — не предлагается",
      not any(o["sweep"] == "mem_docker" for o in dc.mem_offers(gl, WORLD, docker=lambda: False)))
check("Docker не ответил — не предлагается",
      not any(o["sweep"] == "mem_docker" for o in dc.mem_offers(gl, WORLD, docker=lambda: None)))
check("симулятор трогали 5 мин назад — не предлагается",
      not any(o["sweep"] == "mem_sim" for o in
              dc.mem_offers(gl, WORLD, sims={UDID: {"name": "iPhone", "idle_s": 300}})))
busy = WORLD + [P(800, 1, "/usr/bin/xcodebuild test -destination id=" + UDID)]
check("симулятор упоминает тест — не предлагается",
      not any(o["sweep"] == "mem_sim" for o in
              dc.mem_offers(dc.memory_groups(busy, uid=UID), busy, sims={UDID: {"name": "iPhone", "idle_s": 2 * H}})))
building = WORLD + [P(801, 600, "/usr/bin/clang -c a.m")]
check("Xcode во время сборки — не предлагается",
      not any(o["name"] == "Xcode" for o in dc.mem_offers(dc.memory_groups(building, uid=UID), building)))
top = dc.mem_top(gl, offers)
check("топ: можно ли закрыть и как",
      top[0]["name"] == "Google Chrome" and top[0]["can_close"] and top[0]["how"] == "quit"
      and next(t for t in top if t["kind"] == "claude")["can_close"] is False)

# --- 5. строгие сироты --------------------------------------------------------
MCP = "/Users/me/.nvm/versions/node/v22/bin/node /Users/me/.npm/_npx/x/node_modules/@modelcontextprotocol/server-fs/dist/index.js"
ORPH = [
    P(10, 1, MCP),                                                            # MCP-сирота
    P(11, 1, "/usr/bin/sourcekit-lsp", age=2 * H),                            # языковой сервер-сирота
    P(12, 4242, MCP),                                                         # родитель жив
    P(13, 1, MCP, uid=UID + 1),                                               # чужой uid
    P(14, 1, MCP, age=60),                                                    # только что осиротел
    P(15, 1, "/opt/homebrew/bin/node vite.js --port 5173"),                   # не служебный сервер
    P(16, 1, "/Applications/Some.app/Contents/MacOS/mcp-helper"),             # приложение с окном
    P(17, 1, "/usr/lib/sourcekitd.framework/XPCServices/SourceKitService.xpc/Contents/MacOS/SourceKitService"),
    P(18, 1, "/usr/bin/swift-frontend -frontend -c x.swift"),                 # сборщик: смотрим задачу
    P(19, 1, "/usr/bin/clang -c a.c"),                                        # сборщик живой задачи
    P(20, 1, "claude mcp serve"),                                             # сама сессия Claude
    P(21, 1, "/usr/bin/python3 -m my_mcp_server", age=3 * H),                 # MCP на python
]
cands = {p["pid"]: rule for p, rule, _ in dc.mem_orphan_candidates(ORPH, uid=UID)}
check("кандидаты: только PPID=1 + известное имя + свой uid + не моложе 10 мин",
      cands == {10: "stdio", 11: "stdio", 18: "job", 19: "job", 21: "stdio"})
check("текущая сессия и её предки защищены",
      10 not in {p["pid"] for p, _, _ in dc.mem_orphan_candidates(ORPH, uid=UID, protect={10})})

signals = []
cmds = {p["pid"]: p["cmd"] for p in ORPH}
cmds[21] = "/usr/bin/other"   # PID переиспользован другим процессом
done = dc.mem_reap(ORPH, uid=UID, token=lambda pid: f"tok{pid}",
                   kill=lambda pid, tok: signals.append((pid, tok)),
                   stdio_check=lambda pid: pid != 11,              # у 11 слушающий порт
                   job_check=lambda pid: "0000abcd" if pid == 18 else None,
                   current_cmd=lambda pid: cmds[pid])
check("завершены только проверенные: MCP-сирота и сборщик завершённой задачи",
      sorted(signals) == [(10, "tok10"), (18, "tok18")] and sorted(k["pid"] for k in done) == [10, 18])
check("причина записана", {k["pid"]: k["why"] for k in done}[18] == "сборка завершённой задачи Claude 0000abcd")
signals.clear()
dry = dc.mem_reap(ORPH, uid=UID, dry=True, token=lambda pid: "t", kill=lambda pid, tok: signals.append(pid),
                  stdio_check=lambda pid: True, job_check=lambda pid: "x", current_cmd=lambda pid: cmds[pid])
check("без --act: список «сделал бы», сигнала нет", signals == [] and {k["pid"] for k in dry} == {10, 11, 18, 19})
check("ядро не подтвердило (чужой uid / не сирота) → сигнала нет",
      dc.mem_reap(ORPH, uid=UID, token=lambda pid: None, kill=lambda pid, tok: signals.append(pid),
                  stdio_check=lambda pid: True, job_check=lambda pid: "x", current_cmd=lambda pid: cmds[pid]) == []
      and signals == [])


def refusing(pid, tok):
    raise dc.Refused("changed")


check("процесс сменился перед сигналом → не в списке",
      dc.mem_reap(ORPH, uid=UID, token=lambda pid: "t", kill=refusing, stdio_check=lambda pid: True,
                  job_check=lambda pid: "x", current_cmd=lambda pid: cmds[pid]) == [])
check("служебный сервер по имени",
      dc.helper_kind(MCP) == "mcp" and dc.helper_kind("node /x/tsserver.js") == "lsp"
      and dc.helper_kind("/opt/homebrew/bin/node vite.js") is None
      and dc.helper_kind("/usr/bin/vim notes-mcp.txt") is None)

# stdio: клиент через канал, слушающих портов нет


def lsof_fake(fd0, listen):
    def f(args, empty_ok=False):
        if "-d" in args:
            return (fd0 is not None), (f"p1\nf0\nt{fd0}\n" if fd0 else "")
        return (listen is not None), (listen or "")
    return f


check("stdin — канал, портов нет → клиента нет", dc.stdio_client_gone(1, lsof=lsof_fake("PIPE", "")))
check("stdin — терминал → не трогать", not dc.stdio_client_gone(1, lsof=lsof_fake("CHR", "")))
check("слушает порт → не трогать", not dc.stdio_client_gone(1, lsof=lsof_fake("unix", "p1\nf5\nnlocalhost:3000\n")))
check("lsof не ответил → не трогать", not dc.stdio_client_gone(1, lsof=lsof_fake(None, None)))

jobs_root = os.path.realpath(dc.JOBS)
check("задача завершена → id", dc.job_finished_for(1, {"abcd0001": {"terminal": True}},
                                                  cwd=lambda pid: (jobs_root + "/abcd0001/tmp/b", 1)) == "abcd0001")
check("задача жива → None", dc.job_finished_for(1, {"abcd0001": {"terminal": False}},
                                               cwd=lambda pid: (jobs_root + "/abcd0001/tmp/b", 1)) is None)
check("папка вне задач → None", dc.job_finished_for(1, {}, cwd=lambda pid: ("/Users/me/x", 1)) is None)

# --- 6. тик: при ok ничего; при давлении — сироты сами, остальное вопросом ----
notes = []
reaps = []


def fake_reap(dry):
    reaps.append(dry)
    return [{"pid": 10, "bytes": 50 * MB, "cmd": MCP, "why": "MCP-сервер без клиента"}]


osa = []
real_run = dc.run


def guarded_run(args, **kw):
    if args and args[0] in ("osascript", "xcrun", "kill", "purge", "sudo"):
        osa.append(args)
        return None
    return real_run(args, **kw)


# --- 6a. по умолчанию запущенное не останавливается (2026-10-21) --------------
# Открытой программой пользуются: ни «Закрыть Chrome?», ни «выключить
# симулятор», ни «остановить Docker». Совет — про место на диске под своп.
check("по умолчанию MEM_OFFER_STOPS выключен", dc.MEM_OFFER_STOPS is False)
probes = []
with patch.object(dc, "notify", lambda t, x: notes.append((t, x))), \
        patch.object(dc, "process_token", lambda pid: f"tok{pid}"), patch.object(dc, "run", guarded_run), \
        patch.object(dc, "booted_sims", lambda now=None: probes.append("simctl") or {}), \
        patch.object(dc, "docker_idle", lambda: probes.append("docker") or True):
    sec = dc.memory_tick(act=True, now=NOW - 7200, snap=S(pct=5, disk=3 * GB), procs=WORLD, jobs={},
                         reap=lambda dry: [])
    check("критично: вопросов закрыть/выключить/остановить нет",
          sec["offers"] == [] and sec["asked"] == [] and dc.load_decisions()["pending"] == [] and osa == [])
    check("критично: simctl и docker даже не спрашиваются", probes == [])
    check("топ: ничего нельзя закрыть", not any(t["can_close"] for t in sec["top"]))
    check("топ: открытая программа — не трогается",
          next(t for t in sec["top"] if t["name"] == "Google Chrome")["hint"] == "открытая программа — не трогается")
    words = " ".join(sec["advice"]) + " " + " ".join(n[1] for n in notes)
    check("советы и уведомление не предлагают закрыть программу",
          "Закрыть" not in words and "закрыть ненужные" not in words and "закрыть тяжёлые" not in words)
    check("совет — про своп на диске и скрытые кэши",
          any("Своп" in a and "программы закрывать не нужно" in a for a in sec["advice"])
          and any("Глубже" in a for a in sec["advice"]))
notes.clear()
dc.update_decisions(lambda d: d.update(pending=[], declined={}))
_mem_state = os.path.join(dc.STATE_DIR, "memory.json")
if os.path.exists(_mem_state):
    os.unlink(_mem_state)

# --- 6b. старый путь вопросов (MEM_OFFER_STOPS=True) --------------------------
# Код вопросов и ответов оставлен: на уже показанный вопрос можно ответить.
dc.MEM_OFFER_STOPS = True
with patch.object(dc, "notify", lambda t, x: notes.append((t, x))), \
        patch.object(dc, "process_token", lambda pid: f"tok{pid}"), patch.object(dc, "run", guarded_run):
    sec = dc.memory_tick(act=True, now=NOW, snap=S(pct=50), procs=WORLD, jobs={}, sims={}, docker=lambda: True,
                         reap=fake_reap)
    check("ok + --act: только «сделал бы», без сигналов и вопросов",
          reaps == [True] and not sec["auto_done"] and dc.load_decisions()["pending"] == [] and notes == [])
    check("секция: уровень, своп, топ", sec["level"] == "ok" and sec["swap_used_bytes"] == GB
          and sec["top"][0]["name"] == "Google Chrome")
    reaps.clear()
    sec = dc.memory_tick(act=True, now=NOW + 60, snap=S(pct=12), procs=WORLD, jobs={}, sims={},
                         docker=lambda: True, reap=fake_reap)
    pend = dc.load_decisions()["pending"]
    check("pressure + --act: сироты завершены сами", reaps == [False] and sec["auto_done"]
          and sec["actions"][-1]["auto"] and "pid 10" in sec["actions"][-1]["what"])
    check("ask — в decisions, не исполнены", len(pend) == dc.MEM_DECISION_MAX and osa == []
          and {x["sweep"] for x in pend} <= {"mem_quit", "mem_docker", "mem_sim"}
          and all(x["verb"] and x["identity"][1] for x in pend))
    check("вопросы по убыванию памяти", pend[0]["short"] == "Google Chrome")
    check("уведомление с предложением шагов", len(notes) == 1 and "Закрыть Google Chrome?" in notes[0][1])
    journal = [json.loads(line) for line in open(os.environ["DISKCARE_REMOVED_LOG"], encoding="utf-8")]
    check("действие в журнале", journal[-1]["sweep"] == "memory" and journal[-1]["tier"] == "safe")
    first_id = pend[0]["id"]
    dc.memory_tick(act=True, now=NOW + 120, snap=S(pct=12), procs=WORLD, jobs={}, sims={},
                   docker=lambda: True, reap=fake_reap)
    check("повторный тик: тот же вопрос, тот же id; уведомление не повторяется",
          dc.load_decisions()["pending"][0]["id"] == first_id and len(notes) == 1)
    # человек ответил «оставить»
    res = dc.answer_decision(first_id, False)
    check("«оставить» — ничего не исполнено", res["ok"] and osa == [])
    dc.memory_tick(act=True, now=NOW + 180, snap=S(pct=12), procs=WORLD, jobs={}, sims={},
                   docker=lambda: True, reap=fake_reap)
    check("отказ запомнен — Chrome не спрашивается снова",
          not any(x["short"] == "Google Chrome" for x in dc.load_decisions()["pending"]))
    # подмена pid: приложение перезапущено → отказ без osascript
    x = next(x for x in dc.load_decisions()["pending"] if x["sweep"] == "mem_quit")
    with patch.object(dc, "process_token", lambda pid: "other-start-time"):
        check("приложение перезапущено → отказ", raises(dc.Refused, lambda: dc.answer_memory_decision(x, True)))
    check("osascript не вызывался", osa == [])
    # давление прошло (держится 3 мин) — вопросы о памяти сняты
    dc.memory_tick(act=True, now=NOW + 600, snap=S(pct=50), procs=WORLD, jobs={}, sims={},
                   docker=lambda: True, reap=fake_reap)
    check("давление прошло — вопросы о памяти сняты",
          not any(dc.is_memory_decision(x) for x in dc.load_decisions()["pending"]))

# согласие человека: тот же процесс → quit через osascript (подставной)
quits = []
with patch.object(dc, "process_token", side_effect=["tok100", None, None]), \
        patch.object(dc, "run", lambda args, **kw: quits.append(args) or ""):
    x = {"id": "x1", "sweep": "mem_quit", "key": "mem_quit:com.google.Chrome", "path": CHROME,
         "short": "Google Chrome", "bytes": 2500 * MB, "title": "Закрыть Google Chrome?",
         "target": {"pid": 100, "bundle": "com.google.Chrome"}, "identity": ["com.google.Chrome", "tok100"],
         "expires": time.time() + 600}
    res = dc.answer_memory_decision(x, True)
check("согласие: закрытие как ⌘Q, не сигнал",
      res["ok"] and res["freed"] == 2500 * MB and quits[0][0] == "osascript"
      and 'tell application id "com.google.Chrome" to quit' in quits[0])
bad = dict(x, target={"pid": 100, "bundle": 'x" to do shell script "rm'})
check("подозрительный bundle id — отказ", raises(dc.Refused, lambda: dc.answer_memory_decision(bad, True)))

# симулятор: выключить только то же загруженное устройство
with patch.object(dc, "booted_sims", lambda now=None: {UDID: {"name": "Другой", "idle_s": H}}), \
        patch.object(dc, "checked_run", lambda *a, **k: osa.append(a)):
    sim = {"id": "s1", "sweep": "mem_sim", "key": "mem_sim:" + UDID, "path": "/x", "short": "iPhone",
           "bytes": GB, "title": "t", "target": {"udid": UDID, "name": "iPhone"}, "identity": [UDID, "iPhone"],
           "expires": time.time() + 600}
    check("симулятор подменён (другое имя) → отказ", raises(dc.Refused, lambda: dc.answer_memory_decision(sim, True)))
check("simctl не вызывался", osa == [])

# старая панель DiskPulse (отметка «1») показала бы «Удалить» — вопросы о памяти не кладутся
with open(dc.DECISIONS_UI, "w") as fh:
    fh.write("1")
with patch.object(dc, "notify", lambda t, x: notes.append((t, x))), \
        patch.object(dc, "process_token", lambda pid: f"tok{pid}"), patch.object(dc, "run", guarded_run):
    dc.memory_tick(act=True, now=NOW + 900, snap=S(pct=5), procs=WORLD, jobs={}, sims={},
                   docker=lambda: True, reap=lambda dry: [])
    check("старая панель: вопросов о памяти нет, только уведомление",
          not any(dc.is_memory_decision(x) for x in dc.load_decisions()["pending"])
          and notes[-1][0].startswith("Память: критично"))
    with open(dc.DECISIONS_UI, "w") as fh:
        fh.write("2")
    dc.memory_tick(act=True, now=NOW + 960, snap=S(pct=5), procs=WORLD, jobs={}, sims={},
                   docker=lambda: True, reap=lambda dry: [])
    check("новая панель: вопросы о памяти есть",
          any(dc.is_memory_decision(x) for x in dc.load_decisions()["pending"]))
os.unlink(dc.DECISIONS_UI)

# --- 7. общий decisions.json: поиск дисковых вопросов не стирает вопросы о памяти
dc.update_decisions(lambda d: d.update(pending=[{"id": "m1", "sweep": "mem_quit", "expires": time.time() + 600,
                                                 "path": "/x", "short": "x", "bytes": GB}]))


class FakeCtx:
    pass


with patch.object(dc, "collect", lambda *a, **k: []):
    dc.scan_decisions(10 * GB, ctx=FakeCtx())
check("вопрос о памяти пережил поиск дисковых", [x["id"] for x in dc.load_decisions()["pending"]] == ["m1"])

# --- 8. status.json: секция памяти добавляется, остальное не меняется -----------
status = dc.write_status({}, 40 * GB, None, "ok", None,
                         {"builds": 0, "booted_sims": 0, "live_jobs": 0, "claude_sessions": 0,
                          "swap_used_bytes": GB, "orphans": [], "dead_translocated": 0})
check("write_status: memory из последнего замера",
      status["memory"] and status["memory"]["updated_epoch"] == NOW + 960 and status["memory"]["level"] == "critical")
check("старые поля на месте", status["level"] == "ok" and "activity" in status and "headline" in status)
old = json.load(open(dc.STATUS, encoding="utf-8"))
dc._patch_status({"level": "pressure", "headline": "Память: не хватает", "advice": []})
new = json.load(open(dc.STATUS, encoding="utf-8"))
check("patch: только поле memory", new["memory"]["level"] == "pressure" and
      {k: v for k, v in new.items() if k != "memory"} == {k: v for k, v in old.items() if k != "memory"})
check("отчёт упоминает память", "Память: не хватает" in open(dc.REPORT, encoding="utf-8").read())

# --- 9. watch: память проверяется первой, даже если уборка занята -----------------
ticks = []


class BusyLock:
    error = None
    def acquire(self): return False
    def release(self): pass


with patch.object(dc, "memory_tick", lambda **kw: ticks.append(kw)), patch.object(dc, "Lock", BusyLock):
    dc.watch()
check("watch: memory_tick(act=True) до блокировки уборки", ticks == [{"act": True, "trigger": "watch"}])
with patch.object(dc, "memory_tick", lambda **kw: (_ for _ in ()).throw(RuntimeError("x"))), \
        patch.object(dc, "Lock", BusyLock):
    dc.watch()
check("watch: сбой памяти не роняет тик", True)

# параллельный запуск: второй ждать не будет
fh = dc._flock(dc.MEMORY_LOCK, blocking=False)
check("проверка памяти уже идёт → None, без ожидания",
      dc.memory_tick(act=True, snap=S(), procs=[], jobs={}, sims={}, docker=lambda: None,
                     reap=lambda dry: []) is None)
fh.close()

sys.exit(check.done())
