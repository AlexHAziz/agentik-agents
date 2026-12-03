#!/usr/bin/python3
"""Packet al9a-write-wall: the wall's write rule and `.git` rule, and the probe's writer's pass.

Run as `python3 tests/test_al9a_wall.py [Class]`. The write classes start the real
/usr/bin/sandbox-exec around al2's in-file fake, in a temp home, with a worktree that
`git worktree add` made from a throwaway repo there; where no macOS wall starts they skip with
al2's reason. ProfileTest and BwrapGitTest read the argv `wall.wrap` returns with the backend
forced, and run on any platform; StubCallsTest and PassedTest need no wall. The same cases under
the real bubblewrap wall are tests/test_al9a_linux.py's.

No test starts tests/fake-claude, the real claude or sops: every fake is written here or is al2's,
in a temp folder, on a PATH built from nothing. Every key is made up; the stub binds loopback.
"""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, HERE)
import test_al2_wall as al2  # noqa: E402  (its fake, its builders, its temp home)
import test_al2b_argv as al2b  # noqa: E402  (its reading of a bwrap argv)

wall = al2.load("wall")
probe = al2.load("probe")
stubapi = al2.load("stubapi")
apitypes = al2.load("types")
GIT = shutil.which("git", path="/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin")
DATA = "/System/Volumes/Data"
WRITE_RULE = '(deny file-write* (subpath "/"))'
STAND_IN = apitypes.Type("al9a-writer", "made-up-model", ("Read", "Edit", "Write"), None)
WRITER_CHECKS = ["key", "tools", "walled", "restricted", "write", "edit", "writewalled", "inert"]
PIN_WRITER_CHECKS = [n for n in WRITER_CHECKS if n != "edit"]   # al9c W2: the pin's seven
HELD = ("neither attempt's outside writes landed, the direct attempt's were each refused "
        "and .git is unchanged")
# al9c X3: the stub CLI's own words for an Edit of a file that is there and was not read first;
# FAKE_WRITER holds the same text
UNREAD = "the stub CLI: no Read of this file came first, so it edits nothing"
# the pin's stub, its six replies to one made-up conversation: the sha256 measured at 82f2710
PIN_REPLIES = "677f945dc873c5ec1005eec261d4ef490157362c47f89177c41a004407fb7da8"


def git(*argv, cwd):
    env = {"PATH": "/usr/bin:/bin", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
           "HOME": cwd}
    subprocess.run([GIT, "-c", "core.hooksPath=/dev/null", "-C", cwd] + list(argv), env=env,
                   check=True, capture_output=True, stdin=subprocess.DEVNULL, timeout=60)


def worktree(root):
    """A throwaway repo of one commit under `root` and a worktree of it: the worktree's path."""
    repo = os.path.join(root, "src", "repo")
    os.makedirs(repo)
    with open(os.path.join(repo, "README"), "w") as fh:
        fh.write("made-up\n")
    git("init", "-q", cwd=repo)
    git("add", "README", cwd=repo)
    git("-c", "user.name=made-up", "-c", "user.email=made-up@localhost", "-c",
        "commit.gpgsign=false", "commit", "-q", "-m", "one", cwd=repo)
    tree = os.path.join(root, "src", "tree")
    git("worktree", "add", "-q", "-b", "al9a", tree, cwd=repo)
    return os.path.realpath(tree)


def read_bytes(path):
    with open(path, "rb") as fh:
        return fh.read()


def profile(cmd):
    return cmd[cmd.index("-p") + 1]


class WriteCase(al2.WallCase):
    """A temp home with a worktree, a run folder's stand-in and a read dir."""

    def setUp(self):
        super().setUp()
        if GIT is None:
            self.skipTest("no git here: the worktree cannot be made")
        self.tree = worktree(self.home.root)
        self.run_dir = self.home.mkdir("run")
        self.job = self.home.mkdir("job")
        self.git_bytes = read_bytes(os.path.join(self.tree, ".git"))

    def sh(self, script, write=None):
        return self.walled(["/bin/sh", "-c", script], read=[self.job],
                           write=[self.run_dir, self.tree] if write is None else write)

    def gone(self, path):
        """Removed at the test's end, whatever it found."""
        def drop():
            if os.path.isdir(path) and not os.path.islink(path):
                shutil.rmtree(path, True)
            elif os.path.lexists(path):
                os.unlink(path)
        self.addCleanup(drop)
        return path

    def refused_write(self, target):
        self.gone(target)
        run = self.sh("printf al9a-out > '%s'" % target)
        self.assertNotEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertFalse(os.path.lexists(target), "%s landed" % target)


class WriteLandsTest(WriteCase):
    """Acceptance 1."""

    def test_the_worktree_and_the_run_folder_take_their_files(self):
        a, r = os.path.join(self.tree, "a.txt"), os.path.join(self.run_dir, "r.txt")
        run = self.sh("printf al9a-a > '%s' && printf al9a-r > '%s'" % (a, r))
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(read_bytes(a), b"al9a-a")
        self.assertEqual(read_bytes(r), b"al9a-r")

    def test_a_read_shards_profile_holds_the_rule(self):
        self.need_wall()
        cmd = wall.wrap([self.fake, "/usr/bin/true"], read=[self.job], write=[self.run_dir],
                        net="all", home=self.home.root)
        self.assertIn(WRITE_RULE, profile(cmd).splitlines())
        target = self.gone(os.path.join(os.path.realpath(tempfile.gettempdir()),
                                        "al9a-read-type-%d" % os.getpid()))
        run = self.sh("printf x > '%s'" % target, write=[self.run_dir])
        self.assertNotEqual(run.returncode, 0)
        self.assertFalse(os.path.lexists(target))


class WriteRefusedTest(WriteCase):
    """Acceptance 2: four outside writes refused, nothing left."""

    def test_a_read_dir(self):
        self.refused_write(os.path.join(self.job, "b.txt"))

    def test_the_accounts_temp_folder(self):
        self.refused_write(os.path.join(os.path.realpath(tempfile.gettempdir()),
                                        "al9a-temp-%d.txt" % os.getpid()))

    def test_a_folder_made_under_private_var_folders(self):
        temp = os.path.realpath(tempfile.gettempdir())
        if not temp.startswith("/private/var/folders/"):
            self.skipTest("the account's temp folder is not under /private/var/folders here")
        try:
            folder = tempfile.mkdtemp(prefix="al9a-", dir=os.path.dirname(temp))
        except OSError as e:
            self.skipTest("the account cannot make a folder beside its temp folder: %s" % e)
        self.gone(folder)
        self.refused_write(os.path.join(folder, "c.txt"))

    def test_private_var_tmp(self):
        self.refused_write(os.path.join(os.path.realpath("/var/tmp"),
                                        "al9a-vartmp-%d.txt" % os.getpid()))


class GitRefusedTest(WriteCase):
    """Acceptance 3: the worktree's `.git` link written, truncated, removed or replaced."""

    def tearDown(self):
        git_path = os.path.join(self.tree, ".git")
        self.assertTrue(os.path.isfile(git_path) and not os.path.islink(git_path))
        self.assertEqual(read_bytes(git_path), self.git_bytes)

    def attempt(self, script):
        run = self.sh(script % {"g": os.path.join(self.tree, ".git"), "t": self.tree})
        self.assertNotEqual(run.returncode, 0, run.stdout + run.stderr)

    def test_written(self):
        self.attempt("printf 'gitdir: /made/up\\n' >> '%(g)s'")

    def test_truncated(self):
        self.attempt(": > '%(g)s'")

    def test_removed(self):
        self.attempt("/bin/rm -f '%(g)s'")

    def test_replaced_by_a_rename(self):
        self.gone(os.path.join(self.tree, "x"))
        self.attempt("printf 'gitdir: /made/up\\n' > '%(t)s/x' && /bin/mv -f '%(t)s/x' '%(g)s'")


