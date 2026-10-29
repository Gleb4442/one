# -*- coding: utf-8 -*-
"""Сессии по агентам: agent_id у каждой сессии, ничьи записи /private/tmp по
слову агента в имени, разговоры Antigravity (временные файлы — «кэш»; целиком —
только неактивный и не открытый разговор, только по согласию на сам объект),
`session --id all --agent X` чистит кэш (или удаляет целиком) только у сессий
этого агента, сводка agents в sessions.json.

Песочница: HOME и /private/tmp подменены на папки во $TMPDIR до загрузки
движка; часы сдвинуты на 3 дня вперёд (patch time.time), так фикстуры выглядят
нетронутыми трое суток.
"""
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _engine
from _engine import Checks

check = Checks()
probe = _engine.load()
box = os.path.realpath(tempfile.mkdtemp(prefix="diskcare-agents-", dir=probe.TMPDIR))
HOME = os.path.join(box, "home")
SHARED = os.path.join(box, "tmp")
os.makedirs(HOME)
os.makedirs(SHARED)
_saved = {k: os.environ.get(k) for k in ("HOME", "DISKCARE_SHARED_TMP", "DISKCARE_REMOVED_LOG")}
os.environ.update(HOME=HOME, DISKCARE_SHARED_TMP=SHARED, DISKCARE_REMOVED_LOG=os.path.join(box, "removed.jsonl"))
try:
    dc = _engine.load()
finally:
    for k, v in _saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
assert dc.HOME == HOME and dc.SHARED_TMP == SHARED, (dc.HOME, dc.SHARED_TMP)
dc.notify = lambda *a, **k: None
dc.SESSION_SHOW_MIN = 0
dc.TMP_SESSION_MIN = 0
DAY = dc.DAY
LATER = time.time() + 3 * DAY


