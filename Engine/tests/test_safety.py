# -*- coding: utf-8 -*-
"""Слои защиты diskcare: ничего настоящего не удаляет, песочница — во $TMPDIR."""
import os, subprocess, sys, tempfile, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _engine import load, Checks
dc = load()
check = Checks()

def raises(exc, fn):
    try:
        fn()
    except exc as e:
        return str(e) or True
    return False

H = dc.H


def load_broken():
    state = tempfile.mkdtemp(prefix="diskcare-state-")
    open(os.path.join(state, "config.json"), "w").write("{not json")
    os.environ["DISKCARE_STATE_DIR"] = state
    import importlib.util
    from _engine import ENGINE
    spec = importlib.util.spec_from_file_location("diskcare_broken", ENGINE)
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    return m.CFG.get("invalid") is True and raises(m.Refused, m.assert_config)

# 1. самопроверка правил
check("самопроверка: оба ключа отказывают защищённому", dc.safety_selftest() == [])

# 2. второй ключ и белый список
for p in [H(".claude/projects/-Users-me/memory/MEMORY.md"), H(".claude/file-history"),
          H(".claude.json"), dc.JOBS, os.path.join(dc.JOBS, "abcd1234"),
          os.path.join(dc.JOBS, "abcd1234", "work", "x"), H("Developer/r/.claude/worktrees/w"),
          H("Developer/r/.claude/worktrees/w/.git"), H("Library/Caches/org.swift.swiftpm/x"), dc.HOME]:
    check(f"отказ: {dc.short(p)}", raises(dc.Refused, lambda p=p: dc.remove(p)))
check("разрешён: tmp чужой задачи", dc.permitted(os.path.join(dc.JOBS, "abcd1234", "tmp")))

box = tempfile.mkdtemp(prefix="diskcare-test-", dir=dc.TMPDIR)
repo = os.path.join(box, "repo"); os.makedirs(repo)
subprocess.run(["git", "init", "-q", repo], check=True)
check("второй ключ: корень репозитория нельзя", not dc.second_key(repo))
check("второй ключ: внутри .git нельзя", not dc.second_key(os.path.join(repo, ".git", "objects")))

# 3. несохранённая работа в git
open(os.path.join(repo, "a.txt"), "w").write("x")
check("незакоммиченный файл найден", dc.unsaved_git_work(box) == repo)
env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
subprocess.run(["git", "-C", repo, "add", "."], check=True)
subprocess.run(["git", "-C", repo, "commit", "-qm", "x"], check=True, env=env)
check("неотправленный коммит найден", dc.unsaved_git_work(box) == repo)
clean = os.path.join(box, "plain"); os.makedirs(os.path.join(clean, "sub"))
check("без git — работы нет", dc.unsaved_git_work(clean) is None)

# 4. свежая запись внутри
check("только что созданное — свежее", dc.recently_written(clean))
old = time.time() - 3600
for root, dirs, files in os.walk(clean, topdown=False):
    for n in dirs + files:
        os.utime(os.path.join(root, n), (old, old))
os.utime(clean, (old, old))
check("час без записи — не свежее", not dc.recently_written(clean))
open(os.path.join(clean, "sub", "new.log"), "w").write("y")
os.utime(os.path.join(clean, "sub"), (old, old))
check("свежий файл глубоко внутри замечен", dc.recently_written(clean))

# 5. последний взгляд: открытый файл = занято
held = open(os.path.join(clean, "sub", "held.txt"), "w")
os.utime(os.path.join(clean, "sub", "new.log"), (old, old))
dc.guard_live(fresh=True)
check("открытый процессом путь пропускается", raises(dc.Skipped, lambda: dc.last_look(clean)))
held.close()

# 6. задача снова активна → её tmp не трогать
class Ctx: job_settle = 2 * 3600
real_load = dc.load_jobs
dc.load_jobs = lambda: {"abcd1234": {"dir": "/x", "state": "running", "idle": 9999, "terminal": False}}
check("задачу продолжили — tmp пропущен", raises(dc.Skipped, lambda: dc.drop_job_tmp(Ctx, "abcd1234", "/nope")))
dc.load_jobs = lambda: {}
check("задачи больше нет — tmp пропущен", raises(dc.Skipped, lambda: dc.drop_job_tmp(Ctx, "abcd1234", "/nope")))
dc.load_jobs = real_load


# 7. реестр живых сессий: «done», но процесс жив — не завершена
import json as _json
roster = os.path.join(tempfile.mkdtemp(dir=dc.TMPDIR), "roster.json")
_json.dump({"workers": {"aaaa1111": {"pid": os.getpid()}, "bbbb2222": {"pid": 999999}}}, open(roster, "w"))
dc.DAEMON_ROSTER = roster
live = dc.live_job_ids()
check("реестр: живой pid — задача жива", "aaaa1111" in live)
check("реестр: мёртвый pid — задача не жива", "bbbb2222" not in live)
dc.DAEMON_ROSTER = roster + ".missing"
check("реестр не читается → живы все (None)", dc.live_job_ids() is None)

subprocess.run(["rm", "-rf", box])

# 8. личные правила из config.json
mine = os.path.join(dc.HOME, "Library", "Caches", "my-private-store")
spm = os.path.join(dc.HOME, "Library", "Caches", "my-spm")
pc = load({"protect": [mine], "spm_store": spm, "agent_sim_prefix": "myapp-",
           "erase_idle_simulators": True})
check("config: свой путь под защитой", raises(pc.Refused, lambda: pc.remove(os.path.join(mine, "x"))))
check("config: склад SPM под защитой", raises(pc.Refused, lambda: pc.remove(os.path.join(spm, "x"))))
check("config: самопроверка с личными правилами", pc.safety_selftest() == [])
check("config: агентский симулятор по префиксу", pc.AGENT_SIM.search("myapp-1234abcd-run")
      and pc.AGENT_SIM_JOB.search("myapp-1234abcd-run").group(1) == "1234abcd")
check("config: стирание общих симуляторов включено", pc.ERASE_IDLE_SIMS)

# 9. без config.json — самые осторожные значения
check("по умолчанию: склада SPM нет", dc.SPM_CANONICAL is None and "spm_dedupe" not in [n for n, *_ in dc.SWEEPS])
check("по умолчанию: общие симуляторы не стираются", not dc.ERASE_IDLE_SIMS)
check("по умолчанию: «iPhone 16» — не агентский", not dc.AGENT_SIM.search("iPhone 16"))
check("по умолчанию: агентский — только с id задачи", dc.AGENT_SIM.search("ui-job-1234abcd"))
check("битый config.json запрещает очистку", load_broken())
sys.exit(check.done())
