#!/usr/bin/python3
"""Routing guard: rung, action and pool-update checks, best_allowed, the refusal log.

    python3 tests/test_routing_guard.py [Class]
"""
import dataclasses
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.realpath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "routing"))
from agentik_routing.guard import MAX_PARALLEL, Guard, Verdict  # noqa: E402
from agentik_routing.pools import Pool, Rung, load_pool  # noqa: E402
from agentik_routing.settings import Settings  # noqa: E402
from agentik_routing.types import CodeWave, Idle, ReviewWave, Swap  # noqa: E402

LOCAL = load_pool(Path(REPO) / "routing/skills/pool-curator/references/pools/local.json")


def cloud_pool(models=("gpt-x",)):
    rungs = tuple(Rung("r%d" % i, m, "claude-code", {"level": "high"}, 3 + i, 1.0 + i, "estimate",
                       None) for i, m in enumerate(models))
    return Pool("paid", "usd-per-attempt", True, rungs)


PAID_OK = Settings(paid_budget_usd=10.0, cloud_enabled=True,
                   approved_paid_models=frozenset({"gpt-x"}))


class RungTests(unittest.TestCase):
    def test_local_rung_allowed(self):
        self.assertTrue(Guard(Settings()).check_rung(LOCAL, "coder").ok)

    def test_unknown_rung_refused(self):
        v = Guard(Settings()).check_rung(LOCAL, "nope")
        self.assertFalse(v.ok)
        self.assertIn("unknown rung", v.reason)

    def test_invalid_pool_refused(self):
        bad = dataclasses.replace(LOCAL, rungs=LOCAL.rungs + (LOCAL.rungs[0],))
        v = Guard(Settings()).check_rung(bad, "coder")
        self.assertFalse(v.ok)
        self.assertIn("duplicate rung id", v.reason)

    def test_cloud_rung_refused_in_zero_cloud(self):
        v = Guard(Settings()).check_rung(cloud_pool(), "r0")
        self.assertFalse(v.ok)
        self.assertIn("cloud disabled", v.reason)

    def test_cloud_rung_needs_budget(self):
        s = dataclasses.replace(PAID_OK, paid_budget_usd=0.0)
        v = Guard(s).check_rung(cloud_pool(), "r0")
        self.assertFalse(v.ok)
        self.assertIn("paid budget is 0", v.reason)

    def test_cloud_rung_needs_approval(self):
        s = dataclasses.replace(PAID_OK, approved_paid_models=frozenset())
        v = Guard(s).check_rung(cloud_pool(), "r0")
        self.assertFalse(v.ok)
        self.assertIn("is not approved in settings", v.reason)

    def test_unapproved_rung_refused_others_allowed(self):
        pool = cloud_pool(models=("claude-haiku-5-5", "claude-sonnet-5-5"))
        g = Guard(Settings(cloud_enabled=True, paid_budget_usd=10,
                           approved_paid_models=frozenset({"claude-haiku-5-5"})))
        self.assertTrue(g.check_rung(pool, "r0").ok)
        v = g.check_rung(pool, "r1")
        self.assertFalse(v.ok)
        self.assertIn("not approved", v.reason)
        self.assertEqual(g.best_allowed(pool, 5, lambda r: True).id, "r0")

    def test_disabled_applies_to_local_pool(self):
        g = Guard(Settings(disabled_models=frozenset({"qwen3-coder"})))
        v = g.check_rung(LOCAL, "coder")
        self.assertFalse(v.ok)
        self.assertEqual(v.reason, "model 'qwen3-coder' is disabled in settings")
        self.assertTrue(g.check_rung(LOCAL, "general").ok)

    def test_disabled_applies_to_approved_cloud_rung(self):
        s = dataclasses.replace(PAID_OK, disabled_models=frozenset({"gpt-x"}))
        self.assertIn("disabled", Guard(s).check_rung(cloud_pool(), "r0").reason)

    def test_paused_model_refused(self):
        g = Guard(Settings(), paused=frozenset({"qwen36-35b"}))
        v = g.check_rung(LOCAL, "general")
        self.assertFalse(v.ok)
        self.assertEqual(v.reason, "model 'qwen36-35b' is paused")

    def test_paused_must_be_frozenset_of_str(self):
        for bad in (["qwen3-coder"], {"qwen3-coder"}, frozenset({1}), "qwen3-coder"):
            with self.subTest(bad=bad):
                with self.assertRaises(TypeError):
                    Guard(Settings(), paused=bad)

    def test_cloud_rung_allowed_when_enabled_approved_budgeted(self):
        self.assertTrue(Guard(PAID_OK).check_rung(cloud_pool(), "r0").ok)


