#!/usr/bin/python3
"""Executor Codex adapter: argv and env, usage-limit detection, read-only review.

The flags and event shape are pinned only against tests/fakes/fake_codex.py.

    python3 tests/test_exec_codex.py [Class]
"""
import contextlib
import dataclasses
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.realpath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "routing"))
sys.path.insert(0, os.path.join(REPO, "executor"))
sys.path.insert(0, HERE)
from agentik_exec import codex_run  # noqa: E402
from agentik_exec.codex_run import CodexLimit, review_codex, run_codex  # noqa: E402
from agentik_exec.config import ExecConfig  # noqa: E402
from agentik_exec.safety import ConfigGuard  # noqa: E402
from agentik_routing.menu import MenuEntry  # noqa: E402
from agentik_routing.protocol import BeadWork, ReviewRef, WorktreeRef  # noqa: E402

FAKE = os.path.join(HERE, "fakes", "fake_codex.py")
CODEX = MenuEntry("codex", "gpt-codex", "codex", "codex", {"reasoning": "high"}, 4, 0.5,
                  None, None)
PASS = '{"verdict":"pass","findings":[]}'


@contextlib.contextmanager
def patched_environ(**kw):
    old = dict(os.environ)
    os.environ.update(kw)
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(old)


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@invalid",
                           "-c", "commit.gpgsign=false"] + list(args),
                          cwd=str(cwd), check=True, capture_output=True, text=True).stdout.strip()


