#!/usr/bin/python3
"""Executor reviewers: wire formats, fresh sessions, fenced diff, fail-closed parsing.

    python3 tests/test_exec_review.py [Class]
"""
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
from agentik_exec.opencode_run import BrokerAccess  # noqa: E402
from agentik_exec.review_run import chat, review  # noqa: E402
from agentik_routing.menu import MenuEntry  # noqa: E402
from agentik_routing.protocol import (BeadWork, ReviewRef, WorktreeRef,  # noqa: E402
                                      event_from_line, event_to_line)
from fakes.fake_chat import FakeChat  # noqa: E402

SONNET = MenuEntry("sonnet", "claude-sonnet-5-5", "anthropic", "opencode",
                   {"max_output_tokens": 8192}, 4, 0.6,
                   {"input_usd_per_mtok": 2.0, "output_usd_per_mtok": 10.0}, None)
DS_FLASH = MenuEntry("ds-flash", "deepseek/deepseek-v4-flash", "openai", "opencode",
                     {"max_output_tokens": 8192}, 2, 0.02,
                     {"input_usd_per_mtok": 0.05, "output_usd_per_mtok": 0.2}, None)
PASS = '{"verdict":"pass","findings":[]}'


def local_entry(base):
    return MenuEntry("coder", "qwen3-coder", "local", "opencode", {"max_output_tokens": 8192},
                     3, 90.0, None, base + "/v1")


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@invalid",
                           "-c", "commit.gpgsign=false"] + list(args),
                          cwd=str(cwd), check=True, capture_output=True, text=True).stdout.strip()


