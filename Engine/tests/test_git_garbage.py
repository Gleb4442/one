# -*- coding: utf-8 -*-
"""Мусор git: брошенные временные пакеты (git_pack_garbage, safe) и снимки Codex
с крупными файлами (codex_refs_ask, только с согласия).

Песочница: HOME подменён на папку во $TMPDIR до загрузки движка, репозитории —
настоящие git-репозитории в ней, «крупные» файлы — несколько килобайт (пороги
понижены). Процессы и их рабочие папки — подставные (FakeLive, process_cwds).
"""
import json, os, subprocess, sys, tempfile, time
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _engine
from _engine import Checks

check = Checks()
probe = _engine.load()
box = os.path.realpath(tempfile.mkdtemp(prefix="diskcare-git-", dir=probe.TMPDIR))
HOME = os.path.join(box, "home")
DEV = os.path.join(HOME, "Developer")
os.makedirs(DEV)
_real_home = os.environ.get("HOME")
os.environ["HOME"] = HOME
os.environ["DISKCARE_REMOVED_LOG"] = os.path.join(box, "removed.jsonl")
os.environ["DISKCARE_DEV_ROOTS"] = DEV
try:
    dc = _engine.load()
finally:
    if _real_home is not None:
        os.environ["HOME"] = _real_home
assert dc.HOME == HOME, dc.HOME
GB, MB, MIN = dc.GB, dc.MB, 60
dc.notify = lambda *a, **k: None
GENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
GENV.update(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com", GIT_COMMITTER_NAME="t",
            GIT_COMMITTER_EMAIL="t@example.com", GIT_CONFIG_NOSYSTEM="1", HOME=HOME)


def g(repo, *args, env=None, input=None, ok=True):
    p = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, input=input,
                       env=dict(GENV, **(env or {})))
    if ok and p.returncode != 0:
        raise RuntimeError(f"git {args}: {p.stderr}")
    return p


def make(path, data=b"x", when=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)
    if when:
        os.utime(path, (when, when))


def new_repo(name):
    repo = os.path.join(DEV, name)
    os.makedirs(repo)
    g(repo, "init", "-q", "-b", "main")
    make(os.path.join(repo, "README"), b"hello\n")
    g(repo, "add", "README")
    g(repo, "commit", "-qm", "init")
    return os.path.realpath(repo)


class FakeLive:
    ps_ok = lsof_ok = True

    def __init__(self, busy=(), procs=()):
        self._busy = {os.path.realpath(b) for b in busy}
        self.procs = [(pid, 1, 100, cmd) for pid, cmd in procs]
        self.by_pid = {p[0]: p for p in self.procs}
        self.own = {os.getpid()}

    def busy(self, p):
        p = os.path.realpath(p)
        return any(p == b or b.startswith(p + "/") for b in self._busy)

    def cmd_mentions(self, needle):
        return any(needle in c for _p, _pp, _e, c in self.procs)

    def cmd_matches(self, pattern):
        import re
        return any(re.search(pattern, c) for _p, _pp, _e, c in self.procs)


def ctx(live=None, free=50 * GB, trigger="app"):
    return SimpleNamespace(live=live or FakeLive(), now=time.time(), skipped=[], failed=[], mode="app",
                           trigger=trigger, free_before=free, out_of_time=lambda: False)


def cwds_of(mapping):
    return lambda pids: {p: mapping.get(p) for p in pids}


# --- 1. Брошенные временные пакеты ------------------------------------------

REPO = new_repo("Repo")
g(REPO, "worktree", "add", "-q", os.path.join(REPO, ".claude/worktrees/w"), "-b", "w")
WT = os.path.realpath(os.path.join(REPO, ".claude/worktrees/w"))
OTHER = new_repo("Other")
PACK = os.path.join(REPO, ".git/objects/pack")
g(REPO, "repack", "-adq")
real_packs = sorted(n for n in os.listdir(PACK) if n.startswith("pack-"))
now = time.time()
old_tmp = os.path.join(PACK, "tmp_pack_u0OT7P")
make(old_tmp, b"p" * 4096, now - 40 * MIN)
fresh_tmp = os.path.join(PACK, "tmp_pack_fresh1")
make(fresh_tmp, b"p" * 4096, now - 5 * MIN)
mid_tmp = os.path.join(PACK, "tmp_idx_mid20m")
make(mid_tmp, b"p" * 4096, now - 20 * MIN)