class CodexBase(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.tmp = Path(self._td.name)
        remote, clone = self.tmp / "remote.git", self.tmp / "clone"
        git(self.tmp, "init", "-q", "--bare", str(remote))
        git(self.tmp, "clone", "-q", str(remote), str(clone))
        (clone / "a.py").write_text("x = 1\n")
        git(clone, "add", "a.py")
        git(clone, "commit", "-q", "-m", "base")
        self.base = git(clone, "rev-parse", "HEAD")
        self.wt = self.tmp / "wt"
        git(clone, "worktree", "add", "-q", "-b", "factory/bd-1-1", str(self.wt), self.base)
        state = self.tmp / "state"
        self.home = self.tmp / "codex-home"
        self.home.mkdir()
        self.cfg = ExecConfig(codex=FAKE, codex_home=self.home, lock_dir=state / "locks",
                              log_dir=state / "logs")
        self.plan_path = self.tmp / "plan.json"
        self.record = self.tmp / "record.json"
        env = patched_environ(FAKE_CODEX_PLAN=str(self.plan_path),
                              FAKE_CODEX_RECORD=str(self.record))
        env.__enter__()
        self.addCleanup(env.__exit__, None, None, None)

    def plan(self, **kw):
        self.plan_path.write_text(json.dumps(kw))

    def recorded(self):
        return json.loads(self.record.read_text()) if self.record.exists() else None

    def bead(self, files, **ctx):
        context = {"files": list(files), "run": ["make test"], "base_sha": self.base}
        context.update(ctx)
        return BeadWork("bd-1", 1, "code", "write hello", context,
                        WorktreeRef(str(self.wt), "factory/bd-1-1"), (CODEX,), None, (), None)

    def review_bead(self, roles=("correctness",)):
        (self.wt / "a.py").write_text("x = 2\n")
        git(self.wt, "commit", "-q", "-am", "work")
        head = git(self.wt, "rev-parse", "HEAD")
        ctx = {"base_sha": self.base, "files": ["a.py"], "run": ["make test"]}
        return BeadWork("bd-1", 1, "review", "make x two", ctx,
                        WorktreeRef(str(self.wt), "factory/bd-1-1"), (CODEX,), None, (),
                        ReviewRef(head, tuple(roles)))


class RunCodexTests(CodexBase):
    def test_codex_argv_and_env(self):
        self.plan(edits={"a.py": "x\n"})
        with patched_environ(SSH_AUTH_SOCK="/s", OPENAI_API_KEY="sk-x", CODEX_HOME="/elsewhere",
                             OPENCODE_CONFIG="/c"):
            r = run_codex(self.cfg, self.bead(files=["a.py"], plan_excerpt="step one of the plan"),
                          CODEX)
        rec = self.recorded()
        self.assertEqual(rec["argv"][1:8], ["exec", "--json", "--sandbox", "workspace-write",
                                            "--skip-git-repo-check", "-m", "gpt-codex"])
        self.assertIn("model_reasoning_effort=high", rec["argv"])
        self.assertEqual(rec["argv"][-2], "--")
        self.assertIn("write hello", rec["argv"][-1])
        self.assertIn("Plan excerpt", rec["argv"][-1])
        self.assertIn("step one of the plan", rec["argv"][-1])
        self.assertEqual(rec["env"]["CODEX_HOME"], str(self.cfg.codex_home))
        self.assertEqual(rec["env"]["GIT_SSH_COMMAND"], "false")
        for name in ("SSH_AUTH_SOCK", "OPENAI_API_KEY", "OPENCODE_CONFIG",
                     "OPENCODE_CONFIG_CONTENT", "OPENCODE_PURE"):
            self.assertNotIn(name, rec["env"])
        self.assertEqual(os.path.realpath(rec["cwd"]), os.path.realpath(str(self.wt)))
        self.assertEqual(r.outcome, "ok")
        self.assertEqual(r.changed, ("a.py",))
        self.assertEqual(git(self.wt, "rev-parse", "HEAD"), r.commit)
        self.assertEqual(git(self.wt, "rev-parse", "HEAD~1"), self.base)

    def test_usage_limit_raises_codex_limit(self):
        self.plan(error="You've hit your usage limit. Try again at 4pm.")
        with self.assertRaises(CodexLimit) as cm:
            run_codex(self.cfg, self.bead(files=["a.py"]), CODEX)
        self.assertIn("usage limit", str(cm.exception))

    def test_rate_limit_is_case_insensitive_and_message_has_no_env(self):
        self.plan(error="Rate Limit reached", print_env="HOME")
        with self.assertRaises(CodexLimit) as cm:
            run_codex(self.cfg, self.bead(files=["a.py"]), CODEX)
        self.assertEqual(str(cm.exception), "Rate Limit reached")
        self.assertNotIn(os.environ["HOME"], str(cm.exception))

    def test_other_error_is_run_failed_not_limit(self):
        self.plan(error="model exploded")
        r = run_codex(self.cfg, self.bead(files=["a.py"]), CODEX)
        self.assertEqual(r.outcome, "run_failed")

    def test_limit_text_outside_json_error_event_is_ignored(self):
        self.plan(message="the usage limit is a topic", exit_code=1)
        r = run_codex(self.cfg, self.bead(files=["a.py"]), CODEX)
        self.assertEqual(r.outcome, "run_failed")

    def test_missing_codex_home_runs_nothing(self):
        cfg = dataclasses.replace(self.cfg, codex_home=None)
        r = run_codex(cfg, self.bead(files=["a.py"]), CODEX)
        self.assertEqual(r.outcome, "run_failed")
        self.assertEqual(r.reason, "codex_home not configured")
        self.assertIsNone(r.commit)
        self.assertTrue(r.log_path.exists())
        self.assertIsNone(self.recorded())

    def test_nonexistent_codex_home_runs_nothing(self):
        cfg = dataclasses.replace(self.cfg, codex_home=self.tmp / "nope")
        r = run_codex(cfg, self.bead(files=["a.py"]), CODEX)
        self.assertEqual((r.outcome, r.reason), ("run_failed", "codex_home not configured"))
        self.assertIsNone(self.recorded())

    def test_out_of_scope_edit_uses_shared_fold(self):
        self.plan(edits={"b.py": "y\n"})
        r = run_codex(self.cfg, self.bead(files=["a.py"]), CODEX)
        self.assertEqual(r.outcome, "out_of_scope")
        self.assertIn("b.py", r.reason)
        self.assertEqual(git(self.wt, "rev-parse", "HEAD"), self.base)

    def test_empty_diff(self):
        self.plan()
        r = run_codex(self.cfg, self.bead(files=["a.py"]), CODEX)
        self.assertEqual((r.outcome, r.reason), ("empty_diff", "no changes"))

    def test_bad_context_runs_nothing(self):
        r = run_codex(self.cfg, self.bead(files=["a.py"], base_sha="nothex"), CODEX)
        self.assertEqual(r.outcome, "run_failed")
        self.assertIsNone(self.recorded())

    def test_nonzero_exit_is_run_failed(self):
        self.plan(edits={"a.py": "x\n"}, exit_code=3)
        r = run_codex(self.cfg, self.bead(files=["a.py"]), CODEX)
        self.assertEqual(r.outcome, "run_failed")

    def test_config_tamper_is_detected(self):
        self.plan(edits={"a.py": "x\n"})
        orig = ConfigGuard.changed
        ConfigGuard.changed = lambda self: ["fake-config"]
        self.addCleanup(setattr, ConfigGuard, "changed", orig)
        r = run_codex(self.cfg, self.bead(files=["a.py"]), CODEX)
        self.assertEqual(r.outcome, "git_config_tampered")

    def test_tamper_wins_over_usage_limit(self):
        self.plan(error="You've hit your usage limit.")
        orig = ConfigGuard.changed
        ConfigGuard.changed = lambda self: ["fake-config"]
        self.addCleanup(setattr, ConfigGuard, "changed", orig)
        r = run_codex(self.cfg, self.bead(files=["a.py"]), CODEX)
        self.assertEqual(r.outcome, "git_config_tampered")

    def test_timeout_kills_and_fails(self):
        self.plan(sleep=30)
        old = codex_run.CODEX_TIMEOUT
        codex_run.CODEX_TIMEOUT = 1
        self.addCleanup(setattr, codex_run, "CODEX_TIMEOUT", old)
        r = run_codex(self.cfg, self.bead(files=["a.py"]), CODEX)
        self.assertEqual(r.outcome, "run_failed")
        self.assertIn("timed out", r.log_path.read_text())

    def test_attempt_home_removed(self):
        self.plan(edits={"a.py": "x\n"})
        run_codex(self.cfg, self.bead(files=["a.py"]), CODEX)
        d = self.cfg.log_dir.parent / "codex-home"
        self.assertFalse((d / "bd-1-1").exists())

    def test_events_land_in_log(self):
        self.plan(edits={"a.py": "x\n"}, message="done")
        r = run_codex(self.cfg, self.bead(files=["a.py"]), CODEX)
        self.assertIn("agent_message", r.log_path.read_text())


class ReviewCodexTests(CodexBase):
    def test_review_is_read_only(self):
        self.plan(message=PASS)
        v = review_codex(self.cfg, self.review_bead(), CODEX)
        rec = self.recorded()
        self.assertIn("read-only", rec["argv"])
        self.assertNotIn("workspace-write", rec["argv"])
        self.assertEqual(rec["env"]["CODEX_HOME"], str(self.cfg.codex_home))
        self.assertIn("+x = 2", rec["argv"][-1])
        self.assertIn("make x two", rec["argv"][-1])
        self.assertTrue(v[0].passed)
        self.assertEqual((v[0].role, v[0].model), ("correctness", "gpt-codex"))

    def test_one_fresh_run_per_role(self):
        self.plan(message=PASS)
        vs = review_codex(self.cfg, self.review_bead(roles=["correctness", "design"]), CODEX)
        self.assertEqual([v.role for v in vs], ["correctness", "design"])
        self.assertEqual(self.recorded()["count"], 2)

    def test_invalid_output_retries_once_then_fails_closed(self):
        self.plan(message="not json")
        vs = review_codex(self.cfg, self.review_bead(), CODEX)
        self.assertEqual(self.recorded()["count"], 2)
        self.assertFalse(vs[0].passed)
        self.assertEqual(vs[0].findings[0].severity, "important")
        self.assertIn("reviewer_output_invalid", vs[0].findings[0].message)

    def test_retry_can_recover(self):
        self.plan(message=["not json", PASS])
        vs = review_codex(self.cfg, self.review_bead(), CODEX)
        self.assertTrue(vs[0].passed)

    def test_pass_with_important_finding_does_not_pass(self):
        self.plan(message='{"verdict":"pass","findings":[{"severity":"important",'
                          '"file":"a.py","line":1,"message":"m"}]}')
        self.assertFalse(review_codex(self.cfg, self.review_bead(), CODEX)[0].passed)

    def test_limit_raises(self):
        self.plan(error="usage limit reached")
        with self.assertRaises(CodexLimit):
            review_codex(self.cfg, self.review_bead(), CODEX)

    def test_missing_codex_home_fails_with_reason(self):
        cfg = dataclasses.replace(self.cfg, codex_home=None)
        vs = review_codex(cfg, self.review_bead(roles=["correctness", "design"]), CODEX)
        self.assertEqual([v.passed for v in vs], [False, False])
        self.assertIn("codex_home not configured", vs[0].findings[0].message)
        self.assertIsNone(self.recorded())

    def test_bad_base_sha_fails_closed_without_running(self):
        b = self.review_bead()
        b = dataclasses.replace(b, context=dict(b.context, base_sha="zz"))
        vs = review_codex(self.cfg, b, CODEX)
        self.assertFalse(vs[0].passed)
        self.assertIsNone(self.recorded())

    def test_multibyte_diff_prompt_fits_one_argv_element(self):
        self.plan(message=PASS)
        b = self.review_bead()
        (self.wt / "a.py").write_text("s = '%s'\n" % ("\u20ac" * 70000))
        git(self.wt, "commit", "-q", "-am", "big")
        b = dataclasses.replace(b, review=ReviewRef(git(self.wt, "rev-parse", "HEAD"),
                                                    ("correctness",)))
        vs = review_codex(self.cfg, b, CODEX)
        self.assertTrue(vs[0].passed, vs[0].findings)
        prompt = self.recorded()["argv"][-1]
        self.assertLessEqual(len(prompt.encode("utf-8")), 100000)
        self.assertIn("[diff truncated]", prompt)
        self.assertTrue(prompt.rstrip().endswith("DIFF>>>"))

    def test_no_review_ref_returns_empty(self):
        self.assertEqual(review_codex(self.cfg, self.bead(files=["a.py"]), CODEX), [])


if __name__ == "__main__":
    unittest.main()
