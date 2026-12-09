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
    CLOUD_UNIT, CODEX_EFFORTS, PRICE_KEYS, PROVIDERS, Pool, PoolError, Rung, RUNTIMES, load_pool,
    pool_from_json, pool_to_json, validate_pool)
from agentik_routing.settings import Settings  # noqa: E402

LOCAL = Path(REPO) / "routing/skills/pool-curator/references/pools/local.json"


def rung(rid, model="m-x", capability=2, cost=300.0, runtime="opencode", effort=None):
    return Rung(rid, model, runtime, effort if effort is not None else {"max_output_tokens": 4096},
                capability, cost, "estimate", None)


def good_rungs():
    return [rung("a", "m-a", 2, 300.0), rung("b", "m-b", 3, 700.0), rung("c", "m-c", 4, 900.0)]


def pool(rungs, cloud=False, unit="machine-seconds-per-attempt"):
    return Pool("p", unit, cloud, tuple(rungs))


LOCAL_JSON = json.loads(LOCAL.read_text())
PRICES = {"input_usd_per_mtok": 2.0, "output_usd_per_mtok": 10.0}
LONG = {"long_above_input_tokens": 100000, "long_input_usd_per_mtok": 4.0,
        "long_output_usd_per_mtok": 15.0}


def cloud_json(provider="anthropic", runtime="opencode", effort=None, prices=PRICES,
               model="claude-sonnet-5-5"):
    r = {"id": "r0", "model": model, "runtime": runtime,
         "effort": effort if effort is not None else {"max_output_tokens": 8192},
         "capability": 4, "cost": 0.6, "cost_source": "estimate", "cost_updated_at": None,
         "provider": provider}
    if prices is not None:
        r["prices"] = prices
    return {"name": "hosted", "unit": "usd-per-attempt", "cloud": True, "rungs": [r]}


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
            "unit": pool([a, b, c], cloud=True),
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
                       "estimate", None)], cloud=True, unit=CLOUD_UNIT)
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


HOSTED = Path(REPO) / "routing/skills/pool-curator/references/pools/hosted.json"


class HostedPoolTests(unittest.TestCase):
    def test_hosted_pool_is_valid_and_ordered(self):
        p = load_pool(HOSTED)
        self.assertEqual(validate_pool(p, Settings()), [])
        self.assertEqual([r.id for r in p.rungs],
                         ["ds-flash", "ds-pro", "haiku", "sonnet", "codex", "opus"])
        self.assertTrue(p.cloud)
        self.assertEqual(p.unit, "usd-per-attempt")

    def test_hosted_claude_prices(self):
        p = load_pool(HOSTED)
        want = {"haiku": ("claude-haiku-5-5", 0.10, 0.50),
                "sonnet": ("claude-sonnet-5-5", 2.0, 10.0),
                "opus": ("claude-opus-5-5", 4.0, 20.0)}
        for rid, (model, pin, pout) in want.items():
            r = p.rung(rid)
            self.assertEqual((r.model, r.provider), (model, "anthropic"))
            self.assertEqual({k: r.prices[k] for k in PRICE_KEYS},
                             {"input_usd_per_mtok": pin, "output_usd_per_mtok": pout})
        self.assertEqual(dict(p.rung("haiku").prices), dict(
            input_usd_per_mtok=0.10, output_usd_per_mtok=0.50, long_above_input_tokens=100000,
            long_input_usd_per_mtok=0.5, long_output_usd_per_mtok=2.5))
        self.assertEqual(validate_pool(p, Settings()), [])
        self.assertEqual(p.rung("codex").provider, "codex")
        self.assertIsNone(p.rung("codex").prices)


