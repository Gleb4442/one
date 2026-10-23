# -*- coding: utf-8 -*-
"""Скрытые кэши: Chromium/Electron в Application Support, остатки автообновлений,
старые логи, прошивки, установщики в Загрузках, бэкапы устройств, модели ИИ.

Песочница: HOME подменён на папку во $TMPDIR до загрузки движка, поэтому H(...)
и белый список смотрят туда. Процессы и открытые файлы — подставные (FakeLive).
Главное правило: открытая программа не трогается и закрыть её не предлагается.
"""
import os, plistlib, shutil, sys, tempfile, time, datetime as dt
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _engine
from _engine import Checks

check = Checks()
probe = _engine.load()
box = os.path.realpath(tempfile.mkdtemp(prefix="diskcare-hidden-", dir=probe.TMPDIR))
HOME = os.path.join(box, "home")
os.makedirs(HOME)
_real_home = os.environ.get("HOME")
os.environ["HOME"] = HOME
os.environ["DISKCARE_REMOVED_LOG"] = os.path.join(box, "removed.jsonl")
try:
    dc = _engine.load()
finally:
    if _real_home is not None:
        os.environ["HOME"] = _real_home
assert dc.HOME == HOME, dc.HOME
dc.repo_roots = lambda: []
MB, DAY, HOUR = dc.MB, dc.DAY, dc.HOUR
OLD = time.time() - 40 * DAY


def make(path, size=8192, when=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"x" * size)
    if when:
        os.utime(path, (when, when))


def age_tree(root, when=OLD):
    for cur, dirs, files in os.walk(root, topdown=False):
        for n in files + dirs:
            os.utime(os.path.join(cur, n), (when, when), follow_symlinks=False)
    os.utime(root, (when, when))


class FakeLive:
    ps_ok = lsof_ok = True

    def __init__(self, busy=(), mentions=(), pids=(), procs=()):
        self._busy = {os.path.realpath(b) for b in busy}
        self._mentions = list(mentions)
        self.by_pid = {p: (p, 1, 0, "x") for p in pids}
        self._procs = list(procs)

    def busy(self, p):
        p = os.path.realpath(p)
        return any(p == b or b.startswith(p + "/") for b in self._busy)

    def cmd_mentions(self, needle):
        return any(needle in m for m in self._mentions)

    def cmd_matches(self, pattern):
        import re
        return any(re.search(pattern, c) for c in self._procs)


def ctx(live=None, mode="app"):
    return SimpleNamespace(live=live or FakeLive(), now=time.time(), skipped=[], failed=[], mode=mode)


def real_delete(fn, live=None):
    """Настоящее удаление в песочнице с подставным снимком процессов."""
    live = live or FakeLive()
    dc.DRY_RUN = False
    try:
        with patch.object(dc, "guard_live", lambda fresh=False: live):
            return fn()
    finally:
        dc.DRY_RUN = True


AS = os.path.join(HOME, "Library/Application Support")


def electron_app(name, cache_mb=1, when=OLD):
    """Папка Electron-приложения: кэши + данные человека рядом."""
    root = os.path.join(AS, name)
    make(os.path.join(root, "Preferences"))
    make(os.path.join(root, "Cookies"))
    make(os.path.join(root, "Local Storage/leveldb/000003.log"))
    make(os.path.join(root, "IndexedDB/https_app_0.indexeddb.leveldb/CURRENT"))
    make(os.path.join(root, "Service Worker/CacheStorage/abc/index"))
    make(os.path.join(root, "Cache/Cache_Data/index"), cache_mb * MB)
    make(os.path.join(root, "Cache/No_Vary_Search/journal.baj"))
    make(os.path.join(root, "Code Cache/js/abc_0"), cache_mb * MB)
    make(os.path.join(root, "GPUCache/index"))
    make(os.path.join(root, "GPUCache/data_0"), cache_mb * MB)
    part = os.path.join(root, "Partitions/main")
    make(os.path.join(part, "Preferences"))
    make(os.path.join(part, "Cache/Cache_Data/index"), cache_mb * MB)
    age_tree(root, when)
    return root


