#!/usr/bin/python3
"""Executor link: runner socket requests, event sink and config.

    python3 tests/test_exec_link.py [Class]
"""
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.realpath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "routing"))
sys.path.insert(0, os.path.join(REPO, "executor"))
sys.path.insert(0, HERE)
from agentik_exec.config import ConfigError, ExecConfig, load_config  # noqa: E402
from agentik_exec.link import EventSink, LinkError, RunnerLink  # noqa: E402
from agentik_routing.protocol import BatchEnd, event_from_line  # noqa: E402
from fakes.fake_runner import FakeRunner  # noqa: E402


class LinkTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.tmp = Path(self._td.name)

    def test_requests_round_trip_through_fake_runner(self):
        with FakeRunner({"machine_state": {"servers": [], "hosts": []},
                         "budget": {"remaining_usd": 3.5, "bead_remaining_usd": 1.0}}) as fr:
            link = RunnerLink(fr.path)
            self.assertEqual(link.machine_state(), {"servers": [], "hosts": []})
            self.assertEqual(link.budget("bd-1")["remaining_usd"], 3.5)
            self.assertEqual([type(r).__name__ for r in fr.requests],
                             ["MachineStateReq", "BudgetReq"])

    def test_credentials_request_carries_fields(self):
        with FakeRunner({"credentials": {"token": "t"}}) as fr:
            self.assertEqual(RunnerLink(fr.path).credentials("bd-2", 3, "model"), {"token": "t"})
            r = fr.requests[0]
            self.assertEqual((r.bead, r.attempt, r.need), ("bd-2", 3, "model"))

    def test_refusal_and_missing_socket_raise_link_error(self):
        with FakeRunner({}, refuse={"credentials": "no such bead"}) as fr:
            with self.assertRaises(LinkError):
                RunnerLink(fr.path).credentials("bd-9", 1, "model")
        with self.assertRaises(LinkError):
            RunnerLink(Path("/nonexistent/sock")).machine_state()

    def test_stopped_runner_refuses_new_connections(self):
        with FakeRunner({"machine_state": {}}) as fr:
            fr.stop()
            with self.assertRaises(LinkError):
                RunnerLink(fr.path).machine_state()

    def test_timeout_raises_link_error(self):
        with FakeRunner({}, stall=True) as fr:
            with self.assertRaises(LinkError):
                RunnerLink(fr.path, timeout=0.2).machine_state()

    def test_event_sink_writes_one_line_per_event_from_threads(self):
        buf = io.StringIO()
        sink = EventSink(buf)
        ts = [threading.Thread(target=sink.emit, args=(BatchEnd(str(i)),)) for i in range(20)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        lines = buf.getvalue().splitlines()
        self.assertEqual(len(lines), 20)
        self.assertTrue(all(isinstance(event_from_line(l), BatchEnd) for l in lines))

    def test_config_rejects_unknown_keys_and_reads_swap(self):
        p = self.tmp / "c.json"
        p.write_text(json.dumps({"swap": {"http://127.0.0.1:8010/v1": ["/x/swap.sh", "{model}"]}}))
        self.assertEqual(load_config(p).swap["http://127.0.0.1:8010/v1"], ("/x/swap.sh", "{model}"))
        p.write_text(json.dumps({"bogus": 1}))
        with self.assertRaises(ConfigError):
            load_config(p)

    def test_config_defaults_and_env(self):
        old = os.environ.pop("AGENTIK_EXEC_CONFIG", None)
        self.addCleanup(lambda: old is None or os.environ.__setitem__("AGENTIK_EXEC_CONFIG", old))
        c = load_config(None)
        self.assertEqual((c.opencode, c.codex, c.codex_home), ("opencode", "codex", None))
        self.assertEqual(c.lock_dir, Path.home() / ".local/state/agentik/locks")
        self.assertEqual(c.log_dir, Path.home() / ".local/state/agentik/logs")
        p = self.tmp / "e.json"
        p.write_text(json.dumps({"opencode": "/o", "lock_dir": str(self.tmp / "l")}))
        os.environ["AGENTIK_EXEC_CONFIG"] = str(p)
        c = load_config(None)
        self.assertEqual((c.opencode, c.lock_dir), ("/o", self.tmp / "l"))
        self.assertIsInstance(c, ExecConfig)


if __name__ == "__main__":
    unittest.main()
