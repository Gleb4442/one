# -*- coding: utf-8 -*-
"""Pin, shadow journal and growth attribution on top of the memory-aware engine.

All of this only observes and protects. Where possible, remove/kill are replaced with a
bomb: if anything here reached for deletion, the test would fail."""
import json, os, subprocess, sys, tempfile, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _engine import load, Checks, ENGINE

check = Checks()
now = 1_800_000_000


def boom(*a, **k):
    raise AssertionError("destructive API touched")


# ---------------------------------------------------------------- pin
dc = load({"pin": ["~/Developer/pinned-project", "abc12345"]})
GB = dc.GB
pinned_real = os.path.realpath(os.path.expanduser("~/Developer/pinned-project"))
check("pin: путь стал защищённым", pinned_real in dc.PROTECTED and pinned_real in dc.PIN_PATHS)
check("pin: id задачи запомнен", dc.PIN_JOBS == {"abc12345"})
check("pin: config валиден", not dc.CFG.get("invalid"))
check("pin: путь внутри закреплённого запрещён",
      not dc.permitted(os.path.join(pinned_real, ".claude/worktrees/x/node_modules")))

plain = load({})
sample = os.path.join(plain.DERIVED, "Pinned-abcdef")
pinned_dd = load({"pin": [sample]})
check("pin: без pin этот путь был бы разрешён (контроль теста)", plain.permitted(sample))
check("pin: с pin тот же путь запрещён", not pinned_dd.permitted(sample))

for bad in (["relative/dir"], ["has space"], [""], [1], "abc", ["../x/../y"]):
    check(f"pin: {bad!r} → настройки повреждены (очистка запрещена)", load({"pin": bad}).CFG.get("invalid") is True)

# закреплённая задача не считается завершённой, даже когда процесса нет
tmp = tempfile.mkdtemp()
jobs_dir = os.path.join(tmp, "jobs")
for jid in ("abc12345", "dead0001"):
    os.makedirs(os.path.join(jobs_dir, jid))
    with open(os.path.join(jobs_dir, jid, "state.json"), "w") as fh:
        json.dump({"state": "done"}, fh)
roster = os.path.join(tmp, "roster.json")
with open(roster, "w") as fh:
    json.dump({"workers": {}}, fh)   # процессов сессий нет вообще
dc.JOBS, dc.DAEMON_ROSTER = jobs_dir, roster
jobs = dc.load_jobs()
check("pin: закреплённая задача жива (terminal=False)", jobs["abc12345"]["terminal"] is False and jobs["abc12345"]["alive"])
check("pin: обычная завершённая задача по-прежнему terminal", jobs["dead0001"]["terminal"] is True)

act0 = {"builds": 0, "booted_sims": 0, "live_jobs": 0, "claude_sessions": 0, "swap_used_bytes": 0, "orphans": []}
st = dc.write_status({}, 60 * GB, None, "ok", None, act0, persist=False)
check("статус: закрепления видны (без полных путей)",
      st["pins"]["jobs"] == ["abc12345"] and len(st["pins"]["paths"]) == 1 and st["pins"]["paths"][0].startswith("~"))
check("отчёт: закрепления упомянуты", "закреплено: путей 1, задач 1" in dc.render_report(st))

# CLI: configure --pin / --unpin, в изолированном каталоге состояния
state_dir = tempfile.mkdtemp(prefix="diskcare-cli-")
env = dict(os.environ, DISKCARE_STATE_DIR=state_dir)
def cli(*args):
    return subprocess.run([sys.executable, ENGINE, "configure", *args], env=env, capture_output=True, text=True, timeout=180)
cfg_path = os.path.join(state_dir, "config.json")
r = cli("--pin", "~/Developer/keep-me", "--json")
check("configure --pin: записал", r.returncode == 0 and json.load(open(cfg_path))["pin"] == ["~/Developer/keep-me"])
r = cli("--pin", "~/Developer/keep-me")
check("configure --pin: повтор не дублирует", json.load(open(cfg_path))["pin"] == ["~/Developer/keep-me"])
before = open(cfg_path).read()
r = cli("--pin", "relative/path")
check("configure --pin: относительный путь отклонён, файл не тронут", r.returncode != 0 and open(cfg_path).read() == before)
r = cli("--unpin", "~/Developer/keep-me")
check("configure --unpin: снял", json.load(open(cfg_path))["pin"] == [])