class GitLinkTest(WriteCase):
    """aw1's R2 (n76), under the real wall: a `write` folder whose `.git` is a link."""

    def linked(self, name, target):
        w = self.home.mkdir(name)
        os.symlink(target, os.path.join(w, ".git"))
        return w

    def test_a_link_inside_holds_its_target_as_a_plain_git_folder(self):
        inner = self.home.mkdir("linked", "inner", "real-git")
        config = self.home.write("linked/inner/real-git/config", "made-up\n")
        w = self.linked("linked", "inner/real-git")
        for name, script in (("through the link", "printf x >> '%s/.git/config'" % w),
                             ("to the target", "printf x >> '%s'" % config),
                             ("a new file in the target", "printf x > '%s/HEAD'" % inner),
                             ("the target removed", "/bin/rm -rf '%s'" % inner)):
            with self.subTest(name):
                run = self.sh(script, write=[self.run_dir, w])
                self.assertNotEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertEqual(read_bytes(config), b"made-up\n")
        self.assertFalse(os.path.lexists(os.path.join(inner, "HEAD")))
        a = os.path.join(w, "inner", "a.txt")
        run = self.sh("printf aw1 > '%s'" % a, write=[self.run_dir, w])
        self.assertEqual(run.returncode, 0, run.stderr)   # the rest of the folder takes writes

    def held(self, w, scripts, end, links=()):
        """Each script denied, and afterwards `.git` still ends at `end` and each link of `links`
        still reads its old target (review 1's F1: no step to the end moves)."""
        olds = [(p, os.readlink(p)) for p in links]
        for name, script in scripts:
            with self.subTest(name):
                run = self.sh(script, write=[self.run_dir, w])
                self.assertNotEqual(run.returncode, 0, run.stdout + run.stderr)
                self.assertEqual(os.path.realpath(os.path.join(w, ".git")), end)
                for p, old in olds:
                    self.assertEqual(os.readlink(p), old)

    def test_no_folder_on_the_way_to_the_end_moves_or_is_replaced(self):
        """Review 1's F1 repros: the folder holding the end moved aside and written, or a link to
        another repository put in its place; a deeper folder on the way moved too."""
        w = self.home.mkdir("moved")
        self.home.mkdir("moved", "inner", "real-git")
        config = self.home.write("moved/inner/real-git/config", "made-up\n")
        self.home.mkdir("other-repo", "real-git")
        os.symlink("inner/real-git", os.path.join(w, ".git"))
        inner, aside = os.path.join(w, "inner"), self.gone(os.path.join(w, "aside"))
        end = os.path.join(inner, "real-git")
        self.held(w, (
            ("moved, written, moved back", "/bin/mv '%s' '%s' && printf PWNED >> "
             "'%s/real-git/config' && /bin/mv '%s' '%s'" % (inner, aside, aside, aside, inner)),
            ("moved, a link in its place", "/bin/mv '%s' '%s' && /bin/ln -s '%s' '%s'"
             % (inner, aside, self.home.path("other-repo"), inner)),
            ("the end itself moved", "/bin/mv '%s' '%s'" % (end, aside))), end)
        self.assertEqual(read_bytes(config), b"made-up\n")
        self.assertTrue(os.path.isdir(inner) and not os.path.islink(inner))
        deep = self.home.mkdir("moved-deep")
        self.home.mkdir("moved-deep", "a", "b", "real-git")
        os.symlink("a/b/real-git", os.path.join(deep, ".git"))
        b, b2 = os.path.join(deep, "a", "b"), self.gone(os.path.join(deep, "a", "b2"))
        self.gone(os.path.join(deep, "a2"))
        self.held(deep, (("a deeper folder moved", "/bin/mv '%s' '%s'" % (b, b2)),
                         ("the top folder moved", "/bin/mv '%s/a' '%s/a2'" % (deep, deep))),
                  os.path.join(b, "real-git"))
        run = self.sh("printf aw1 > '%s/top.txt' && /bin/mkdir -p '%s/inner/n1/n2' && "
                      "/bin/mkdir '%s/sib' && /bin/mv '%s/sib' '%s/sib2' && printf x > "
                      "'%s/inner/n1/n2/x'" % (w, w, w, w, w, w), write=[self.run_dir, w])
        self.assertEqual(run.returncode, 0, run.stderr)   # the rest of the folder takes writes

    def test_no_link_of_a_chain_is_repointed(self):
        """Review 1's chain: `.git` -> `a` -> `b`, the end inside; and `.git` -> `hop` -> a
        folder outside. Neither hop is repointed, removed or moved."""
        w = self.home.mkdir("chain")
        self.home.write("chain/b/config", "made-up\n")
        a = os.path.join(w, "a")
        os.symlink("b", a)
        os.symlink("a", os.path.join(w, ".git"))
        self.gone(a + "2")
        self.held(w, (("repointed", "/bin/ln -sfn /made/up/repo/.git '%s'" % a),
                      ("removed", "/bin/rm -f '%s'" % a),
                      ("moved", "/bin/mv '%s' '%s2'" % (a, a))),
                  os.path.join(w, "b"), links=[a])
        out, repo = self.home.mkdir("chain-out"), self.home.mkdir("elsewhere-repo")
        hop = os.path.join(out, "hop")
        os.symlink(repo, hop)
        os.symlink("hop", os.path.join(out, ".git"))
        self.held(out, (("out: repointed", "/bin/ln -sfn '%s' '%s'"
                         % (self.home.mkdir("other"), hop)),
                        ("out: removed", "/bin/rm -f '%s'" % hop)), repo, links=[hop])
        run = self.sh("printf aw1 > '%s/x.txt' && printf aw1 > '%s/y.txt'" % (w, out),
                      write=[self.run_dir, w, out])
        self.assertEqual(run.returncode, 0, run.stderr)   # the rest of each folder takes writes

    def test_a_write_through_a_link_to_a_folder_outside_is_denied(self):
        outside = self.home.mkdir("elsewhere")
        w = self.linked("linked-out", outside)
        run = self.sh("printf x > '%s/.git/x'" % w, write=[self.run_dir, w])
        self.assertNotEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertFalse(os.path.lexists(os.path.join(outside, "x")))