class ProviderTests(unittest.TestCase):
    def test_constants(self):
        self.assertEqual(PROVIDERS, ("local", "anthropic", "openai", "codex"))
        self.assertEqual(RUNTIMES, ("opencode", "claude-code", "codex"))
        self.assertEqual(CODEX_EFFORTS, ("low", "medium", "high"))
        self.assertEqual(CLOUD_UNIT, "usd-per-attempt")

    def test_provider_defaults_to_local_and_round_trips(self):
        p = pool_from_json(LOCAL_JSON)
        self.assertTrue(all(r.provider == "local" for r in p.rungs))
        self.assertNotIn("provider", pool_to_json(p)["rungs"][0])  # default not written back
        self.assertNotIn("prices", pool_to_json(p)["rungs"][0])

    def test_cloud_rung_round_trips_with_provider_and_prices(self):
        j = cloud_json()
        p = pool_from_json(j)
        self.assertEqual(p.rungs[0].provider, "anthropic")
        self.assertEqual(dict(p.rungs[0].prices), PRICES)
        self.assertEqual(pool_to_json(p), j)
        self.assertEqual(pool_from_json(pool_to_json(p)), p)

    def test_long_price_triple_accepted(self):
        p = pool_from_json(cloud_json(prices=dict(PRICES, **LONG)))
        self.assertEqual(validate_pool(p, Settings()), [])
        self.assertEqual(pool_to_json(p)["rungs"][0]["prices"], dict(PRICES, **LONG))

    def test_partial_long_price_triple_rejected(self):
        for drop in LONG:
            partial = {k: v for k, v in LONG.items() if k != drop}
            p = pool_from_json(cloud_json(prices=dict(PRICES, **partial)))
            self.assertTrue(validate_pool(p, Settings()), drop)
        p = pool_from_json(cloud_json(prices=dict(PRICES, long_above_input_tokens=0,
                                                  long_input_usd_per_mtok=1,
                                                  long_output_usd_per_mtok=2)))
        self.assertTrue(validate_pool(p, Settings()))

    def test_unknown_price_key_rejected(self):
        p = pool_from_json(cloud_json(prices=dict(PRICES, surprise=1.0)))
        self.assertIn("surprise", " ".join(validate_pool(p, Settings())))

    def test_prices_are_read_only(self):
        r = pool_from_json(cloud_json()).rungs[0]
        with self.assertRaises(TypeError):
            r.prices["input_usd_per_mtok"] = 0

    def test_anthropic_rung_requires_prices_and_opencode(self):
        bad = cloud_json(provider="anthropic", prices=None)
        self.assertIn("prices", " ".join(validate_pool(pool_from_json(bad), Settings())))
        bad = cloud_json(provider="openai", runtime="claude-code", effort={"level": "high"})
        self.assertTrue(validate_pool(pool_from_json(bad), Settings()))

    def test_unknown_provider_rejected(self):
        self.assertIn("provider", " ".join(
            validate_pool(pool_from_json(cloud_json(provider="bedrock")), Settings())))

    def test_codex_provider_requires_codex_runtime_and_reasoning_effort(self):
        ok = cloud_json(provider="codex", runtime="codex", effort={"reasoning": "high"},
                        prices=None)
        self.assertEqual(validate_pool(pool_from_json(ok), Settings()), [])
        for bad in (cloud_json(provider="codex", runtime="opencode",
                               effort={"max_output_tokens": 10}),
                    cloud_json(provider="anthropic", runtime="codex",
                               effort={"reasoning": "high"}),
                    cloud_json(provider="codex", runtime="codex", effort={"reasoning": "max"},
                               prices=None),
                    cloud_json(provider="codex", runtime="codex",
                               effort={"reasoning": "low", "x": 1}, prices=None)):
            with self.subTest(bad=bad["rungs"][0]):
                self.assertTrue(validate_pool(pool_from_json(bad), Settings()))

    def test_local_pool_rejects_non_local_provider(self):
        j = json.loads(json.dumps(LOCAL_JSON))
        j["rungs"][0]["provider"] = "anthropic"
        j["rungs"][0]["prices"] = PRICES
        self.assertTrue(validate_pool(pool_from_json(j), Settings()))

    def test_cloud_pool_must_use_cloud_unit(self):
        j = cloud_json()
        j["unit"] = "dollars"
        self.assertTrue(validate_pool(pool_from_json(j), Settings()))

    def test_unapproved_model_is_not_a_pool_problem(self):
        self.assertEqual(validate_pool(pool_from_json(cloud_json()), Settings()), [])

    def test_prices_must_be_finite_non_negative_with_both_keys(self):
        for bad in ({"input_usd_per_mtok": -1, "output_usd_per_mtok": 1},
                    {"input_usd_per_mtok": 1},
                    {"input_usd_per_mtok": True, "output_usd_per_mtok": 1},
                    {"input_usd_per_mtok": float("nan"), "output_usd_per_mtok": 1},
                    {"input_usd_per_mtok": 1, "output_usd_per_mtok": 1, "cache": 1}):
            with self.subTest(bad=bad):
                self.assertTrue(validate_pool(pool_from_json(cloud_json(prices=bad)), Settings()))

    def test_only_keyed_providers_carry_prices(self):
        codex = cloud_json(provider="codex", runtime="codex", effort={"reasoning": "high"})
        self.assertIn("carry prices", " ".join(validate_pool(pool_from_json(codex), Settings())))
        j = json.loads(json.dumps(LOCAL_JSON))
        j["rungs"][0]["prices"] = {"foo": "bar"}
        self.assertTrue(validate_pool(pool_from_json(j), Settings()))

    def test_bad_provider_or_prices_shape_raises(self):
        j = cloud_json()
        j["rungs"][0]["prices"] = "cheap"
        with self.assertRaises(PoolError):
            pool_from_json(j)


if __name__ == "__main__":
    unittest.main()