# ---------------------------------------------------------------- shadow-журнал
dc = load({})
dc.SHADOW_LOG = os.path.join(tempfile.mkdtemp(), "logs", "shadow.jsonl")
check("heuristics: memory_link по умолчанию on (как в SAFETY.md)", dc.heuristic_mode("memory_link") == "on")
check("heuristics: shadow из config", load({"heuristics": {"memory_link": "shadow"}}).heuristic_mode("memory_link") == "shadow")
check("heuristics: чужое имя → настройки повреждены", load({"heuristics": {"adaptive": "on"}}).CFG.get("invalid") is True)
check("heuristics: чужой режим → настройки повреждены", load({"heuristics": {"memory_link": "yes"}}).CFG.get("invalid") is True)
check("shadow: первая запись", dc.shadow_log("x", now, a=1) is True)
check("shadow: повтор через 10 мин подавлен", dc.shadow_log("x", now + 600, a=2) is False)
check("shadow: другое событие пишется", dc.shadow_log("y", now + 600) is True)
check("shadow: через 31 мин снова пишется", dc.shadow_log("x", now + 31 * 60, a=3) is True)
lines = [json.loads(l) for l in open(dc.SHADOW_LOG)]
check("shadow: в журнале 3 записи в порядке", [l["event"] for l in lines] == ["x", "y", "x"] and lines[0]["a"] == 1)
dc.SHADOW_MAX = 2000
for i in range(60):
    dc.shadow_log(f"e{i}", now + i * 3600, pad="z" * 100)
check("shadow: журнал не растёт бесконечно", os.path.getsize(dc.SHADOW_LOG) < 2000 + 400)
check("shadow: после обрезки файл читается построчно", all(json.loads(l) for l in open(dc.SHADOW_LOG)))
blocker = os.path.join(tempfile.mkdtemp(), "file")
open(blocker, "w").close()
dc.SHADOW_LOG = os.path.join(blocker, "sub", "x.jsonl")
check("shadow: ошибка записи не роняет движок", dc.shadow_log("z", now) is False)


def stub_watch(mod, mem_level):
    """Настоящий watch() с подменой всего тяжёлого: диск «tight» (25 ГБ), чистили час назад.
    Возвращает вызовы run_clean."""
    calls = []
    mod.memory_tick = lambda **kw: None
    mod.free_bytes = lambda: 25 * mod.GB
    mod.memory_section = lambda: {"level": mem_level, "headline": "своп растёт"}
    mod.save_state({"last_clean": {"ts_epoch": time.time() - 3600}})
    mod.refresh_status = lambda state, note=None, **kw: {}
    mod.maybe_discover = lambda *a, **k: None
    mod.run_attribution = lambda *a, **k: None
    def fake_clean(state, trigger, mode, **kw):
        calls.append(trigger)
        return None, {}, 25 * mod.GB, {"last_clean": {"free_before": 25 * mod.GB, "freed_estimate": 0}, "level": "tight"}
    mod.run_clean = fake_clean
    mod.remove = boom
    mod.watch()
    return calls


w = load({})
w.SHADOW_LOG = os.path.join(tempfile.mkdtemp(), "shadow.jsonl")
check("memory_link=on (по умолчанию): память critical + tight → обычная чистка", stub_watch(w, "critical") == ["watch"])
check("memory_link=on: журнал shadow не пишется", not os.path.exists(w.SHADOW_LOG))

w = load({"heuristics": {"memory_link": "shadow"}})
w.SHADOW_LOG = os.path.join(tempfile.mkdtemp(), "shadow.jsonl")
calls = stub_watch(w, "critical")
log = [json.loads(l) for l in open(w.SHADOW_LOG)] if os.path.exists(w.SHADOW_LOG) else []
check("memory_link=shadow: чистка НЕ запущена", calls == [])
check("memory_link=shadow: журнал: would=clean, actual=None",
      len(log) == 1 and log[0]["event"] == "memory_link" and log[0]["would"] == "clean" and log[0]["actual"] is None)

w = load({"heuristics": {"memory_link": "off"}})
w.SHADOW_LOG = os.path.join(tempfile.mkdtemp(), "shadow.jsonl")
check("memory_link=off: ни чистки, ни журнала", stub_watch(w, "critical") == [] and not os.path.exists(w.SHADOW_LOG))

