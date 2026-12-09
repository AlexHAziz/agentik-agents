#!/usr/bin/python3
"""Executor model choice: coder and reviewer picks from the bead's own menu.

    python3 tests/test_exec_choose.py [Class]
"""
import os
import sys
import types
import unittest

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.realpath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "routing"))
sys.path.insert(0, os.path.join(REPO, "executor"))
from agentik_exec.choose import Choice, assess_bead, choose_coder, choose_reviewer  # noqa: E402
from agentik_routing.menu import MenuEntry  # noqa: E402
from agentik_routing.protocol import BeadWork, Prior, WorktreeRef  # noqa: E402


def _claude(rid, model, cap, cost, pin, pout):
    return MenuEntry(rid, model, "anthropic", "opencode", {"max_output_tokens": 8192}, cap, cost,
                     {"input_usd_per_mtok": pin, "output_usd_per_mtok": pout}, None)


HAIKU = _claude("haiku", "claude-haiku-5-5", 3, 0.06, 0.10, 0.50)
SONNET = _claude("sonnet", "claude-sonnet-5-5", 4, 0.6, 2.0, 10.0)
OPUS = _claude("opus", "claude-opus-5-5", 5, 1.2, 4.0, 20.0)
QWEN_CODER = MenuEntry("coder", "qwen3-coder", "local", "opencode", {"max_output_tokens": 8192},
                       3, 90.0, None, "http://127.0.0.1:8010/v1")


def bead(kind="code", menu=(HAIKU, SONNET, OPUS), cap=100.0, prior=(), findings=None,
         task="do it", files=("a.py",)):
    ctx = {"files": list(files), "run": []}
    if findings is not None:
        ctx["findings"] = findings
    return BeadWork("b1", 1, kind, task, ctx, WorktreeRef("/tmp/w", "br"), tuple(menu), cap,
                    tuple(Prior(m, o) for m, o in prior), None)