def tmp_keys(c):
    return [i.key for i in dc.sweep_git_pack_garbage(c)]


check("репозиторий с воркtree — один общий .git, без повторов",
      [r[0] for r in dc.git_repos()].count(os.path.join(REPO, ".git")) == 1)
check("общий .git воркtree — .git основного чекаута", dc.git_common_dir(WT) == os.path.join(REPO, ".git"))
with patch.object(dc, "process_cwds", cwds_of({})):
    keys = tmp_keys(ctx())
    items = list(dc.sweep_git_pack_garbage(ctx()))
check("старый tmp_pack — в плане (safe)", old_tmp in keys and all(i.tier == "safe" for i in items))
check("ровно один пункт на файл", keys.count(old_tmp) == 1)
check("описание: репо, «брошенный временный пакет git», возраст",
      any(i.desc == "Repo: брошенный временный пакет git (упавшая упаковка), не менялся 40 мин" for i in items))
check("свежий tmp_pack — нет", fresh_tmp not in keys)
check("20 мин при свободных ≥ 8 ГБ — нет", mid_tmp not in keys)
with patch.object(dc, "process_cwds", cwds_of({})):
    check("20 мин при < 8 ГБ — да (15 мин хватает)", mid_tmp in tmp_keys(ctx(free=5 * GB)))
    check("занятый (lsof) — нет", old_tmp not in tmp_keys(ctx(FakeLive(busy=[old_tmp]))))
    check("fsmonitor в репозитории не мешает",
          old_tmp in tmp_keys(ctx(FakeLive(procs=[(4242, "git fsmonitor--daemon run")]))))
with patch.object(dc, "process_cwds", cwds_of({4242: REPO})):
    check("git идёт в репозитории (cwd) — нет",
          old_tmp not in tmp_keys(ctx(FakeLive(procs=[(4242, "git repack -d -q")]))))
with patch.object(dc, "process_cwds", cwds_of({4242: os.path.join(WT, "Sources")})):
    check("git идёт в воркtree того же репо — нет",
          old_tmp not in tmp_keys(ctx(FakeLive(procs=[(4242, "/usr/bin/git status")]))))
with patch.object(dc, "process_cwds", cwds_of({4242: HOME})):
    check("git -C <репо> из другой папки — нет",
          old_tmp not in tmp_keys(ctx(FakeLive(procs=[(4242, f"git -C Developer/Repo gc --auto")]))))
    check("git --git-dir=<.git> — нет",
          old_tmp not in tmp_keys(ctx(FakeLive(procs=[(4242, f"git --git-dir={REPO}/.git fetch")]))))
with patch.object(dc, "process_cwds", cwds_of({4242: None})):
    check("cwd git не узнали — нет (неизвестное не трогаем)",
          old_tmp not in tmp_keys(ctx(FakeLive(procs=[(4242, "git pack-objects")]))))
with patch.object(dc, "process_cwds", cwds_of({4242: OTHER})):
    check("git в другом репо не мешает",
          old_tmp in tmp_keys(ctx(FakeLive(procs=[(4242, "git repack -d -q")]))))

dead = subprocess.Popen(["true"])
dead.wait()
dead_tmp = os.path.join(PACK, f".tmp-{dead.pid}-pack-abc.pack")
alive_tmp = os.path.join(PACK, f".tmp-{os.getpid()}-pack-abc.pack")
make(dead_tmp, b"p" * 4096, now - 40 * MIN)
make(alive_tmp, b"p" * 4096, now - 40 * MIN)
with patch.object(dc, "process_cwds", cwds_of({})):
    keys = tmp_keys(ctx())