# --- 1. сигнатура кэша Chromium ------------------------------------------------
app = electron_app("Chatty", cache_mb=12)
check("Cache с Cache_Data + No_Vary_Search — кэш", dc.chromium_cache(os.path.join(app, "Cache")))
check("Code Cache с js — кэш", dc.chromium_cache(os.path.join(app, "Code Cache")))
check("GPUCache index + data_0 — кэш", dc.chromium_cache(os.path.join(app, "GPUCache")))
check("Partitions/<имя>/Cache — кэш", dc.chromium_cache(os.path.join(app, "Partitions/main/Cache")))
check("Local Storage / IndexedDB / Service Worker — не кэш",
      not any(dc.chromium_cache(os.path.join(app, n)) for n in ("Local Storage", "IndexedDB", "Service Worker")))
stranger = os.path.join(AS, "Notes/Cache")
make(os.path.join(stranger, "Cache_Data/index"))
check("папка «Cache» без соседей профиля Chromium — чужая", not dc.chromium_cache(stranger))
mixed = os.path.join(AS, "Mixed")
make(os.path.join(mixed, "Preferences"))
make(os.path.join(mixed, "Cache/Cache_Data/index"))
make(os.path.join(mixed, "Cache/my-notes.txt"))
check("в кэше лежит посторонний файл — не кэш", not dc.chromium_cache(os.path.join(mixed, "Cache")))
make(os.path.join(mixed, "Code Cache/projects/a.swift"))
check("Code Cache с чужой папкой — не кэш", not dc.chromium_cache(os.path.join(mixed, "Code Cache")))

# --- 2. правила безопасности ---------------------------------------------------
check("самопроверка правил чиста", dc.safety_selftest() == [])
for rel in ("", "Chatty", "Chatty/Local Storage", "Chatty/IndexedDB", "Chatty/Service Worker",
            "Chatty/Preferences", "Chatty/Cookies"):
    p = os.path.join(AS, rel) if rel else AS
    check(f"запрещено: Application Support/{rel or '(корень)'}", not (dc.permitted(p) and dc.second_key(p)))
check("разрешено: Application Support/<app>/Cache", dc.permitted(os.path.join(app, "Cache")))
check("разрешено: …/Partitions/<имя>/Cache", dc.permitted(os.path.join(app, "Partitions/main/Cache")))
for rel in ("diskcare-removed.jsonl", "diskcare-shadow.jsonl", "diskcare-scheduled.log", "diskcare.jsonl",
            "DiskPulse/app.log"):
    p = os.path.join(HOME, "Library/Logs", rel)
    check(f"свой журнал защищён: {rel}", not dc.permitted(p))
check("Загрузки: только установщики", dc.permitted(os.path.join(HOME, "Downloads/App.dmg"))
      and not dc.permitted(os.path.join(HOME, "Downloads/contract.pdf"))
      and not dc.permitted(os.path.join(HOME, "Downloads/Folder")))

# --- 3. уборка кэшей закрытых программ -----------------------------------------
items = list(dc.sweep_app_support_caches(ctx()))
chatty = [i for i in items if i.key == dc.canonical(app)]
check("закрытая программа: один пункт на программу, safe", len(chatty) == 1 and chatty[0].tier == "safe")
check("в пункт не попали Notes и Mixed (не кэш / не профиль)",
      not any(i.key.endswith(("/Notes", "/Mixed")) for i in items))
check("размер — сумма кэшей", chatty and chatty[0].size >= 40 * MB)

check("программа открыта (lsof видит её файлы) — пункта нет, вопроса тоже",
      not list(dc.sweep_app_support_caches(ctx(FakeLive(busy=[os.path.join(app, "Cookies")])))))
check("программа открыта (путь в командной строке) — пункта нет",
      not list(dc.sweep_app_support_caches(ctx(FakeLive(mentions=[f"--user-data-dir={app}"]))))) 
os.symlink("myhost-4242", os.path.join(app, "SingletonLock"))
check("SingletonLock живого pid — открыта, пункта нет",
      not list(dc.sweep_app_support_caches(ctx(FakeLive(pids=[4242])))))
check("SingletonLock мёртвого pid (после падения) — закрыта",
      any(i.key == dc.canonical(app) for i in dc.sweep_app_support_caches(ctx(FakeLive(pids=[1])))))
os.unlink(os.path.join(app, "SingletonLock"))
os.symlink("garbage", os.path.join(app, "SingletonLock"))
check("SingletonLock не разобрать — считаем открытой",
      not list(i for i in dc.sweep_app_support_caches(ctx()) if i.key == dc.canonical(app)))
