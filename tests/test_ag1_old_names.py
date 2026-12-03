#!/usr/bin/python3
"""Packet ag1-old-name-links: a tool started by an old name keeps its tree through later installs.

An old name (agentroute, claude-agents, claude-local, localrig) is a link of install-cli's to the
dispatcher in the newest frozen tree, which execs the tool there by its real path, so a process
started by the old name has that tree on its command line and every later prune counts the tree
live (R1). A link of the old form, straight to a tool's own file in a tree, is moved to the new
form by the next install-cli, but stays where it points while a process names it by its path in
the bin folder: the prune counts that process's tree live through the link alone (R3). ia1's rules
hold (R2), and both uninstalls take the new form and keep a person's file (R4).

Each case runs in a temp HOME and a temp prefix, with a stand-in `ps` first on PATH that prints
the probe's line and the lines a case writes, and copies of this tree's plugin/ under five
versions, so each install freezes a tree of its own. No router, rig or model starts: the one
tool a case starts runs a stand-in `bash`, which records its arguments and exits.
"""

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest

REPO = os.path.realpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
OLD = ("agentroute", "claude-agents", "claude-local", "localrig")
VERSIONS = ("1.6.4", "1.9.0", "1.9.3", "1.9.4", "1.9.5")
PASSED = ("install-cli: left %s in %s as it is: not a link, so no old name's to refresh\n")
PS = """#!/bin/sh
[ ! -e '%(dir)s/ps-fails' ] || exit 1
printf '    1 /sbin/init AGENTIK_PRUNE_PROBE=%%s\\n' "$AGENTIK_PRUNE_PROBE"
cat '%(dir)s/ps-lines' 2>/dev/null
exit 0
"""
BASH = """#!/bin/sh
printf '%%s\\n' "$@" > '%(dir)s/argv'
"""