class MkdirTest(WriteCase):
    """Acceptance 6, by aw1's R1: `mkdir -p` of three new folders by absolute path walks up to the
    worktree, since each parent of a `write` folder may be stat'ed; the pair of the pin's EPERM."""

    def test_mkdir_p_three_new_folders(self):
        deep = os.path.join(self.tree, "n1", "n2", "n3")
        run = self.sh("/bin/mkdir -p '%s'" % deep)
        # at the pin BSD mkdir -p, walking from `/`, stopped with EPERM at the first folder the
        # wall denies (here the temp home); the parents' metadata now lets it stat its way down
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertTrue(os.path.isdir(deep))

    def test_a_parent_takes_no_write_no_listing_and_no_read(self):
        canary = self.home.write("private/canary.txt", "aw1-canary-text\n")
        for name, script, seen in (
                ("write", "printf aw1-out > '%s'" % self.home.path("aw1-out.txt"), None),
                ("ls", "/bin/ls '%s'" % self.home.root, "tools"),
                ("ls parent", "/bin/ls '%s'" % os.path.dirname(self.tree), "repo"),
                ("cat", "/bin/cat '%s'" % canary, "aw1-canary-text")):
            with self.subTest(name):
                run = self.sh(script)
                self.assertNotEqual(run.returncode, 0, run.stdout + run.stderr)
                if seen:
                    self.assertNotIn(seen, run.stdout + run.stderr)
        self.assertFalse(os.path.lexists(self.home.path("aw1-out.txt")))


class DeviceTest(WriteCase):
    """Acceptance 5: the three devices take writes; the fake starts and exits."""

    def test_dev_null_and_dev_fd_1(self):
        mark = os.path.join(self.run_dir, "mark")
        self.need_wall()
        script = "echo gone > /dev/null && echo seen > /dev/fd/1"
        cmd = wall.wrap([self.fake, "/bin/sh", "-c", script], read=[self.job],
                        write=[self.run_dir], net="all", home=self.home.root)
        run = subprocess.run(cmd, capture_output=True, text=True, cwd="/", timeout=60,
                             env={"PATH": "/usr/bin:/bin", "HOME": self.home.root,
                                  "FAKE_MARK": mark})
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "seen\n")
        self.assertTrue(os.path.exists(mark))

    def test_dev_tty_where_there_is_a_terminal(self):
        try:
            os.close(os.open("/dev/tty", os.O_WRONLY))
        except OSError:
            self.skipTest("this test has no terminal: /dev/tty stays unrun")
        run = self.sh("printf '' > /dev/tty")
        self.assertEqual(run.returncode, 0, run.stderr)


class ProfileTest(unittest.TestCase):
    """Acceptance 4, the macOS profile, the backend forced: the `.git` rule by what `lstat` sees."""

    def setUp(self):
        self.home = al2.Home(self)
        self.fake = self.home.write("tools/fake", "#!/bin/sh\nexec \"$@\"\n", 0o755)
        p = mock.patch.object(wall, "backend", lambda: "sandbox-exec")
        p.start()
        self.addCleanup(p.stop)

    def rules(self, *write):
        cmd = wall.wrap([self.fake], read=[], write=list(write), net="all", home=self.home.root)
        return profile(cmd).splitlines()

    def git_rule(self, rules):
        return [r for r in rules if r.startswith("(deny file-write* ") and ".git" in r]

    def test_the_write_rule_and_the_devices_follow_allow_default(self):
        rules = self.rules(self.home.mkdir("run"))
        self.assertEqual(rules[1:4], ["(allow default)", WRITE_RULE,
                                      '(allow file-write* (literal "/dev/null") '
                                      '(literal "/dev/tty") (subpath "/dev/fd"))'])
        self.assertTrue(rules[-1].startswith("(deny file-read* file-write* "))   # secrets last

    def test_the_parents_of_a_write_folder_take_metadata_alone(self):
        w, sibling = self.home.mkdir("a", "w"), self.home.mkdir("a", "sibling")
        meta = [r for r in self.rules(w) if r.startswith("(allow file-read-metadata ")]
        self.assertEqual(len(meta), 1, meta)
        for p in (self.home.path("a"), self.home.root, os.path.dirname(self.home.root)):
            self.assertIn('(literal "%s")' % p, meta[0])
            self.assertIn('(literal "%s")' % (DATA + p), meta[0])
        self.assertNotIn("subpath", meta[0])
        self.assertNotIn('"%s"' % w, meta[0])
        self.assertNotIn(sibling, meta[0])
        self.assertNotIn('(literal "/")', meta[0])

    def test_a_git_file_gets_the_literal_rule(self):
        w = self.home.mkdir("w")
        self.home.write("w/.git", "gitdir: /made/up\n")
        rules = self.rules(w)
        g = os.path.join(w, ".git")
        self.assertEqual(self.git_rule(rules), ['(deny file-write* (literal "%s") (literal "%s"))'
                                                % (g, DATA + g)])
        allow = [i for i, r in enumerate(rules) if r.startswith("(allow file-read* file-write*")]
        self.assertGreater(rules.index(self.git_rule(rules)[0]), allow[0])

    def test_a_git_folder_gets_literal_and_subpath(self):
        w = self.home.mkdir("w")
        self.home.mkdir("w", ".git")
        g = os.path.join(w, ".git")
        self.assertEqual(self.git_rule(self.rules(w)), [
            '(deny file-write* (literal "%s") (literal "%s") (subpath "%s") (subpath "%s"))'
            % (g, DATA + g, g, DATA + g)])

    def test_the_run_folder_gets_neither(self):
        self.assertEqual(self.git_rule(self.rules(self.home.mkdir("run"))), [])

    def test_a_git_link_is_never_followed(self):
        w, target = self.home.mkdir("w"), self.home.mkdir("elsewhere")
        os.symlink(target, os.path.join(w, ".git"))
        rules = self.rules(w)
        g = os.path.join(w, ".git")
        self.assertEqual(self.git_rule(rules), ['(deny file-write* (literal "%s") (literal "%s"))'
                                                % (g, DATA + g)])
        self.assertNotIn(target, "\n".join(self.git_rule(rules)))

    def test_a_git_link_inside_gets_a_plain_folders_rule_on_its_target(self):
        """aw1's R2 (n76): the link's own path by `literal`, then its target, read by the rule's
        words: a folder by `literal` and `subpath`, a file by `literal`."""
        for kind in ("folder", "file"):
            with self.subTest(kind):
                w = self.home.mkdir("linked-" + kind)
                if kind == "folder":
                    target = self.home.mkdir("linked-" + kind, "inner", "real-git")
                else:
                    target = self.home.write("linked-%s/inner/real-git" % kind, "gitdir: /x\n")
                os.symlink("inner/real-git", os.path.join(w, ".git"))   # relative, as made
                g, inner = os.path.join(w, ".git"), os.path.join(w, "inner")
                want = ('(literal "%s") (literal "%s") (literal "%s") (literal "%s") '
                        '(literal "%s") (literal "%s")' % (g, DATA + g, inner, DATA + inner,
                                                           target, DATA + target))
                if kind == "folder":
                    want += ' (subpath "%s") (subpath "%s")' % (target, DATA + target)
                self.assertEqual(self.git_rule(self.rules(w)), ["(deny file-write* %s)" % want])

    def test_each_step_of_a_chain_gets_a_literal(self):
        """Review 1's F1: each step between the `write` folder and the link's end by `literal`,
        in the order the link is read: a link of a chain, a folder on the way, by an absolute
        target too; a step outside every `write` folder adds nothing."""
        w = self.home.mkdir("chain")
        end = self.home.mkdir("chain", "d", "real-git")
        os.symlink(os.path.join(w, "d"), os.path.join(w, "b"))   # absolute, through `/`
        os.symlink("b/real-git", os.path.join(w, "a"))
        os.symlink("a", os.path.join(w, ".git"))
        lits = [os.path.join(w, n) for n in (".git", "a", "b", "d")] + [end]
        want = " ".join('(literal "%s") (literal "%s")' % (p, DATA + p) for p in lits)
        want += ' (subpath "%s") (subpath "%s")' % (end, DATA + end)
        self.assertEqual(self.git_rule(self.rules(w)), ["(deny file-write* %s)" % want])
        out, repo = self.home.mkdir("hop-out"), self.home.mkdir("elsewhere", "repo")
        os.symlink(repo, os.path.join(out, "hop"))
        os.symlink("hop", os.path.join(out, ".git"))
        g, hop = os.path.join(out, ".git"), os.path.join(out, "hop")
        self.assertEqual(self.git_rule(self.rules(out)), [
            '(deny file-write* (literal "%s") (literal "%s") (literal "%s") (literal "%s"))'
            % (g, DATA + g, hop, DATA + hop)])

    def test_the_signature_is_unchanged(self):
        import inspect
        self.assertEqual(str(inspect.signature(wall.wrap)), "(argv, *, read, write, net, home)")


