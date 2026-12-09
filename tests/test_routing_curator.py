#!/usr/bin/python3
"""The pool curator skill: measured local costs, inventory suggestions, guarded pool writes.

    python3 tests/test_routing_curator.py [Class]
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.realpath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "routing"))
from agentik_routing import skills  # noqa: E402
from agentik_routing.guard import Guard  # noqa: E402
from agentik_routing.pools import Pool, Rung, load_pool, pool_to_json  # noqa: E402
from agentik_routing.records import AttemptRecord, OutcomeRecord  # noqa: E402
from agentik_routing.settings import Settings  # noqa: E402
from agentik_routing.types import Suggestion  # noqa: E402

cur = skills.load_script("pool-curator", "curate")
LOCAL = Path(REPO) / "routing/skills/pool-curator/references/pools/local.json"
NOW = "2026-12-06T12:00:00Z"


def outcome(attempts, pool="local"):
    return OutcomeRecord("b", "d", pool, "code", 2, "fallback", {}, tuple(attempts), (), 0.0,
                         "passing", None, "t")


def att(rung_id, seconds, result="accepted"):
    return AttemptRecord(rung_id, result, float(seconds), None)


def coder_history(seconds, result="accepted"):
    return [outcome([att("coder", s, result)]) for s in seconds]


PRICES = {"input_usd_per_mtok": 1.0, "output_usd_per_mtok": 5.0}


def cloud_pool(cost=0.06):
    r = Rung("haiku", "claude-haiku-5-5", "opencode", {"max_output_tokens": 8192}, 3, cost,
             "estimate", None, "anthropic", PRICES)
    return Pool("hosted", "usd-per-attempt", True, (r,))


def cloud_att(usd, tokens_in=None, tokens_out=None, result="accepted"):
    return AttemptRecord("haiku", result, 999.0, None, tokens_in, tokens_out, usd)


class CloudMeasureTests(unittest.TestCase):
    def test_cloud_pool_recosts_from_attempt_usd(self):
        pool = cloud_pool()
        hist = [outcome([cloud_att(u)], pool="hosted") for u in (0.1, 0.2, 0.15, 0.3, 0.12)]
        new = cur.measure_costs(pool, hist, "2026-12-08T00:00:00Z")
        self.assertEqual(new.rung("haiku").cost, 0.15)  # median dollars, not 999 seconds
        self.assertEqual(new.rung("haiku").cost_source, "measured: median usd per attempt (n=5)")

    def test_cloud_attempts_without_usd_are_skipped(self):
        pool = cloud_pool(cost=0.06)
        hist = [outcome([cloud_att(None, 100_000, 10_000)], pool="hosted") for _ in range(9)]
        self.assertEqual(cur.measure_costs(pool, hist, "t").rung("haiku").cost, 0.06)

    def test_cloud_tokens_are_not_priced(self):
        # Summed tokens would price at 0.15 per attempt (cache reads at the full input price);
        # the recorded usd is what was charged.
        pool = cloud_pool()
        hist = [outcome([cloud_att(0.02, 100_000, 10_000)], pool="hosted") for _ in range(5)]
        self.assertEqual(cur.measure_costs(pool, hist, "t").rung("haiku").cost, 0.02)

    def test_cloud_window_keeps_newest_usd_samples(self):
        pool = cloud_pool()
        hist = [outcome([cloud_att(u)], pool="hosted")
                for u in [9.0] * 3 + [0.01, 0.02, 0.03, 0.04, 0.05]]
        new = cur.measure_costs(pool, hist, "t", min_samples=5, window=5)
        self.assertEqual(new.rung("haiku").cost, 0.03)

    def test_cloud_infra_attempts_excluded(self):
        pool = cloud_pool(cost=0.06)
        hist = [outcome([cloud_att(0.5, result="infra")], pool="hosted") for _ in range(9)]
        self.assertEqual(cur.measure_costs(pool, hist, "t").rung("haiku").cost, 0.06)


class MeasureTests(unittest.TestCase):
    def setUp(self):
        self.pool = load_pool(LOCAL)

    def test_measure_costs_median_and_window(self):
        new = cur.measure_costs(self.pool, coder_history([100, 200, 300, 400, 500, 10000]), NOW)
        r = new.rung("coder")
        self.assertEqual(r.cost, 350.0)
        self.assertEqual(r.cost_source, "measured: median wall seconds per attempt (n=6)")
        self.assertEqual(r.cost_updated_at, NOW)
        self.assertEqual(new.rung("general"), self.pool.rung("general"))

    def test_window_keeps_newest(self):
        hist = coder_history([9999] * 3 + [10, 20, 30, 40, 50])
        new = cur.measure_costs(self.pool, hist, NOW, min_samples=5, window=5)
        self.assertEqual(new.rung("coder").cost, 30.0)
        self.assertIn("(n=5)", new.rung("coder").cost_source)

    def test_rounds_to_a_tenth(self):
        new = cur.measure_costs(self.pool, coder_history([1, 2, 2.26, 2.34, 9]), NOW)
        self.assertEqual(new.rung("coder").cost, 2.3)

    def test_measure_costs_too_few_samples_unchanged(self):
        new = cur.measure_costs(self.pool, coder_history([100, 200, 300, 400]), NOW)
        self.assertEqual(new, self.pool)

    def test_measure_costs_excludes_infra(self):
        hist = coder_history([100, 200, 300, 400]) + coder_history([5000, 6000], "infra")
        self.assertEqual(cur.measure_costs(self.pool, hist, NOW), self.pool)

    def test_other_pools_attempts_ignored(self):
        hist = [outcome([att("coder", 1)], pool="elsewhere") for _ in range(6)]
        self.assertEqual(cur.measure_costs(self.pool, hist, NOW), self.pool)

    def test_input_pool_not_mutated(self):
        before = self.pool
        cur.measure_costs(self.pool, coder_history([1, 2, 3, 4, 5]), NOW)
        self.assertEqual(self.pool, before)


class UpdateFileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.path = Path(self.tmp) / "local.json"
        shutil.copyfile(str(LOCAL), str(self.path))
        self.guard = Guard(Settings())

    def test_out_of_order_measurement_refused(self):
        old_bytes = self.path.read_bytes()
        new = cur.measure_costs(load_pool(self.path), coder_history([2000] * 5), NOW)
        self.assertEqual(new.rung("coder").cost, 2000.0)
        v = cur.update_pool_file(self.path, new, self.guard)
        self.assertFalse(v.ok)
        self.assertIn("order", v.reason)
        self.assertEqual(self.path.read_bytes(), old_bytes)
        self.assertEqual(os.listdir(self.tmp), ["local.json"])

    def test_valid_update_written_atomically(self):
        new = cur.measure_costs(load_pool(self.path), coder_history([100, 200, 300, 400, 500]), NOW)
        v = cur.update_pool_file(self.path, new, self.guard)
        self.assertTrue(v.ok)
        raw = self.path.read_text(encoding="utf-8")
        self.assertTrue(raw.endswith("}\n"))
        self.assertEqual(json.loads(raw), pool_to_json(new))
        self.assertEqual(load_pool(self.path).rung("coder").cost, 300.0)
        self.assertEqual(os.listdir(self.tmp), ["local.json"])

    def test_missing_file_propagates_oserror(self):
        with self.assertRaises(OSError):
            cur.update_pool_file(Path(self.tmp) / "nope.json", load_pool(LOCAL), self.guard)


class RecostTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.path = Path(self.tmp) / "local.json"
        shutil.copyfile(str(LOCAL), str(self.path))
        self.sugg = Path(self.tmp) / "suggestions.jsonl"
        self.guard = Guard(Settings())

    def test_recost_writes_a_valid_measurement(self):
        v = cur.recost(self.path, coder_history([100, 200, 300, 400, 500]), NOW, self.guard,
                       self.sugg)
        self.assertTrue(v.ok)
        self.assertEqual(load_pool(self.path).rung("coder").cost, 300.0)
        self.assertFalse(self.sugg.exists())

    def test_refused_recost_leaves_a_suggestion(self):
        old = self.path.read_bytes()
        v = cur.recost(self.path, coder_history([2000] * 5), NOW, self.guard, self.sugg)
        self.assertFalse(v.ok)
        self.assertEqual(self.path.read_bytes(), old)
        rows = [json.loads(l) for l in self.sugg.read_text().splitlines()]
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["kind"], rows[0]["model"], rows[0]["created_at"]),
                         ("out_of_order", "*", NOW))
        self.assertEqual(rows[0]["detail"], v.reason)
        cur.recost(self.path, coder_history([2000] * 5), NOW, self.guard, self.sugg)
        self.assertEqual(len(self.sugg.read_text().splitlines()), 1)

    def test_skill_md_points_at_recost(self):
        self.assertIn("recost", skills.read_skill("pool-curator"))


class InventoryTests(unittest.TestCase):
    def test_inventory_report(self):
        pool = load_pool(LOCAL)
        got = cur.inventory_report(pool, {"mac": ["qwen3-coder", "qwen36-35b", "new-model"]}, NOW)
        self.assertEqual(got, [
            Suggestion("missing", "qwen38-flash-next-iq2xs",
                       "in pool local but no machine serves it", NOW),
            Suggestion("new_local_model", "new-model",
                       "served by mac but in no rung of pool local", NOW)])

    def test_machines_sorted_in_detail(self):
        pool = load_pool(LOCAL)
        served = {"zed": ["new-model"], "abe": ["new-model", "qwen3-coder", "qwen36-35b",
                                                 "qwen38-flash-next-iq2xs"]}
        got = cur.inventory_report(pool, served, NOW)
        self.assertEqual([s.detail for s in got],
                         ["served by abe, zed but in no rung of pool local"])

    def test_curator_never_adds_paid_models(self):
        rung = Rung("sonnet", "claude-sonnet", "claude-code", {"level": "low"}, 3, 1.0,
                    "estimate", None)
        pool = Pool("cloud", "usd-per-attempt", True, (rung,))
        got = cur.inventory_report(pool, {"mac": ["claude-sonnet", "other"]}, NOW)
        self.assertEqual([s for s in got if s.kind == "new_local_model"], [])


class AppendTests(unittest.TestCase):
    def test_append_suggestions_dedupes(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        path = Path(tmp) / "sub" / "suggestions.jsonl"
        a = Suggestion("missing", "m1", "d1", "t1")
        b = Suggestion("new_local_model", "m2", "d2", "t1")
        self.assertEqual(cur.append_suggestions(path, [a, b, a]), 2)
        self.assertEqual(cur.append_suggestions(path, [replace(a, created_at="t2"), b]), 0)
        c = Suggestion("missing", "m3", "d3", "t3")
        self.assertEqual(cur.append_suggestions(path, [c]), 1)
        rows = [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(rows), 3)
        self.assertEqual(sorted(rows[0]), ["created_at", "detail", "kind", "model"])
        self.assertEqual(rows[2]["model"], "m3")


class SkillMdTests(unittest.TestCase):
    def test_skill_md_format(self):
        path = Path(REPO) / "routing/skills/pool-curator/SKILL.md"
        raw = path.read_bytes()
        self.assertLessEqual(len(raw), 15360)
        text = raw.decode("utf-8")
        lines = text.split("\n")
        self.assertEqual(lines[0], "---")
        end = lines.index("---", 1)
        fm = dict(l.split(": ", 1) for l in lines[1:end])
        self.assertEqual(fm["name"], "pool-curator")
        self.assertLessEqual(len(fm["description"]), 1024)
        self.assertEqual(fm["version"], "1")
        self.assertEqual(skills.read_skill("pool-curator"), text)
        section = skills.evolvable_section(text)
        self.assertTrue(section.strip())
        for word in ("capability", "starting", "$0", "local models only", "re-cost", "reorder",
                     "re-rate", "never add"):
            self.assertIn(word, section)


if __name__ == "__main__":
    unittest.main()
