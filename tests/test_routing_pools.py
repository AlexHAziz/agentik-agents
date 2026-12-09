#!/usr/bin/python3
"""Routing pools: format, shape errors, validation rules, the shipped local pool.

    python3 tests/test_routing_pools.py [Class]
"""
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
from agentik_routing.pools import (  # noqa: E402
    Pool, PoolError, Rung, RUNTIMES, load_pool, pool_from_json, pool_to_json, validate_pool)
from agentik_routing.settings import Settings  # noqa: E402

LOCAL = Path(REPO) / "routing/skills/pool-curator/references/pools/local.json"


def rung(rid, model="m-x", capability=2, cost=300.0, runtime="opencode", effort=None):
    return Rung(rid, model, runtime, effort if effort is not None else {"max_output_tokens": 4096},
                capability, cost, "estimate", None)


def good_rungs():
    return [rung("a", "m-a", 2, 300.0), rung("b", "m-b", 3, 700.0), rung("c", "m-c", 4, 900.0)]


def pool(rungs, cloud=False):
    return Pool("p", "machine-seconds-per-attempt", cloud, tuple(rungs))


class PoolTests(unittest.TestCase):
    def test_shipped_local_pool_is_valid(self):
        p = load_pool(LOCAL)
        self.assertEqual(validate_pool(p, Settings()), [])
        self.assertEqual(p.unit, "machine-seconds-per-attempt")
        self.assertFalse(p.cloud)
        self.assertEqual([r.id for r in p.rungs], ["coder", "general", "deep"])
        got = [(r.model, r.capability, r.cost, r.effort) for r in p.rungs]
        self.assertEqual(got, [
            ("qwen3-coder", 2, 300, {"max_output_tokens": 4096}),
            ("qwen36-35b", 4, 750, {"max_output_tokens": 8192, "thinking": True}),
            ("qwen38-flash-next-iq2xs", 5, 3600, {"max_output_tokens": 8192, "thinking": True}),
        ])
        for r in p.rungs:
            self.assertEqual((r.cost_source, r.runtime), ("estimate", "opencode"))
        self.assertEqual(p.index("general"), 1)
        self.assertEqual(p.rung("deep").capability, 5)
        with self.assertRaises(PoolError):
            p.index("nope")

    def test_each_rule(self):
        a, b, c = good_rungs()
        cases = {
            "duplicate rung id": pool([a, rung("a", "m-b", 3, 700.0), c]),
            "capability": pool([a, b, rung("c", "m-c", 6, 900.0)]),
            "capability ": pool([rung("a", "m-a", 0, 300.0), b, c]),
            "cost": pool([rung("a", "m-a", 2, 0), b, c]),
            "order (cost)": pool([a, rung("b", "m-b", 3, 100.0), c]),
            "order (capability)": pool([a, b, rung("c", "m-c", 2, 900.0)]),
            "identical": pool([a, rung("b", "m-a", 3, 700.0), c]),
            "runtime": pool([a, rung("b", "m-b", 3, 700.0, runtime="vllm"), c]),
            "effort": pool([a, rung("b", "m-b", 3, 700.0, effort={"level": "high"}), c]),
            "not approved": pool([a, b, c], cloud=True),
        }
        for label, p in cases.items():
            with self.subTest(label):
                problems = validate_pool(p, Settings(
                    cloud_enabled=True, approved_paid_models=frozenset({"m-a", "m-b"})))
                self.assertEqual(len(problems), 1, problems)
                self.assertIn(label.split(" (")[0].strip(), problems[0])

    def test_effort_rules(self):
        bad = [
            ("opencode", {}), ("opencode", {"max_output_tokens": 0}),
            ("opencode", {"max_output_tokens": True}),
            ("opencode", {"max_output_tokens": 10, "thinking": "yes"}),
            ("opencode", {"max_output_tokens": 10, "extra": 1}),
            ("claude-code", {}), ("claude-code", {"level": "ultra"}),
            ("claude-code", {"level": "low", "thinking": True}),
        ]
        for runtime, effort in bad:
            with self.subTest(runtime=runtime, effort=effort):
                p = pool([rung("a", "m-a", effort=effort, runtime=runtime)])
                problems = validate_pool(p, Settings(
                    cloud_enabled=True, approved_paid_models=frozenset({"m-a"})))
                self.assertEqual(len(problems), 1, problems)
                self.assertIn("effort", problems[0])

    def test_validate_never_raises_on_junk(self):
        junk = Rung(None, 5, ["x"], "not a mapping", "high", "free", 3, 4)  # type: ignore
        problems = validate_pool(pool([junk, junk]), Settings())
        self.assertTrue(problems)
        self.assertTrue(all(isinstance(m, str) for m in problems))
        self.assertTrue(validate_pool(pool([]), Settings()))

    def test_cloud_pool_with_approved_models_is_valid(self):
        s = Settings(cloud_enabled=True, approved_paid_models=frozenset({"claude-haiku"}),
                     paid_budget_usd=5)
        p = pool([Rung("h", "claude-haiku", "claude-code", {"level": "low"}, 2, 0.01,
                       "estimate", None)], cloud=True)
        self.assertEqual(validate_pool(p, s), [])

    def test_effort_is_read_only(self):
        src = {"max_output_tokens": 4096}
        r = rung("a", effort=src)
        with self.assertRaises(TypeError):
            r.effort["max_output_tokens"] = 1
        src["max_output_tokens"] = 1  # the caller's dict is not aliased
        self.assertEqual(r.effort["max_output_tokens"], 4096)
        self.assertEqual(r, rung("a"))
        self.assertEqual(hash(r), hash(rung("a")))
        self.assertIsInstance(pool_to_json(pool([r]))["rungs"][0]["effort"], dict)
        json.dumps(pool_to_json(pool([r])))

    def test_round_trip_json(self):
        p = load_pool(LOCAL)
        self.assertEqual(pool_from_json(pool_to_json(p)), p)
        self.assertEqual(pool_from_json(json.loads(json.dumps(pool_to_json(p)))), p)
        self.assertEqual(hash(p), hash(pool_from_json(pool_to_json(p))))
        self.assertIn("claude-code", RUNTIMES)

    def test_shape_errors_raise(self):
        good = pool_to_json(load_pool(LOCAL))
        bad = []
        for key in ("name", "unit", "cloud", "rungs"):
            d = dict(good)
            del d[key]
            bad.append(d)
        bad.append(dict(good, rungs="coder"))
        bad.append(dict(good, rungs=["coder"]))
        bad.append(dict(good, cloud="no"))
        for field in ("id", "model", "runtime", "effort", "capability", "cost", "cost_source",
                      "cost_updated_at"):
            d = json.loads(json.dumps(good))
            del d["rungs"][0][field]
            bad.append(d)
        d = json.loads(json.dumps(good))
        d["rungs"][0]["effort"] = [1]
        bad.append(d)
        bad.append([1, 2])
        for data in bad:
            with self.subTest(data=str(data)[:60]):
                with self.assertRaises(PoolError):
                    pool_from_json(data)

    def test_load_pool_bad_json_raises_pool_error(self):
        with tempfile.TemporaryDirectory() as t:
            f = Path(t) / "p.json"
            f.write_text("{nope")
            with self.assertRaises(PoolError):
                load_pool(f)


if __name__ == "__main__":
    unittest.main()
