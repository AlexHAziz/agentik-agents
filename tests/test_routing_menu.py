#!/usr/bin/python3
"""Routing menus: the allowed rungs of a pool, cut to the remaining budget for cloud pools.

    python3 tests/test_routing_menu.py [Class]
"""
import os
import sys
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.realpath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "routing"))
from agentik_routing.guard import Guard  # noqa: E402
from agentik_routing.menu import Menu, MenuEntry, build_menu  # noqa: E402
from agentik_routing.pools import Pool, Rung, load_pool  # noqa: E402
from agentik_routing.settings import Settings  # noqa: E402

LOCAL = load_pool(Path(REPO) / "routing/skills/pool-curator/references/pools/local.json")


def _claude(rid, model, cap, cost, pin, pout):
    return Rung(rid, model, "opencode", {"max_output_tokens": 8192}, cap, cost, "estimate", None,
                "anthropic", {"input_usd_per_mtok": pin, "output_usd_per_mtok": pout})


HOSTED_CLAUDE = Pool("hosted", "usd-per-attempt", True, (
    _claude("haiku", "claude-haiku-5-5", 3, 0.06, 0.10, 0.50),
    _claude("sonnet", "claude-sonnet-5-5", 4, 0.6, 2.0, 10.0),
    _claude("opus", "claude-opus-5-5", 5, 1.2, 4.0, 20.0),
))


def cloud_guard(approve):
    return Guard(Settings(cloud_enabled=True, paid_budget_usd=100,
                          approved_paid_models=frozenset(approve)))


class MenuTests(unittest.TestCase):
    def test_menu_keeps_only_allowed_rungs_in_pool_order(self):
        g = Guard(Settings(disabled_models=frozenset({"qwen36-35b"})))
        m = build_menu(LOCAL, g, None, lambda r: "http://127.0.0.1:8010/v1")
        self.assertIsInstance(m, Menu)
        self.assertEqual([e.rung_id for e in m.entries], ["coder", "deep"])
        self.assertEqual(m.unit, "machine-seconds-per-attempt")
        self.assertEqual(m.pool, "local")
        self.assertEqual(m.entries[0].endpoint, "http://127.0.0.1:8010/v1")
        self.assertEqual(m.entries[0].provider, "local")

    def test_paused_model_left_out(self):
        g = Guard(Settings(), paused=frozenset({"qwen3-coder"}))
        self.assertEqual([e.model for e in build_menu(LOCAL, g, None, lambda r: None).entries],
                         ["qwen36-35b", "qwen38-flash-next-iq2xs"])

    def test_cloud_menu_drops_rungs_costing_more_than_remaining(self):
        g = cloud_guard(("claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"))
        m = build_menu(HOSTED_CLAUDE, g, remaining_usd=0.7, endpoint_for=lambda r: None)
        self.assertEqual([e.model for e in m.entries], ["claude-haiku-5-5", "claude-sonnet-5-5"])
        self.assertEqual(dict(m.entries[1].prices),
                         {"input_usd_per_mtok": 2.0, "output_usd_per_mtok": 10.0})

    def test_long_prices_stay_off_the_wire(self):
        r = Rung("haiku", "claude-haiku-5-5", "opencode", {"max_output_tokens": 8192}, 3, 0.06,
                 "estimate", None, "anthropic",
                 {"input_usd_per_mtok": 0.1, "output_usd_per_mtok": 0.5,
                  "long_above_input_tokens": 100000, "long_input_usd_per_mtok": 0.5,
                  "long_output_usd_per_mtok": 2.5})
        pool = Pool("hosted", "usd-per-attempt", True, (r,))
        m = build_menu(pool, cloud_guard(("claude-haiku-5-5",)), 50, lambda x: None)
        self.assertEqual(dict(m.entries[0].prices),
                         {"input_usd_per_mtok": 0.1, "output_usd_per_mtok": 0.5})
        from agentik_routing import protocol
        wire = protocol._entry_to(m.entries[0])
        self.assertEqual(protocol._entry_from(wire, "menu[0]"), m.entries[0])

    def test_cloud_menu_leaves_out_unapproved(self):
        m = build_menu(HOSTED_CLAUDE, cloud_guard(("claude-sonnet-5-5",)), 50, lambda r: None)
        self.assertEqual([e.rung_id for e in m.entries], ["sonnet"])

    def test_cloud_menu_empty_when_budget_below_every_rung(self):
        g = cloud_guard(("claude-haiku-5-5",))
        self.assertEqual(build_menu(HOSTED_CLAUDE, g, 0.0001, lambda r: None).entries, ())

    def test_remaining_none_means_no_budget_filter_for_local(self):
        self.assertEqual(len(build_menu(LOCAL, Guard(Settings()), None, lambda r: None).entries),
                         3)

    def test_cloud_menu_requires_remaining(self):
        for bad in (None, -1, float("nan"), True):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    build_menu(HOSTED_CLAUDE, cloud_guard(("claude-haiku-5-5",)), bad,
                               lambda r: None)

    def test_entry_lookup(self):
        m = build_menu(LOCAL, Guard(Settings()), None, lambda r: None)
        self.assertEqual(m.entry("qwen3-coder").rung_id, "coder")
        self.assertIsNone(m.entry("x"))

    def test_building_a_menu_writes_no_refusal_log(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "refusals.jsonl"
            g = Guard(Settings(disabled_models=frozenset({"qwen3-coder"})), log_path=log)
            build_menu(LOCAL, g, None, lambda r: None)
            self.assertFalse(log.exists())

    def test_entries_are_read_only_copies(self):
        m = build_menu(HOSTED_CLAUDE, cloud_guard(("claude-haiku-5-5",)), 5, lambda r: None)
        e = m.entries[0]
        self.assertIsInstance(e, MenuEntry)
        with self.assertRaises(TypeError):
            e.effort["max_output_tokens"] = 1
        with self.assertRaises(TypeError):
            e.prices["input_usd_per_mtok"] = 0


if __name__ == "__main__":
    unittest.main()