check(".tmp-<pid>-pack мёртвого repack — в плане", dead_tmp in keys)
check(".tmp-<pid>-pack живого процесса — нет", alive_tmp not in keys)
os.unlink(alive_tmp)

check("tmp_pack разрешён обоими ключами", dc.permitted(old_tmp) and dc.second_key(old_tmp))
check("пакеты, idx и объекты .git — нет",
      not any(dc.permitted(os.path.join(PACK, n)) or dc.second_key(os.path.join(PACK, n)) for n in real_packs))
link = os.path.join(PACK, "tmp_pack_link01")
os.symlink(old_tmp, link)
os.utime(link, (now - 40 * MIN, now - 40 * MIN), follow_symlinks=False)
tdir = os.path.join(PACK, "tmp_pack_dir001")
os.makedirs(tdir)
os.utime(tdir, (now - 40 * MIN, now - 40 * MIN))
check("ссылка и каталог с именем tmp_pack — нет", not dc.second_key(link) and not dc.second_key(tdir))
with patch.object(dc, "process_cwds", cwds_of({})):
    keys = tmp_keys(ctx())
check("…и в план они не попадают", link not in keys and tdir not in keys)
os.unlink(link)
os.rmdir(tdir)
check("подмодуль и чужие каталоги objects/pack — нет",
      not dc.permitted(os.path.join(REPO, ".git/modules/m/objects/pack/tmp_pack_abc"))
      and not dc.permitted(os.path.join(REPO, "x/objects/pack/tmp_pack_abc")))
check("самопроверка правил чиста", dc.safety_selftest() == [])


def run_action(item, live, cwds=None):
    dc.DRY_RUN = False
    try:
        with patch.object(dc, "guard_live", lambda fresh=False: live), \
                patch.object(dc, "process_cwds", cwds_of(cwds or {})):
            item.action()
            return None
    except (dc.Skipped, dc.Refused) as exc:
        return exc
    finally:
        dc.DRY_RUN = True


def item_for(path, c=None):
    with patch.object(dc, "process_cwds", cwds_of({})):
        return next(i for i in dc.sweep_git_pack_garbage(c or ctx()) if i.key == path)


it = item_for(old_tmp)
err = run_action(it, FakeLive(procs=[(4243, "git gc")]), {4243: WT})
check("перед удалением: git стартовал в репо — пропуск, файл цел",
      isinstance(err, dc.Skipped) and os.path.exists(old_tmp))
it = item_for(old_tmp)
os.utime(old_tmp, None)
err = run_action(it, FakeLive())
check("перед удалением: файл ожил — пропуск", isinstance(err, dc.Skipped) and os.path.exists(old_tmp))
os.utime(old_tmp, (now - 40 * MIN, now - 40 * MIN))
it = item_for(old_tmp)
err = run_action(it, FakeLive(busy=[old_tmp]))
check("перед удалением: файл открыли — пропуск", isinstance(err, dc.Skipped) and os.path.exists(old_tmp))
it = item_for(old_tmp)
err = run_action(it, FakeLive())
check("брошенный tmp_pack удалён", err is None and not os.path.exists(old_tmp))
check("настоящие пакеты целы, репозиторий в порядке",
      all(os.path.exists(os.path.join(PACK, n)) for n in real_packs)
      and g(REPO, "fsck", "--connectivity-only", ok=False).returncode == 0)
for p in (fresh_tmp, mid_tmp, dead_tmp):
    os.unlink(p)


# --- 2. Снимки Codex ----------------------------------------------------------

dc.CODEX_BIG_BLOB = 1000
dc.CODEX_ASK_MIN = 3000
BIG = os.urandom(6000)


