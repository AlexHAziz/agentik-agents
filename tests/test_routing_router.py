#!/usr/bin/python3
"""Skill loader and the router skill: fallback rule, assessment parsing, start rung, SKILL.md.

    python3 tests/test_routing_router.py [Class]
"""
import http.client
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.realpath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "routing"))
from agentik_routing import skills  # noqa: E402
from agentik_routing.pools import load_pool  # noqa: E402
from agentik_routing.types import Assessment, TaskInfo  # noqa: E402

LOCAL = Path(REPO) / "routing/skills/pool-curator/references/pools/local.json"
route = skills.load_script("router", "route")
GOOD = '{"difficulty": 3, "class": "refactor", "reason": "r"}'


def task(files=("a.py",), title="T", body="B", run=("make test",)):
    return TaskInfo(title, body, tuple(files), tuple(run))


class FallbackTests(unittest.TestCase):
    def test_fallback_rule(self):
        self.assertEqual(route.fallback_assessment(task(files=["f%d.py" % i for i in range(5)])).difficulty, 4)
        self.assertEqual(route.fallback_assessment(task(files=["src/auth/login.py"])).difficulty, 4)
        self.assertEqual(route.fallback_assessment(task(files=["a.py", "b.py"])).difficulty, 2)
        a = route.fallback_assessment(task())
        self.assertEqual((a.assessor, a.task_class), ("fallback", "unknown"))


class AssessTests(unittest.TestCase):
    def test_assess_parses_model_json(self):
        self.assertEqual(route.assess(task(), "rub", lambda s, u: GOOD),
                         Assessment(3, "refactor", "r", "model"))

    def test_assess_accepts_fenced_json(self):
        a = route.assess(task(), "rub", lambda s, u: "```json\n%s\n```" % GOOD)
        self.assertEqual(a.assessor, "model")
        self.assertEqual(a.difficulty, 3)

    def test_assess_falls_back(self):
        def bad(text):
            return lambda s, u: text

        def boom(s, u):
            raise OSError("down")
        cases = [bad("not json"), bad('{"difficulty": 0, "class": "bugfix", "reason": "r"}'),
                 bad('{"difficulty": 6, "class": "bugfix", "reason": "r"}'),
                 bad('{"difficulty": "3", "class": "bugfix", "reason": "r"}'),
                 bad('{"difficulty": 3, "class": "poetry", "reason": "r"}'), boom, None]
        for chat in cases:
            self.assertEqual(route.assess(task(), "rub", chat).assessor, "fallback")

    def test_assess_prompt_carries_rubric_and_task(self):
        seen = []

        def spy(system, user):
            seen.append((system, user))
            return GOOD
        t = task(files=("x/one.py", "y/two.py"), title="Fix the thing", run=("make a", "make b"))
        route.assess(t, "THE RUBRIC", spy)
        system, user = seen[0]
        self.assertEqual(system, "THE RUBRIC")
        for needle in ("Fix the thing", "x/one.py", "y/two.py", "make a", "make b"):
            self.assertIn(needle, user)

    def test_assess_truncates_body(self):
        seen = []
        route.assess(task(body="z" * 7000), "r", lambda s, u: seen.append(u) or GOOD)
        self.assertEqual(seen[0].count("z"), 6000)


class AssessRobustnessTests(unittest.TestCase):
    def test_any_exception_from_chat_falls_back(self):
        for exc in (RuntimeError("x"), KeyError("choices"), http.client.IncompleteRead(b"")):
            def boom(s, u, exc=exc):
                raise exc
            self.assertEqual(route.assess(task(), "rub", boom).assessor, "fallback")

    def test_base_exception_is_not_swallowed(self):
        def stop(s, u):
            raise KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            route.assess(task(), "rub", stop)


class PickRungTests(unittest.TestCase):
    def setUp(self):
        self.pool = load_pool(LOCAL)

    def pick(self, d, unusable=()):
        r = route.pick_rung(self.pool, d, lambda r: r.id not in unusable)
        return r.id if r else None

    def test_pick_rung(self):
        self.assertEqual(self.pick(2), "coder")
        self.assertEqual(self.pick(3), "general")
        self.assertEqual(self.pick(5), "deep")
        self.assertEqual(self.pick(3, ("general",)), "deep")
        self.assertEqual(self.pick(5, ("deep",)), "general")
        self.assertIsNone(self.pick(3, ("coder", "general", "deep")))


class SkillMdTests(unittest.TestCase):
    def test_skill_md_format(self):
        path = Path(REPO) / "routing/skills/router/SKILL.md"
        raw = path.read_bytes()
        self.assertLessEqual(len(raw), 15360)
        text = raw.decode("utf-8")
        lines = text.split("\n")
        self.assertEqual(lines[0], "---")
        end = lines.index("---", 1)
        fm = dict(l.split(": ", 1) for l in lines[1:end])
        self.assertEqual(fm["name"], "router")
        self.assertLessEqual(len(fm["description"]), 1024)
        self.assertEqual(fm["version"], "1")
        self.assertEqual(skills.read_skill("router"), text)
        section = skills.evolvable_section(text)
        self.assertTrue(section.strip())
        for n in range(1, 6):
            self.assertIn(str(n), section)

    def test_evolvable_section_errors(self):
        b, e = "<!-- evolvable:begin -->", "<!-- evolvable:end -->"
        for text in ("none", b + " only", e + " only", e + "x" + b):
            with self.assertRaises(ValueError):
                skills.evolvable_section(text)
        self.assertEqual(skills.evolvable_section("a" + b + "mid" + e + "z"), "mid")

    def test_load_script_custom_root(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "s" / "scripts"
            p.mkdir(parents=True)
            (p / "m.py").write_text("X = 7\n")
            self.assertEqual(skills.load_script("s", "m", Path(d)).X, 7)

    def test_load_script_allows_postponed_dataclass(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "s" / "scripts"
            p.mkdir(parents=True)
            (p / "m.py").write_text(
                "from __future__ import annotations\nfrom dataclasses import dataclass\n\n"
                "@dataclass\nclass C:\n    x: int = 3\n")
            self.assertEqual(skills.load_script("s", "m", Path(d)).C().x, 3)

    def test_failed_load_leaves_no_module_behind(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "s" / "scripts"
            p.mkdir(parents=True)
            (p / "bad.py").write_text("raise RuntimeError('no')\n")
            with self.assertRaises(RuntimeError):
                skills.load_script("s", "bad", Path(d))
            self.assertNotIn("agentik_skill_s_bad", sys.modules)


if __name__ == "__main__":
    unittest.main()