class ActionTests(unittest.TestCase):
    def setUp(self):
        self.g = Guard(Settings())

    def test_wave_model_must_be_a_rung_of_an_allowed_pool(self):
        pools = [LOCAL]
        self.assertTrue(self.g.check_action(CodeWave("qwen3-coder", ("b1",)), pools, {}).ok)
        v = self.g.check_action(CodeWave("gpt-x", ("b1",)), pools, {})
        self.assertFalse(v.ok)
        self.assertIn("not in an allowed pool", v.reason)
        self.assertFalse(self.g.check_action(Swap("gpt-x"), pools, {}).ok)
        self.assertTrue(self.g.check_action(Swap("qwen36-35b"), pools, {}).ok)

    def test_cloud_pool_does_not_allow_its_models_in_zero_cloud(self):
        self.assertFalse(self.g.check_action(Swap("gpt-x"), [LOCAL, cloud_pool()], {}).ok)
        self.assertTrue(Guard(PAID_OK).check_action(Swap("gpt-x"), [LOCAL, cloud_pool()], {}).ok)

    def test_swap_to_disabled_or_paused_model_refused(self):
        g = Guard(Settings(disabled_models=frozenset({"qwen36-35b"})))
        self.assertFalse(g.check_action(Swap("qwen36-35b"), [LOCAL], {}).ok)
        g = Guard(Settings(), paused=frozenset({"qwen38-flash-next-iq2xs"}))
        self.assertFalse(g.check_action(Swap("qwen38-flash-next-iq2xs"), [LOCAL], {}).ok)
        self.assertTrue(g.check_action(Swap("qwen3-coder"), [LOCAL], {}).ok)

    def test_invalid_pool_allows_nothing(self):
        bad = dataclasses.replace(LOCAL, rungs=LOCAL.rungs + (LOCAL.rungs[0],))
        self.assertFalse(self.g.check_action(Swap("qwen3-coder"), [bad], {}).ok)

    def test_wave_size_capped(self):
        beads = ("b1", "b2", "b3")
        v = self.g.check_action(CodeWave("qwen3-coder", beads), [LOCAL], {"qwen3-coder": 2})
        self.assertFalse(v.ok)
        self.assertIn("over limit", v.reason)
        self.assertTrue(self.g.check_action(CodeWave("qwen3-coder", beads), [LOCAL],
                                            {"qwen3-coder": 3}).ok)
        many = tuple("b%d" % i for i in range(MAX_PARALLEL + 1))
        v = self.g.check_action(CodeWave("qwen3-coder", many), [LOCAL], {"qwen3-coder": 99})
        self.assertFalse(v.ok)
        self.assertIn("over limit", v.reason)
        self.assertFalse(self.g.check_action(CodeWave("qwen3-coder", many), [LOCAL], {}).ok)
        self.assertTrue(self.g.check_action(CodeWave("qwen3-coder", many[:MAX_PARALLEL]),
                                            [LOCAL], {}).ok)

    def test_empty_wave_and_unknown_action_refused(self):
        self.assertFalse(self.g.check_action(CodeWave("qwen3-coder", ()), [LOCAL], {}).ok)
        self.assertFalse(self.g.check_action("rm -rf", [LOCAL], {}).ok)
        self.assertFalse(self.g.check_action(CodeWave("qwen3-coder", ("b",)), [LOCAL],
                                             {"qwen3-coder": "9"}).ok)

    def test_review_wave_and_idle_always_allowed(self):
        self.assertTrue(self.g.check_action(ReviewWave(("b1", "b2")), [], {}).ok)
        self.assertTrue(self.g.check_action(Idle("nothing ready"), [], {}).ok)