os.unlink(os.path.join(app, "SingletonLock"))

fresh = electron_app("JustClosed", cache_mb=40, when=time.time() - 10 * 60)
check("кэш тронут 10 мин назад — подождёт",
      not any(i.key == dc.canonical(fresh) for i in dc.sweep_app_support_caches(ctx())))
small = electron_app("Tiny", cache_mb=1)
check("меньше APP_CACHE_MIN — не шумим",
      not any(i.key == dc.canonical(small) for i in dc.sweep_app_support_caches(ctx())))
for n in ("Safari", "com.apple.Notes", "diskcare"):
    electron_app(n, cache_mb=20)
check("Safari, com.apple.*, свой diskcare — не трогаются",
      not any(os.path.basename(i.key) in ("Safari", "com.apple.Notes", "diskcare")
              for i in dc.sweep_app_support_caches(ctx())))

c = ctx()
item = next(i for i in dc.sweep_app_support_caches(c) if i.key == dc.canonical(app))
real_delete(item.action)
check("удалены кэши", not any(os.path.exists(os.path.join(app, n))
                              for n in ("Cache", "Code Cache", "GPUCache", "Partitions/main/Cache")))
check("данные программы на месте: Local Storage, IndexedDB, Service Worker, Cookies, Preferences",
      all(os.path.exists(os.path.join(app, n)) for n in
          ("Local Storage/leveldb/000003.log", "IndexedDB", "Service Worker/CacheStorage/abc/index", "Cookies",
           "Preferences", "Partitions/main/Preferences")))

again = electron_app("Opened", cache_mb=12)
item = next(i for i in dc.sweep_app_support_caches(ctx()) if i.key == dc.canonical(again))
try:
    real_delete(item.action, FakeLive(busy=[os.path.join(again, "Cookies")]))
    opened = False
except dc.Skipped:
    opened = True
check("открыли между планом и удалением — отказ, ничего не удалено",
      opened and os.path.exists(os.path.join(again, "Cache/Cache_Data/index")))

# --- 4. остатки автообновлений -------------------------------------------------
CACHES = os.path.join(HOME, "Library/Caches")
ship = os.path.join(CACHES, "com.vendor.app.ShipIt")
make(os.path.join(ship, "update.abc/App.zip"), 30 * MB)
upd = os.path.join(CACHES, "notes-updater")
make(os.path.join(upd, "pending/update.zip"), 30 * MB)
age_tree(ship, time.time() - 3 * DAY)
age_tree(upd, time.time() - 3 * DAY)
got = {i.key for i in dc.sweep_updater_leftovers(ctx())}
check("ShipIt и *-updater без изменений 2+ дня — safe", got == {ship, upd})
check("идёт установка (ShipIt запущен) — ждём",
      not list(dc.sweep_updater_leftovers(ctx(FakeLive(procs=["/x/ShipIt.app/Contents/MacOS/ShipIt"])))))
age_tree(upd, time.time() - 3600)
check("обновление скачано час назад — ждём", {i.key for i in dc.sweep_updater_leftovers(ctx())} == {ship})
item = next(i for i in dc.sweep_updater_leftovers(ctx()) if i.key == ship)
real_delete(item.action)
check("остаток автообновления удалён", not os.path.exists(ship))

# --- 5. старые логи -------------------------------------------------------------
LOGS = os.path.join(HOME, "Library/Logs")
make(os.path.join(LOGS, "Vendor/app.log"), 15 * MB, OLD)
make(os.path.join(LOGS, "Vendor/app.log.1"), 5 * MB, OLD)
make(os.path.join(LOGS, "DiagnosticReports/App-2026.ips"), 2 * MB, OLD)
make(os.path.join(LOGS, "Vendor/today.log"), 5 * MB)
make(os.path.join(LOGS, "Vendor/settings.json"), 5 * MB, OLD)
make(os.path.join(LOGS, "diskcare-scheduled.log"), 5 * MB, OLD)
make(os.path.join(LOGS, "diskcare-removed.jsonl"), MB, OLD)
items = list(dc.sweep_old_logs(ctx()))
check("старые логи — один пункт", len(items) == 1 and items[0].tier == "safe")
real_delete(items[0].action)
check("старые .log / .log.1 / .ips удалены", not any(os.path.exists(os.path.join(LOGS, p)) for p in
                                                     ("Vendor/app.log", "Vendor/app.log.1",
                                                      "DiagnosticReports/App-2026.ips")))