def snapshot(repo, ref, kind="tree"):
    """Как Codex: снимок всей рабочей папки (с неотслеживаемым) во временном индексе."""
    idx = os.path.join(box, "idx-" + os.path.basename(repo))
    if os.path.exists(idx):
        os.unlink(idx)
    env = {"GIT_INDEX_FILE": idx}
    g(repo, "read-tree", "HEAD", env=env)
    g(repo, "add", "-A", env=env)
    tree = g(repo, "write-tree", env=env).stdout.strip()
    oid = tree if kind == "tree" else g(repo, "commit-tree", tree, "-p", "HEAD", "-m", "snap").stdout.strip()
    g(repo, "update-ref", ref, oid)
    age_objects(repo)
    return oid


def age_objects(repo, seconds=3600):
    """Объекты снимка «старые»: repack/prune оставляют недостижимое моложе
    GIT_PRUNE_GRACE (его мог только что записать параллельный git)."""
    old = time.time() - seconds
    for root, _dirs, files in os.walk(os.path.join(repo, ".git", "objects")):
        for name in files:
            os.utime(os.path.join(root, name), (old, old))


def codex_items(c=None):
    return list(dc.sweep_codex_refs_ask(c or ctx()))


CX = new_repo("Cx")
make(os.path.join(CX, "artifacts/motion/clip.mov"), BIG)
REF1 = "refs/codex/turn-diffs/checkpoints/aa/bb/1700000000000/0001"
REF2 = "refs/codex/snapshots/0002"
o1 = snapshot(CX, REF1)
o2 = snapshot(CX, REF2, kind="commit")
blob = g(CX, "hash-object", "artifacts/motion/clip.mov").stdout.strip()

SMALL = new_repo("Small")
make(os.path.join(SMALL, "notes.txt"), b"tiny")
snapshot(SMALL, "refs/codex/turn-diffs/checkpoints/cc/dd/1/0003")

KEPT = new_repo("Kept")
make(os.path.join(KEPT, "media/big.bin"), BIG)
snapshot(KEPT, "refs/codex/turn-diffs/checkpoints/ee/ff/1/0004")
g(KEPT, "checkout", "-qb", "assets")
g(KEPT, "add", "media/big.bin")
g(KEPT, "commit", "-qm", "keep media")
g(KEPT, "checkout", "-q", "main")

calls = []
orig_bigs = dc._codex_ref_bigs
dc._codex_ref_bigs = lambda gd, oid, s: (calls.append(oid), orig_bigs(gd, oid, s))[1]
items = codex_items()
by_repo = {i.meta["name"]: i for i in items}
cx = by_repo.get("Cx")
check("снимки Codex с крупным — вопрос (ask)", cx is not None and cx.tier == "ask" and cx.sweep == "codex_refs_ask")
check("обе ссылки (дерево и коммит) в вопросе", cx and cx.meta["refs"] == {REF1: o1, REF2: o2})
check("размер — крупный объект один раз (общий у двух снимков)", cx and 5000 <= cx.size < 12000)
check("верхний каталог крупных путей — artifacts/", cx and cx.meta["dirs"][0][0] == "artifacts"
      and cx.meta["dirs"][0][2] == "dir")
check("мелкие снимки — без вопроса", "Small" not in by_repo)
check("крупное достижимо из ветки — без вопроса", "Kept" not in by_repo)
n = len(calls)
items2 = codex_items()
check("повторный проход — из кэша, git rev-list по снимкам не идёт", len(calls) == n and len(items2) == len(items))
make(os.path.join(SMALL, "notes.txt"), b"tiny, edited")
o3 = snapshot(SMALL, "refs/codex/turn-diffs/checkpoints/cc/dd/2/0005")
calls.clear()
codex_items()
check("новый снимок — меряется только он (кэш по oid)", calls == [o3])
dc._codex_ref_bigs = orig_bigs

title, explain, safe = dc._decision_text(cx, 3600)
check("заголовок вопроса", title == "Удалить снимки Codex с крупными файлами?")
check("объяснение: репо, размер, папки", "«Cx»" in explain and "artifacts/" in explain and "КБ" in explain)
check("безопасно: откат ходов, рабочие файлы, repack, exclude",
      "откат этих ходов Codex" in safe and "файлы в рабочей папке" in safe and "git repack" in safe
      and ".git/info/exclude" in safe)
