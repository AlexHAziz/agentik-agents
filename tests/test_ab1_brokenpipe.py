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


class HelpShut(Lane):
    """Review 1's F1: one rule for `--help` with fd 1 closed (`>&-`) across the agents entry
    points, main's: the help on stderr, where Python sends it while `sys.stdout` is None, the
    entry's own code, no traceback."""

    def test_help(self):
        cfg = os.path.join(self.home, ".config", "agentik", "agents", "config.yaml")
        os.makedirs(os.path.dirname(cfg))
        with open(cfg, "w") as fh:
            fh.write("api:\n  enabled: true\n")
        for argv, code, first in (
                ([PY, os.path.join(LIB, "claude-agents"), "--help"], 0, "usage: agentik agents"),
                ([PY, os.path.join(LIB, "claude-agents"), "status", "--help"], 0,
                 "usage: agentik agents status"),
                ([PY, U.RUNNER, "status", "--help"], 0, "usage: agentik agents status"),
                ([PY, U.RUNNER, "route", "--help"], 0, "usage: agentik agents route"),
                ([PY, U.RUNNER, "install-cli", "--help"], 0, "usage: agentik agents install-cli"),
                ([PY, os.path.join(LIB, "agentroute"), "--help"], 0, "usage: agentik agents route"),
                ([PY, os.path.join(LIB, "agents_install.py"), "--help"], 0,
                 "usage: agentik agents install-cli"),
                ([PY, os.path.join(LIB, "agents_plug.py"), "1.0", "--help"], 2, "usage:"),
                (self.lane("fanout", "--help"), 0, M.say("fanout.help").splitlines()[0])):
            with self.subTest(argv=" ".join(os.path.basename(a) for a in argv[-3:])):
                rc, err = self.shut(argv)
                self.assertNotIn("Traceback", err)
                self.assertEqual(rc, code, err[-300:])
                self.assertTrue(err.startswith(first), err[:300])


# -- R2, R3: the fan-out's own lines, in process; its run a stand-in ---------------------------

from apilane import cli as CLI  # noqa: E402
from apilane import fanout as F  # noqa: E402
from apilane import messages as M  # noqa: E402

NOTES = {"added": ", added .claude/worktrees/ to .git/info/exclude",
         "failed": ", .claude/worktrees/ not added to .git/info/exclude"}


class Parts(CLI.Parts):
    """The real parse and plan; a wall, a claude, a start time and a run that start nothing."""

    def __init__(self, test, exclude=None):
        self.test, self.exclude = test, exclude

    def wall_backend(self):
        return "stand-in"

    def find_claude(self):
        return "/bin/false"

    def started(self, pid):
        return "t-made-up"

    def alive(self, pid, started=None):
        return pid == os.getpid()

    def run(self, job, *, roots, session, emit, **_kw):
        """As fanout.run does: the live record lists the shard, then `shard.start`, before the
        shard's run.json is written; then the done event, with the note where one is given."""
        run_id = job.id + "-01"
        emit("reserved", fanout=job.id, budget_usd=1.0, day_sum_usd=0.0)   # start.json
        live = os.path.join(roots.state, "live", session)
        os.makedirs(live, exist_ok=True)
        with open(os.path.join(live, job.id + ".json"), "w") as fh:
            json.dump({"schema": "agentik.api.live/1", "fanout": job.id, "pid": os.getpid(),
                       "pid_started": "t-made-up", "session": session, "budget_usd": 1.0,
                       "spent_usd": 0.0, "queued": 0, "running": [{"run": run_id, "type": "explore"}],
                       "ok": 0, "failed": 0, "beat": U.stamp(time.time()), "ended": None}, fh)
        emit("shard.start", run=run_id, type="explore", label="a")
        emit("done", fanout=job.id, ok=1, failed=0, spent_usd=0.1, budget_usd=1.0,
             **({"exclude": self.exclude} if self.exclude else {}))
        shard = F.ShardResult("a", "explore", "ok", 0.1, False, None, None, "m")
        return F.FanoutResult(job.id, 0, 0.1, 1.0, [shard], None)


