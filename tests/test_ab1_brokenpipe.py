#!/usr/bin/python3
"""tests/test_ab1_brokenpipe.py: the lane's CLI ends quietly on a closed or gone stdout (R1), and
three of its lines tell the truth (R2 to R4); packet ab1-brokenpipe.

Every run is under a temp HOME; the lane's runs are made-up records under a temp state root
handed to the lane's CLI, and a fan-out's run is a stand-in that starts nothing. No `claude` is
started, nothing spends, nothing is read under the account's home. Stdlib, 3.9.
"""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import types as pytypes
import unittest
from unittest import mock

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, HERE)
import test_ux12_verbs as U  # noqa: E402

LIB, PY = U.LIB, U.PY
sys.path.insert(0, LIB)
SESSION = "s-made-up"
VERBS = (["fanout", "status"], ["fanout", "status", "--all"], ["fanout", "status", "--json"],
         ["fanout", "status", "--all", "--json"])


class Lane(U.Home):
    """The lane's CLI through ux12's harness: the dispatcher's way in, the account's home a temp."""

    RUNS = 1500          # each line ~120 bytes: well past a pipe's 64 KiB

    def setUp(self):
        super().setUp()
        self.env["CLAUDE_CODE_SESSION_ID"] = SESSION

    lane = U.ClosedPipe.lane

    def plant(self, n=None):
        state = os.path.join(self.home, ".local", "state", "agentik-agents", "api", "fanouts")
        now = time.time() - 86400
        for i in range(self.RUNS if n is None else n):
            fid = "rv-made-up-run-%04d" % i
            d = os.path.join(state, fid)
            os.makedirs(d)
            with open(os.path.join(d, "start.json"), "w") as fh:
                json.dump({"schema": "agentik.fanout.start/1", "id": fid, "pid": 999999,
                           "pid_started": "t", "session": SESSION, "tag": None,
                           "budget_usd": 2.0, "at": U.stamp(now + i)}, fh)
            with open(os.path.join(d, "fanout.json"), "w") as fh:
                json.dump({"schema": "agentik.fanout/1", "id": fid, "rc": 0, "session": SESSION,
                           "spent_usd": 0.2, "budget_usd": 2.0, "tag": None,
                           "shards": [{"label": "a", "type": "explore", "state": "ok"}],
                           "ended": U.stamp(now + i + 60)}, fh)

    def shut(self, argv):
        """argv run with fd 1 closed (`>&-`): (rc, stderr)."""
        return U.ClosedFd.shut(self, argv)

    def devnull(self, argv):
        """argv's own code, its stdout the null device."""
        return subprocess.run(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              env=self.env, cwd=self.home, timeout=60).returncode

    def one_byte(self, argv):
        """argv's stdout a pipe whose reader takes one byte and leaves: (rc, stderr)."""
        err = tempfile.TemporaryFile(dir=self.home)
        p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=err, env=self.env,
                             cwd=self.home)
        first = p.stdout.read(1)
        p.stdout.close()
        rc = p.wait(timeout=60)
        err.seek(0)
        text = err.read().decode()
        err.close()
        self.assertEqual(len(first), 1)
        return rc, text


class ClosedFd(Lane):
    """R1: with fd 1 closed, each verb ends as it does into the null device, stderr empty."""

    def test_status_no_runs(self):
        for argv in VERBS:
            with self.subTest(argv=argv):
                rc, err = self.shut(self.lane(*argv))
                self.assertNotIn("Traceback", err)
                self.assertEqual((rc, err), (0, ""))

    def test_status_runs(self):
        self.plant(40)
        for argv in VERBS:
            with self.subTest(argv=argv):
                rc, err = self.shut(self.lane(*argv))
                self.assertNotIn("Traceback", err)
                self.assertEqual((rc, err), (0, ""))

    def test_other_verbs(self):
        """wait, stop, help and api status: the code they give into the null device."""
        self.plant(2)
        for argv in (["fanout", "wait", "rv-made-up-run-0001"], ["fanout", "stop", "rv-made-up-run-0001"],
                     ["fanout", "wait", "rv-made-up-run-0001", "--json"], ["fanout", "--help"],
                     ["api", "status"], ["api", "status", "--json"]):
            with self.subTest(argv=argv):
                rc, err = self.shut(self.lane(*argv))
                self.assertNotIn("Traceback", err)
                self.assertEqual(rc, self.devnull(self.lane(*argv)), err[-300:])

    def test_plug_describe(self):
        rc, err = self.shut([PY, os.path.join(LIB, "agents_plug.py"), "1.0", "describe", "--json"])
        self.assertNotIn("Traceback", err)
        self.assertEqual((rc, err), (0, ""))


class GoneReader(Lane):
    """R1: a reader that leaves after one byte, the output past 64 KiB: 141, stderr empty."""

    def test_status(self):
        self.plant()
        for argv in VERBS:
            with self.subTest(argv=argv):
                rc, err = self.one_byte(self.lane(*argv))
                self.assertNotIn("Traceback", err)
                self.assertEqual((rc, err), (141, ""))


if __name__ == "__main__":
    unittest.main()