check("ссылки refs/codex удаляются не remove(): белый список их не пускает",
      not dc.permitted(os.path.join(CX, ".git/refs/codex/snapshots/0002")))

with patch.object(dc, "ASK_SWEEPS", {"codex_refs_ask"}), \
        patch.object(dc, "collect", lambda c, only=None, quiet=False: codex_items()):
    new = dc.scan_decisions(1 * GB, ctx=ctx())
pend = {x["sweep"]: x for x in dc.load_decisions()["pending"]}
x = pend.get("codex_refs_ask")
check("вопрос в панели решений, со списком показанных снимков",
      x is not None and x["refs"] == {REF1: o1, REF2: o2} and x["title"].startswith("Удалить снимки Codex"))

dc.ASK_REFS = {REF1: o1}
only1 = [i for i in codex_items() if i.meta["name"] == "Cx"]
dc.ASK_REFS = None
check("ответ касается только показанных снимков (новые — нет)", only1 and only1[0].meta["refs"] == {REF1: o1})


class LiveFactory:
    """Ctx() и guard_live() снимают Live — подставной, с заданными процессами."""
    procs = []

    def __call__(self):
        return FakeLive(procs=self.procs)


factory = LiveFactory()


def answer(decision, procs=(), cwds=None):
    factory.procs = list(procs)
    with patch.object(dc, "Live", factory), patch.object(dc, "process_cwds", cwds_of(cwds or {})), \
            patch.object(dc, "load_jobs", lambda: {}), patch.object(dc, "background_priority", lambda: None):
        dc._GUARD = None
        try:
            return dc.answer_decision(decision["id"], True, wait=5)
        finally:
            dc._GUARD = None


def has_obj(repo, oid):
    return g(repo, "cat-file", "-e", oid, ok=False).returncode == 0


def refs_of(repo, prefix="refs/codex/"):
    return g(repo, "for-each-ref", "--format=%(refname)", prefix).stdout.split()


before_branches = g(CX, "for-each-ref", "--format=%(refname) %(objectname)", "refs/heads").stdout
res = answer(x)
excl = open(os.path.join(CX, ".git/info/exclude"), encoding="utf-8").read()
check("«да»: ответ ok", res.get("ok") is True)
check("«да»: ссылки refs/codex удалены", refs_of(CX) == [])
check("«да»: ветки целы", g(CX, "for-each-ref", "--format=%(refname) %(objectname)", "refs/heads").stdout
      == before_branches)
check("«да»: файл в рабочей папке цел", open(os.path.join(CX, "artifacts/motion/clip.mov"), "rb").read() == BIG)
check("«да»: repack убрал объекты снимков", not has_obj(CX, blob) and res.get("freed", 0) > 0)
check("«да»: exclude с комментарием и /artifacts/", "/artifacts/\n" in excl and "# DiskPulse" in excl
      and "Codex" in excl)
check("«да»: git status больше не видит artifacts/",
      "artifacts" not in g(CX, "status", "--porcelain").stdout)
check("«да»: fsck чистый", g(CX, "fsck", "--connectivity-only").returncode == 0)
check("«да»: вопрос снят", not any(p.get("id") == x["id"] for p in dc.load_decisions()["pending"]))
journal = [json.loads(l) for l in open(os.environ["DISKCARE_REMOVED_LOG"], encoding="utf-8")]
check("«да»: удаление в журнале", any(j.get("sweep") == "codex_refs_ask" for j in journal))