class ChooseTests(unittest.TestCase):
    def test_code_bead_takes_first_entry_at_or_above_difficulty(self):
        b = bead(kind="code", menu=[HAIKU, SONNET, OPUS])
        self.assertEqual(choose_coder(b, 4).entry.model, "claude-sonnet-5-5")
        self.assertEqual(choose_coder(b, 1).entry.model, "claude-haiku-5-5")

    def test_falls_back_to_strongest_when_none_capable(self):
        self.assertEqual(choose_coder(bead(menu=[HAIKU]), 5).entry.model, "claude-haiku-5-5")

    def test_empty_menu_is_no_model(self):
        c = choose_coder(bead(menu=[]), 2)
        self.assertEqual(c.failure.kind, "no_model")
        self.assertIsNone(c.entry)

    def test_over_cap_is_budget_not_downgrade(self):
        c = choose_coder(bead(menu=[HAIKU, OPUS], cap=0.5), 5)
        self.assertEqual(c.failure.kind, "budget")
        self.assertEqual(c.entry.model, "claude-opus-5-5")
        self.assertIn("claude-opus-5-5", c.failure.reason)

    def test_local_entries_ignore_cap(self):
        self.assertIsNone(choose_coder(bead(menu=[QWEN_CODER], cap=None), 2).failure)
        self.assertIsNone(choose_coder(bead(menu=[QWEN_CODER], cap=0.01), 2).failure)

    def test_fix_bead_climbs_from_prior_model(self):
        b = bead(kind="fix", menu=[HAIKU, SONNET, OPUS],
                 prior=[("claude-haiku-5-5", "failed_round")],
                 findings=[{"severity": "important", "file": "a.py", "line": 1, "message": "x"}])
        self.assertEqual(choose_coder(b, 3).entry.model, "claude-sonnet-5-5")

    def test_fix_bead_reads_findings_as_parsed_from_a_batch(self):
        # batch_from_json freezes context: each finding arrives as a mapping proxy
        finding = types.MappingProxyType({"severity": "critical", "file": "a.py", "line": 1,
                                          "message": "x"})
        b = bead(kind="fix", menu=[HAIKU, SONNET, OPUS],
                 prior=[("claude-haiku-5-5", "failed_round")], findings=(finding,))
        self.assertEqual(choose_coder(b, 5).entry.model, "claude-opus-5-5")  # climbs two

    def test_fix_bead_gives_up_on_top_after_two_failures(self):
        b = bead(kind="fix", menu=[HAIKU, OPUS],
                 prior=[("claude-opus-5-5", "failed_round"), ("claude-opus-5-5", "failed_round")])
        self.assertEqual(choose_coder(b, 5).failure.kind, "give_up")

    def test_interrupted_never_counts_toward_give_up(self):
        o = "claude-opus-5-5"
        b = bead(kind="fix", menu=[HAIKU, OPUS],
                 prior=[(o, "interrupted"), (o, "interrupted"), (o, "failed_round")])
        self.assertIsNone(choose_coder(b, 5).failure)

    def test_interrupted_between_failed_rounds_is_ignored(self):
        o = "claude-opus-5-5"
        b = bead(kind="fix", menu=[HAIKU, OPUS],
                 prior=[(o, "failed_round"), (o, "interrupted"), (o, "failed_round")])
        self.assertEqual(choose_coder(b, 5).failure.kind, "give_up")

    def test_trailing_interrupted_retries_same_model_without_climbing(self):
        b = bead(kind="fix", menu=[HAIKU, SONNET, OPUS],
                 prior=[("claude-haiku-5-5", "failed_round"), ("claude-sonnet-5-5", "interrupted")])
        c = choose_coder(b, 3)
        self.assertIsNone(c.failure)
        self.assertEqual(c.entry.model, "claude-sonnet-5-5")

    def test_give_up_ignores_earlier_done(self):
        o = "claude-opus-5-5"
        b = bead(kind="fix", menu=[HAIKU, OPUS],
                 prior=[(o, "done"), (o, "failed_round"), (o, "failed_round")])
        self.assertEqual(choose_coder(b, 5).failure.kind, "give_up")

    def test_fix_bead_on_top_after_one_failure_stays(self):
        b = bead(kind="fix", menu=[HAIKU, OPUS], prior=[("claude-opus-5-5", "failed_round")])
        c = choose_coder(b, 5)
        self.assertIsNone(c.failure)
        self.assertEqual(c.entry.model, "claude-opus-5-5")

    def test_fix_bead_whose_model_left_the_menu_is_chosen_afresh(self):
        b = bead(kind="fix", menu=[SONNET], prior=[("claude-haiku-5-5", "failed_round")])
        self.assertEqual(choose_coder(b, 2).entry.model, "claude-sonnet-5-5")

    def test_reviewer_prefers_first_capability_four_and_may_be_coders_model(self):
        b = bead(kind="review", menu=[HAIKU, SONNET, OPUS], prior=[("claude-sonnet-5-5", "done")])
        c = choose_reviewer(b)
        self.assertEqual(c.entry.model, "claude-sonnet-5-5")
        self.assertEqual(c.difficulty, 0)
        self.assertIsInstance(c, Choice)

    def test_reviewer_takes_strongest_when_none_reaches_four(self):
        self.assertEqual(choose_reviewer(bead(kind="review", menu=[QWEN_CODER])).entry.model,
                         "qwen3-coder")

    def test_reviewer_empty_menu_is_no_model(self):
        self.assertEqual(choose_reviewer(bead(kind="review", menu=[])).failure.kind, "no_model")

    def test_assess_uses_chat_or_fallback(self):
        b = bead(task="Rename a variable", files=["a.py"])
        self.assertEqual(assess_bead(b, lambda s, u: '{"difficulty": 3, "class": "refactor", "reason": "r"}'), 3)
        self.assertEqual(assess_bead(b, None), 2)

    def test_assess_survives_chat_errors(self):
        def boom(s, u):
            raise RuntimeError("down")
        self.assertEqual(assess_bead(bead(), boom), 2)


if __name__ == "__main__":
    unittest.main()
