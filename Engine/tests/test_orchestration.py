"""Regression cases for disk orchestration, isolated from machine state."""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if os.environ.get("ORCHESTRATION_ENGINE_DIR"):
    sys.path.insert(0, os.environ["ORCHESTRATION_ENGINE_DIR"])
STATE = tempfile.TemporaryDirectory(prefix="orchestration-")
os.environ["DISKCARE_STATE_DIR"] = STATE.name
os.environ["DISKCARE_REMOVED_LOG"] = os.path.join(STATE.name, "removed.jsonl")
os.environ["DISKCARE_NO_THROTTLE"] = "1"
import arm
import diskcare as dc
import pressure


class OrchestrationTests(unittest.TestCase):
    def setUp(self):
        self.cfg = arm.default_config()
        self.now = time.time()
        self.lease = {"id": "managed", "pool": "compile", "need": 3 * arm.GB,
                      "started": self.now, "alive": True, "child_pid": 101,
                      "child_start": "verified", "source": "run"}
        self.rows = [(101, 1, 10, "/usr/bin/swift-build"),
                     (102, 101, 9, "/usr/bin/swift-build"),
                     (202, 1, 10, "/usr/bin/swift-build")]

    def test_external_survives_managed_exclusion(self):
        obs = arm.observe(self.rows, [101])
        with patch.object(arm, "leases", return_value=[self.lease]):
            _, total = arm.reserves(self.cfg, self.now, obs)
            ticket = {"id": "new", "pool": "compile", "need": 3 * arm.GB}
            gate = arm.disk_gate(self.cfg, ticket, [ticket], obs, self.now, free=14 * arm.GB)
        self.assertEqual(total, 4.5 * arm.GB)
        self.assertEqual(gate["light"], arm.RED)

    def test_unfiltered_and_cached_observation_matches_tree(self):
        obs = arm.observe(self.rows)
        # Exercise the serialized cache contract as well as live observations.
        for candidate in [obs, arm.ObservedPools(json.loads(json.dumps(obs)),
                                                obs.parents, obs.labels)]:
            with patch.object(arm, "leases", return_value=[self.lease]), \
                 patch.object(dc, "proc_start", return_value="verified"):
                _, total = arm.reserves(self.cfg, self.now, candidate)
            self.assertEqual(total, 4.5 * arm.GB)

    def test_reused_pid_is_not_covered(self):
        with patch.object(arm, "leases", return_value=[self.lease]), \
             patch.object(dc, "proc_start", return_value="different"):
            _, total = arm.reserves(self.cfg, self.now, arm.observe(self.rows))
        self.assertEqual(total, 6 * arm.GB)

    def test_hook_does_not_cover_another_agents_build(self):
        hook = dict(self.lease, expires=self.now + 45, agent_pid=50,
                    agent_start="verified", label="swift build")
        rows = [(50, 1, 100, "/usr/bin/agent"),
                (101, 50, 10, "/usr/bin/swift-build"),
                (202, 1, 10, "/usr/bin/swift-build")]
        with patch.object(arm, "leases", return_value=[hook]), \
             patch.object(arm, "_holder_alive", return_value=True), \
             patch.object(dc, "proc_start", return_value="verified"):
            _, total = arm.reserves(self.cfg, self.now, arm.observe(rows))
        self.assertEqual(total, 4.5 * arm.GB)

    def test_shadow_crisis_does_not_suppress_queue_cleanup(self):
        daemon = pressure.Daemon(dc, mono=lambda: 1000)
        daemon.scenario.active = True
        daemon._clear = Mock(return_value="cleared")
        demand = {"queue_id": "head", "target": 12 * arm.GB}
        with patch.object(pressure, "crisis_mode", return_value="shadow"), \
             patch.object(arm, "queue_mode", return_value="on"), \
             patch.object(arm, "load_config", return_value=self.cfg), \
             patch.object(arm, "clear_demand", return_value=demand):
            self.assertEqual(daemon.clear_tick(4 * arm.GB, pressure.CRISIS,
                                              self.now, inline=True), "cleared")
        daemon._clear.assert_called_once()

    def test_real_crisis_keeps_single_executor(self):
        daemon = pressure.Daemon(dc)
        daemon.scenario.active = True
        daemon._clear = Mock()
        with patch.object(pressure, "crisis_mode", return_value="on"):
            daemon.clear_tick(4 * arm.GB, pressure.CRISIS, self.now, inline=True)
        daemon._clear.assert_not_called()


if __name__ == "__main__":
    unittest.main()