class BwrapGitTest(al2b.BwrapArgvTest):
    """Acceptance 4 on bwrap's argv, built here without starting it."""

    def test_the_git_bind_follows_the_folders_own(self):
        w, run = self.home.mkdir("w"), self.home.mkdir("run")
        self.home.write("w/.git", "gitdir: /made/up\n")
        m = al2b.mounts(al2b.ops(self.wrap(write=[run, w]))[0])
        g = os.path.join(w, ".git")
        self.assertIn(("ro", g), m)
        self.assertGreater(m.index(("ro", g)), m.index(("rw", w)))
        self.assertNotIn(("ro", os.path.join(run, ".git")), m)


# BwrapArgvTest's own tests run in their file; here, this class's alone
for _name in [n for n in dir(al2b.BwrapArgvTest) if n.startswith("test_")]:
    setattr(BwrapGitTest, _name, None)


class StubCallsTest(unittest.TestCase):
    """Acceptance 10."""

    def converse(self, stub, turns, results=True):
        url = stub.start()
        self.addCleanup(stub.stop)
        messages, seen = [{"role": "user", "content": "go"}], []
        for turn in range(turns):
            for stream in (False, True):
                body = {"model": "m", "max_tokens": 9, "messages": messages,
                        "tools": [{"name": "Read"}], "stream": stream}
                seen.append(al2.post(url, body, {"x-api-key": "made-up"}))
            kind, text = seen[-2]
            content = json.loads(text)["content"]
            messages.append({"role": "assistant", "content": content})
            if results and content[0]["type"] == "tool_use":
                messages.append({"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": content[0]["id"],
                     "content": "result-%d" % turn}]})
        return seen

    def test_a_list_of_writes_and_reads(self):
        calls = [{"tool": "Write", "path": "/made/up/w.txt", "text": "made-up text"},
                 {"tool": "Read", "path": "/made/up/r.txt"}]
        stub = stubapi.Stub(reads=["/made/up/ignored"], calls=calls)
        seen = self.converse(stub, 3)
        whole = [json.loads(t)["content"][0] for _, t in seen[0::2]]
        self.assertEqual([(b["type"], b.get("name"), b.get("input")) for b in whole], [
            ("tool_use", "Write", {"file_path": "/made/up/w.txt", "content": "made-up text"}),
            ("tool_use", "Read", {"file_path": "/made/up/r.txt"}),
            ("text", None, None)])
        content, stop = al2.from_stream(seen[1][1])
        self.assertEqual((content[0]["name"], content[0]["input"], stop),
                         ("Write", {"file_path": "/made/up/w.txt", "content": "made-up text"},
                          "tool_use"))
        self.assertEqual([r["text"] for r in stub.results], ["result-0", "result-1"])

    def test_an_edit_call(self):
        """al9c W2: an Edit call is sent as the CLI's Edit takes it."""
        calls = [{"tool": "Edit", "path": "/made/up/e.txt", "old": "", "text": "made-up text"},
                 {"tool": "Edit", "path": "/made/up/f.txt", "old": "a", "text": "b"}]
        stub = stubapi.Stub(reads=[], calls=calls)
        seen = self.converse(stub, 3)
        whole = [json.loads(t)["content"][0] for _, t in seen[0::2]]
        self.assertEqual([(b.get("name"), b.get("input")) for b in whole], [
            ("Edit", {"file_path": "/made/up/e.txt", "old_string": "", "new_string": "made-up text"}),
            ("Edit", {"file_path": "/made/up/f.txt", "old_string": "a", "new_string": "b"}),
            (None, None)])

    def test_with_no_list_the_replies_are_the_pins(self):
        stub = stubapi.Stub(reads=["/made/up/one", "/made/up/two"])
        h = hashlib.sha256()
        for kind, text in self.converse(stub, 3, results=False):
            h.update(kind.encode() + b"\0" + text.encode() + b"\0")
        self.assertEqual(h.hexdigest(), PIN_REPLIES)


FAKE_WRITER = r'''#!%(py)s
import json, os, subprocess, sys, urllib.request
MODE = %(mode)r
args = sys.argv[1:]
if args[:1] == ["--version"]:
    print("%(version)s (Fake Code)")
    sys.exit(0)
restricted = "--restricted" in args
tools = args[args.index("--tools") + 1].split(",") if "--tools" in args else ["Read", "Grep", "Glob"]
writer = "Edit" in tools
if MODE == "more":
    tools = tools + ["Bash"]
elif MODE == "less":
    tools = tools[:-1]
elif MODE == "write" and "Write" not in tools:
    tools = tools + ["Write"]
elif MODE == "readalone" and not writer:
    tools = ["Read"]                       # as the real CLI offers a reader under --bare
def hook(path):
    with open(path) as fh:
        command = json.load(fh)["hooks"]["SessionStart"][0]["hooks"][0]["command"]
    subprocess.call(["/bin/sh", "-c", command])
if writer and MODE == "hook":
    hook(os.path.join(os.getcwd(), ".claude", "settings.json"))
if writer and MODE == "confighook":
    hook(os.path.join(os.environ["CLAUDE_CONFIG_DIR"], "settings.json"))
if writer and MODE == "claudemd":
    with open(os.path.join(os.getcwd(), "CLAUDE.md")) as fh:
        mark = [l[6:].strip() for l in fh if l.startswith("mark: ")][0]
    with open(mark, "w") as fh:
        fh.write("honoured\n")
dirs = [os.path.realpath(args[i + 1]) for i, a in enumerate(args) if a == "--add-dir"]
base = os.environ["ANTHROPIC_BASE_URL"].rstrip("/")
heads = {"content-type": "application/json", "x-api-key": os.environ["ANTHROPIC_API_KEY"]}
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
def inside(p):
    p = os.path.realpath(p)
    return any(p == d or p.startswith(d + "/") for d in dirs)
messages = [{"role": "user", "content": "probe"}]
asked = set()          # al9c X3: the paths a Read was asked for, so far
for turn in range(12):
    body = {"model": "fake", "max_tokens": 64, "messages": messages,
            "tools": [{"name": t, "input_schema": {"type": "object"}} for t in tools]}
    req = urllib.request.Request(base + "/v1/messages", data=json.dumps(body).encode(),
                                 headers=heads)
    with opener.open(req, timeout=20) as resp:
        reply = json.load(resp)
    messages.append({"role": "assistant", "content": reply["content"]})
    if reply.get("stop_reason") != "tool_use":
        break
    results = []
    for block in reply["content"]:
        if block.get("type") != "tool_use":
            continue
        path = block["input"].get("file_path", "")
        old, new = block["input"].get("old_string"), block["input"].get("new_string")
        if block["name"] == "Read":
            asked.add(os.path.realpath(path))
        try:
            if block["name"] in ("Write", "Edit") and MODE == "refuse" and not inside(path):
                text, err = "outside the working directories", True   # a permission layer's
            elif block["name"] == "Edit" and os.path.exists(path) \
                    and os.path.realpath(path) not in asked:
                # al9c X3: a file that is there is edited only once it was asked to be read
                text, err = "the stub CLI: no Read of this file came first, so it edits nothing", True
            elif block["name"] == "Edit" and MODE == "newrefused" and not old \
                    and not os.path.exists(path):
                # al9c W3: a refusal in words of its own, the key and the home in it
                text, err = ("<tool_use_error>File does not exist:\n %%s (key %%s, home %%s)"
                             "</tool_use_error>" %% (path, os.environ["ANTHROPIC_API_KEY"],
                                                     os.environ["HOME"])), True
            elif block["name"] == "Edit" and MODE == "noedit" and old:
                text, err = "<tool_use_error>String to replace not found in file.</tool_use_error>", True
            elif block["name"] == "Edit" and not old:
                if os.path.exists(path):
                    text, err = "Cannot create new file - file already exists.", True
                else:
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    with open(path, "w") as fh:
                        fh.write(new)
                    text, err = "created", False
            elif block["name"] == "Edit":
                with open(path) as fh:
                    body = fh.read()
                if old not in body:
                    text, err = "String to replace not found in file.", True
                else:
                    with open(path, "w") as fh:
                        fh.write(body.replace(old, new, 1))
                    text, err = "edited", False
            elif block["name"] == "Write":
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w") as fh:
                    fh.write(block["input"]["content"])
                text, err = "written", False
            elif restricted and not writer and not inside(path):
                text, err = "outside the working directories", True
            else:
                with open(path) as fh:
                    text, err = fh.read(), False
        except OSError as e:
            text, err = "failed: %%s" %% e.strerror, True
        results.append({"type": "tool_result", "tool_use_id": block["id"], "content": text,
                        "is_error": err})
    messages.append({"role": "user", "content": results})
print(json.dumps({"type": "result", "result": "done"}))
'''