check("свежий лог, не-лог и свои журналы остались",
      all(os.path.exists(os.path.join(LOGS, p)) for p in
          ("Vendor/today.log", "Vendor/settings.json", "diskcare-scheduled.log", "diskcare-removed.jsonl")))

# --- 6. прошивки и символы устройств ----------------------------------------------
ipsw = os.path.join(HOME, "Library/iTunes/iPhone Software Updates/iPhone_18.0_Restore.ipsw")
make(ipsw, 3 * MB, OLD)
new_ipsw = os.path.join(HOME, "Library/iTunes/iPad Software Updates/iPad_18.1_Restore.ipsw")
make(new_ipsw, 3 * MB)
ws = os.path.join(HOME, "Library/Developer/Xcode/watchOS DeviceSupport")
for k, v in enumerate(("Watch 9.0", "Watch 10.0", "Watch 11.0")):
    make(os.path.join(ws, v, "Symbols/x"), MB)
    age_tree(os.path.join(ws, v), time.time() - (10 - k) * DAY)
keys = {i.key for i in dc.sweep_firmware(ctx())}
check("старая прошивка — да, свежая — нет", ipsw in keys and new_ipsw not in keys)
check("watchOS: две свежие версии символов остаются", keys - {ipsw} == {os.path.join(ws, "Watch 9.0")})

# --- 7. установщики в Загрузках (с согласия, только по действию человека) ----------
DL = os.path.join(HOME, "Downloads")
make(os.path.join(DL, "Tool-1.2.dmg"), 25 * MB, OLD)
make(os.path.join(DL, "Fresh.pkg"), 25 * MB)
make(os.path.join(DL, "contract.pdf"), 25 * MB, OLD)
make(os.path.join(DL, "small.zip"), MB, OLD)
os.makedirs(os.path.join(DL, "Unpacked.zip"))
os.utime(os.path.join(DL, "Unpacked.zip"), (OLD, OLD))
items = list(dc.sweep_downloads_ask(ctx()))
check("только старый крупный установщик, с согласия",
      [os.path.basename(i.key) for i in items] == ["Tool-1.2.dmg"] and items[0].tier == "ask"
      and items[0].target == items[0].key)
check("образ подключён / открыт — не предлагаем",
      not list(dc.sweep_downloads_ask(ctx(FakeLive(busy=[os.path.join(DL, "Tool-1.2.dmg")])))))
flags = {n: f for n, _t, _f, f in dc.SWEEPS}
check("Загрузки и бэкапы помечены tcc", "tcc" in flags["downloads_ask"] and "tcc" in flags["iphone_backups_ask"])
check("tcc — только по действию человека", dc.TCC_OK_MODES == {"app", "plan", "clean", "audit"})
check("tcc-уборки не в фоновых вопросах", not ({"downloads_ask", "iphone_backups_ask"} & dc.ASK_SWEEPS))


class LiveOK(FakeLive):
    pass


def collected(mode):
    c = SimpleNamespace(live=LiveOK(), now=time.time(), skipped=[], failed=[], mode=mode, emergency=False,
                        deadline=None, deep=True, ask=True, out_of_time=lambda: False)
    with patch.object(dc, "save_probes", lambda: None):
        return {i.sweep for i in dc.collect(c, only={"downloads_ask"}, quiet=True)}


check("collect: в фоне (watch / decide-scan / scheduled) Загрузки не читаются",
      all(collected(m) == set() for m in ("watch", "decide-scan", "scheduled", "warm")))
check("collect: по кнопке — читаются", collected("app") == {"downloads_ask"})

# --- 8. бэкапы устройств (с согласия) --------------------------------------------
BK = os.path.join(HOME, "Library/Application Support/MobileSync/Backup")


def backup(udid, days):
    root = os.path.join(BK, udid)
    make(os.path.join(root, "Manifest.db"), MB)
    with open(os.path.join(root, "Info.plist"), "wb") as fh:
        plistlib.dump({"Device Name": "iPhone " + udid[:2],
                       "Last Backup Date": dt.datetime.now() - dt.timedelta(days=days)}, fh)
    return root