# Повторный ответ — exclude не дублируется; отслеживаемая папка в exclude не попадает.
TR = new_repo("Tracked")
make(os.path.join(TR, "assets/logo.txt"), b"logo")
g(TR, "add", "assets")
g(TR, "commit", "-qm", "assets")
make(os.path.join(TR, "assets/raw.mov"), BIG)
make(os.path.join(TR, "renders/out.mov"), os.urandom(6000))
snapshot(TR, "refs/codex/turn-diffs/checkpoints/11/22/1/0006")
roots = [os.path.join(TR, ".git"), TR]
added = dc.add_codex_excludes(os.path.join(TR, ".git"), roots, [["assets", 6000, "dir"], ["renders", 6000, "dir"]])
check("exclude: отслеживаемая папка — нет, неотслеживаемая — да", added == ["/renders/"])
again = dc.add_codex_excludes(os.path.join(TR, ".git"), roots, [["renders", 6000, "dir"]])
check("exclude: уже есть — не дублируется", again == []
      and open(os.path.join(TR, ".git/info/exclude"), encoding="utf-8").read().count("/renders/") == 1)

# Ответ, пока в репозитории идёт git: ссылки удаляются, уплотнение — позже.
BUSY = new_repo("Busy")
make(os.path.join(BUSY, "out/video.mp4"), BIG)
snapshot(BUSY, "refs/codex/turn-diffs/checkpoints/33/44/1/0007")
bblob = g(BUSY, "hash-object", "out/video.mp4").stdout.strip()
with patch.object(dc, "ASK_SWEEPS", {"codex_refs_ask"}), \
        patch.object(dc, "collect", lambda c, only=None, quiet=False: codex_items()):
    dc.scan_decisions(1 * GB, ctx=ctx())
xb = next(p for p in dc.load_decisions()["pending"] if p.get("sweep") == "codex_refs_ask" and "Busy" in p["path"])
res = answer(xb, procs=[(5151, "git commit -m wip")], cwds={5151: BUSY})
pending = dc._pending_repacks()
check("git идёт: ссылки удалены, ответ ok с пометкой об отложенном уплотнении",
      res.get("ok") is True and refs_of(BUSY) == [] and "отложено" in res.get("note", ""))
check("git идёт: repack не запускался (объект на месте), уплотнение запомнено",
      has_obj(BUSY, bblob) and os.path.join(BUSY, ".git") in pending)
with patch.object(dc, "process_cwds", cwds_of({5151: BUSY})):
    check("отложенное уплотнение ждёт, пока git работает",
          not list(dc.sweep_git_repack_pending(ctx(FakeLive(procs=[(5151, "git commit")])))))
with patch.object(dc, "process_cwds", cwds_of({})):
    pend_items = list(dc.sweep_git_repack_pending(ctx()))
check("git закончил: отложенное уплотнение в плане (safe)",
      len(pend_items) == 1 and pend_items[0].tier == "safe")
err = run_action(pend_items[0], FakeLive())
check("отложенное уплотнение сделано: объекты ушли, отметка снята, fsck чистый",
      err is None and not has_obj(BUSY, bblob) and not dc._pending_repacks()
      and g(BUSY, "fsck", "--connectivity-only").returncode == 0)

# Ссылку передвинули после вопроса — её не удаляем.
MV = new_repo("Moved")
make(os.path.join(MV, "art/a.bin"), BIG)
mref = "refs/codex/turn-diffs/checkpoints/55/66/1/0008"
snapshot(MV, mref)
with patch.object(dc, "ASK_SWEEPS", {"codex_refs_ask"}), \
        patch.object(dc, "collect", lambda c, only=None, quiet=False: codex_items()):
    dc.scan_decisions(1 * GB, ctx=ctx())
xm = next(p for p in dc.load_decisions()["pending"] if p.get("sweep") == "codex_refs_ask" and "Moved" in p["path"])
make(os.path.join(MV, "art/b.bin"), os.urandom(6000))
snapshot(MV, mref)
res = answer(xm)
check("снимок изменился после вопроса — не удалён", res.get("ok") is False and refs_of(MV) == [mref])

# fsck после уплотнения не чистый — громко: ошибка в результате, журнал, уведомление.
FK = new_repo("Fsck")
orig_git = dc._git
notes = []