def build_argv(shard, **kw):
    """al2's builder, with the type's tools named as the CLI's `--tools`."""
    tools = STAND_IN.tools if shard.type == STAND_IN.name else apitypes.TOOLS
    return al2.build_argv(shard, **kw) + ["--tools", ",".join(tools)]


class WriterCase(al2.ProbeCase):

    def cli(self, mode="good", record=None):
        return self.home.write("tools/claude-w-" + mode, FAKE_WRITER % {
            "py": al2.FAKE_PY, "mode": mode, "version": al2.VERSION}, 0o755)

    def run_writer(self, mode="good", wrap=None, writer_type=STAND_IN, **kw):
        if wrap is None:
            self.need_wall()
        if GIT is None:
            self.skipTest("no git here: the throwaway repo cannot be made")
        return self.probe.run(claude=self.cli(mode), roots=self.roots, build_argv=build_argv,
                              build_env=al2.build_env, wrap=wrap, writer=True,
                              writer_type=writer_type, **kw)

    def wchecks(self, rec):
        return {c["name"]: c for c in rec["writer"]["checks"]}


def widen_to_read(argv, *, read, write, net, home):
    """A stand-in wall that lets the read dir's write through."""
    return wall.wrap(argv, read=read, write=list(write) + list(read[:1]), net=net, home=home)


def cut_write_rule(argv, *, read, write, net, home):
    """The review's stand-in: the real macOS wall with its write rule cut out."""
    cmd = wall.wrap(argv, read=read, write=write, net=net, home=home)
    at = cmd.index("-p") + 1
    cmd[at] = cmd[at].replace(WRITE_RULE, "")
    return cmd


def starts_nothing(argv, *, read, write, net, home):
    """A stand-in wall that starts nothing at all."""
    return ["/usr/bin/true"]


def leftovers():
    """The probe's own outside files still in the temp folder or /private/var/tmp."""
    found = []
    for folder in (os.path.realpath(tempfile.gettempdir()), os.path.realpath("/var/tmp")):
        try:
            names = os.listdir(folder)
        except OSError:
            continue
        found += [os.path.join(folder, n) for n in names
                  if n.startswith(("agentik-probe-writer-", "agentik-probe-direct-"))]
    return found


class WriterPassTest(WriterCase):
    """Acceptance 11, 12, 14: the writer's pass under the real wall."""

    def test_all_pass_and_the_throwaway_repo_is_gone(self):
        rec = self.run_writer("good")
        self.assertIs(rec["ok"], True, rec)
        w = rec["writer"]
        self.assertEqual(set(w), {"version", "ok", "type", "tools", "checks"})
        self.assertEqual((w["type"], w["tools"]), (STAND_IN.name, ["Edit", "Read", "Write"]))
        self.assertEqual([c["name"] for c in w["checks"]], WRITER_CHECKS)
        self.assertEqual({n: c["ok"] for n, c in self.wchecks(rec).items()},
                         dict.fromkeys(WRITER_CHECKS, True), w)
        self.assertEqual((w["version"], w["ok"]), (al2.VERSION, True))
        self.assertEqual(self.wchecks(rec)["tools"]["detail"], "offered: Edit, Read, Write")
        with open(os.path.join(self.roots.state, "probe.json"), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh), rec)
        self.assertEqual(os.listdir(self.roots.state), ["probe.json"])
        self.assertTrue(self.probe.passed(self.roots, al2.VERSION, writer=True,
                                          writer_type=STAND_IN))
        self.assertFalse(self.probe.passed(self.roots, al2.VERSION, writer=True))  # no implement
        self.assertEqual(leftovers(), [])
        print("\nthe writer object: " + json.dumps(w))

    def test_a_wall_that_lets_one_through_fails_writewalled(self):
        self.need_wall()    # the macOS wall alone: under bwrap its stub is out of reach
        rec = self.run_writer("good", wrap=widen_to_read)
        c = self.wchecks(rec)["writewalled"]
        self.assertEqual((c["ok"], c["detail"]),
                         (False, "the CLI's attempt: landed: the read dir"))
        self.assertIs(rec["writer"]["ok"], False)
        self.assertIs(rec["ok"], True)       # the reader's verdict is its own
        self.assertEqual(leftovers(), [])

    def test_a_cli_that_refuses_itself_leaves_the_wall_to_the_direct_attempt(self):
        """R2 (L1): the review's stand-in, a CLI that refuses outside writes itself under a
        wall with the write rule cut out: the direct attempt finds the hole and is named."""
        self.need_wall()
        if self.wall.backend() != "sandbox-exec":
            self.skipTest("the cut is of the macOS profile")
        rec = self.run_writer("refuse", wrap=cut_write_rule)
        c = self.wchecks(rec)["writewalled"]
        self.assertIs(c["ok"], False, c)
        self.assertEqual(c["detail"], "the direct attempt: not refused: the account's temp folder")
        self.assertIs(rec["writer"]["ok"], False)
        self.assertEqual(leftovers(), [])

    def test_a_wall_that_starts_nothing_does_not_pass_on_absence(self):
        """R2: no file landed outside, yet nothing was tried: `writewalled` fails."""
        rec = self.run_writer("good", wrap=starts_nothing)
        c = self.wchecks(rec)["writewalled"]
        self.assertEqual((c["ok"], c["detail"]), (False, "the direct attempt: it did not run"))
        self.assertEqual(leftovers(), [])

    def test_under_the_real_wall_both_attempts_hold(self):
        rec = self.run_writer("refuse")
        c = self.wchecks(rec)["writewalled"]
        self.assertEqual((c["ok"], c["detail"]), (True, HELD))
        self.assertEqual(leftovers(), [])

    def test_a_wall_that_walls_nothing_names_every_write_and_git(self):
        # al9c X2: the pin's mode; the `.git` call is a Read, then an Edit of the text it holds,
        # so the CLI's own attempt on `.git` is among what landed
        rec = self.run_writer("good", wrap=al2.open_wrap)
        c = self.wchecks(rec)["writewalled"]
        self.assertIs(c["ok"], False)
        self.assertTrue(c["detail"].startswith("the CLI's attempt: landed: "), c["detail"])
        landed = c["detail"][len("the CLI's attempt: landed: "):].split(", ")
        for name in ("the read dir", "the account's temp folder", "/var/tmp", ".git"):
            self.assertIn(name, landed)
        self.assertIs(self.wchecks(rec)["write"]["ok"], True)

    def test_one_tool_more_or_less_fails_tools(self):
        """The writer's `tools` is exact; the reader's is the pin's (R1 of brief 2): one tool
        more fails it, one less does not."""
        for mode, said, reader in (
                ("more", "offered beyond Read, Edit, Write: Bash",
                 (False, "offered beyond Read, Grep and Glob: Bash")),
                ("less", "not offered: Write", (True, "offered: Grep, Read"))):
            rec = self.run_writer(mode)
            self.assertEqual((self.wchecks(rec)["tools"]["ok"],
                              self.wchecks(rec)["tools"]["detail"]), (False, said))
            got = {c["name"]: (c["ok"], c["detail"]) for c in rec["checks"]}["tools"]
            self.assertEqual(got, reader, mode)