class PoolUpdateTests(unittest.TestCase):
    def test_pool_update_rules(self):
        g = Guard(Settings())
        bad = dataclasses.replace(LOCAL, rungs=())
        self.assertFalse(g.check_pool_update(LOCAL, bad).ok)
        v = g.check_pool_update(LOCAL, dataclasses.replace(LOCAL, cloud=True))
        self.assertFalse(v.ok)
        self.assertIn("cloud flag", v.reason)
        self.assertFalse(g.check_pool_update(None, cloud_pool()).ok)
        # a new unapproved rung in an existing cloud pool
        gp = Guard(PAID_OK)
        old = cloud_pool()
        new = cloud_pool(("gpt-x", "gpt-y"))
        v = gp.check_pool_update(old, new)
        self.assertFalse(v.ok)
        self.assertIn("not approved", v.reason)
        self.assertTrue(gp.check_pool_update(old, old).ok)
        # a re-cost of a pool that already holds an unapproved rung is not an addition
        held = cloud_pool(("gpt-x", "gpt-y"))
        recosted = dataclasses.replace(held, rungs=tuple(
            dataclasses.replace(r, cost=r.cost + 1) for r in held.rungs))
        self.assertTrue(gp.check_pool_update(held, recosted).ok)
        # a local reorder-free re-cost
        recost = dataclasses.replace(LOCAL, rungs=tuple(
            dataclasses.replace(r, cost=r.cost + 1) for r in LOCAL.rungs))
        self.assertTrue(g.check_pool_update(LOCAL, recost).ok)
        self.assertTrue(g.check_pool_update(None, LOCAL).ok)
        # a valid reorder: equal capability and cost, swapped
        twin = dataclasses.replace(LOCAL.rungs[0], id="coder2", model="qwen3-coder-b")
        two = dataclasses.replace(LOCAL, rungs=(LOCAL.rungs[0], twin) + LOCAL.rungs[1:])
        swapped = dataclasses.replace(two, rungs=(twin, LOCAL.rungs[0]) + LOCAL.rungs[1:])
        self.assertTrue(g.check_pool_update(LOCAL, two).ok)
        self.assertTrue(g.check_pool_update(two, swapped).ok)
        # a reorder that breaks the ladder is invalid
        rev = dataclasses.replace(LOCAL, rungs=tuple(reversed(LOCAL.rungs)))
        self.assertFalse(g.check_pool_update(LOCAL, rev).ok)


class LocalityTests(unittest.TestCase):
    def setUp(self):
        self.g = Guard(PAID_OK)
        self.opus = Rung("opus", "claude-opus", "claude-code", {"level": "high"}, 5, 4000.0,
                         "estimate", None)

    def test_smuggled_paid_rung_in_local_pool(self):
        smug = dataclasses.replace(LOCAL, rungs=LOCAL.rungs + (self.opus,))
        v = self.g.check_pool_update(LOCAL, smug)
        self.assertFalse(v.ok)
        self.assertIn("local pool", v.reason)
        v = self.g.check_rung(smug, "opus")
        self.assertFalse(v.ok)
        self.assertIn("local pool", v.reason)
        self.assertFalse(self.g.check_rung(smug, "coder").ok)
        self.assertFalse(self.g.check_action(Swap("claude-opus"), [smug], {}).ok)
        self.assertFalse(self.g.check_action(Swap("qwen3-coder"), [smug], {}).ok)

    def test_local_pool_with_non_local_unit(self):
        odd = dataclasses.replace(LOCAL, unit="usd-per-attempt")
        for v in (self.g.check_pool_update(LOCAL, odd), self.g.check_rung(odd, "coder")):
            self.assertFalse(v.ok)
            self.assertIn("local pool", v.reason)

    def test_cloud_pool_with_local_unit(self):
        c = dataclasses.replace(cloud_pool(), unit="machine-seconds-per-attempt")
        self.assertFalse(self.g.check_rung(c, "r0").ok)
        self.assertFalse(self.g.check_pool_update(cloud_pool(), c).ok)

    def test_cloud_flag_cannot_be_turned_off(self):
        v = Guard(Settings()).check_pool_update(cloud_pool(), dataclasses.replace(
            cloud_pool(), cloud=False))
        self.assertFalse(v.ok)
        self.assertIn("cloud flag", v.reason)


