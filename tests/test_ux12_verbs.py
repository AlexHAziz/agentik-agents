#!/usr/bin/python3
"""tests/test_ux12_verbs.py: an unknown verb is named with every verb listed (R1), usage lines
say `agentik agents <verb>` (R2), and a closed stdout ends any verb quietly (R3); packet
ux12-agents-verbs.

Every run is under a temp HOME; the fan-out list reads made-up runs under a temp root handed to
the lane's CLI. No `claude` is started, no fan-out runs, nothing is read under the account's
home. Stdlib, 3.9.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

REPO = os.path.realpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
LIB = os.path.join(REPO, "plugin", "lib")
DISPATCH = os.path.join(LIB, "agentik-agents")
RUNNER = os.path.join(LIB, "agentik-agents.py")
PY = "/usr/bin/python3" if os.path.exists("/usr/bin/python3") else sys.executable
VERBS = "verbs: local status rig route doctor describe install-cli fanout api help"
OLD = ("claude-local", "claude-agents", "localrig", "agentroute")


class Home(unittest.TestCase):
    def setUp(self):
        self.home = os.path.realpath(tempfile.mkdtemp(prefix="ux12-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        self.env = {"HOME": self.home, "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
                    "XDG_CACHE_HOME": os.path.join(self.home, ".cache"), "LC_ALL": "C"}

    def sh(self, *argv):
        return subprocess.run(["/bin/sh", DISPATCH] + list(argv), env=self.env, cwd=self.home,
                              capture_output=True, text=True, timeout=60)

    def closed(self, argv):
        """argv run with its stdout a pipe whose reader has already left: (rc, stderr)."""
        r, w = os.pipe()
        os.close(r)
        try:
            p = subprocess.run(argv, stdout=w, stderr=subprocess.PIPE, env=self.env,
                               cwd=self.home, text=True, timeout=60)
        finally:
            os.close(w)
        return p.returncode, p.stderr


class UnknownVerb(Home):
    """R1: the word named, every verb listed, exit 2."""

    def test_nosuchverb(self):
        p = self.sh("nosuchverb")
        self.assertEqual(p.returncode, 2)
        self.assertEqual(p.stdout, "")
        lines = p.stderr.splitlines()
        self.assertEqual(lines[0], "agentik agents: no verb 'nosuchverb'")
        self.assertIn(VERBS, lines)

    def test_no_verb_lists_every_verb(self):
        p = self.sh()
        self.assertEqual(p.returncode, 2)
        self.assertTrue(p.stderr.startswith("usage: agentik agents"), p.stderr)
        self.assertIn(VERBS, p.stderr.splitlines())


class UsageNames(Home):
    """R2: usage lines say `agentik agents <verb>`; the help names no old name."""

    def test_status_help(self):
        p = self.sh("status", "--help")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(p.stdout.startswith("usage: agentik agents status"), p.stdout[:200])

    def test_route_help(self):
        p = self.sh("route", "--help")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(p.stdout.startswith("usage: agentik agents route"), p.stdout[:200])

    def test_install_cli_help(self):
        """Review 1's F2: install-cli's usage, help and error alike."""
        p = self.sh("install-cli", "--help")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(p.stdout.startswith("usage: agentik agents install-cli"), p.stdout[:200])
        p = self.sh("install-cli", "--bogus")
        self.assertEqual(p.returncode, 2)
        self.assertTrue(p.stderr.startswith("usage: agentik agents install-cli"), p.stderr)
        self.assertIn("agentik agents install-cli: error:", p.stderr)

    def test_rig_usage_errors(self):
        """Review 1's F3: rig's usage errors open with `agentik agents rig`, never `localrig:`."""
        for argv, code in ((["up"], 1), (["default"], 1), (["keys", "set"], 1),
                           (["keys", "bogus"], 1), (["bogus"], 2)):
            with self.subTest(argv=argv):
                p = self.sh("rig", *argv)
                self.assertEqual(p.returncode, code, p.stderr)
                self.assertTrue(p.stderr.startswith("agentik agents rig: "), p.stderr)
                for old in OLD:
                    self.assertNotIn(old, p.stderr)

    def test_bad_flag(self):
        p = self.sh("status", "--bogus")
        self.assertEqual(p.returncode, 2)
        self.assertTrue(p.stderr.startswith("usage: agentik agents"), p.stderr)
        for old in OLD:
            self.assertNotIn(old, p.stderr)

    def test_help_table(self):
        p = self.sh("--help")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(p.stdout.startswith("usage: agentik agents <verb>"), p.stdout)
        self.assertNotIn("runs (beside", p.stdout)
        for old in OLD:
            self.assertNotIn(old, p.stdout)
        for verb in ("local", "status", "rig", "route", "doctor", "describe", "install-cli"):
            self.assertRegex(p.stdout, r"(?m)^  " + verb + r"\b")


# The lane's CLI run as its own __main__, its account's roots pointed at the temp home: the
# entry point the dispatcher runs, with only the home read from the user database replaced.
LANE = r"""
import runpy, sys, types
lib, home, cli = sys.argv[1], sys.argv[2], sys.argv[3]
sys.path.insert(0, lib)
from apilane import paths
import os
def account(env=None):
    return types.SimpleNamespace(
        home=home, config=os.path.join(home, ".config", "agentik", "agents", "config.yaml"),
        state=os.path.join(home, ".local", "state", "agentik-agents", "api"),
        store=os.path.join(home, ".config", "agentik", "agents", "secrets", "k.sops.yaml"))
