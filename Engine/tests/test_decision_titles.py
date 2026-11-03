#!/usr/bin/env python3
"""Decision labels use only the owning session, without touching deletion rules."""
import json
import os
import sys
import tempfile
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _engine import load, Checks

dc = load()
check = Checks()
box = os.path.realpath(tempfile.mkdtemp(prefix="diskpulse-titles-"))
sid = "12345678-abcd-1234-abcd-123456789abc"
project = os.path.join(box, "project")
os.makedirs(project)
transcript = os.path.join(project, sid + ".jsonl")

def write(*entries):
    with open(transcript, "w") as f:
        for entry in entries:
            f.write(json.dumps(entry) + "\n")

job = {"sessions": {sid}, "name": "Background task", "intent": "Initial request"}
with patch.object(dc, "CLAUDE_PROJECTS", box), patch.object(dc, "remove", side_effect=AssertionError("must not delete")):
    write({"type": "ai-title", "aiTitle": "Search improvements"},
          {"type": "custom-title", "customTitle": "Fix search results"})
    check("Claude Agents name wins over a different transcript title", dc.job_session_title(job) == "Background task")
    check("explicit transcript title is fallback", dc.job_session_title({"sessions": {sid}}) == "Fix search results")
    write({"type": "ai-title", "aiTitle": "Search improvements"})
    check("automatic session title is supported", dc.job_session_title({"sessions": {sid}}) == "Search improvements")
    write({"type": "user", "message": {"content": "Improve search"}})
    check("job name when no session title", dc.job_session_title(job) == "Background task")
    check("request fallback", dc.job_session_title({"sessions": {sid}}) == "Improve search")
    check("does not borrow another session title", dc.job_session_title({"sessions": {"abcdefab"}}) == "")
    write({"type": "custom-title", "customTitle": "token=supersecret Fix search"})
    check("secrets are masked", "supersecret" not in dc.job_session_title({"sessions": {sid}}))
    write({"type": "custom-title", "customTitle": "x" * 300})
    check("long titles are bounded", len(dc.job_session_title({"sessions": {sid}})) <= 121)
    check("missing metadata stays compatible", dc.job_session_title({}) == "")

# Exercise propagation into the persisted decision, preserving its identity.
path = os.path.join(box, "cache")
os.mkdir(path)
it = dc.Item("jobs_cache_ask", "ask", "cache", dc.GB, lambda: None,
             target=path, meta={"job": "fixture", "state": "blocked", "idle_s": 10800}, key=path)
class Ctx:
    jobs = {"fixture": job}
def collect(*a, **k):
    dc.MEASURED_IDENTITIES[path] = (1, 2, 3)
    return [it]
with patch.object(dc, "collect", side_effect=collect), patch.object(dc, "job_session_title", return_value="Fix search results"):
    first = dc.scan_decisions(dc.GB, ctx=Ctx())[0]
    dc.scan_decisions(dc.GB, ctx=Ctx())
    refreshed = dc.load_decisions()["pending"][0]
    check("title is persisted for notification UI", refreshed["session_title"] == "Fix search results")
    check("decision id and guards unchanged", refreshed["id"] == first["id"] and refreshed["identity"] == [1, 2, 3])
sys.exit(check.done())