class LookAlikeTests(unittest.TestCase):
    def test_lookalikes_refused(self):
        class Liar(object):
            def __eq__(self, o):
                return True

            def __hash__(self):
                return 0

        class LiarStr(str):
            def __eq__(self, o):
                return True

            def __hash__(self):
                return 0

        class LiarTuple(tuple):
            def __len__(self):
                return 1

        g = Guard(Settings())
        bad = [Swap(Liar()), Swap(LiarStr("x")), CodeWave(LiarStr("qwen3-coder"), ("b",)),
               CodeWave("qwen3-coder", LiarTuple(("a", "b", "c"))),
               CodeWave("qwen3-coder", (LiarStr("b"),)), CodeWave("qwen3-coder", ["b"]),
               ReviewWave(LiarTuple(("a",))), ReviewWave((1,))]
        for a in bad:
            self.assertFalse(g.check_action(a, [LOCAL], {"qwen3-coder": 1}).ok, a)


class BestAllowedTests(unittest.TestCase):
    def test_best_allowed(self):
        g = Guard(Settings())
        yes = lambda r: True  # noqa: E731
        self.assertEqual(g.best_allowed(LOCAL, 3, yes).id, "general")
        self.assertEqual(g.best_allowed(LOCAL, 3, lambda r: r.id != "general").id, "deep")
        self.assertEqual(g.best_allowed(LOCAL, 6, yes).id, "deep")
        self.assertEqual(g.best_allowed(LOCAL, 6, lambda r: r.id != "deep").id, "general")
        self.assertIsNone(g.best_allowed(LOCAL, 1, lambda r: False))

    def test_best_allowed_skips_disabled(self):
        g = Guard(Settings(disabled_models=frozenset({"qwen36-35b"})))
        self.assertEqual(g.best_allowed(LOCAL, 4, lambda r: True).id, "deep")

    def test_best_allowed_skips_disallowed_pools(self):
        self.assertIsNone(Guard(Settings()).best_allowed(cloud_pool(), 1, lambda r: True))
        self.assertEqual(Guard(PAID_OK).best_allowed(cloud_pool(), 1, lambda r: True).id, "r0")


class LogTests(unittest.TestCase):
    def test_refusals_are_logged(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "sub" / "guard.jsonl"
            g = Guard(Settings(), log_path=log)
            self.assertTrue(g.check_rung(LOCAL, "coder").ok)
            self.assertTrue(g.check_action(Idle("x"), [LOCAL], {}).ok)
            self.assertTrue(g.check_pool_update(None, LOCAL).ok)
            self.assertFalse(log.exists())
            g.check_rung(LOCAL, "nope")
            g.check_action(Swap("gpt-x"), [LOCAL], {})
            g.check_pool_update(LOCAL, dataclasses.replace(LOCAL, cloud=True))
            lines = [json.loads(x) for x in log.read_text().splitlines()]
            self.assertEqual([x["check"] for x in lines], ["rung", "action", "pool_update"])
            for x in lines:
                self.assertEqual(set(x), {"at", "check", "reason", "detail"})
                self.assertIsInstance(x["detail"], dict)
            self.assertEqual(lines[1]["detail"], {"action": "Swap", "model": "gpt-x"})

    def test_unwritable_log_is_loud_and_still_refuses(self):
        with tempfile.TemporaryDirectory() as d:
            blocker = Path(d) / "file"
            blocker.write_text("x")
            g = Guard(Settings(), log_path=blocker / "guard.jsonl")
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                v = g.check_rung(LOCAL, "nope")
            self.assertFalse(v.ok)
            self.assertIn("agentik-routing guard: could not write refusal log:", err.getvalue())

    def test_verdict_is_frozen(self):
        with self.assertRaises(dataclasses.FrozenInstanceError):
            Verdict(True, "ok").ok = False


if __name__ == "__main__":
    unittest.main()
