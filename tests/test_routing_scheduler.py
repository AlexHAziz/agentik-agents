#!/usr/bin/python3
"""The scheduler skill: plan_next, learned parallel limits, limits.json, SKILL.md.

    python3 tests/test_routing_scheduler.py [Class]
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
from agentik_routing import skills  # noqa: E402
from agentik_routing.guard import MAX_PARALLEL  # noqa: E402
from agentik_routing.records import WaveRecord  # noqa: E402
from agentik_routing.types import (CodeWave, Idle, MachineState, ReadyBead,  # noqa: E402
                                   ReviewWave, Swap)

sched = skills.load_script("scheduler", "schedule")
NOW = 100000.0


def state(loaded="a", servable=("a", "b", "c"), ready=(), review=(), limits=None, now=NOW,
          in_flight=()):
    return MachineState("mac", loaded, frozenset(servable), tuple(ready), tuple(review),
                        dict(limits or {}), now, tuple(in_flight))


def rb(bead_id, model, age=10):
    return ReadyBead(bead_id, model, NOW - age)


def wave(model="a", parallel=2, n=None, errors=0, kind="code"):
    n = parallel if n is None else n
    return WaveRecord("w", "mac", model, kind, tuple("b%d" % i for i in range(n)), parallel,
                      "t0", "t1", n - errors, errors, None)


class PlanNextTests(unittest.TestCase):
    def test_in_flight_work_means_idle(self):
        s = state(ready=[rb("x", "b", 99999)], review=("r1",), in_flight=("w1",))
        self.assertEqual(sched.plan_next(s), Idle("wave in flight"))
        s = state(ready=[rb("x", "a")], in_flight=("w1",))
        self.assertEqual(sched.plan_next(s), Idle("wave in flight"))

    def test_in_flight_defaults_to_empty(self):
        s = MachineState("mac", "a", frozenset("a"), (), (), {}, NOW)
        self.assertEqual(s.in_flight, ())

    def test_review_first(self):
        s = state(ready=[rb("x", "a")], review=("r2", "r1"))
        self.assertEqual(sched.plan_next(s), ReviewWave(("r2", "r1")))

    def test_code_wave_oldest_first_up_to_limit(self):
        s = state(ready=[rb("c", "a", 5), rb("a", "a", 50), rb("b", "a", 20)], limits={"a": 2})
        self.assertEqual(sched.plan_next(s), CodeWave("a", ("a", "b")))

    def test_ties_break_by_bead_id(self):
        s = state(ready=[rb("z", "a", 9), rb("m", "a", 9), rb("k", "a", 9)], limits={"a": 2})
        self.assertEqual(sched.plan_next(s), CodeWave("a", ("k", "m")))

    def test_default_limit_is_2(self):
        self.assertEqual(sched.DEFAULT_LIMIT, 2)
        s = state(ready=[rb("1", "a", 3), rb("2", "a", 2), rb("3", "a", 1)])
        self.assertEqual(sched.plan_next(s), CodeWave("a", ("1", "2")))

    def test_swap_to_busiest_model_when_loaded_model_idle(self):
        s = state(ready=[rb("1", "b"), rb("2", "c"), rb("3", "c")])
        self.assertEqual(sched.plan_next(s), Swap("c"))

    def test_swap_tie_breaks(self):
        s = state(ready=[rb("1", "c", 30), rb("2", "b", 20)])
        self.assertEqual(sched.plan_next(s), Swap("c"))  # oldest ready_since
        s = state(ready=[rb("1", "c", 30), rb("2", "b", 30)])
        self.assertEqual(sched.plan_next(s), Swap("b"))  # then model name

    def test_starving_bead_forces_swap_even_with_loaded_work(self):
        loaded = rb("L", "a", 5)
        s = state(ready=[loaded, rb("s", "b", 1800)])
        self.assertEqual(sched.plan_next(s), Swap("b"))
        s = state(ready=[loaded, rb("s", "b", 1799)])
        self.assertEqual(sched.plan_next(s), CodeWave("a", ("L",)))

    def test_starving_swap_goes_to_oldest_starving_bead(self):
        s = state(ready=[rb("1", "b", 2000), rb("2", "c", 3000), rb("3", "c", 2500)])
        self.assertEqual(sched.plan_next(s), Swap("c"))

    def test_review_beats_starvation(self):
        s = state(ready=[rb("s", "b", 5000)], review=("r",))
        self.assertEqual(sched.plan_next(s), ReviewWave(("r",)))

    def test_never_swaps_to_unservable_model(self):
        s = state(servable=("a",), ready=[rb("1", "z", 9000), rb("2", "z", 1)])
        self.assertIsInstance(sched.plan_next(s), Idle)
        s = state(servable=("a", "b"), ready=[rb("1", "z", 9000), rb("2", "b", 1)])
        self.assertEqual(sched.plan_next(s), Swap("b"))

    def test_idle_when_nothing_ready(self):
        r = sched.plan_next(state())
        self.assertIsInstance(r, Idle)
        self.assertTrue(r.reason)

    def test_nothing_loaded_swaps(self):
        s = state(loaded=None, ready=[rb("1", "b"), rb("2", "b"), rb("3", "a")])
        self.assertEqual(sched.plan_next(s), Swap("b"))

    def test_is_pure_and_uses_state_now(self):
        s = state(ready=[rb("L", "a", 5), rb("s", "b", 1000)])
        self.assertEqual(sched.plan_next(s), CodeWave("a", ("L",)))
        late = state(ready=[rb("L", "a", 5), rb("s", "b", 1000)], now=NOW + 800)
        self.assertEqual(sched.plan_next(late), Swap("b"))


class AdjustLimitTests(unittest.TestCase):
    def test_error_in_newest_lowers(self):
        self.assertEqual(sched.adjust_limit("a", 3, [wave(parallel=3, errors=1)]), 2)
        self.assertEqual(sched.adjust_limit("a", 1, [wave(parallel=1, errors=1)]), 1)

    def test_three_full_clean_waves_raise(self):
        recent = [wave(parallel=2)] * 3
        self.assertEqual(sched.adjust_limit("a", 2, recent), 3)

    def test_unchanged_cases(self):
        self.assertEqual(sched.adjust_limit("a", 2, [wave()] * 2), 2)  # fewer than 3
        self.assertEqual(sched.adjust_limit("a", 2, [wave(), wave(), wave(n=1)]), 2)  # not full
        self.assertEqual(sched.adjust_limit("a", 2, [wave(), wave(), wave(parallel=3)]), 2)
        self.assertEqual(sched.adjust_limit("a", 2, []), 2)

    def test_old_errors_do_not_matter(self):
        recent = [wave()] * 3 + [wave(errors=1)]
        self.assertEqual(sched.adjust_limit("a", 2, recent), 3)

    def test_never_above_max_parallel(self):
        recent = [wave(parallel=MAX_PARALLEL)] * 3
        self.assertEqual(sched.adjust_limit("a", MAX_PARALLEL, recent), MAX_PARALLEL)

    def test_only_this_models_code_waves_count(self):
        recent = [wave("b", errors=1), wave(kind="review", errors=1), wave(), wave(), wave()]
        self.assertEqual(sched.adjust_limit("a", 2, recent), 3)


class LimitsFileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name) / "state"

    def test_limits_round_trip_and_missing_file(self):
        self.assertEqual(sched.load_limits(self.dir), {})
        sched.save_limits(self.dir, {"b": 3, "a": 2})
        self.assertEqual(sched.load_limits(self.dir), {"a": 2, "b": 3})
        raw = (self.dir / "limits.json").read_text()
        self.assertTrue(raw.endswith("\n"))
        self.assertLess(raw.index('"a"'), raw.index('"b"'))
        self.assertEqual(sorted(os.listdir(str(self.dir))), ["limits.json"])

    def test_junk_values_raise(self):
        self.dir.mkdir()
        for junk in ('{"a": "2"}', '{"a": true}', '{"a": 0}', '{"a": 1.5}', '[1]', 'nope'):
            (self.dir / "limits.json").write_text(junk)
            with self.assertRaises(ValueError, msg=junk):
                sched.load_limits(self.dir)

    def test_save_rejects_junk(self):
        with self.assertRaises(ValueError):
            sched.save_limits(self.dir, {"a": 0})
        self.assertFalse((self.dir / "limits.json").exists())


class SkillMdTests(unittest.TestCase):
    def test_skill_md_format(self):
        path = Path(REPO) / "routing/skills/scheduler/SKILL.md"
        raw = path.read_bytes()
        self.assertLessEqual(len(raw), 15360)
        text = raw.decode("utf-8")
        lines = text.split("\n")
        self.assertEqual(lines[0], "---")
        end = lines.index("---", 1)
        fm = dict(l.split(": ", 1) for l in lines[1:end])
        self.assertEqual(fm["name"], "scheduler")
        self.assertLessEqual(len(fm["description"]), 1024)
        self.assertEqual(fm["version"], "1")
        self.assertEqual(skills.read_skill("scheduler"), text)
        section = skills.evolvable_section(text)
        self.assertTrue(section.strip())
        for word in ("in_flight", "wave in flight", "awaiting_review", "1800", "starving", "oldest", "most ready beads",
                     "Idle", "servable", "adjust_limit", "3 ", "limit - 1", "limit + 1"):
            self.assertIn(word, section)


if __name__ == "__main__":
    unittest.main()
