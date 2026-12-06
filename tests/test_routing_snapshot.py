#!/usr/bin/python3
"""Daily skill snapshots: plumbing-only commits to a side branch, user state untouched.

    python3 tests/test_routing_snapshot.py [Class]

Every case works in temp git repos; nothing touches the real repo or the network.
"""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.realpath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "routing"))
from agentik_routing.__main__ import main  # noqa: E402
from agentik_routing.snapshot import snapshot  # noqa: E402

BRANCH = "skills-snapshots"


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=str(repo), check=True, capture_output=True,
                          text=True).stdout


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        git(self.repo, "config", "user.name", "Test")
        git(self.repo, "config", "user.email", "test-user")
        (self.repo / "README").write_text("hi\n")
        self.skill = self.repo / "routing" / "skills" / "router" / "SKILL.md"
        self.skill.parent.mkdir(parents=True)
        self.skill.write_text("v1\n")
        git(self.repo, "add", "README")
        git(self.repo, "commit", "-q", "-m", "init")

    def test_first_snapshot_creates_branch(self):
        sha = snapshot(self.repo)
        self.assertEqual(git(self.repo, "rev-parse", BRANCH).strip(), sha)
        files = git(self.repo, "ls-tree", "-r", "--name-only", BRANCH).split()
        self.assertEqual(files, ["routing/skills/router/SKILL.md"])

    def test_unchanged_returns_none(self):
        snapshot(self.repo)
        self.assertIsNone(snapshot(self.repo))

    def test_change_creates_child_commit(self):
        first = snapshot(self.repo)
        self.skill.write_text("v2\n")
        second = snapshot(self.repo)
        self.assertNotEqual(first, second)
        self.assertEqual(git(self.repo, "rev-parse", second + "^").strip(), first)

    def test_user_state_untouched(self):
        (self.repo / "staged.txt").write_text("s\n")
        git(self.repo, "add", "staged.txt")
        (self.repo / "README").write_text("edited\n")
        self.skill.write_text("v2\n")

        def state():
            return (git(self.repo, "rev-parse", "HEAD"), git(self.repo, "diff", "--cached"),
                    git(self.repo, "status", "--porcelain"))
        before = state()
        snapshot(self.repo)
        self.assertEqual(before, state())

    def test_metrics_in_tree_and_message(self):
        metrics = {"b": 2, "a": 1}
        sha = snapshot(self.repo, metrics=metrics, now_iso="2026-12-06T03:17:00+00:00")
        body = json.dumps(metrics, indent=2, sort_keys=True) + "\n"
        self.assertEqual(git(self.repo, "show", "%s:metrics.json" % BRANCH), body)
        msg = git(self.repo, "log", "-1", "--format=%B", sha)
        self.assertTrue(msg.startswith("skills snapshot 2026-12-06T03:17:00+00:00\n\n{"))
        self.assertIn(body, msg)
        self.assertEqual(git(self.repo, "log", "-1", "--format=%an <%ae>", sha).strip(),
                         "agentik-routing <agentik-routing@localhost>")

    def test_message_carries_diff_summary(self):
        sha1 = snapshot(self.repo, now_iso="2026-12-06T03:17:00+00:00")
        self.assertIn("initial snapshot", git(self.repo, "log", "-1", "--format=%B", sha1))
        self.skill.write_text("v2 changed\n")
        sha2 = snapshot(self.repo, now_iso="2026-12-07T03:17:00+00:00")
        msg = git(self.repo, "log", "-1", "--format=%B", sha2)
        self.assertIn("routing/skills/router/SKILL.md", msg)
        self.assertIn("1 file changed", msg)
        self.assertNotIn("initial snapshot", msg)

    def test_push_uses_remote(self):
        bare = self.root / "origin.git"
        git(self.root, "init", "-q", "--bare", str(bare))
        git(self.repo, "remote", "add", "origin", str(bare))
        sha = snapshot(self.repo, push=True)
        self.assertEqual(git(bare, "rev-parse", BRANCH).strip(), sha)

    def test_push_failure_raises_and_keeps_commit(self):
        git(self.repo, "remote", "add", "origin", str(self.root / "missing.git"))
        with self.assertRaises(subprocess.CalledProcessError):
            snapshot(self.repo, push=True)
        self.assertTrue(git(self.repo, "rev-parse", BRANCH).strip())

    def test_cli_snapshot(self):
        env = {"AGENTIK_ROUTING_SETTINGS": str(self.root / "settings.json")}
        out = io.StringIO()
        with unittest.mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out):
            self.assertEqual(main(["snapshot", "--repo", str(self.repo)]), 0)
            first = out.getvalue().strip()
            self.assertEqual(first, git(self.repo, "rev-parse", BRANCH).strip())
            out.truncate(0)
            out.seek(0)
            self.assertEqual(main(["snapshot", "--repo", str(self.repo)]), 0)
        self.assertEqual(out.getvalue().strip(), "unchanged")

    def test_cli_db_summary_uses_local_pool(self):
        db = self.root / "r.db"
        from agentik_routing import records as R
        for bead, pool in (("a", "local"), ("b", "cloud")):
            R.write_outcome(db, R.OutcomeRecord(
                bead, "d", pool, "code", 2, "fallback", {},
                (R.AttemptRecord("coder", "accepted", 1.0, None),), (), 1.0, "at_most", "coder",
                "2026-12-06T00:00:00Z"))
        env = {"AGENTIK_ROUTING_SETTINGS": str(self.root / "settings.json")}
        with unittest.mock.patch.dict(os.environ, env), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["snapshot", "--repo", str(self.repo), "--db", str(db)]), 0)
        self.assertEqual(json.loads(git(self.repo, "show", "%s:metrics.json" % BRANCH))["outcomes"], 1)

    def test_cli_bad_settings_returns_2(self):
        bad = self.root / "settings.json"
        bad.write_text("{not json")
        err = io.StringIO()
        with unittest.mock.patch.dict(os.environ, {"AGENTIK_ROUTING_SETTINGS": str(bad)}), \
                contextlib.redirect_stderr(err):
            self.assertEqual(main(["snapshot", "--repo", str(self.repo)]), 2)
        self.assertEqual(len(err.getvalue().strip().splitlines()), 1)

    def test_cli_requires_repo(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(main(["snapshot"]), 2)


if __name__ == "__main__":
    unittest.main()