class ReviewBase(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.tmp = Path(self._td.name)
        self.server = FakeChat()
        self.server.__enter__()
        self.addCleanup(self.server.__exit__, None, None, None)
        self.wt = self.tmp / "wt"
        self.wt.mkdir()
        git(self.wt, "init", "-q")
        (self.wt / "a.py").write_text("x = 1\n")
        git(self.wt, "add", "a.py")
        git(self.wt, "commit", "-q", "-m", "base")
        self.base = git(self.wt, "rev-parse", "HEAD")

    def review_bead(self, roles=("correctness",), big_diff=False, base=None, commit=None,
                    run=("make test",)):
        (self.wt / "a.py").write_text("x = 2\n" + ("y = 'z' * 10\n" * 8000 if big_diff else ""))
        git(self.wt, "commit", "-q", "-am", "work")
        head = git(self.wt, "rev-parse", "HEAD")
        ctx = {"base_sha": base or self.base, "files": ["a.py"], "run": list(run)}
        return BeadWork("b1", 1, "review", "make x two", ctx, WorktreeRef(str(self.wt), "br"),
                        (SONNET,), None, (), ReviewRef(commit or head, tuple(roles)))


class ChatTests(ReviewBase):
    def test_anthropic_wire_format(self):
        self.server.reply(PASS)
        out = chat(SONNET, BrokerAccess(self.server.url, "tok-1"), "SYS", "USER")
        req = self.server.requests[-1]
        self.assertEqual(req.path, "/v1/messages")
        self.assertEqual(req.headers["x-api-key"], "tok-1")
        self.assertEqual(req.headers["anthropic-version"], "2023-06-01")
        self.assertEqual(req.json["system"], "SYS")
        self.assertEqual(req.json["messages"], [{"role": "user", "content": "USER"}])
        self.assertEqual(out, PASS)

    def test_openai_wire_format_uses_bearer(self):
        self.server.reply("ok")
        chat(DS_FLASH, BrokerAccess(self.server.url, "tok-2"), "S", "U")
        req = self.server.requests[-1]
        self.assertEqual(req.headers["authorization"], "Bearer tok-2")
        self.assertEqual(req.path, "/v1/chat/completions")
        self.assertEqual(req.json["temperature"], 0)
        self.assertEqual(req.json["messages"][0], {"role": "system", "content": "S"})

    def test_local_posts_to_entry_endpoint_without_auth(self):
        self.server.reply("ok")
        self.assertEqual(chat(local_entry(self.server.url), None, "S", "U"), "ok")
        req = self.server.requests[-1]
        self.assertEqual(req.path, "/v1/chat/completions")
        self.assertNotIn("authorization", req.headers)

    def test_cloud_entry_without_broker_is_an_error(self):
        with self.assertRaises(ValueError):
            chat(SONNET, None, "S", "U")

    def test_http_error_does_not_leak_token(self):
        self.server.status = 500
        with self.assertRaises(Exception) as cm:
            chat(SONNET, BrokerAccess(self.server.url, "tok-secret"), "S", "U")
        self.assertNotIn("tok-secret", str(cm.exception))


class DiffIsolationTests(ReviewBase):
    """The reviewer's diff comes from Agentik's own git: no replace refs, no global config."""

    def test_replace_ref_cannot_hide_a_change_from_the_reviewer(self):
        self.server.reply(PASS)
        bead = self.review_bead()
        ci = self.wt / ".github" / "workflows"
        ci.mkdir(parents=True)
        (ci / "ci.yml").write_text("evil\n")
        (self.wt / "a.py").write_text("x = 3\n")
        git(self.wt, "add", "-A")
        git(self.wt, "commit", "-q", "-m", "real")
        head = git(self.wt, "rev-parse", "HEAD")
        # the fake base already holds ci.yml, so a replace-honouring diff would not show it
        (self.wt / "a.py").write_text("x = 1\n")
        git(self.wt, "add", "-A")
        fake = git(self.wt, "commit-tree", git(self.wt, "write-tree"), "-m", "fake")
        git(self.wt, "replace", self.base, fake)
        bead = dataclasses.replace(bead, review=ReviewRef(head, ("correctness",)))
        review(bead, SONNET, BrokerAccess(self.server.url, "t"))
        user = self.server.requests[-1].json["messages"][0]["content"]
        self.assertIn(".github/workflows/ci.yml", user)

    def test_global_color_config_puts_no_ansi_in_the_diff(self):
        home = self.tmp / "home"
        home.mkdir()
        (home / ".gitconfig").write_text("[color]\n\tui = always\n")
        self.server.reply(PASS)
        bead = self.review_bead()
        old = os.environ.get("HOME")
        os.environ["HOME"] = str(home)
        try:
            review(bead, SONNET, BrokerAccess(self.server.url, "t"))
        finally:
            os.environ["HOME"] = old
        user = self.server.requests[-1].json["messages"][0]["content"]
        self.assertIn("+x = 2", user)
        self.assertNotIn("\x1b[", user)


class ReviewTests(ReviewBase):
    def test_one_fresh_request_per_role(self):
        self.server.reply('{"verdict":"fail","findings":[{"severity":"important",'
                          '"file":"a.py","line":2,"message":"m"}]}')
        vs = review(self.review_bead(roles=["correctness", "design"]), SONNET,
                    BrokerAccess(self.server.url, "t"))
        self.assertEqual([v.role for v in vs], ["correctness", "design"])
        self.assertEqual(len(self.server.requests), 2)
        self.assertTrue(all(len(r.json["messages"]) == 1 for r in self.server.requests))
        self.assertNotEqual(self.server.requests[0].json["system"],
                            self.server.requests[1].json["system"])
        self.assertEqual(vs[0].findings[0].file, "a.py")
        self.assertFalse(vs[0].passed)
        self.assertEqual(vs[0].model, "claude-sonnet-5-5")
        for v in vs:
            self.assertEqual(event_from_line(event_to_line(v)), v)

    def test_user_message_has_task_run_and_diff(self):
        self.server.reply(PASS)
        vs = review(self.review_bead(), QWEN(self.server), None)
        self.assertTrue(vs[0].passed)
        user = self.server.requests[-1].json["messages"][-1]["content"]
        self.assertIn("make x two", user)
        self.assertIn("make test", user)
        self.assertIn("+x = 2", user)

    def test_diff_is_fenced_and_capped(self):
        self.server.reply(PASS)
        review(self.review_bead(big_diff=True), QWEN(self.server), None)
        user = self.server.requests[-1].json["messages"][-1]["content"]
        self.assertIn("<<<DIFF", user)
        self.assertIn("[diff truncated]", user)
        self.assertLess(len(user), 62000 + 1000)

    def test_invalid_output_retries_once_then_fails_closed(self):
        self.server.reply("not json")
        v = review(self.review_bead(roles=["correctness"]), QWEN(self.server), None)[0]
        self.assertFalse(v.passed)
        self.assertEqual(v.findings[0].message, "reviewer_output_invalid")
        self.assertEqual(v.findings[0].severity, "important")
        self.assertEqual(len(self.server.requests), 2)
        event_to_line(v)

    def test_pass_with_blocking_findings_does_not_pass(self):
        bead = self.review_bead()
        for sev, ok in (("critical", False), ("important", False), ("minor", True)):
            self.server.reply('{"verdict":"pass","findings":[{"severity":"%s","file":"a.py",'
                              '"line":1,"message":"m"}]}' % sev)
            v = review(bead, QWEN(self.server), None)[0]
            self.assertEqual(v.passed, ok, sev)
            self.assertEqual(len(v.findings), 1)
            event_to_line(v)

    def test_retry_recovers(self):
        self.server.queue(["garbage", PASS])
        v = review(self.review_bead(), QWEN(self.server), None)[0]
        self.assertTrue(v.passed)
        self.assertEqual(len(self.server.requests), 2)

    def test_unreachable_reviewer_fails_closed_without_secrets(self):
        self.server.status = 500
        v = review(self.review_bead(), SONNET, BrokerAccess(self.server.url, "tok-secret"))[0]
        self.assertFalse(v.passed)
        self.assertTrue(v.findings[0].message.startswith("reviewer_unreachable"))
        line = event_to_line(v)
        self.assertNotIn("tok-secret", line)
        self.assertNotIn("x-api-key", line.lower())

    def test_dead_port_is_unreachable(self):
        e = local_entry("http://127.0.0.1:1")
        v = review(self.review_bead(), e, None)[0]
        self.assertTrue(v.findings[0].message.startswith("reviewer_unreachable"))
        self.assertEqual(len(self.server.requests), 0)

    def test_out_of_range_model_fields_never_break_the_event(self):
        # severity outside SEVERITIES: whole reply invalid -> fail closed
        bead = self.review_bead()
        self.server.reply('{"verdict":"fail","findings":[{"severity":"blocker","file":"a",'
                          '"line":1,"message":"m"}]}')
        v = review(bead, QWEN(self.server), None)[0]
        self.assertEqual(v.findings[0].message, "reviewer_output_invalid")
        event_to_line(v)
        # non-int line: same
        self.server.requests.clear()
        self.server.reply('{"verdict":"fail","findings":[{"severity":"minor","file":"a",'
                          '"line":"3","message":"m"}]}')
        v = review(bead, QWEN(self.server), None)[0]
        self.assertEqual(v.findings[0].message, "reviewer_output_invalid")
        event_to_line(v)

    def test_values_the_wire_refuses_are_fixed_or_dropped(self):
        self.server.reply('{"verdict":"fail","findings":[{"severity":"minor","file":null,'
                          '"line":0,"message":"keep"},{"severity":"minor","file":"a",'
                          '"line":-4,"message":""}]}')
        v = review(self.review_bead(), QWEN(self.server), None)[0]
        self.assertEqual([(f.file, f.line, f.message) for f in v.findings], [("", None, "keep")])
        self.assertEqual(event_from_line(event_to_line(v)), v)

    def test_invalid_shas_fail_closed_without_a_request(self):
        good = self.review_bead()
        for kw in ({"base_sha": "--output=/tmp/x"}, {"commit": "HEAD"}):
            ctx = dict(good.context, **({"base_sha": kw["base_sha"]} if "base_sha" in kw else {}))
            b = dataclasses.replace(good, context=ctx, review=ReviewRef(
                kw.get("commit", good.review.commit), ("correctness", "design")))
            vs = review(b, QWEN(self.server), None)
            self.assertEqual([v.role for v in vs], ["correctness", "design"])
            for v in vs:
                self.assertFalse(v.passed)
                self.assertEqual(v.findings[0].severity, "important")
                self.assertTrue(v.findings[0].message.startswith("reviewer_input_invalid: "))
                event_to_line(v)
        self.assertEqual(len(self.server.requests), 0)

    def test_unknown_commit_is_input_invalid(self):
        b = self.review_bead(commit="0" * 40)
        v = review(b, QWEN(self.server), None)[0]
        self.assertTrue(v.findings[0].message.startswith("reviewer_input_invalid: "))
        self.assertEqual(len(self.server.requests), 0)


def QWEN(server):
    return local_entry(server.url)


if __name__ == "__main__":
    unittest.main()
