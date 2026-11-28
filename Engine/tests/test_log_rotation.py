"""Verify that every deletion and queue journal writer uses bounded, serialized storage."""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
with tempfile.TemporaryDirectory(prefix="diskpulse-log-") as root:
    os.environ["DISKCARE_STATE_DIR"] = root
    import arm
    import diskcare as dc

    assert dc.JSON_LOG_MAX == 1 * dc.MB
    assert arm.QUEUE_LOG_MAX == 1 * 1024 * 1024

    dc.REMOVED_LOG = os.path.join(root, "removed.jsonl")
    writers = (
        lambda: dc.journal_pressure("held", {"orig": root, "kind": "build"}, "test"),
        lambda: dc.journal_note({"sweep": "test", "bytes": 1, "short": "example"}, "kept"),
        lambda: dc.journal_memory("test", "test", "ask", "test", 1, "example", False),
        lambda: dc._space_journal({"title": "test", "kind": "test"}, 1, True, ""),
    )
    for write in writers:
        old = json.dumps({"padding": "x" * (dc.JSON_LOG_MAX + 1)}) + "\n"
        with open(dc.REMOVED_LOG, "w") as f:
            f.write(old)
        write()
        with open(dc.REMOVED_LOG + ".1") as f:
            assert f.read() == old
        with open(dc.REMOVED_LOG) as f:
            assert len(f.readlines()) == 1
        assert os.path.getsize(dc.REMOVED_LOG) < 4096

    arm.QUEUE_LOG = os.path.join(root, "queue.jsonl")
    old_queue = json.dumps({"padding": "y" * (arm.QUEUE_LOG_MAX + 1)}) + "\n"
    with open(arm.QUEUE_LOG, "w") as f:
        f.write(old_queue)
    arm.queue_log({"event": "test"})
    with open(arm.QUEUE_LOG + ".1") as f:
        assert f.read() == old_queue
    with open(arm.QUEUE_LOG) as f:
        assert len(f.readlines()) == 1
    assert os.path.getsize(arm.QUEUE_LOG) < 4096
print("ALL OK: deletion and queue writers rotate at 1 MB without losing the previous file")