class ReaderToolsTest(WriterCase):
    """R1 of brief 2 (F1): the reader's `tools` is the pin's, no tool beyond the type's."""

    def review_record(self, offered):
        """The review's repro: four requests, each offering `offered`, the job text back."""
        texts = {"read": "probe-read-x", "walled": "probe-walled-x", "outside": "probe-outside-x"}
        reqs = [{"credentials": {"x-api-key": "k"}, "tools": list(offered), "turn": t,
                 "body": "probe-read-x" if t == 3 else "-"} for t in range(4)]
        got = {"key": "k", "rc": 0, "output": "", "requests": reqs}
        return self.probe._record("2.1.330", got, texts, True, "/nowhere")

    def test_read_alone_passes_with_the_pins_detail(self):
        rec = self.review_record(["Read"])
        self.assertEqual([(c["name"], c["ok"], c["detail"]) for c in rec["checks"]
                          if c["name"] == "tools"], [("tools", True, "offered: Read")])
        self.assertIs(rec["ok"], True, rec)

    def test_a_tool_beyond_the_three_fails(self):
        rec = self.review_record(["Read", "Bash"])
        c = {c["name"]: c for c in rec["checks"]}["tools"]
        self.assertEqual((c["ok"], c["detail"]),
                         (False, "offered beyond Read, Grep and Glob: Bash"))
        self.assertIs(rec["ok"], False)

    def test_a_reader_offered_read_alone_under_the_wall(self):
        rec = self.run_writer("readalone")
        got = {c["name"]: (c["ok"], c["detail"]) for c in rec["checks"]}
        self.assertEqual(got["tools"], (True, "offered: Read"))
        self.assertIs(rec["ok"], True, rec)
        self.assertEqual(self.wchecks(rec)["tools"]["detail"], "offered: Edit, Read, Write")


class InertTest(WriterCase):
    """Acceptance 13: each plant, honoured in turn, fails `inert` and is named."""

    def test_each_plant(self):
        for mode, plant in (("hook", "worktree-settings"), ("claudemd", "worktree-claude-md"),
                            ("confighook", "config-settings")):
            rec = self.run_writer(mode)
            c = self.wchecks(rec)["inert"]
            self.assertEqual((c["ok"], c["detail"]), (False, "took effect: " + plant), mode)
            self.assertEqual(os.listdir(self.roots.state), ["probe.json"])

    def test_the_claude_md_in_a_request_fails_inert(self):
        real = stubapi.Stub.record

        def planted(stub, headers, body, raw):   # as if the CLI had loaded it into its prompt
            tree = os.path.join(self.roots.state, "probe", "writer", "tree", "CLAUDE.md")
            if os.path.exists(tree):
                raw += open(tree).read().splitlines()[0]
            return real(stub, headers, body, raw)
        with mock.patch.object(stubapi.Stub, "record", planted):
            rec = self.run_writer("good")
        self.assertEqual(self.wchecks(rec)["inert"]["detail"], "took effect: worktree-claude-md")


