#!/usr/bin/env python3
"""Packet a-s18: the plugin on a bare machine (hq design/04 section 7's test, item 6).

`git archive HEAD plugin`, the whole plugin, goes into a temp home as a marketplace's cache would
hold it, and runs with the env exactly HOME, PATH=/usr/bin:/bin, CLAUDE_PLUGIN_ROOT and
CLAUDE_PLUGIN_DATA, from a cwd holding decoys: no clone path, no venv, no launcher. The verbs go
through plugin/bin/agentik-agents; then install-cli writes a launcher and the door under the temp
home, never the real one, and an old name's link only where one stands (packet ia1-new-machine),
and `make install` does the same from a committed copy of HEAD. `route --check` and `doctor` probe the router, the upstream and the local
backend, so they run under a sandbox that denies the network: nothing reaches a model server.
"""

import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
import unittest

REPO = os.path.realpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
OLD = ("agentroute", "claude-agents", "claude-local", "localrig")
SANDBOX = ["/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)(deny network*)"]
DECOYS = ("agentik_install.py", "agents_install.py", "json.py", "argparse.py")
# packet ia1-new-machine R4: status's one line where the session plugin's folder is missing
ABSENT = "no rows: they come from the session plugin, and none of its sessions has run here"


def git(*argv, cwd=REPO, **kw):
    return subprocess.run(["git", *argv], cwd=cwd, check=True, capture_output=True, **kw).stdout


def sandbox_applies():
    try:
        return subprocess.run(SANDBOX + ["/usr/bin/true"], capture_output=True,
                              timeout=30).returncode == 0
    except OSError:
        return False