paths.account = account
sys.argv = [cli] + sys.argv[4:]
runpy.run_path(cli, run_name="__main__")
"""


def stamp(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


class ClosedPipe(Home):
    """R3: a closed stdout ends a verb with nothing on stderr."""

    RUNS = 3000          # well over a pipe's buffer, so the list is still writing when head leaves

    def plant(self):
        state = os.path.join(self.home, ".local", "state", "agentik-agents", "api", "fanouts")
        now = time.time() - 86400
        for i in range(self.RUNS):
            fid = "rv-made-up-run-%04d" % i
            d = os.path.join(state, fid)
            os.makedirs(d)
            with open(os.path.join(d, "start.json"), "w") as fh:
                json.dump({"schema": "agentik.fanout.start/1", "id": fid, "pid": 999999,
                           "pid_started": "t", "session": "s-abc", "tag": None,
                           "budget_usd": 2.0, "at": stamp(now + i)}, fh)
            with open(os.path.join(d, "fanout.json"), "w") as fh:
                json.dump({"schema": "agentik.fanout/1", "id": fid, "rc": 0, "session": "s-abc",
                           "spent_usd": 0.2, "budget_usd": 2.0, "tag": None,
                           "shards": [{"label": "a", "type": "explore", "state": "ok"}],
                           "ended": stamp(now + i + 60)}, fh)

    def lane(self, *argv):
        return [PY, "-I", "-c", LANE, LIB, self.home, os.path.join(LIB, "apilane", "cli.py")] + list(argv)

    def test_fanout_status_all_head(self):
        self.plant()
        err = os.path.join(self.home, "err")
        cmd = " ".join("'%s'" % a for a in self.lane("fanout", "status", "--all"))
        p = subprocess.run(["/bin/sh", "-c", "%s 2>'%s' | head -1" % (cmd, err)], env=self.env,
                           cwd=self.home, capture_output=True, text=True, timeout=100)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(p.stdout.startswith("rv-made-up-run-"), p.stdout[:200])
        with open(err) as fh:
            self.assertEqual(fh.read(), "")

    def test_fanout_status_all_closed(self):
        self.plant()
        rc, err = self.closed(self.lane("fanout", "status", "--all"))
        self.assertEqual(err, "")
        self.assertEqual(rc, 141)

    def test_runner_verbs(self):
        """Through the runner, the launcher's way in: the shell and the tools it runs."""
        for argv in (["--help"], ["rig", "--help"], ["local", "--help"], ["route", "--help"],
                     ["status"], ["describe", "--json"], ["nosuchverb"]):
            rc, err = self.closed([PY, RUNNER] + argv)
            if argv == ["nosuchverb"]:
                self.assertEqual(rc, 2)
                self.assertIn("no verb 'nosuchverb'", err)
                continue
            self.assertEqual(err, "", argv)
            self.assertIn(rc, (0, 141, -13), argv)

    def test_python_entries(self):
        for argv in ([os.path.join(LIB, "agentroute"), "--help"],
                     [os.path.join(LIB, "claude-agents"), "status", "--help"],
                     [os.path.join(LIB, "agents_install.py"), "--help"]):
            rc, err = self.closed([PY] + argv)
            self.assertEqual(err, "", argv)
            self.assertIn(rc, (141, -13), argv)


class ClosedFd(Home):
    """Review 1's F1: a stdout closed as a descriptor (`>&-`), where Python sets `sys.stdout`
    None, ends each entry point as f21e535 did: no traceback, the entry's own code."""

    lane = ClosedPipe.lane

    def shut(self, argv):
        """argv run with fd 1 closed: (rc, stderr)."""
        p = subprocess.run(["/bin/sh", "-c", 'exec "$@" >&-', "sh"] + list(argv),
                           stderr=subprocess.PIPE, env=self.env, cwd=self.home, text=True,
                           timeout=60)
        return p.returncode, p.stderr

    def test_entries(self):
        for argv, code in (([os.path.join(LIB, "agentroute"), "--help"], 0),
                           ([os.path.join(LIB, "agentroute"), "--version"], 0),
                           ([os.path.join(LIB, "agents_install.py"), "--help"], 0),
                           ([os.path.join(LIB, "agents_plug.py"), "1.0", "bogus"], 2),
                           ([RUNNER, "route", "--help"], 0)):
            with self.subTest(argv=[os.path.basename(argv[0])] + argv[1:]):
                rc, err = self.shut([PY] + argv)
                self.assertNotIn("Traceback", err)
                self.assertEqual(rc, code, err[-300:])
        with self.subTest(argv="the lane's CLI, nosuch"):
            rc, err = self.shut(self.lane("nosuch"))
            self.assertNotIn("Traceback", err)
            self.assertEqual(rc, 2, err[-300:])

    def test_install_cli(self):
        """A done install exits 0 with fd 1 closed, so a script reads it as done."""
        prefix = os.path.join(self.home, "pfx")
        rc, err = self.shut([PY, RUNNER, "install-cli", "--prefix", prefix])
        self.assertNotIn("Traceback", err)
        self.assertEqual(rc, 0, err[-300:])
        self.assertTrue(os.path.exists(os.path.join(prefix, "bin", "agentik")),
                        os.listdir(prefix) if os.path.isdir(prefix) else prefix)


if __name__ == "__main__":
    unittest.main()