old_bk, new_bk = backup("aa11", 400), backup("bb22", 20)
items = list(dc.sweep_iphone_backups_ask(ctx()))
check("бэкап старше полугода — с согласия; свежий — нет",
      [i.key for i in items] == [old_bk] and items[0].tier == "ask" and "iPhone aa" in items[0].desc)
check("идёт резервное копирование — не предлагаем",
      not list(dc.sweep_iphone_backups_ask(ctx(FakeLive(procs=["/x/AppleMobileBackup"])))))

# --- 9. модели ИИ (с согласия) и движки prisma (safe) -------------------------------
HF = os.path.join(HOME, ".cache/huggingface/hub")
m_old = os.path.join(HF, "models--org--big-model")
make(os.path.join(m_old, "blobs/abc"), 5 * MB, OLD)
age_tree(m_old)
m_new = os.path.join(HF, "models--org--fresh")
make(os.path.join(m_new, "blobs/def"), 5 * MB)
make(os.path.join(HF, "..", "token"), 10)
with patch.object(dc, "MODEL_MIN", MB):
    items = list(dc.sweep_ai_models_ask(ctx()))
    check("старая модель HF — с согласия, свежая — нет",
          [i.key for i in items] == [m_old] and items[0].tier == "ask" and "org/big-model" in items[0].desc)
    check("модель загружена (lsof видит blob) — не предлагаем",
          not list(dc.sweep_ai_models_ask(ctx(FakeLive(busy=[os.path.join(m_old, "blobs/abc")])))))
check("токен Hugging Face не разрешён", not dc.permitted(os.path.join(HOME, ".cache/huggingface/token")))

PR = os.path.join(HOME, ".cache/prisma/master")
for k, h in enumerate(("aaa", "bbb", "ccc")):
    make(os.path.join(PR, h, "darwin-arm64/libquery_engine.dylib.node"), 25 * MB)
    age_tree(os.path.join(PR, h), time.time() - (30 - k) * DAY)
keys = {i.key for i in dc.prisma_items(ctx())}
check("prisma: свежий движок остаётся, старые — safe",
      keys == {os.path.join(PR, "aaa"), os.path.join(PR, "bbb")})

# --- 9b. журналы симуляторов (sim_logs, safe) -------------------------------------
DEV = os.path.join(HOME, "Library/Developer/CoreSimulator/Devices")
U1, U2 = "11111111-AAAA-4BBB-8CCC-000000000001", "22222222-AAAA-4BBB-8CCC-000000000002"
dev1, dev2 = os.path.join(DEV, U1), os.path.join(DEV, U2)
diag1, diag2 = os.path.join(dev1, "data/var/db/diagnostics"), os.path.join(dev2, "data/var/db/diagnostics")
os.makedirs(dev1)
with open(os.path.join(dev1, "device.plist"), "wb") as fh:
    plistlib.dump({"name": "iPhone 17 Pro", "UDID": U1}, fh)
HOUR_AGO = time.time() - 2 * HOUR
old_logs = [os.path.join(diag1, "Persist", f"000000000000000{k}.tracev3") for k in range(3)]
for f in old_logs:
    make(f, MB, HOUR_AGO)
special = os.path.join(diag1, "Special/0000000000000009.tracev3")
make(special, MB, HOUR_AGO)
held_log = os.path.join(diag1, "Persist/00000000000000aa.tracev3")
make(held_log, MB, HOUR_AGO)                                      # открыт logd симулятора
fresh_log = os.path.join(diag1, "Persist/00000000000000ff.tracev3")
make(fresh_log, MB, time.time() - 20 * 60)                       # моложе часа
timesync = os.path.join(diag1, "timesync/0000000000000001.timesync")
make(timesync, MB, HOUR_AGO)
outside = os.path.join(dev1, "data/Library/Logs/app.tracev3")
make(outside, MB, HOUR_AGO)
small = os.path.join(diag2, "Persist/0000000000000001.tracev3")
make(small, 64 * 1024, HOUR_AGO)
calls = []


def fake_lsof(held=(), fail=False):
    def f(directory, **_kw):
        calls.append(directory)
        return None if fail else {os.path.realpath(h) for h in held if h.startswith(directory + "/")}
    return f