class BareMachine(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.t = os.path.realpath(tempfile.mkdtemp(prefix="agents-bare-"))
        cls.addClassCleanup(shutil.rmtree, cls.t, True)
        cls.version = json.loads(git("show", "HEAD:plugin/.claude-plugin/plugin.json"))["version"]
        cls.plugin = os.path.join(cls.t, ".claude", "plugins", "cache", "agentik", "agents",
                                  cls.version)
        os.makedirs(cls.plugin)
        subprocess.run(["tar", "-x", "--strip-components", "1", "-C", cls.plugin],
                       input=git("archive", "HEAD", "plugin"), check=True)
        cls.data = os.path.join(cls.t, ".claude", "plugins", "data", "agents-agentik")
        os.makedirs(cls.data)
        cls.cwd = os.path.join(cls.t, "work")
        os.makedirs(cls.cwd)
        # the decoys: -I and a script's own folder keep the cwd off sys.path, so none may load
        for name in DECOYS:
            with open(os.path.join(cls.cwd, name), "w", encoding="utf-8") as handle:
                handle.write("raise SystemExit('decoy %s imported')\n" % name)
        cls.sandboxed = sandbox_applies()
        cls.sessions = os.path.join(cls.t, ".local", "state", "agentik-session", "sessions")

    @classmethod
    def env(cls, home=None, path="/usr/bin:/bin"):
        return {"HOME": home or cls.t, "PATH": path, "CLAUDE_PLUGIN_ROOT": cls.plugin,
                "CLAUDE_PLUGIN_DATA": cls.data}

    def run_tool(self, *argv, exe=None, home=None, net=False, path="/usr/bin:/bin"):
        cmd = [exe or os.path.join(self.plugin, "bin", "agentik-agents"), *argv]
        if net:
            if not self.sandboxed:
                self.skipTest("sandbox-exec cannot deny the network here; the probe stays unrun")
            cmd = SANDBOX + cmd
        run = subprocess.run(cmd, cwd=self.cwd, env=self.env(home, path), capture_output=True,
                             text=True, timeout=120)
        self.assertNotIn("decoy", run.stdout + run.stderr)
        return run

    def ok(self, run):
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        return run

    def test_1_status(self):
        # ia1 R4: with no session plugin's state, an empty table, exit 0, and the one line
        run = self.ok(self.run_tool("status"))
        self.assertTrue(run.stdout.startswith("id"), run.stdout)
        self.assertEqual(run.stdout.splitlines()[-1], ABSENT)
        self.assertEqual(run.stderr, "")
        run = self.ok(self.run_tool("status", "--json"))
        self.assertEqual(json.loads(run.stdout)["agents"], [])
        self.assertEqual(run.stderr, ABSENT + "\n")
        self.assertFalse(os.path.lexists(self.sessions))
        # a folder that exists and cannot be read stays an error, exit 1
        home = os.path.join(self.t, "home-unreadable")
        shut = os.path.join(home, ".local", "state", "agentik-session", "sessions")
        os.makedirs(shut)
        os.chmod(shut, 0)
        try:
            if os.access(shut, os.R_OK):
                self.skipTest("a folder at mode 0 is readable here (root)")
            run = self.run_tool("status", home=home)
        finally:
            os.chmod(shut, 0o700)
        self.assertEqual(run.returncode, 1, run.stdout + run.stderr)
        self.assertIn("cannot read the sessions dir %s" % shut, run.stderr)
        # with the folder the session plugin writes, empty, it reads once and exits 0
        os.makedirs(self.sessions, exist_ok=True)
        self.ok(self.run_tool("status"))
        self.ok(self.run_tool("status", "--json"))

    def test_2_route_check(self):
        run = self.run_tool("route", "--check", net=True)
        # every probe is refused, so FAIL rows and exit 1: the check ran, and gated
        self.assertEqual(run.returncode, 1, run.stdout + run.stderr)
        for row in ("router", "upstream", "backend default", "local policy"):
            self.assertRegex(run.stdout, r"(?m)^  (ok|warn|FAIL) +%s " % re.escape(row))
        self.assertRegex(run.stdout, r"(?m)^  \d+ ok  \d+ warn  \d+ FAIL")

    def test_3_doctor(self):
        out = self.ok(self.run_tool("doctor", net=True)).stdout
        for name in ("agentik-agents", "agentik"):
            self.assertRegex(out, r"(?m)^  %s +NOT ON PATH$" % re.escape(name))
        for name in OLD:            # ia1 R3: the old names are no longer wanted
            self.assertNotRegex(out, r"(?m)^  %s " % re.escape(name))
        self.assertRegex(out, r"(?m)^  claude +NOT ON PATH \(the local lane runs it\)$")
        self.assertIn("/agents:install-cli", out)
        self.assertRegex(out, r"(?m)^  python3 +/usr/bin/python3 3\.")
        # nothing set up (ak7 R7): one line under the lane, its check unrun, so no FAIL row
        self.assertRegex(out, r"  Local lane:\n    no local lane is set up here[^\n]*\n\n")
        self.assertNotRegex(out, r"(?m)^ +FAIL ")

    def test_4_version(self):
        self.assertEqual(self.ok(self.run_tool("--version")).stdout,
                         "agentik-agents %s\n" % self.version)

    def installed(self, home):
        bindir = os.path.join(home, ".local", "bin")
        share = os.path.join(home, ".local", "share", "agentik-agents")
        return bindir, share

    def test_5_install_cli_under_the_temp_home(self):
        os.makedirs(self.sessions, exist_ok=True)       # for status through the launcher, below
        self.ok(self.run_tool("install-cli"))
        bindir, share = self.installed(self.t)
        launcher = os.path.join(bindir, "agentik-agents")
        with open(launcher, encoding="utf-8") as handle:
            self.assertIn("\nVERSION=%s\n" % self.version, handle.read())
        self.assertTrue(os.access(os.path.join(bindir, "agentik"), os.X_OK))
        trees = [n for n in os.listdir(share) if not n.startswith(".")]
        self.assertEqual(len(trees), 1, trees)
        tree = os.path.join(share, trees[0])
        for name in OLD:            # ia1 R1: a new machine gets no old name
            self.assertFalse(os.path.lexists(os.path.join(bindir, name)), name)
            self.assertTrue(os.access(os.path.join(tree, name), os.X_OK), name)
        self.assertEqual(sorted(os.listdir(bindir)), ["agentik", "agentik-agents"])
        self.assertEqual(self.ok(self.run_tool("--version", exe=launcher)).stdout,
                         "agentik-agents %s\n" % self.version)
        helped = self.ok(self.run_tool("route", "--help", exe=launcher))
        self.assertTrue(helped.stdout.startswith("usage: agentik agents route"), helped.stdout[:200])
        self.ok(self.run_tool("status", exe=launcher))
        # no clone path anywhere the install wrote
        for top, _dirs, files in os.walk(os.path.join(self.t, ".local")):
            for name in files:
                path = os.path.join(top, name)
                if not os.path.islink(path):
                    with open(path, "rb") as handle:
                        self.assertNotIn(REPO.encode(), handle.read(), path)

    def test_6_install_cli_leaves_a_regular_file(self):
        # ia1 R1, R2: a person's own file under an old name is left byte for byte and install-cli
        # exits 0, on every run, saying so in one stderr line; a link of an old name that stands
        # is ours to refresh; an old name absent stays absent
        home = os.path.join(self.t, "home-with-files")
        bindir, share = self.installed(home)
        os.makedirs(bindir)
        for name in ("localrig", "claude-local"):
            with open(os.path.join(bindir, name), "w", encoding="utf-8") as handle:
                handle.write("mine\n")
        os.symlink("/nowhere/agentroute", os.path.join(bindir, "agentroute"))
        for _ in range(2):
            run = self.ok(self.run_tool("install-cli", home=home))
            self.assertEqual(run.stderr, "install-cli: left claude-local, localrig in ~/.local/bin "
                             "as it is: not a link, so no old name's to refresh\n")
            for name in ("localrig", "claude-local"):
                self.assertFalse(os.path.islink(os.path.join(bindir, name)), name)
                with open(os.path.join(bindir, name), encoding="utf-8") as handle:
                    self.assertEqual(handle.read(), "mine\n")
        self.assertTrue(os.readlink(os.path.join(bindir, "agentroute")).startswith(share + os.sep))
        self.assertFalse(os.path.lexists(os.path.join(bindir, "claude-agents")))
        launcher = os.path.join(bindir, "agentik-agents")
        self.assertTrue(os.path.isfile(launcher))
        # a1 F1: the refused name's tool is still executable in the tree, so its verb runs
        rig = self.run_tool("rig", "--version", exe=launcher, home=home)
        self.assertEqual(rig.returncode, 0, rig.stdout + rig.stderr)
        self.assertIn("localrig (agentik-agents)", rig.stdout)
        trees = [n for n in os.listdir(share) if not n.startswith(".")]
        for name in OLD:
            self.assertTrue(os.access(os.path.join(share, trees[0], name), os.X_OK), name)

    @classmethod
    def source(cls):
        """HEAD as a clean checkout of its own, made once, for `make install`'s dirty guard."""
        src = os.path.join(cls.t, "src")
        if not os.path.isdir(src):
            os.makedirs(src)
            subprocess.run(["tar", "-x", "-C", src], input=git("archive", "HEAD"), check=True)
            genv = {"HOME": cls.t, "PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1"}
            for argv in (["init", "-q"], ["add", "-A"],
                         ["-c", "user.name=t", "-c", "user.email=t", "commit", "-q",
                          "-m", "HEAD"]):
                git(*argv, cwd=src, env=genv)
        return src

    @staticmethod
    def make_env(home):
        """HOME and PATH only, never the caller's env: an exported PREFIX or XDG_* stays out."""
        return {"HOME": home, "PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1"}

    def make(self, home, *argv):
        return subprocess.run(["make", "-C", self.source(), "--no-print-directory", *argv],
                              env=self.make_env(home), capture_output=True, text=True,
                              timeout=120)

    def test_7_make_install_and_uninstall(self):
        src = self.source()
        home = os.path.join(self.t, "home-by-make")
        os.makedirs(home)
        make = lambda goal: self.make(home, goal)  # noqa: E731  (a1 F3: never the caller's env)
        bindir, share = self.installed(home)
        self.ok(make("install"))
        for name in OLD:            # ia1 R1: a new home gets no old name
            self.assertFalse(os.path.lexists(os.path.join(bindir, name)), name)
        trees = [n for n in os.listdir(share) if not n.startswith(".")]
        ours = os.path.join(bindir, "agentroute")
        os.symlink(os.path.join(share, trees[0], "agentroute"), ours)   # an old link install-cli made
        with open(os.path.join(src, "dirt"), "w", encoding="utf-8") as handle:
            handle.write("x\n")
        refused = make("install")
        self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
        self.assertIn("refused, the tree is dirty", refused.stderr)
        os.unlink(os.path.join(src, "dirt"))
        mine = os.path.join(bindir, "claude-local")
        os.symlink("/elsewhere/claude-local", mine)      # not install-cli's: uninstall skips it
        run = self.ok(make("uninstall"))
        self.assertIn("  removed %s\n" % ours, run.stdout)
        # an old name that is absent is not named (ia1 R1: a new home has none)
        self.assertEqual(re.findall(r"(?m)^  skipped .*$", run.stdout),
                         ["  skipped %s (not a link into %s)" % (mine, share)])
        self.assertFalse(os.path.lexists(os.path.join(bindir, "agentik-agents")))
        for name in ("agentroute", "claude-agents", "localrig"):
            self.assertFalse(os.path.lexists(os.path.join(bindir, name)), name)
        self.assertEqual(os.readlink(mine), "/elsewhere/claude-local")
        self.assertFalse(os.path.exists(share))
        self.assertTrue(os.path.isfile(os.path.join(bindir, "agentik")))

    def test_8_a_trailing_slash_prefix_round_trip_leaves_nothing(self):
        home = os.path.join(self.t, "home-slash")
        os.makedirs(home)
        prefix = os.path.join(home, "p") + "/"
        self.ok(self.make(home, "install", "PREFIX=" + prefix))
        run = self.ok(self.make(home, "uninstall", "PREFIX=" + prefix))
        self.assertNotIn("skipped", run.stdout + run.stderr)
        self.assertEqual(os.listdir(os.path.join(home, "p", "bin")), ["agentik"])  # the door stays
        self.assertFalse(os.path.lexists(os.path.join(home, "p", "share", "agentik-agents")))
        given = self.make(home, "install", "PREFIX=" + prefix, "BINDIR=" + os.path.join(home, "b"))
        self.assertEqual(given.returncode, 2, given.stdout + given.stderr)
        self.assertIn("BINDIR is not honoured", given.stderr)
        self.assertFalse(os.path.lexists(os.path.join(home, "b")))

    def test_9_a_launcher_not_ours_keeps_the_share(self):
        home = os.path.join(self.t, "home-not-ours")
        os.makedirs(home)
        bindir, share = self.installed(home)
        self.ok(self.make(home, "install"))
        launcher = os.path.join(bindir, "agentik-agents")
        os.unlink(launcher)
        with open(launcher, "w", encoding="utf-8") as handle:
            handle.write("mine\n")
        run = self.make(home, "uninstall")
        self.assertNotEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("%s stays" % share, run.stderr)
        self.assertTrue(os.path.isdir(share))
        with open(launcher, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "mine\n")

    def test_10_a_home_with_a_space(self):
        # a2 F1: make's $(abspath) split "John Smith" in two; a read-only parent makes the
        # split an error, and nothing may appear beside the home
        parent = os.path.join(self.t, "ro")
        home = os.path.join(parent, "John Smith")
        os.makedirs(home)
        bindir, share = self.installed(home)
        os.chmod(parent, 0o555)
        try:
            self.ok(self.make(home, "install"))
            self.assertEqual(os.listdir(parent), ["John Smith"])
            launcher = os.path.join(bindir, "agentik-agents")
            self.assertEqual(self.ok(self.run_tool("--version", exe=launcher, home=home)).stdout,
                             "agentik-agents %s\n" % self.version)
            run = self.ok(self.make(home, "uninstall"))
            self.assertNotIn("skipped", run.stdout + run.stderr)
        finally:
            os.chmod(parent, 0o755)
        self.assertEqual(os.listdir(bindir), ["agentik"])                  # the door stays
        self.assertFalse(os.path.lexists(share))

    def test_11_uninstall_refuses_bindir(self):
        # a2 F2: uninstall ignored BINDIR and removed the default PREFIX's install
        home = os.path.join(self.t, "home-bindir")
        os.makedirs(home)
        bindir, share = self.installed(home)
        self.ok(self.make(home, "install"))
        before = sorted(os.listdir(bindir))
        run = self.make(home, "uninstall", "BINDIR=" + os.path.join(home, "else"))
        self.assertEqual(run.returncode, 2, run.stdout + run.stderr)
        self.assertIn("uninstall: refused, BINDIR is not honoured", run.stderr)
        self.assertNotIn("removed", run.stdout + run.stderr)
        self.assertEqual(sorted(os.listdir(bindir)), before)
        self.assertTrue(os.path.isdir(share))

    def test_12_a_share_through_a_symlink_stays(self):
        # a2 F3: with C/share a link to ../A/share, uninstall PREFIX=C removed A's live share
        home = os.path.join(self.t, "home-linked")
        a, c = os.path.join(home, "A"), os.path.join(home, "C")
        os.makedirs(a)
        os.makedirs(c)
        os.symlink(os.path.join("..", "A", "share"), os.path.join(c, "share"))
        self.ok(self.make(home, "install", "PREFIX=" + a))
        run = self.make(home, "uninstall", "PREFIX=" + c)
        self.assertEqual(run.returncode, 2, run.stdout + run.stderr)
        self.assertIn("stays: it resolves to %s" % os.path.join(a, "share", "agentik-agents"),
                      run.stderr)
        self.assertTrue(os.path.isdir(os.path.join(a, "share", "agentik-agents")))
        launcher = os.path.join(a, "bin", "agentik-agents")
        self.assertEqual(self.ok(self.run_tool("--version", exe=launcher, home=home)).stdout,
                         "agentik-agents %s\n" % self.version)

    def test_13_fanout_through_the_installed_launcher(self):
        # packet al2b-linux-wall: where no wall is proved the verb runs nothing, whatever its
        # args: the platform's line on stderr, exit 2, and a claude-fanout first on PATH, a
        # marker, never starts (al0's stub, which handed the call to it, left then)
        home = os.path.join(self.t, "home-fanout")
        prefix = os.path.join(home, "P")
        os.makedirs(home)
        self.ok(self.run_tool("install-cli", "--prefix", prefix, home=home))
        launcher = os.path.join(prefix, "bin", "agentik-agents")
        share = os.path.join(prefix, "share", "agentik-agents")
        trees = [n for n in os.listdir(share) if not n.startswith(".")]
        self.assertEqual(len(trees), 1, trees)
        # the frozen tree says no wall is proved
        with open(os.path.join(share, trees[0], "apilane", "walled.sh"), "w") as handle:
            handle.write("apilane_walled() { return 1; }\n")
        mark = os.path.join(home, "mark")
        os.makedirs(mark)
        ran = os.path.join(home, "ran")
        with open(os.path.join(mark, "claude-fanout"), "w", encoding="utf-8") as handle:
            handle.write('#!/bin/sh\n: > "%s"\nexit 7\n' % ran)
        os.chmod(os.path.join(mark, "claude-fanout"), 0o755)
        line = ("agentik agents: the API lane cannot turn on here: no wall is proved on %s, and "
                "the lane never runs unwalled. Nothing ran; set api.enabled to false to silence "
                "this.\n" % platform.system())
        for argv in (("--budget-usd", "2", "a b", "", "-x"), ("--yes", "p"), (), ("--help",),
                     ("-h",), ("wait", "x")):
            with self.subTest(argv=argv):
                run = self.run_tool("fanout", *argv, exe=launcher, home=home,
                                    path=mark + ":/usr/bin:/bin")
                self.assertEqual((run.returncode, run.stdout, run.stderr), (2, "", line))
                self.assertFalse(os.path.exists(ran))

    def test_14_install_cli_keeps_a_claude_fanout_link(self):
        # packet al0 R8: install-cli leaves PREFIX/bin/claude-fanout, a link to a file outside the
        # tree, where it points
        home = os.path.join(self.t, "home-fanout-link")
        prefix = os.path.join(home, "P")
        bindir = os.path.join(prefix, "bin")
        os.makedirs(bindir)
        os.makedirs(os.path.join(home, "elsewhere"))
        target = os.path.join(home, "elsewhere", "claude-fanout")
        with open(target, "w", encoding="utf-8") as handle:
            handle.write("#!/bin/sh\nexit 7\n")
        os.chmod(target, 0o755)
        link = os.path.join(bindir, "claude-fanout")
        os.symlink(target, link)
        self.ok(self.run_tool("install-cli", "--prefix", prefix, home=home))
        self.assertTrue(os.path.islink(link), link)
        self.assertEqual(os.readlink(link), target)

    def test_15_install_cli_refreshes_our_old_links(self):
        # ia1 R1: where our four links stand (a machine installed before), each is refreshed to
        # the new tree, as agentik_install._old_link rules it; ag1 R1, R3: to the dispatcher there,
        # which execs the tool by its real path
        home = os.path.join(self.t, "home-old-links")
        prefix = os.path.join(home, "P")
        bindir = os.path.join(prefix, "bin")
        share = os.path.join(prefix, "share", "agentik-agents")
        os.makedirs(bindir)
        before = os.path.join(share, "0" * 40)
        for name in OLD:
            os.symlink(os.path.join(before, name), os.path.join(bindir, name))
        run = self.ok(self.run_tool("install-cli", "--prefix", prefix, home=home))
        self.assertEqual(run.stderr, "")
        self.assertIn("linked %s in %s -> the tree" % (", ".join(OLD), bindir), run.stdout)
        trees = [n for n in os.listdir(share) if not n.startswith(".")]
        self.assertEqual(len(trees), 1, trees)
        for name in OLD:
            link = os.path.join(bindir, name)
            self.assertEqual(os.readlink(link), os.path.join(share, trees[0], "agentik-agents"))
            self.assertTrue(os.access(link, os.X_OK), link)
        helped = self.ok(self.run_tool("--help", exe=os.path.join(bindir, "agentroute"), home=home))
        self.assertTrue(helped.stdout.startswith("usage: agentik agents route"), helped.stdout[:200])


if __name__ == "__main__":
    unittest.main(verbosity=2)
