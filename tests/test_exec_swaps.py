#!/usr/bin/python3
"""Executor local model scheduling and the host swap lock.

    python3 tests/test_exec_swaps.py [Class]
"""
import dataclasses
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.realpath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "routing"))
sys.path.insert(0, os.path.join(REPO, "executor"))
sys.path.insert(0, HERE)
from agentik_exec import swaps  # noqa: E402
from agentik_exec.config import ExecConfig  # noqa: E402
from agentik_exec.link import EventSink, LinkError, RunnerLink  # noqa: E402
from agentik_exec.swaps import SwapError, ensure_loaded, order_for_swaps  # noqa: E402
from agentik_routing.menu import MenuEntry  # noqa: E402
from agentik_routing.protocol import BeadWork, WorktreeRef  # noqa: E402
from fakes.fake_runner import FakeRunner  # noqa: E402
from test_exec_choose import QWEN_CODER, SONNET  # noqa: E402

EP = "http://127.0.0.1:8010/v1"
QWEN_GENERAL = MenuEntry("general", "qwen36-35b", "local", "opencode", {"max_output_tokens": 8192},
                         3, 80.0, None, EP)
FAKE_SWAP = os.path.join(HERE, "fakes", "fake_swap.py")


def b(i):
    return BeadWork(i, 1, "code", "t", {}, WorktreeRef("/tmp/w", "br"), (), 1.0, (), None)


class SwapTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmp = Path(self._tmp.name)
        self.statef, self.logf = tmp / "state", tmp / "swaps.log"
        self.cfg = ExecConfig(
            swap={EP: (sys.executable, FAKE_SWAP, str(self.statef), str(self.logf), "{model}")},
            lock_dir=tmp / "locks")
        self.fake = FakeRunner({"machine_state": self._machine_state})
        self.fake.__enter__()
        self.addCleanup(self.fake.__exit__, None, None, None)
        self.link = RunnerLink(self.fake.path)
        self.out = io.StringIO()
        self.sink = EventSink(self.out)
        old = swaps.POLL_SECONDS
        swaps.POLL_SECONDS = 0.05
        self.addCleanup(setattr, swaps, "POLL_SECONDS", old)
        self.addCleanup(os.environ.pop, "FAKE_SWAP_SECONDS", None)

    def _machine_state(self):
        loaded = self.statef.read_text() if self.statef.exists() else ""
        return {"servers": [{"endpoint": EP, "loaded": [loaded] if loaded else [], "up": True}],
                "hosts": []}

    def state(self, loaded):
        self.statef.write_text(loaded)

    def swaps_run(self):
        return self.logf.read_text().split() if self.logf.exists() else []

    def events(self):
        return [json.loads(x) for x in self.out.getvalue().splitlines()]

    def test_already_loaded_does_nothing(self):
        self.state("qwen3-coder")
        ensure_loaded(self.cfg, self.link, QWEN_CODER, self.sink)
        self.assertEqual(self.swaps_run(), [])
        self.assertEqual(self.events(), [])

    def test_swaps_and_emits_event(self):
        self.state("qwen36-35b")
        ensure_loaded(self.cfg, self.link, QWEN_CODER, self.sink)
        self.assertEqual(self.swaps_run(), ["qwen3-coder"])
        ev = self.events()[-1]
        self.assertEqual((ev["type"], ev["endpoint"], ev["from"], ev["to"]),
                         ("swapped", EP, "qwen36-35b", "qwen3-coder"))
        self.assertGreaterEqual(ev["seconds"], 0)

    def test_second_process_rechecks_under_lock_and_does_not_swap_back(self):
        self.state("qwen36-35b")
        os.environ["FAKE_SWAP_SECONDS"] = "0.5"
        t = threading.Thread(target=ensure_loaded,
                             args=(self.cfg, self.link, QWEN_CODER, self.sink))
        t.start()
        time.sleep(0.15)
        ensure_loaded(self.cfg, RunnerLink(self.fake.path), QWEN_CODER, self.sink)
        t.join()
        self.assertEqual(self.swaps_run(), ["qwen3-coder"])
        self.assertEqual(len(self.events()), 1)

    def test_lock_wait_counts_against_budget(self):
        self.state("something-else")
        os.environ["FAKE_SWAP_SECONDS"] = "1.5"
        t = threading.Thread(target=ensure_loaded,
                             args=(self.cfg, self.link, QWEN_CODER, self.sink))
        t.start()
        time.sleep(0.2)
        with self.assertRaises(SwapError):
            ensure_loaded(self.cfg, self.link, QWEN_GENERAL, self.sink, wait=0.3)
        t.join()
        self.assertEqual(self.swaps_run(), ["qwen3-coder"])

    def test_lock_dir_is_created_0700(self):
        self.state("qwen36-35b")
        ensure_loaded(self.cfg, self.link, QWEN_CODER, self.sink)
        self.assertEqual(self.cfg.lock_dir.stat().st_mode & 0o777, 0o700)
        self.assertTrue((self.cfg.lock_dir / "swap.lock").exists())

    def test_missing_swap_command_and_timeout_raise(self):
        self.state("qwen36-35b")
        with self.assertRaises(SwapError):
            ensure_loaded(dataclasses.replace(self.cfg, swap={}), self.link, QWEN_CODER, self.sink)
        bad = dataclasses.replace(self.cfg, swap={EP: ("/nonexistent/swapper", "{model}")})
        with self.assertRaises(SwapError):
            ensure_loaded(bad, self.link, QWEN_CODER, self.sink)
        os.environ["FAKE_SWAP_SECONDS"] = "5"
        t0 = time.time()
        with self.assertRaises(SwapError):
            ensure_loaded(self.cfg, self.link, QWEN_CODER, self.sink, wait=0.5)
        self.assertLess(time.time() - t0, 3)
        self.assertEqual(self.swaps_run(), [])

    def test_nonzero_exit_raises(self):
        self.state("qwen36-35b")
        cfg = dataclasses.replace(self.cfg, swap={EP: (sys.executable, "-c", "raise SystemExit(3)")})
        with self.assertRaises(SwapError):
            ensure_loaded(cfg, self.link, QWEN_CODER, self.sink)

    def test_swap_that_never_loads_times_out(self):
        self.state("qwen36-35b")
        cfg = dataclasses.replace(self.cfg, swap={EP: (sys.executable, "-c", "pass")})
        with self.assertRaises(SwapError):
            ensure_loaded(cfg, self.link, QWEN_CODER, self.sink, wait=0.4)

    def test_swap_env_is_scrubbed(self):
        self.state("qwen36-35b")
        envf = Path(self._tmp.name) / "env.json"
        code = ("import json,os,sys;json.dump(dict(os.environ),open(sys.argv[1],'w'));"
                "open(sys.argv[2],'w').write(sys.argv[3])")
        cfg = dataclasses.replace(self.cfg, swap={EP: (
            sys.executable, "-c", code, str(envf), str(self.statef), "{model}")})
        os.environ["SOME_API_KEY"] = "sekrit"
        self.addCleanup(os.environ.pop, "SOME_API_KEY", None)
        ensure_loaded(cfg, self.link, QWEN_CODER, self.sink)
        self.assertNotIn("SOME_API_KEY", json.loads(envf.read_text()))

    def test_cloud_entry_needs_nothing(self):
        ensure_loaded(self.cfg, self.link, SONNET, self.sink)
        self.assertEqual(self.fake.requests, [])

    def test_link_error_propagates(self):
        self.fake.stop()
        with self.assertRaises(LinkError):
            ensure_loaded(self.cfg, self.link, QWEN_CODER, self.sink)

    def test_down_server_is_not_loaded(self):
        self.fake.answers["machine_state"] = {"servers": [
            {"endpoint": EP, "loaded": ["qwen3-coder"], "up": False}], "hosts": []}
        self.assertFalse(swaps.is_loaded(self.link.machine_state(), QWEN_CODER))
        self.fake.answers["machine_state"] = {"servers": [
            {"endpoint": "http://other/v1", "loaded": ["qwen3-coder"], "up": True}], "hosts": []}
        self.assertFalse(swaps.is_loaded(self.link.machine_state(), QWEN_CODER))


class OrderTests(unittest.TestCase):
    def test_order_groups_by_model_loaded_first(self):
        pairs = [(b("1"), QWEN_CODER), (b("2"), QWEN_GENERAL), (b("3"), QWEN_CODER),
                 (b("4"), SONNET)]
        out = order_for_swaps(pairs, loaded={EP: "qwen36-35b"})
        self.assertEqual([x[0].id for x in out], ["4", "2", "1", "3"])

    def test_nothing_loaded_keeps_first_seen_group_order(self):
        pairs = [(b("1"), QWEN_CODER), (b("2"), QWEN_GENERAL), (b("3"), QWEN_CODER)]
        out = order_for_swaps(pairs, loaded={})
        self.assertEqual([x[0].id for x in out], ["1", "3", "2"])


if __name__ == "__main__":
    unittest.main()