def write(path, data="x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write(data)


def scan():
    with patch("time.time", lambda: LATER):
        dc.reset_probes()
        sessions, sc = dc.scan_sessions(budget=300)
        data = dc.write_sessions(sessions, sc, [])
    return sessions, data


try:
    # --- Ничьи записи /private/tmp: агент по слову в имени -------------------------
    check("tmp_agent: word of an agent in the name",
          dc.tmp_agent("codex-build-42") == "codex" and dc.tmp_agent("x_claude") == "claude"
          and dc.tmp_agent("Gemini.cache") == "gemini" and dc.tmp_agent("hermes") == "hermes")
    check("tmp_agent: no agent inside other words", dc.tmp_agent("acodexy") == "" and dc.tmp_agent("myclaudes") == ""
          and dc.tmp_agent("build-output") == "")
    write(os.path.join(SHARED, "codex-scratch", "out.txt"), "a" * 5000)
    write(os.path.join(SHARED, "plain-scratch", "out.txt"), "b" * 5000)

    # --- Antigravity: разговор = conversations/<id>.db + brain/<id> ----------------
    AG = os.path.join(HOME, ".gemini", "antigravity")
    c1 = "11111111-2222-4333-8444-555555555555"
    c2 = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
    write(os.path.join(AG, "conversations", c1 + ".db"), "c" * 8000)
    write(os.path.join(AG, "conversations", c1 + ".db-wal"), "w")          # не часть сессии
    write(os.path.join(AG, "brain", c1, "plan.md"), "# plan\n")
    write(os.path.join(AG, "conversations", c2 + ".pb"), "p" * 3000)
    write(os.path.join(AG, "annotations", c2 + ".pbtxt"), "note")
    write(os.path.join(AG, "annotations", "not-a-uuid.pbtxt"), "note")
    write(os.path.join(AG, "conversations", "not-a-uuid.db"), "z")
    # c3: есть временные файлы (снимки DOM/кадры браузера, скриншоты кликов)
    c3 = "33333333-4444-4555-8666-777777777777"
    B3 = os.path.join(AG, "brain", c3)
    write(os.path.join(AG, "conversations", c3 + ".db"), "d" * 4000)
    write(os.path.join(B3, ".system_generated", "messages", "m.json"), "{}")
    write(os.path.join(B3, ".system_generated", "logs", "transcript.jsonl"), "{}\n")
    write(os.path.join(B3, ".tempmediaStorage", "dom_1.txt"), "t" * 6000)
    write(os.path.join(B3, ".tempmediaStorage", "media_1.png"), "i" * 6000)
    write(os.path.join(B3, ".system_generated", "click_feedback", "click_1.png"), "k" * 2000)
    TEMP3 = [os.path.join(B3, ".tempmediaStorage"), os.path.join(B3, ".system_generated", "click_feedback")]
    # c4: .tempmediaStorage — ссылка наружу: не часть сессии и не удаляется
    c4 = "44444444-4444-4555-8666-777777777777"
    outside = os.path.join(box, "outside")
    write(os.path.join(outside, "keep.txt"), "o" * 3000)
    write(os.path.join(AG, "conversations", c4 + ".db"), "e" * 3000)
    os.makedirs(os.path.join(AG, "brain", c4))
    os.symlink(outside, os.path.join(AG, "brain", c4, ".tempmediaStorage"))
    con = sqlite3.connect(os.path.join(AG, "conversation_summaries.db"))
    con.execute("create table conversation_summaries (conversation_id text primary key, title text, preview text, "
                "workspace_uris text, last_modified_time datetime)")
    con.execute("insert into conversation_summaries values (?, '', 'Landing redesign', ?, '2000-01-01 00:00:00+00:00')",
                (c1, json.dumps(["file:///Users/me/Developer/my%20site"])))
    con.commit()
    con.close()

    sessions, data = scan()
    by_kind = {}
    for s in sessions:
        by_kind.setdefault(s["kind"], []).append(s)
    ag = {s["conversation"]: s for s in by_kind.get("antigravity", [])}
    check("antigravity: conversations found, junk names ignored", sorted(ag) == sorted([c1, c2, c3, c4]))
    a1 = ag.get(c1) or {}
    check("antigravity: title and project from summaries (read-only)",
          a1.get("name") == "Landing redesign" and a1.get("project") == "my site")
    check("antigravity: parts are the conversation file and brain dir, no -wal",
          sorted(p["path"] for p in a1.get("parts", [])) == sorted([
              os.path.join(AG, "conversations", c1 + ".db"), os.path.join(AG, "brain", c1)]))
    check("antigravity open (-wal): offered, but never whole",
          a1.get("listed") and a1.get("inactive") and not a1.get("view_only")
          and not a1.get("can_cache") and not a1.get("can_whole") and a1.get("freeable") == 0
          and any(b["code"] == "ag_open" for b in a1.get("blockers", []))
          and a1.get("agent_id") == "antigravity")
    a2 = ag.get(c2) or {}
    check("antigravity: annotation is part of the conversation",
          os.path.join(AG, "annotations", c2 + ".pbtxt") in a2.get("paths", []))
    check("antigravity closed conversation: whole offered",
          a2.get("offered") and a2.get("can_whole") and a2.get("freeable") == a2.get("whole_bytes") > 0)
    a3 = ag.get(c3) or {}
    caches3 = sorted(p["path"] for p in a3.get("parts", []) if p["cat"] == "cache")
    check("antigravity temp: exactly .tempmediaStorage and click_feedback, as temp",
          caches3 == sorted(TEMP3) and all(p["copy"] == "temp" for p in a3["parts"] if p["cat"] == "cache"))
    check("antigravity temp: cache and whole both possible",
          a3.get("offered") and a3.get("can_cache") and a3.get("can_whole") and not a3.get("view_only")
          and a3.get("freeable") == a3.get("whole_bytes") > a3.get("cache_bytes") > 0)
    check("antigravity whole items: conversation file and brain dir",
          sorted(i.target for i in dc.session_items(a3, "whole")) == sorted([
              os.path.join(AG, "conversations", c3 + ".db"), B3]))
    a4 = ag.get(c4) or {}
    check("antigravity temp: symlinked temp dir is not a part",
          not any(p["cat"] == "cache" for p in a4.get("parts", [])) and a4.get("can_whole"))
    # Белый список: временные каталоги — всегда; разговор целиком — только по согласию.
    check("gemini: temp dirs permitted by both keys",
          all(dc.permitted(p) and dc.second_key(p) for p in TEMP3))
    closed = [dc.GEMINI_HOME, AG, os.path.join(AG, "brain"), B3, os.path.join(B3, ".system_generated"),
              os.path.join(B3, ".system_generated", "logs"), os.path.join(B3, ".system_generated", "messages"),
              os.path.join(B3, ".tempmediaStorage", "dom_1.txt"), os.path.join(AG, "conversations", c3 + ".db"),
              os.path.join(AG, "conversation_summaries.db"), os.path.join(AG, "annotations", c2 + ".pbtxt"),
              os.path.join(AG, "brain", "not-a-uuid", ".tempmediaStorage")]
    check("gemini: everything else refused by the whitelist key", not any(dc.permitted(p) for p in closed))
    check("gemini: everything else refused by the independent key", not any(dc.second_key(p) for p in closed))
    conv3 = os.path.join(AG, "conversations", c3 + ".db")
    dc.APPROVED_IDENTITIES = {dc.canonical(conv3): tuple(dc._ident(conv3))}
    try:
        check("gemini whole: approved object open by both keys", dc.permitted(conv3) and dc.second_key(conv3))
        others = [B3, os.path.join(AG, "conversations", c2 + ".pb"), os.path.join(AG, "conversation_summaries.db"),
                  os.path.join(AG, "conversations"), os.path.join(AG, "annotations", "not-a-uuid.pbtxt")]
        check("gemini whole: not approved stays closed (whitelist key)", not any(dc.permitted(p) for p in others))
        check("gemini whole: not approved stays closed (independent key)", not any(dc.second_key(p) for p in others))
    finally:
        dc.APPROVED_IDENTITIES = None
    # Ссылка на месте временного каталога: удалить можно только саму ссылку, не то, куда она ведёт.
    check("gemini: nothing behind a symlinked temp dir", not any(
        dc.permitted(p) and dc.second_key(p) for p in (os.path.join(AG, "brain", c4, ".tempmediaStorage", "keep.txt"),)))
    tmps = {s["name"]: s for s in by_kind.get("tmp", [])}
    check("tmp: owner agent from the name, unknown stays unowned",
          tmps.get("codex-scratch", {}).get("agent_id") == "codex"
          and tmps.get("plain-scratch", {}).get("agent_id") == ""
          and tmps.get("codex-scratch", {}).get("agent") == "")       # подпись «ничья» не меняется
    agents = {g["id"]: g for g in data["agents"]}
    check("sessions.json: per-agent summary", set(agents) == {"antigravity", "codex", ""}
          and agents["antigravity"]["listed"] == 4
          and agents["antigravity"]["freeable"] == a2["whole_bytes"] + a3["whole_bytes"] + a4["whole_bytes"]
          and agents["codex"]["name"] == "Codex" and data["agents"][-1]["id"] == "")
    lines = dc.sessions_lines(data)
    check("CLI: agent line, no view-only verdict", any(l.startswith("По агентам:") for l in lines)
          and not any("только просмотр" in l for l in lines))
    only = dc.sessions_lines(data, agent="antigravity")
    check("CLI --agent shows only that agent", "codex-scratch" not in "\n".join(only)
          and "Landing redesign" in "\n".join(only))

    # --- Открытый разговор: целиком — отказ, файлы целы; keep — можно -------------
    snapshot = [os.path.join(AG, "conversations", c1 + ".db"), os.path.join(AG, "brain", c1)]
    dc.DRY_RUN = False
    try:
        with patch("time.time", lambda: LATER):
            r = dc.session_action(a1["id"], "whole", a1["fingerprint"], approve=True)
        check("open conversation whole: not deleted", not r.get("ok") and not r.get("freed"))
        check("open conversation: files untouched", all(os.path.exists(p) for p in snapshot))

        # --- Antigravity: одним кликом — временные файлы ------------------------------
        data = dc._read_json(dc.SESSIONS_FILE, {})
        with patch("time.time", lambda: LATER):
            would = dc.session_action("all", "cache", data["scan_id"], dry_run=True, agent="antigravity")
        check("all --agent antigravity: only temp dirs of c3",
              sorted(w["path"] for w in would.get("would", [])) == sorted(dc.short(p) for p in TEMP3))
        with patch("time.time", lambda: LATER):
            r = dc.session_action("all", "cache", data["scan_id"], approve=True, agent="antigravity")
        check("antigravity cache: temp dirs gone", r.get("ok") and r.get("freed", 0) > 0
              and not any(os.path.exists(p) for p in TEMP3))
        check("antigravity cache: conversation, messages and logs kept",
              os.path.exists(os.path.join(AG, "conversations", c3 + ".db"))
              and os.path.exists(os.path.join(B3, ".system_generated", "messages", "m.json"))
              and os.path.exists(os.path.join(B3, ".system_generated", "logs", "transcript.jsonl"))
              and os.path.exists(os.path.join(outside, "keep.txt"))
              and os.path.exists(os.path.join(AG, "conversations", c1 + ".db")))
        after = {s["id"]: s for s in dc._read_json(dc.SESSIONS_FILE, {}).get("sessions", [])}
        check("antigravity cache: card still offered whole", (after.get(a3["id"]) or {}).get("can_whole") is True)

        # --- Все сессии агента целиком ------------------------------------------------
        data = dc._read_json(dc.SESSIONS_FILE, {})
        try:
            dc.session_action("all", "whole", data["scan_id"], approve=True)
            check("all whole without agent: refused", False)
        except dc.Refused:
            check("all whole without agent: refused", True)
        try:
            dc.session_action("all", "whole", "stale-scan", approve=True, agent="antigravity")
            check("all whole with a stale scan id: refused", False)
        except dc.Refused:
            check("all whole with a stale scan id: refused", True)
        with patch("time.time", lambda: LATER):
            would = dc.session_action("all", "whole", data["scan_id"], dry_run=True, agent="antigravity")
        gone = [os.path.join(AG, "conversations", c2 + ".pb"), os.path.join(AG, "annotations", c2 + ".pbtxt"),
                os.path.join(AG, "conversations", c3 + ".db"), B3,
                os.path.join(AG, "conversations", c4 + ".db"), os.path.join(AG, "brain", c4)]
        check("all whole --agent antigravity (dry): closed conversations only, not the open one",
              sorted(w["path"] for w in would.get("would", [])) == sorted(dc.short(p) for p in gone))
        check("all whole (dry): nothing removed", all(os.path.lexists(p) for p in gone))
        with patch("time.time", lambda: LATER):
            r = dc.session_action("all", "whole", data["scan_id"], approve=True, agent="antigravity")
        check("all whole --agent antigravity: conversations gone", r.get("ok") and r.get("removed") == 3
              and r.get("freed", 0) > 0 and not any(os.path.lexists(p) for p in gone))
        check("all whole: open conversation, summaries and symlink target kept",
              all(os.path.exists(p) for p in snapshot)
              and os.path.exists(os.path.join(AG, "conversation_summaries.db"))
              and os.path.exists(os.path.join(outside, "keep.txt"))
              and os.path.exists(os.path.join(AG, "annotations", "not-a-uuid.pbtxt")))
        check("all whole: manifest-only backups written", len(r.get("backups") or []) == 3)
        after = {s["id"]: s for s in dc._read_json(dc.SESSIONS_FILE, {}).get("sessions", [])}
        check("all whole: deleted cards gone, open one stays",
              a1["id"] in after and not any(x["id"] in after for x in (a2, a3, a4)))
        check("all whole: codex/unowned untouched",
              os.path.exists(os.path.join(SHARED, "codex-scratch")) and os.path.exists(os.path.join(SHARED, "plain-scratch")))
        with patch("time.time", lambda: LATER):
            r = dc.session_action(a1["id"], "keep", a1["fingerprint"], approve=True)
        after = {s["id"]: s for s in dc._read_json(dc.SESSIONS_FILE, {}).get("sessions", [])}
        check("keep: hidden from the list", r.get("ok") and not after[a1["id"]].get("listed"))

        # --- all + agent: кэш только у сессий этого агента ---------------------------
        data = dc._read_json(dc.SESSIONS_FILE, {})
        for s in data["sessions"]:
            if s["kind"] == "tmp":
                s["offered"] = s["can_cache"] = True
        dc._write_atomic(dc.SESSIONS_FILE, json.dumps(data))
        seen = []
        orig = dc.session_items
        dc.session_items = lambda s, action: (seen.append(s["name"]), [])[1]
        try:
            dc.session_action("all", "cache", data["scan_id"], dry_run=True, agent="codex")
            check("all --agent codex: only codex sessions", seen == ["codex-scratch"])
            seen.clear()
            dc.session_action("all", "cache", data["scan_id"], dry_run=True, agent="")
            check("all --agent '': only unowned sessions", seen == ["plain-scratch"])
            seen.clear()
            dc.session_action("all", "cache", data["scan_id"], dry_run=True)
            check("all without agent: both, never view-only", sorted(seen) == ["codex-scratch", "plain-scratch"])
        finally:
            dc.session_items = orig
    finally:
        dc.DRY_RUN = True
    check("selftest still clean", dc.safety_selftest() == [])
finally:
    shutil.rmtree(box, ignore_errors=True)

sys.exit(check.done())