w = load({"heuristics": {"memory_link": "shadow"}})
w.SHADOW_LOG = os.path.join(tempfile.mkdtemp(), "shadow.jsonl")
check("память ok: ни чистки, ни журнала", stub_watch(w, "ok") == [] and not os.path.exists(w.SHADOW_LOG))

# ---------------------------------------------------------------- атрибуция
dc = load({})
DD, SIMS = dc.DERIVED, dc.SIM_DEVICES
data_spot = [h for h in dc.HOTSPOTS if h[2] not in dc.ATTR_CATEGORIES][0]
prev = {"ts": now - 20 * 60, "sizes": {DD: 10 * GB, SIMS: 5 * GB, data_spot[1]: 50 * GB}}
res = dc.attribute_growth(prev, {DD: 24 * GB, SIMS: 5 * GB + 100 * dc.MB, data_spot[1]: 80 * GB}, now)
check("атрибуция: рост DerivedData +14 ГБ найден, мелочь и личные данные отфильтрованы",
      res["top"][0]["delta_bytes"] == 14 * GB and len(res["top"]) == 1 and res["since_s"] == 1200)
check("атрибуция: в статусе нет путей, только подписи",
      all(set(t) == {"label", "category", "delta_bytes", "size_bytes"} for t in res["top"]))
check("атрибуция: уменьшение (чистка) не попадает", dc.attribute_growth(prev, {DD: 2 * GB}, now)["top"] == [])
check("атрибуция: du не успел (нет размера) — неизвестно, не рост/спад", dc.attribute_growth(prev, {}, now)["top"] == [])
check("атрибуция: прошлый замер слишком старый — сравнивать нечего",
      dc.attribute_growth({"ts": now - 4 * 3600, "sizes": {DD: GB}}, {DD: 30 * GB}, now) is None)
check("атрибуция: первого замера сравнивать не с чем", dc.attribute_growth(None, {DD: GB}, now) is None)
check("due: ok, место стоит — не мерим", not dc.attribution_due({}, "ok", None, now))
check("due: low — мерим", dc.attribution_due({}, "low", None, now))
check("due: ok, но тает 2 ГБ/ч — мерим", dc.attribution_due({}, "ok", -2 * GB / dc.HOUR, now))
check("due: мерили 5 минут назад — рано", not dc.attribution_due({"attrib": {"ts": now - 300}}, "low", None, now))
check("due: мерили 20 минут назад — пора", dc.attribution_due({"attrib": {"ts": now - 1200}}, "low", None, now))

asked = []
def fake_measure(paths):
    asked.extend(paths)
    return {p: (20 * GB if p == DD else None) for p in paths}
dc.measure_all = fake_measure
dc.remove, saved_kill = boom, os.kill
os.kill = boom
try:
    state = {}
    dc.run_attribution(state, now - 1200)
    dc.measure_all = lambda paths: {p: (30 * GB if p == DD else None) for p in paths}
    dc.run_attribution(state, now)
finally:
    os.kill = saved_kill
check("атрибуция: MEASURE_DEADLINE сброшен после замера", dc.MEASURE_DEADLINE is None)
check("атрибуция: замеряются только agent/cache/work",
      DD in asked and all(h[2] in dc.ATTR_CATEGORIES for h in dc.HOTSPOTS if h[1] in asked))
check("атрибуция: второй замер дал рост DerivedData +10 ГБ",
      state["attrib"]["result"]["top"][0]["delta_bytes"] == 10 * GB)
tip = dc.attribution_tip(state, now)
check("атрибуция: текст «за ~20 мин сильнее всего выросло»", tip and "20 мин" in tip)
check("атрибуция: через 4 ч текст устарел", dc.attribution_tip(state, now + 4 * 3600) is None)

state["attrib"]["ts"] = int(time.time())     # свежий замер относительно «сейчас» в write_status
st_low = dc.write_status(state, 15 * GB, None, "low", None, act0, persist=False)
check("статус: атрибуция при low — первым советом и в поле attribution",
      st_low["attribution"]["top"][0]["delta_bytes"] == 10 * GB and st_low["advice"][0].startswith("За ~"))
st_ok = dc.write_status(state, 60 * GB, None, "ok", None, act0, persist=False)
check("статус: при ok советов про атрибуцию нет", not any(t.startswith("За ~") for t in st_ok["advice"]))
check("отчёт упоминает рост", "выросло за" in dc.render_report(st_low))

sys.exit(check.done())
