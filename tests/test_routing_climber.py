#!/usr/bin/python3
"""The climber skill: stay or climb after a failed review, the next rung, SKILL.md.

    python3 tests/test_routing_climber.py [Class]
"""
import os
import sys
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.realpath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "routing"))
from agentik_routing import skills  # noqa: E402
from agentik_routing.pools import load_pool  # noqa: E402
from agentik_routing.types import ClimbDecision, ReviewEvent  # noqa: E402

LOCAL = Path(REPO) / "routing/skills/pool-curator/references/pools/local.json"
climb = skills.load_script("climber", "climb")


def ev(kind, severities=(), difficulty=3):
    return ReviewEvent(kind, tuple(severities), difficulty)


class DecideTests(unittest.TestCase):
    def setUp(self):
        self.pool = load_pool(LOCAL)

    def decide(self, event, rung="coder"):
        return climb.decide(self.pool, rung, event)

    def test_starting_policy(self):
        for kind in ("failed_round", "empty_diff", "out_of_scope"):
            d = self.decide(ev(kind))
            self.assertEqual((d.action, d.steps), ("climb", 1), kind)
            self.assertTrue(d.reason)
        d = self.decide(ev("rebase_conflict"))
        self.assertEqual((d.action, d.steps), ("stay", 0))
        d = self.decide(ev("failed_round", ("minor", "critical"), 5))
        self.assertEqual((d.action, d.steps), ("climb", 2))

    def test_critical_below_difficulty_5_climbs_one(self):
        d = self.decide(ev("failed_round", ("critical",), 4))
        self.assertEqual((d.action, d.steps), ("climb", 1))
        d = self.decide(ev("failed_round", ("minor",), 5))
        self.assertEqual((d.action, d.steps), ("climb", 1))

    def test_top_rung_stays(self):
        for kind in ("failed_round", "empty_diff", "out_of_scope"):
            d = self.decide(ev(kind), "deep")
            self.assertEqual((d.action, d.steps), ("stay", 0), kind)
            self.assertIn("top rung", d.reason)
        d = self.decide(ev("failed_round", ("critical",), 5), "deep")
        self.assertEqual(d.action, "stay")

    def test_unknown_event_kind_raises_value_error(self):
        with self.assertRaises(ValueError):
            self.decide(ev("cosmic_rays"))
        with self.assertRaises(ValueError):
            self.decide(ev("cosmic_rays"), "deep")


class NextRungTests(unittest.TestCase):
    def setUp(self):
        self.pool = load_pool(LOCAL)

    def test_next_rung_clamps(self):
        nxt = lambda rung, d: climb.next_rung(self.pool, rung, d).id  # noqa: E731
        self.assertEqual(nxt("general", ClimbDecision("climb", 2, "r")), "deep")
        self.assertEqual(nxt("coder", ClimbDecision("climb", 1, "r")), "general")
        self.assertEqual(nxt("coder", ClimbDecision("climb", 2, "r")), "deep")
        self.assertEqual(nxt("deep", ClimbDecision("climb", 1, "r")), "deep")
        self.assertEqual(nxt("general", ClimbDecision("stay", 0, "r")), "general")
        self.assertEqual(nxt("general", ClimbDecision("stop", 0, "r")), "general")

    def test_next_rung_returns_the_rung(self):
        r = climb.next_rung(self.pool, "coder", ClimbDecision("climb", 1, "r"))
        self.assertEqual(r, self.pool.rung("general"))


class SkillMdTests(unittest.TestCase):
    def test_skill_md_format(self):
        path = Path(REPO) / "routing/skills/climber/SKILL.md"
        raw = path.read_bytes()
        self.assertLessEqual(len(raw), 15360)
        text = raw.decode("utf-8")
        lines = text.split("\n")
        self.assertEqual(lines[0], "---")
        end = lines.index("---", 1)
        fm = dict(l.split(": ", 1) for l in lines[1:end])
        self.assertEqual(fm["name"], "climber")
        self.assertLessEqual(len(fm["description"]), 1024)
        self.assertEqual(fm["version"], "1")
        self.assertEqual(skills.read_skill("climber"), text)
        section = skills.evolvable_section(text)
        self.assertTrue(section.strip())
        for word in ("failed_round", "empty_diff", "out_of_scope", "rebase_conflict",
                     "critical", "top rung", "stay", "climb"):
            self.assertIn(word, section)


if __name__ == "__main__":
    unittest.main()