class Fore(unittest.TestCase):
    def setUp(self):
        self.home = os.path.realpath(tempfile.mkdtemp(prefix="ab1-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        env = mock.patch.dict(os.environ, {"HOME": self.home})
        env.start()
        self.addCleanup(env.stop)
        sid = mock.patch.object(CLI, "session_id", lambda env=None: SESSION)
        sid.start()
        self.addCleanup(sid.stop)
        self.roots = pytypes.SimpleNamespace(
            home=self.home, config=os.path.join(self.home, ".config/agentik/agents/config.yaml"),
            state=os.path.join(self.home, ".local/state/agentik-agents/api"),
            store=os.path.join(self.home, ".config/agentik/agents/secrets/k.sops.yaml"))
        os.makedirs(os.path.dirname(self.roots.config))
        with open(self.roots.config, "w") as fh:
            fh.write("api:\n  enabled: true\n")

    def cli(self, argv, parts, stdin=""):
        out, errs = io.StringIO(), []
        rc = CLI.main(argv, roots=self.roots, parts=parts, stdin=io.StringIO(stdin), stdout=out,
                      stderr=pytypes.SimpleNamespace(write=errs.append, flush=lambda: None))
        return rc, out.getvalue(), "".join(errs).splitlines()

    def child(self, fid, exclude=None):
        """`fanout - --yes`, as the detached child runs it: (rc, stderr's lines)."""
        job = {"id": fid, "budget_usd": 1.0,
               "shards": [{"label": "a", "type": "explore", "prompt": "p"}]}
        rc, _out, err = self.cli(["fanout", "-", "--yes"], Parts(self, exclude), json.dumps(job))
        self.assertEqual(rc, 0, err)
        return err


class WaitNote(Fore):
    """R2: the detached run's `wait` done line carries the note the foreground's done line does."""

    def test_wait(self):
        for n, (exclude, note) in enumerate(sorted(NOTES.items()) + [(None, "")]):
            fid = "ab1-made-up-%d" % n
            with self.subTest(exclude=exclude):
                done = [l for l in self.child(fid, exclude) if l.startswith("fan-out %s: 1 ok" % fid)]
                self.assertEqual(len(done), 1, done)
                self.assertTrue(done[0].endswith(" spent" + note), done)
                rc, out, err = self.cli(["fanout", "wait", fid], Parts(self))
                self.assertEqual((rc, out.splitlines()[:1]), (0, [fid]), err)
                self.assertEqual(err, done)


class StartLine(Fore):
    """R3: the progress line at a `shard.start`, the shard's run.json not yet written, counts it."""

    def test_start(self):
        err = self.child("ab1-made-up-s")
        lines = [l for l in err if l.startswith("api lane:")]
        self.assertTrue(lines, err)
        self.assertTrue(lines[0].startswith("api lane: 1 agent running (explore)"), lines)
        self.assertFalse([l for l in lines if "0 agents running" in l], lines)


class OffStatus(Fore):
    """R4: `api status` with the lane off: the off line, then the live runs `fanout status --all`
    lists; none, nothing more."""

    def plant(self, fid, pid, ended=False):
        d = os.path.join(self.roots.state, "fanouts", fid)
        os.makedirs(d)
        with open(os.path.join(d, "start.json"), "w") as fh:
            json.dump({"schema": "agentik.fanout.start/1", "id": fid, "pid": pid,
                       "pid_started": "t-made-up", "session": SESSION, "tag": None,
                       "budget_usd": 1.0, "at": U.stamp(time.time() - 60)}, fh)
        if ended:
            with open(os.path.join(d, "fanout.json"), "w") as fh:
                json.dump({"schema": "agentik.fanout/1", "id": fid, "rc": 0, "session": SESSION,
                           "spent_usd": 0.1, "budget_usd": 1.0, "tag": None, "shards": [],
                           "ended": U.stamp(time.time() - 30)}, fh)

    def test_off(self):
        with open(self.roots.config, "w") as fh:
            fh.write("api:\n  enabled: false\n")
        rc, out, err = self.cli(["api", "status"], Parts(self))
        self.assertEqual((rc, out, len(err)), (2, "", 1), err)
        off = err
        self.plant("ab1-made-up-ended", os.getpid(), ended=True)
        self.plant("ab1-made-up-lost", 999999)
        rc, out, err = self.cli(["api", "status"], Parts(self))
        self.assertEqual((rc, out, err), (2, "", off))
        self.plant("ab1-made-up-live", os.getpid())
        rc, out, err = self.cli(["api", "status"], Parts(self))
        self.assertEqual((rc, err), (2, off))
        every = self.cli(["fanout", "status", "--all"], Parts(self))[1].splitlines()
        self.assertEqual(out.splitlines(), [l for l in every if l.startswith("ab1-made-up-live ")])
        self.assertEqual(len(out.splitlines()), 1, out)
        self.assertIn(" running ", out)


if __name__ == "__main__":
    unittest.main()