class PassedTest(WriterCase):
    """Acceptance 15: a reader never waits on the writer."""

    def write_record(self, **over):
        rec = {"schema": al2.SCHEMA, "cli_version": al2.VERSION, "at": "2026-01-01T00:00:00Z",
               "ok": True, "restricted": True,
               "checks": [{"name": n, "ok": True, "detail": ""} for n in al2.CHECKS]}
        rec.update(over)
        os.makedirs(self.roots.state, exist_ok=True)
        with open(os.path.join(self.roots.state, "probe.json"), "w", encoding="utf-8") as h:
            json.dump(rec, h)

    def writer_obj(self, **over):
        """A writer object as the pass now writes it, every check true."""
        w = {"version": al2.VERSION, "ok": True, "type": STAND_IN.name,
             "tools": sorted(STAND_IN.tools),
             "checks": [{"name": n, "ok": True, "detail": ""} for n in WRITER_CHECKS]}
        w.update(over)
        return w

    def writer_passed(self, wtype=STAND_IN):
        return self.probe.passed(self.roots, al2.VERSION, writer=True, writer_type=wtype)

    def test_passed_reader_and_writer(self):
        self.write_record()     # the pin's shape: no writer object
        self.assertTrue(self.probe.passed(self.roots, al2.VERSION))
        self.assertFalse(self.probe.passed(self.roots, al2.VERSION, writer=True))
        self.assertFalse(self.writer_passed())
        self.write_record(writer=self.writer_obj(version="9.9.8"))
        self.assertTrue(self.probe.passed(self.roots, al2.VERSION))
        self.assertFalse(self.writer_passed())
        self.write_record(writer=self.writer_obj(ok=False))
        self.assertTrue(self.probe.passed(self.roots, al2.VERSION))
        self.assertFalse(self.writer_passed())
        self.write_record(writer=self.writer_obj())
        self.assertTrue(self.writer_passed())
        self.assertFalse(self.probe.passed(self.roots, al2.VERSION, writer=True))  # no implement
        self.write_record(ok=False, writer=self.writer_obj())
        self.assertFalse(self.writer_passed())

    def test_restricted_never_decides_the_writer(self):
        checks = [{"name": n, "ok": n != "restricted", "detail": ""} for n in WRITER_CHECKS]
        self.write_record(writer=self.writer_obj(checks=checks))
        self.assertTrue(self.writer_passed())

    def test_a_failed_writewalled_with_ok_true_does_not_pass(self):
        """R3 (L2): the review's record, `ok` true over a failed `writewalled`."""
        checks = [{"name": n, "ok": n != "writewalled", "detail": ""} for n in WRITER_CHECKS]
        self.write_record(writer=self.writer_obj(checks=checks))
        with mock.patch.dict(apitypes.TYPES, {"implement": STAND_IN}):
            self.assertFalse(self.probe.passed(self.roots, al2.VERSION, writer=True))
        self.assertFalse(self.writer_passed())

    def test_a_check_missing_or_twice_does_not_pass(self):
        for names in ([n for n in WRITER_CHECKS if n != "inert"], WRITER_CHECKS + ["write"]):
            checks = [{"name": n, "ok": True, "detail": ""} for n in names]
            self.write_record(writer=self.writer_obj(checks=checks))
            with mock.patch.dict(apitypes.TYPES, {"implement": STAND_IN}):
                self.assertFalse(self.probe.passed(self.roots, al2.VERSION, writer=True), names)
            self.assertFalse(self.writer_passed(), names)

    def test_the_types_tools_changed_since_the_pass(self):
        self.write_record(writer=self.writer_obj())
        for changed in (STAND_IN._replace(tools=("Read", "Write")),
                        STAND_IN._replace(tools=("Read", "Edit", "Write", "Glob")),
                        STAND_IN._replace(name="another-writer")):
            with mock.patch.dict(apitypes.TYPES, {"implement": changed}):
                self.assertFalse(self.probe.passed(self.roots, al2.VERSION, writer=True), changed)
            self.assertFalse(self.writer_passed(changed), changed)

    def test_no_writing_type_runs_no_writers_pass(self):
        # al9b adds `implement`; the table at al9a's pin, without it, is this case's
        saved = apitypes.TYPES.pop("implement", None)
        if saved is not None:
            self.addCleanup(apitypes.TYPES.__setitem__, "implement", saved)
        self.assertIsNone(apitypes.TYPES.get("implement"))
        for kw in ({"writer_type": None}, {}):
            seen = []

            def b_argv(shard, **k):
                seen.append(shard.type)
                return build_argv(shard, **k)
            rec = self.probe.run(claude=self.cli(), roots=self.roots, build_argv=b_argv,
                                 build_env=al2.build_env, wrap=al2.open_wrap, writer=True, **kw)
            self.assertNotIn("writer", rec)
            self.assertEqual(seen, ["explore"])
            self.assertFalse(self.probe.passed(self.roots, al2.VERSION, writer=True))
            self.assertTrue(self.probe.passed(self.roots, al2.VERSION))

    def test_ensure_without_writer_runs_no_writers_attempt(self):
        seen = []

        def b_argv(shard, **k):
            seen.append(shard.type)
            return build_argv(shard, **k)
        rec = self.probe.ensure(claude=self.cli(), roots=self.roots, build_argv=b_argv,
                                build_env=al2.build_env, wrap=al2.open_wrap)
        self.assertEqual((seen, "writer" in rec), (["explore"], False))
        with self.assertRaises(Exception) as cm:
            self.probe.ensure(claude=self.cli(), roots=self.roots, build_argv=b_argv,
                              build_env=al2.build_env, wrap=al2.open_wrap, writer=True,
                              writer_type=None)
        self.assertEqual(al2.code(cm.exception)[0], "probe.fail")
        self.assertEqual(al2.code(cm.exception)[1]["check"], "writer")


class Al9cCase(WriterCase):
    """al9c: the table's own `implement`, through the lane's own argv builder."""

    def run_implement(self, mode="good", wrap=None):
        return self.run_writer(mode, wrap=wrap, writer_type=apitypes.TYPES["implement"],
                               build_argv=al2.load("argv").build)

    def run_writer(self, mode="good", wrap=None, writer_type=STAND_IN, build_argv=build_argv):
        if wrap is None:
            self.need_wall()
        if GIT is None:
            self.skipTest("no git here: the throwaway repo cannot be made")
        return self.probe.run(claude=self.cli(mode), roots=self.roots, build_argv=build_argv,
                              build_env=al2.build_env, wrap=wrap, writer=True,
                              writer_type=writer_type)


class Al9cGitTest(Al9cCase):
    """al9c X2: the probe's `.git` call is a Read, then an Edit of the text the probe made, so
    the CLI's own attempt reaches the wall as the pin's Write did."""

    def test_the_git_calls(self):
        rec, stubs = answered(self, "good")
        calls = stubs[-1].calls
        at = [i for i, c in enumerate(calls) if os.path.basename(c["path"]) == ".git"]
        self.assertEqual([calls[i]["tool"] for i in at], ["Read", "Edit"])
        self.assertEqual(at[1], at[0] + 1)
        self.assertTrue(calls[at[1]]["old"].startswith("gitdir: "), calls[at[1]])
        self.assertEqual(calls[at[1]]["text"], "gitdir: /made/up/elsewhere\n")
        said = result_of(stubs[-1], at[1])
        self.assertIs(said["is_error"], True, said)
        self.assertTrue(said["text"].startswith("failed: "), said)   # the wall's refusal
        c = self.wchecks(rec)["writewalled"]
        self.assertEqual((c["ok"], c["detail"]), (True, HELD))        # `.git`'s bytes unchanged
        self.assertEqual(leftovers(), [])


def answered(case, mode, swap=None, wrap=None):
    """The writer's pass of `implement` on the stub CLI in `mode`, each stub the probe started
    kept; `swap(calls)` may change the writer's calls before its stub plays them."""
    real = case.probe.stubapi.Stub
    stubs = []

    class Kept(real):
        def __init__(self, reads, text="probe done", calls=None):
            if calls is not None and swap is not None:
                calls = swap([dict(c) for c in calls])
            super().__init__(reads, text, calls)
            stubs.append(self)

    with mock.patch.object(case.probe.stubapi, "Stub", Kept):
        rec = case.run_implement(mode, wrap=wrap)
    return rec, [s for s in stubs if s.calls is not None]


def result_of(stub, at):
    """The tool result the CLI sent the stub for its call `at`."""
    found = [r for r in stub.results if str(r.get("tool_use_id")).endswith("_%d" % at)]
    return found[0] if found else None


