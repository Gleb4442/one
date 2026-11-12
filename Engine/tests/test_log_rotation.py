"""Verify that every deletion journal writer uses bounded, serialized storage."""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
with tempfile.TemporaryDirectory(prefix="diskpulse-log-") as root:
    os.environ["DISKCARE_STATE_DIR"] = root
    import diskcare as dc

    dc.REMOVED_LOG = os.path.join(root, "removed.jsonl")
    writers = (
        lambda: dc.journal_pressure("held", {"orig": root, "kind": "build"}, "test"),
        lambda: dc.journal_note({"sweep": "test", "bytes": 1, "short": "example"}, "kept"),
        lambda: dc.journal_memory("test", "test", "ask", "test", 1, "example", False),
        lambda: dc._space_journal({"title": "test", "kind": "test"}, 1, True, ""),
    )
    for write in writers:
        old = json.dumps({"padding": "x" * (4 * dc.MB + 1)}) + "\n"
        with open(dc.REMOVED_LOG, "w") as f:
            f.write(old)
        write()
        with open(dc.REMOVED_LOG + ".1") as f:
            assert f.read() == old
        with open(dc.REMOVED_LOG) as f:
            assert len(f.readlines()) == 1
        assert os.path.getsize(dc.REMOVED_LOG) < 4096
print("ALL OK: deletion writers rotate without losing the previous file")