def bad_fsck(gitdir, args, timeout=60, input=None):
    if args and args[0] == "fsck":
        return subprocess.CompletedProcess(args, 1, stdout="missing blob 1234\n", stderr="")
    return orig_git(gitdir, args, timeout=timeout, input=input)


with patch.object(dc, "_git", bad_fsck), patch.object(dc, "notify", lambda t, m: notes.append(t)), \
        patch.object(dc, "guard_live", lambda fresh=False: FakeLive()), \
        patch.object(dc, "process_cwds", cwds_of({})):
    freed, later, errors = dc.git_repack(os.path.join(FK, ".git"), [os.path.join(FK, ".git"), FK], "Fsck", 0)
log = open(dc.LOG, encoding="utf-8").read() if os.path.exists(dc.LOG) else ""
check("fsck не чистый — ошибка громко (результат, журнал, уведомление)",
      later is None and errors and "fsck" in errors[0] and "git_fsck_failed" in log and notes)

# R1: repack/prune не удаляют свежие недостижимые объекты (их мог только что
# записать параллельный git: объект пишется раньше ссылки на него).
GR = new_repo("Grace")
make(os.path.join(GR, "big/old.bin"), BIG)
snapshot(GR, "refs/codex/turn-diffs/checkpoints/77/88/1/0009")   # старые объекты
old_blob = g(GR, "hash-object", "big/old.bin").stdout.strip()
g(GR, "update-ref", "-d", "refs/codex/turn-diffs/checkpoints/77/88/1/0009")
fresh_blob = g(GR, "hash-object", "-w", "--stdin", input="written by a concurrent git commit\n").stdout.strip()
with patch.object(dc, "guard_live", lambda fresh=False: FakeLive()), \
        patch.object(dc, "process_cwds", cwds_of({})):
    freed, later, errors = dc.git_repack(os.path.join(GR, ".git"), [os.path.join(GR, ".git"), GR], "Grace", 0)
check("R1: старый недостижимый объект убран", not has_obj(GR, old_blob) and later is None and not errors)
check("R1: свежий недостижимый объект (параллельный git) цел", has_obj(GR, fresh_blob))
check("R1: срок — не now", dc.GIT_PRUNE_GRACE != "now" and "minutes" in dc.GIT_PRUNE_GRACE)

# R1: git начал работать, пока шёл repack — prune откладывается, отметка остаётся.
GB2 = new_repo("Grace2")
make(os.path.join(GB2, "big/old.bin"), BIG)
snapshot(GB2, "refs/codex/turn-diffs/checkpoints/99/11/1/0010")
g(GB2, "update-ref", "-d", "refs/codex/turn-diffs/checkpoints/99/11/1/0010")
busy_calls = {"n": 0}


def live_then_busy(fresh=False):
    busy_calls["n"] += 1
    return FakeLive() if busy_calls["n"] == 1 else FakeLive(procs=[(6161, "git commit -m wip")])


prune_ran = []
orig_git2 = dc._git


def spy_git(gitdir, args, timeout=60, input=None):
    if args and args[0] == "prune":
        prune_ran.append(args)
    return orig_git2(gitdir, args, timeout=timeout, input=input)


with patch.object(dc, "guard_live", live_then_busy), patch.object(dc, "_git", spy_git), \
        patch.object(dc, "process_cwds", cwds_of({6161: GB2})):
    freed, later, errors = dc.git_repack(os.path.join(GB2, ".git"), [os.path.join(GB2, ".git"), GB2], "Grace2", 0)
check("R1: git начался во время repack — prune не запускался", not prune_ran and later and "prune" in later)
check("R1: отложенное уплотнение запомнено", os.path.join(GB2, ".git") in dc._pending_repacks())
check("R1: репозиторий цел", g(GB2, "fsck", "--connectivity-only").returncode == 0)

import shutil
shutil.rmtree(box, ignore_errors=True)
sys.exit(check.done())