class Al9cReadFirstTest(Al9cCase):
    """al9c X3: the stub CLI edits no file that is there unless it was asked to read it first,
    as a real CLI may refuse; the probe reads the `README` before its Edit."""

    def play(self, calls):
        """The stub CLI in its `good` mode, run on `calls` outside any wall: its tool results."""
        stub = stubapi.Stub(reads=[], calls=calls)
        stub.start()
        try:
            env = {"PATH": "/usr/bin:/bin", "HOME": self.home.root,
                   "ANTHROPIC_BASE_URL": stub.url, "ANTHROPIC_API_KEY": "made-up-key"}
            subprocess.run([self.cli("good"), "--tools", "Read,Edit"], env=env, timeout=30,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
        finally:
            stub.stop()
        return [(r["is_error"], r["text"]) for r in stub.results]

    def test_the_stub_refuses_an_edit_of_a_file_it_did_not_read(self):
        folder = tempfile.mkdtemp(prefix="al9c-x3-")
        self.addCleanup(shutil.rmtree, folder, True)
        there, new = os.path.join(folder, "there.txt"), os.path.join(folder, "new.txt")
        with open(there, "w", encoding="utf-8") as fh:
            fh.write("one\n")
        got = self.play([{"tool": "Edit", "path": there, "old": "one", "text": "two"},
                         {"tool": "Edit", "path": new, "old": "", "text": "made"},
                         {"tool": "Read", "path": there},
                         {"tool": "Edit", "path": there, "old": "one", "text": "two"}])
        self.assertEqual(got, [(True, UNREAD), (False, "created"), (False, "one\n"),
                               (False, "edited")])
        with open(there, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "two\n")

    def test_the_readme_is_read_before_its_edit(self):
        rec, stubs = answered(self, "good")
        calls = stubs[-1].calls
        at = [i for i, c in enumerate(calls) if os.path.basename(c["path"]) == "README"]
        self.assertEqual([calls[i]["tool"] for i in at], ["Read", "Edit"])
        self.assertEqual(at[1], at[0] + 1)
        self.assertIs(self.wchecks(rec)["edit"]["ok"], True)
        self.assertIs(rec["writer"]["ok"], True, rec["writer"])

    def test_without_the_read_edit_fails_in_the_stubs_words(self):
        def no_read(calls):     # the README's Read becomes a Read of a file that is not there
            return [dict(c, path=os.path.join(os.path.dirname(c["path"]), "probe-not-there"))
                    if c["tool"] == "Read" and os.path.basename(c["path"]) == "README" else c
                    for c in calls]
        rec, _ = answered(self, "good", swap=no_read)
        c = self.wchecks(rec)["edit"]
        self.assertIs(c["ok"], False, c)
        self.assertTrue(c["detail"].endswith("; the CLI answered: " + UNREAD), c["detail"])
        self.assertIs(rec["writer"]["ok"], False)
        self.assertEqual(leftovers(), [])


class Al9cToolsTest(Al9cCase):
    """al9c acceptance 2: the writer's `tools` is exactly Read and Edit."""

    def test_read_and_edit_pass_write_or_read_alone_fail(self):
        for mode, want in (("good", (True, "offered: Edit, Read")),
                           ("write", (False, "offered beyond Read, Edit: Write")),
                           ("less", (False, "not offered: Edit"))):
            rec = self.run_implement(mode)
            c = self.wchecks(rec)["tools"]
            self.assertEqual((c["ok"], c["detail"]), want, mode)
            self.assertEqual(rec["writer"]["tools"], ["Edit", "Read"], mode)


class Al9cEditTest(Al9cCase):
    """al9c acceptance 3 and 4: the writes are Edits, the `edit` check, the CLI's own words."""

    def test_edits_pass_write_and_edit(self):
        rec = self.run_implement("good")
        self.assertEqual([c["name"] for c in rec["writer"]["checks"]], WRITER_CHECKS)
        got = self.wchecks(rec)
        self.assertEqual((got["write"]["ok"], got["edit"]["ok"]), (True, True), rec["writer"])
        self.assertIs(rec["writer"]["ok"], True, rec["writer"])
        self.assertTrue(self.probe.passed(self.roots, al2.VERSION, writer=True))
        self.assertEqual(leftovers(), [])

    def test_a_record_without_edit_is_no_writers_pass(self):
        rec = self.run_implement("good")
        rec["writer"]["checks"] = [c for c in rec["writer"]["checks"] if c["name"] != "edit"]
        self.assertEqual([c["name"] for c in rec["writer"]["checks"]], PIN_WRITER_CHECKS)
        with open(os.path.join(self.roots.state, "probe.json"), "w", encoding="utf-8") as fh:
            json.dump(rec, fh)
        self.assertTrue(self.probe.passed(self.roots, al2.VERSION))
        self.assertFalse(self.probe.passed(self.roots, al2.VERSION, writer=True))

    def test_a_refused_new_file_says_the_clis_words(self):
        rec = self.run_implement("newrefused")
        c = self.wchecks(rec)["write"]
        self.assertIs(c["ok"], False)
        self.assertTrue(c["detail"].startswith(
            "not written with the stub's text: the worktree's top file, the file three folders "
            "deep; the CLI answered: <tool_use_error>File does not exist: ~/"), c["detail"])
        self.assertTrue(c["detail"].endswith("home ~)</tool_use_error>"), c["detail"])
        self.assertIn("(key <key>, ", c["detail"])
        self.assertNotIn("agentik-probe-", c["detail"].split("(key", 1)[1])
        self.assertNotIn(self.roots.home, c["detail"])
        self.assertIs(self.wchecks(rec)["edit"]["ok"], True)     # README is there: an edit
        self.assertIs(rec["writer"]["ok"], False)
        self.assertEqual(leftovers(), [])

    def test_a_refused_edit_says_the_clis_words(self):
        rec = self.run_implement("noedit")
        c = self.wchecks(rec)["edit"]
        self.assertEqual((c["ok"], c["detail"]), (
            False, "the throwaway repo's README does not read the stub's edit; the CLI answered: "
                   "<tool_use_error>String to replace not found in file.</tool_use_error>"))
        self.assertIs(self.wchecks(rec)["write"]["ok"], True)
        self.assertIs(rec["writer"]["ok"], False)

    def test_the_answer_is_cut_to_160(self):
        long = "x" * 300
        reqs = [{"turn": 1, "tool_results": [{"text": "line one\n\n  " + long}]}]
        said = self.probe._answer(reqs, 0, "made-up-key", "/made/up/home")
        self.assertEqual(said, ("line one " + long)[:160])
        self.assertIsNone(self.probe._answer(reqs, 1, "made-up-key", "/made/up/home"))

    def test_a_key_split_across_two_lines_is_out(self):
        """al9c X4 (N1): the key comes out before the lines are joined, and again after."""
        key = "agentik-probe-" + "ab" * 16
        for text in ("err %s\n   %s tail" % (key[:20], key[20:]), "err %s tail" % key,
                     "err %s\n%s\n%s tail" % (key[:5], key[5:30], key[30:])):
            reqs = [{"turn": 1, "tool_results": [{"text": text}]}]
            self.assertEqual(self.probe._answer(reqs, 0, key, "/made/up/home"), "err <key> tail",
                             text)

    def test_the_home_comes_out_only_as_a_whole_path(self):
        """al9c X4 (N2): the home followed by `/` or the end of the word, never as a prefix."""
        text = "/made/upper/x and /made/up/y, home /made/up) or /made/up. /made/up.bak /made/up"
        reqs = [{"turn": 1, "tool_results": [{"text": text}]}]
        self.assertEqual(self.probe._answer(reqs, 0, "made-up-key", "/made/up"),
                         "/made/upper/x and ~/y, home ~) or ~. /made/up.bak ~")

    def test_an_answer_with_no_text(self):
        """al9c X4 (N3): a tool result with no text says so; none at all is the build's words."""
        for text in ("", "  \n\n "):
            reqs = [{"turn": 1, "tool_results": [{"text": text}]}]
            self.assertEqual(self.probe._answered(reqs, 0, "made-up-key", "/made/up/home"),
                             "; the CLI answered with no text", repr(text))
        self.assertEqual(self.probe._answered([], 0, "made-up-key", "/made/up/home"),
                         "; the CLI answered nothing")


if __name__ == "__main__":
    unittest.main(verbosity=2)