class OldNames(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.t = os.path.realpath(tempfile.mkdtemp(prefix="agents-ag1-"))
        cls.addClassCleanup(shutil.rmtree, cls.t, True)
        cls.plugins = []
        for ver in VERSIONS:
            copy = os.path.join(cls.t, "plugins", ver)
            shutil.copytree(os.path.join(REPO, "plugin"), copy, symlinks=True,
                            ignore=shutil.ignore_patterns("__pycache__", ".DS_Store"))
            manifest = os.path.join(copy, ".claude-plugin", "plugin.json")
            with open(manifest, encoding="utf-8") as handle:
                data = json.load(handle)
            data["version"] = ver
            with open(manifest, "w", encoding="utf-8") as handle:
                json.dump(data, handle, indent=2)
            cls.plugins.append(copy)

    def setUp(self):
        self.home = os.path.join(self.t, self.id().rsplit(".", 1)[-1])
        self.stub = os.path.join(self.home, "stub")
        self.at("P")
        os.makedirs(self.stub)
        self.write(os.path.join(self.stub, "ps"), PS % {"dir": self.home}, 0o755)

    def at(self, name):
        """The case's prefix, `name` under its HOME, with an empty bin folder."""
        self.prefix = os.path.join(self.home, name)
        self.bin = os.path.join(self.prefix, "bin")
        self.share = os.path.join(self.prefix, "share", "agentik-agents")
        os.makedirs(self.bin)

    def write(self, path, text, mode=0o644):
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(path, mode)

    def ps(self, *lines):
        """The processes the stand-in `ps` shows beside its probe's line."""
        self.write(os.path.join(self.home, "ps-lines"), "".join(l + "\n" for l in lines))

    def env(self, plugin):
        return {"HOME": self.home, "PATH": self.stub + ":/usr/bin:/bin", "CLAUDE_PLUGIN_ROOT": plugin,
                "CLAUDE_PLUGIN_DATA": os.path.join(self.home, "data")}

    def install(self, i, *argv):
        plugin = self.plugins[i]
        run = subprocess.run([os.path.join(plugin, "bin", "agentik-agents"), "install-cli",
                              "--prefix", self.prefix] + list(argv),
                             env=self.env(plugin), capture_output=True, text=True, timeout=120)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        return run

    @staticmethod
    def tree(run):
        """The frozen tree install-cli's first line names; its path may hold a space."""
        return re.search(r"^installed .+? -> (.+?) \([^()]*\); ", run.stdout, re.M).group(1)

    @staticmethod
    def pruned(run):
        return re.findall(r"^prune-trees: removed .*$", run.stdout, re.M)[-1]

    def old_link(self, tree, name):
        """An old name as a machine before this packet holds it: absolute, to the tool's file."""
        os.symlink(os.path.join(tree, name), os.path.join(self.bin, name))

    # ---- R3 and the finding's reproduction -------------------------------------------------

    def test_1_a_process_through_an_old_absolute_link_keeps_its_tree(self):
        t0 = self.tree(self.install(0))
        link = os.path.join(self.bin, "agentroute")
        self.old_link(t0, "agentroute")
        self.ps("  4242 /usr/bin/python3 %s serve" % link)
        lines = []
        for i in (1, 2, 3):
            run = self.install(i)
            lines.append(self.pruned(run))
            self.assertTrue(os.path.isdir(t0), (i, lines))
            self.assertEqual(os.readlink(link), os.path.join(t0, "agentroute"), i)
            self.assertIn("kept agentroute in %s -> its tree" % self.bin, run.stdout)
        self.assertEqual(lines[-1], "prune-trees: removed 0, kept 4 (1 live, the newest 3)")
        # the process ends: the next install moves the link to the new form, and t0 goes
        self.ps()
        run = self.install(3)
        self.assertEqual(os.readlink(link), os.path.join(self.tree(run), "agentik-agents"))
        self.assertFalse(os.path.exists(t0))
        self.assertEqual(self.pruned(run), "prune-trees: removed 1, kept 3 (0 live, the newest 3)")

    def test_10_a_held_link_whose_tree_the_prune_removed_moves(self):
        # review 1, F1: the prune cuts a process's path at a space, so with a space in the prefix
        # it never counts t0 live and removes it at the third install. A link is held only while
        # its target stands: then it moves like any other, and no `kept` line names it.
        self.at("P q")
        t0 = self.tree(self.install(0))
        link = os.path.join(self.bin, "agentroute")
        self.old_link(t0, "agentroute")
        self.ps("  4242 /usr/bin/python3 %s serve" % link)
        for i in (1, 2):
            run = self.install(i)
            self.assertEqual(os.readlink(link), os.path.join(t0, "agentroute"), i)
            self.assertIn("kept agentroute in %s -> its tree" % self.bin, run.stdout)
        run = self.install(3)
        self.assertFalse(os.path.exists(t0), "the case wants the prune to take t0: %s"
                         % self.pruned(run))
        self.assertEqual(os.readlink(link), os.path.join(self.tree(run), "agentik-agents"))
        self.assertNotIn("kept agentroute", run.stdout)
        helped = subprocess.run([link, "--help"], env={"HOME": self.home, "PATH": "/usr/bin:/bin"},
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(helped.returncode, 0, helped.stderr)
        self.assertTrue(helped.stdout.startswith("usage: agentik agents route"), helped.stdout[:200])

    def test_12_a_persons_link_to_an_old_name_holds_its_tree(self):
        # packet ih1-held-links R1 (review 1 of ag1, F2): a process started through a person's
        # own link to our old link names that link's folder; its program path, followed to its
        # end, lies in t0, so the old link is held and the third install keeps t0
        t0 = self.tree(self.install(0))
        link = os.path.join(self.bin, "agentroute")
        self.old_link(t0, "agentroute")
        mybin = os.path.join(self.home, "mybin")
        os.makedirs(mybin)
        os.symlink(link, os.path.join(mybin, "x"))
        self.ps("  4242 /usr/bin/python3 %s serve" % os.path.join(mybin, "x"))
        lines = []
        for i in (1, 2, 3):
            run = self.install(i)
            lines.append(self.pruned(run))
            self.assertTrue(os.path.isdir(t0), (i, lines))
            self.assertEqual(os.readlink(link), os.path.join(t0, "agentroute"), i)
            self.assertIn("kept agentroute in %s -> its tree" % self.bin, run.stdout)
        self.assertEqual(lines[-1], "prune-trees: removed 0, kept 4 (1 live, the newest 3)")
        self.ps()
        run = self.install(3)
        self.assertEqual(os.readlink(link), os.path.join(self.tree(run), "agentik-agents"))
        self.assertFalse(os.path.exists(t0))

    def install_on(self, i):
        """install-cli of copy `i` with the API lane on, which links claude-fanout on any machine."""
        plugin = self.plugins[i]
        code = ("import sys; sys.path.insert(0, %r); import agents_install; "
                "sys.exit(agents_install.main(['--prefix', %r], lane=True))"
                % (os.path.join(plugin, "lib"), self.prefix))
        env = dict(self.env(plugin), XDG_CACHE_HOME=os.path.join(self.home, "cache"))
        run = subprocess.run(["/usr/bin/python3", "-c", code], env=env, capture_output=True,
                             text=True, timeout=120)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        return run

    def test_13_the_forward_links_to_the_dispatcher(self):
        # packet ih1-held-links R2 (n64): claude-fanout links to the dispatcher in the newest tree,
        # as the four old names do, and runs as `fanout --yes` there; an old-form link is held
        # while a process runs through it and moves once none does
        fwd = os.path.join(self.bin, "claude-fanout")
        self.ps()
        t0 = self.tree(self.install_on(0))
        self.assertEqual(os.readlink(fwd), os.path.join(t0, "agentik-agents"))
        env = {"HOME": self.home, "PATH": "/usr/bin:/bin",
               "XDG_CACHE_HOME": os.path.join(self.home, "cache")}
        got = subprocess.run([fwd, "--help"], capture_output=True, text=True, env=env,
                             stdin=subprocess.DEVNULL, timeout=60)
        want = subprocess.run(["/bin/sh", os.path.join(t0, "agentik-agents"), "fanout", "--yes",
                               "--help"], capture_output=True, text=True, env=env,
                              stdin=subprocess.DEVNULL, timeout=60)
        self.assertEqual((got.returncode, got.stdout, got.stderr),
                         (want.returncode, want.stdout, want.stderr))
        self.assertTrue(got.stdout or got.stderr)
        os.unlink(fwd)
        os.symlink(os.path.join(t0, "claude-fanout"), fwd)
        self.ps("  4242 /bin/sh %s --budget-usd 2" % fwd)
        for i in (1, 2, 3):
            run = self.install_on(i)
            self.assertTrue(os.path.isdir(t0), i)
            self.assertEqual(os.readlink(fwd), os.path.join(t0, "claude-fanout"), i)
            self.assertIn("kept claude-fanout in %s -> its tree" % self.bin, run.stdout)
        self.ps()
        run = self.install_on(3)
        self.assertEqual(os.readlink(fwd), os.path.join(self.tree(run), "agentik-agents"))
        self.assertFalse(os.path.exists(t0))

    # ---- packet ih1-held-links R3: the leads of ag1's review 1 ----------------------------

    def test_14_a_persons_own_link_at_an_old_name_is_left(self):
        # a link to a file of the person's, outside our share and with no dispatcher beside it,
        # is never replaced: one stderr line, exit 0, on every run; ours beside it still moves
        mine = os.path.join(self.home, "mine")
        os.makedirs(mine)
        self.write(os.path.join(mine, "localrig"), "#!/bin/sh\necho mine\n", 0o755)
        link = os.path.join(self.bin, "localrig")
        os.symlink(os.path.join(mine, "localrig"), link)
        self.ps()
        t0 = self.tree(self.install(0))
        self.old_link(t0, "agentroute")
        for i in (1, 2):
            run = self.install(i)
            self.assertEqual(os.readlink(link), os.path.join(mine, "localrig"), i)
            self.assertEqual(run.stderr, "install-cli: left localrig in ~/P/bin as it is: a link "
                             "of your own, not ours to refresh\n")
            self.assertEqual(os.readlink(os.path.join(self.bin, "agentroute")),
                             os.path.join(self.tree(run), "agentik-agents"))
        # a link into a checkout's lib/, where the dispatcher stands beside the tool, is ours
        os.unlink(link)
        os.symlink(os.path.join(self.plugins[0], "lib", "localrig"), link)
        run = self.install(3)
        self.assertEqual(os.readlink(link), os.path.join(self.tree(run), "agentik-agents"))
        self.assertEqual(run.stderr, "")

    def test_15_an_old_name_runs_where_readlink_has_no_f(self):
        # a readlink with no -f, as macOS's before 12.3: the dispatcher follows the links itself
        self.ps()
        t0 = self.tree(self.install(0))
        self.old_link(t0, "agentroute")
        self.install(1)
        stub = os.path.join(self.home, "rl")
        os.makedirs(stub)
        self.write(os.path.join(stub, "readlink"), '#!/bin/sh\ncase "$1" in -f) echo "readlink: '
                   'illegal option -- f" >&2; exit 1 ;; esac\nexec /usr/bin/readlink "$@"\n', 0o755)
        mybin = os.path.join(self.home, "mybin")
        os.makedirs(mybin)
        os.symlink(os.path.join("..", "P", "bin", "agentroute"), os.path.join(mybin, "agentroute"))
        for start in (os.path.join(self.bin, "agentroute"), os.path.join(mybin, "agentroute")):
            helped = subprocess.run([start, "--help"], env={"HOME": self.home,
                                                            "PATH": stub + ":/usr/bin:/bin"},
                                    capture_output=True, text=True, timeout=60)
            self.assertEqual(helped.returncode, 0, helped.stderr)
            self.assertTrue(helped.stdout.startswith("usage: agentik agents route"), helped.stdout[:200])

    def test_16_a_persons_link_to_their_own_script_in_the_bin_folder_is_left(self):
        # review 1 F1: our launcher stands in the bin folder, but a person's script beside it is
        # theirs; only a link that resolves to the launcher itself, or into a tree of ours that
        # holds agents_install.py beside the dispatcher, is ours
        self.write(os.path.join(self.bin, "my-localrig"), "#!/bin/sh\necho mine\n", 0o755)
        link = os.path.join(self.bin, "localrig")
        os.symlink("my-localrig", link)
        self.ps()
        for i in (0, 1):
            run = self.install(i)
            self.assertEqual(os.readlink(link), "my-localrig", i)
            self.assertEqual(run.stderr, "install-cli: left localrig in ~/P/bin as it is: a link "
                             "of your own, not ours to refresh\n")
        # a link to the launcher in the same folder is ours, and moves to the newest tree
        os.unlink(link)
        os.symlink("agentik-agents", link)
        run = self.install(2)
        self.assertEqual(os.readlink(link), os.path.join(self.tree(run), "agentik-agents"))
        self.assertEqual(run.stderr, "")

    def test_17_a_persons_renamed_link_runs_the_name_it_links_to(self):
        # review 1 F2: through a person's link of another name to claude-fanout, or to an old
        # name, the dispatcher runs the name in the chain, as it ran before claude-fanout linked
        # to the dispatcher, never its own verbs
        self.ps()
        self.install_on(0)
        mybin = os.path.join(self.home, "mybin")
        os.makedirs(mybin)
        env = {"HOME": self.home, "PATH": "/usr/bin:/bin",
               "XDG_CACHE_HOME": os.path.join(self.home, "cache")}
        for mine, ours in (("fan", "claude-fanout"), ("x", "agentroute")):
            if not os.path.lexists(os.path.join(self.bin, ours)):
                os.symlink("agentik-agents", os.path.join(self.bin, ours))
                self.install_on(1)
            os.symlink(os.path.join("..", "P", "bin", ours), os.path.join(mybin, "y-" + mine))
            os.symlink("y-" + mine, os.path.join(mybin, mine))
            got = subprocess.run([os.path.join(mybin, mine), "--help"], capture_output=True,
                                 text=True, env=env, stdin=subprocess.DEVNULL, timeout=60)
            want = subprocess.run([os.path.join(self.bin, ours), "--help"], capture_output=True,
                                  text=True, env=env, stdin=subprocess.DEVNULL, timeout=60)
            self.assertEqual((got.returncode, got.stdout, got.stderr),
                             (want.returncode, want.stdout, want.stderr), mine)
            self.assertNotIn("usage: agentik agents <verb>", got.stdout, mine)

    def test_2_an_upgrade_with_no_process_moves_every_old_link(self):
        t0 = self.tree(self.install(0))
        for name in OLD:
            self.old_link(t0, name)
        self.ps()
        run = self.install(1)
        self.assertEqual(run.stderr, "")
        self.assertIn("linked %s in %s -> the tree" % (", ".join(OLD), self.bin), run.stdout)
        t1 = self.tree(run)
        for name in OLD:
            link = os.path.join(self.bin, name)
            self.assertEqual(os.readlink(link), os.path.join(t1, "agentik-agents"), name)
            self.assertTrue(os.access(link, os.X_OK), name)
        helped = subprocess.run([os.path.join(self.bin, "agentroute"), "--help"],
                                env={"HOME": self.home, "PATH": "/usr/bin:/bin"},
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(helped.returncode, 0, helped.stderr)
        self.assertTrue(helped.stdout.startswith("usage: agentik agents route"), helped.stdout[:200])

    def test_3_a_list_it_cannot_read_moves_the_link(self):
        t0 = self.tree(self.install(0))
        self.old_link(t0, "localrig")
        self.write(os.path.join(self.home, "ps-fails"), "")
        run = self.install(1)
        self.assertEqual(os.readlink(os.path.join(self.bin, "localrig")),
                         os.path.join(self.tree(run), "agentik-agents"))
        self.assertIn("keeping every tree", run.stdout)

    # ---- R1: a tool started by an old name names its tree ---------------------------------

    def test_4_a_tool_started_by_an_old_name_names_its_tree(self):
        t0 = self.tree(self.install(0))
        self.old_link(t0, "localrig")
        self.ps()
        t1 = self.tree(self.install(1))
        link = os.path.join(self.bin, "localrig")
        fake = os.path.join(self.home, "fake")
        os.makedirs(fake)
        self.write(os.path.join(fake, "bash"), BASH % {"dir": self.home}, 0o755)
        started = subprocess.run([link, "up"], env={"HOME": self.home,
                                                    "PATH": fake + ":/usr/bin:/bin"},
                                 capture_output=True, text=True, timeout=60)
        self.assertEqual(started.returncode, 0, started.stderr)
        with open(os.path.join(self.home, "argv"), encoding="utf-8") as handle:
            argv = handle.read().split("\n")
        self.assertEqual(argv[:2], [os.path.join(t1, "localrig"), "up"])
        self.ps("  4243 bash %s up" % argv[0])
        lines = []
        for i in (2, 3, 4):
            run = self.install(i)
            lines.append(self.pruned(run))
            self.assertTrue(os.path.isdir(t1), (i, lines))
            self.assertEqual(os.readlink(link), os.path.join(self.tree(run), "agentik-agents"))
        self.assertEqual(lines[-1], "prune-trees: removed 0, kept 4 (1 live, the newest 3)")

    def test_5_the_new_form_moves_while_a_shell_names_it(self):
        # a shell's `_` names the old name's path; the new form holds nothing, so it moves
        t0 = self.tree(self.install(0))
        self.old_link(t0, "agentroute")
        self.ps()
        self.install(1)
        link = os.path.join(self.bin, "agentroute")
        self.ps("  77 /bin/zsh -l _=%s" % link)
        run = self.install(2)
        self.assertEqual(os.readlink(link), os.path.join(self.tree(run), "agentik-agents"))
        self.assertNotIn("kept agentroute", run.stdout)

    # ---- R2: ia1's rules ------------------------------------------------------------------

    def test_6_a_new_prefix_gets_no_old_name(self):
        self.ps()
        self.install(1)
        self.install(2)
        self.assertEqual(sorted(os.listdir(self.bin)), ["agentik", "agentik-agents"])

    def test_7_a_persons_file_is_passed_over(self):
        self.ps()
        mine = os.path.join(self.bin, "localrig")
        self.write(mine, "mine\n", 0o755)
        t0 = self.tree(self.install(0))
        self.old_link(t0, "agentroute")
        for i in (1, 2):
            run = self.install(i)
            self.assertEqual(run.stderr, PASSED % ("localrig", "~/P/bin"))
            self.assertFalse(os.path.islink(mine))
            with open(mine, encoding="utf-8") as handle:
                self.assertEqual(handle.read(), "mine\n")
            self.assertEqual(os.readlink(os.path.join(self.bin, "agentroute")),
                             os.path.join(self.tree(run), "agentik-agents"))
        for name in ("claude-agents", "claude-local"):
            self.assertFalse(os.path.lexists(os.path.join(self.bin, name)), name)

    # ---- R4: both uninstalls take the new form and keep a person's file -------------------

    def upgraded(self):
        """A prefix holding the new form at agentroute and a person's file at claude-local."""
        self.ps()
        t0 = self.tree(self.install(0))
        self.old_link(t0, "agentroute")
        mine = os.path.join(self.bin, "claude-local")
        self.write(mine, "mine\n", 0o755)
        run = self.install(1)
        ours = os.path.join(self.bin, "agentroute")
        self.assertEqual(os.readlink(ours), os.path.join(self.tree(run), "agentik-agents"))
        return ours, mine

    def gone_but_mine(self, ours, mine):
        self.assertFalse(os.path.lexists(ours))
        self.assertFalse(os.path.lexists(os.path.join(self.bin, "agentik-agents")))
        self.assertFalse(os.path.exists(self.share))
        with open(mine, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "mine\n")

    def test_8_the_suites_remove_takes_the_new_form(self):
        ours, mine = self.upgraded()
        code = ("import json, sys; sys.path.insert(0, sys.argv[1]); import agentik_install as a; "
                "a.PS = sys.argv[2]; print(json.dumps(a.uninstall('agentik-agents', sys.argv[3])))")
        run = subprocess.run(["/usr/bin/python3", "-I", "-c", code,
                              os.path.join(self.plugins[1], "lib"), os.path.join(self.stub, "ps"),
                              self.prefix],
                             env={"HOME": self.home, "PATH": "/usr/bin:/bin"},
                             capture_output=True, text=True, timeout=120)
        self.assertEqual(run.returncode, 0, run.stderr)
        rows = [tuple(r) for r in json.loads(run.stdout)]
        self.assertIn((ours, "link", "removed"), rows)
        self.assertNotIn(mine, [r[0] for r in rows])
        self.gone_but_mine(ours, mine)

    # ---- row sy3-sync R3: a newer command is left, and --force places this one ----------------

    def test_11_a_newer_command_is_left_and_force_places_this_one(self):
        launcher = os.path.join(self.bin, "agentik-agents")
        t4 = self.tree(self.install(4))
        link = os.path.join(self.bin, "agentroute")
        os.symlink(os.path.join(t4, "agentik-agents"), link)
        with open(launcher, "rb") as handle:
            newer = handle.read()
        self.ps()
        run = self.install(0)
        # the one line commons' install_cli prints for that case, run on the same state
        lib = os.path.join(self.plugins[0], "lib")
        canon = subprocess.run(["/usr/bin/python3", "-I", "-c",
                                "import sys; sys.path.insert(0, sys.argv[1]); import agentik_install; "
                                "sys.exit(agentik_install.install_cli(sys.argv[2], takes_force=True))",
                                lib, self.prefix],
                               env=self.env(self.plugins[0]), capture_output=True, text=True, timeout=120)
        self.assertEqual((canon.returncode, canon.stderr), (0, ""))
        self.assertEqual(canon.stdout, "Left ~/P/bin/agentik-agents at %s, newer than this plugin's %s; "
                         "--force places it.\n" % (VERSIONS[4], VERSIONS[0]))
        self.assertEqual((run.stdout, run.stderr), (canon.stdout, ""))
        with open(launcher, "rb") as handle:
            self.assertEqual(handle.read(), newer)
        self.assertEqual(os.readlink(link), os.path.join(t4, "agentik-agents"))
        run = self.install(0, "--force")
        t0 = self.tree(run)
        self.assertIn("(%s)" % VERSIONS[0], run.stdout.split("\n")[0])
        with open(launcher, encoding="utf-8") as handle:
            self.assertIn("\nVERSION=%s\n" % VERSIONS[0], handle.read())
        self.assertEqual(os.readlink(link), os.path.join(t0, "agentik-agents"))

    def test_9_make_uninstall_takes_the_new_form(self):
        ours, mine = self.upgraded()
        run = subprocess.run(["make", "-C", REPO, "--no-print-directory", "uninstall"],
                             env={"HOME": self.home, "PATH": "/usr/bin:/bin",
                                  "PREFIX": self.prefix, "GIT_CONFIG_NOSYSTEM": "1"},
                             capture_output=True, text=True, timeout=120)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("  removed %s\n" % ours, run.stdout)
        self.assertIn("  skipped %s (not a link into %s)\n" % (mine, self.share), run.stdout)
        self.gone_but_mine(ours, mine)


if __name__ == "__main__":
    unittest.main(verbosity=2)