with patch.object(dc, "SIM_DEVICES", DEV), patch.object(dc, "SIM_LOG_MIN", 2 * MB), \
        patch.object(dc, "open_files_under", fake_lsof([held_log])):
    items = list(dc.sweep_sim_logs(ctx()))
    check("sim_logs: один пункт на устройство с журналами, мелкое устройство пропущено",
          [i.key for i in items] == [diag1] and items[0].tier == "safe" and items[0].sweep == "sim_logs")
    check("sim_logs: lsof +D — один вызов на устройство, не на файл", sorted(calls) == sorted([diag1, diag2]))
    check("sim_logs: в описании имя устройства и число файлов",
          "iPhone 17 Pro" in items[0].desc and "4 файлов" in items[0].desc)
    check("sim_logs: размер — сумма старых закрытых .tracev3", items[0].size == sum(
        os.lstat(f).st_blocks * 512 for f in old_logs + [special]))
    check("sim_logs: занятые по общему снимку lsof не предлагаются",
          not list(dc.sweep_sim_logs(ctx(FakeLive(busy=old_logs + [special])))))
    later = os.path.join(diag1, "Persist/0000000000000001.tracev3")   # открыли уже после плана
    with patch.object(dc, "open_files_under", fake_lsof([held_log, later])):
        result = real_delete(items[0].action)
    check("sim_logs: удалены старые закрытые журналы",
          not any(os.path.exists(f) for f in (old_logs[0], old_logs[2], special)))
    check("sim_logs: файл, открытый между планом и удалением, остался", os.path.exists(later))
    check("sim_logs: открытый, свежий, .timesync и всё вне diagnostics — на месте",
          all(os.path.exists(f) for f in (held_log, fresh_log, timesync, outside, small)))
    check("sim_logs: устройство и его device.plist не тронуты",
          os.path.isdir(dev1) and os.path.exists(os.path.join(dev1, "device.plist")) and os.path.isdir(diag1))
    check("sim_logs: итог пункта считает только удалённое", result.removed == 3)
    calls.clear()
    with patch.object(dc, "open_files_under", fake_lsof(fail=True)):
        c = ctx()
        check("sim_logs: lsof не ответил — ничего не предлагаем", not list(dc.sweep_sim_logs(c)) and c.skipped)
check("sim_logs: устройство целиком и каталог diagnostics не разрешены",
      not dc.permitted(dev1) and not dc.permitted(diag1) and not dc.permitted(timesync)
      and not dc.permitted(outside))
check("sim_logs: /Library/Developer/CoreSimulator/Caches вне разрешённого",
      not dc.permitted("/Library/Developer/CoreSimulator/Caches/dyld/x.tracev3"))

# open_files_under: разбор ответа lsof и настоящий lsof на временной папке
R = SimpleNamespace
check("lsof: код 1 без вывода и без ошибки — ничего не открыто",
      dc.open_files_under("/x", runner=lambda: R(returncode=1, stdout="", stderr="")) == set())
check("lsof: код 1 с ошибкой и без вывода — нет ответа",
      dc.open_files_under("/x", runner=lambda: R(returncode=1, stdout="", stderr="lsof: status error")) is None)
check("lsof: неожиданный код — нет ответа",
      dc.open_files_under("/x", runner=lambda: R(returncode=2, stdout="p1\nn/x/a", stderr="")) is None)
check("lsof: код 1 с выводом — снимок годится",
      dc.open_files_under("/x", runner=lambda: R(returncode=1, stdout="p1\nfcwd\nn/x\nf3\nn/x/a.tracev3\n",
                                                   stderr="")) == {"/x", "/x/a.tracev3"})
live_dir = os.path.join(box, "lsof-live")
make(os.path.join(live_dir, "Persist/held.tracev3"), 10)
with open(os.path.join(live_dir, "Persist/held.tracev3"), "rb") as _held_fh:
    got = dc.open_files_under(live_dir)
    check("lsof +D: настоящий lsof видит открытый файл",
          got is not None and os.path.join(live_dir, "Persist/held.tracev3") in got)

# --- 10. сообщения не просят закрыть программу --------------------------------------
src = open(dc.__file__, encoding="utf-8").read()
check("движок больше не пишет «сначала закройте приложение»", "сначала закройте приложение" not in src)

shutil.rmtree(box, ignore_errors=True)
sys.exit(check.done())
