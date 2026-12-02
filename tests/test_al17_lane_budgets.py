#!/usr/bin/python3
"""Packet al17-lane-budgets: floors that raise, soft ceilings, a month's pace, the day's dollars
for the band, and the docs that say so.

    python3 tests/test_al17_lane_budgets.py [Class]

No test starts the real claude or reads a key: the plan cases hand in a temp roots and a
stand-in check_dirs, the ledger cases write a temp state folder. Nothing reads the live state
root or user file.
"""
import datetime
import json
import os
import sys
import tempfile
import types as pytypes
import unittest

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.realpath(__file__))
REPO = os.path.dirname(HERE)
LIB = os.path.join(REPO, "plugin", "lib")
sys.path.insert(0, LIB)
from apilane import fanout as F  # noqa: E402
from apilane import job as J  # noqa: E402
from apilane import messages as M  # noqa: E402
from apilane import types as T  # noqa: E402


def roots_in(tmp):
    home = os.path.join(tmp, "home")
    os.makedirs(home, exist_ok=True)
    return pytypes.SimpleNamespace(
        home=home, config=os.path.join(home, ".config/agentik/agents/config.yaml"),
        state=os.path.join(home, ".local/state/agentik-agents/api"),
        store=os.path.join(home, ".config/agentik/agents/secrets/k.sops.yaml"))


def lane(fanout=100.0, day=250.0, month=None):
    return pytypes.SimpleNamespace(enabled=True, max_fanout_usd=fanout, max_day_usd=day,
                                   console_limit_usd=5.0, proxy=None, ca_file=None,
                                   write_repos=(), max_month_usd=month)


def job(shards, budget, **kw):
    obj = {"schema": J.SCHEMA, "id": "al17", "budget_usd": budget, "shards": shards}
    obj.update(kw)
    return J.from_obj(obj)


def sh(kind, label="l", fable=None):
    s = {"label": label, "type": kind, "prompt": "q"}
    if fable is not None:
        s["fable"] = fable
    return s


def plan(tmp, j, ln=None, now=None):
    return F.plan(j, lane=ln or lane(), roots=roots_in(tmp), check_dirs=lambda d, home: list(d),
                  now=now)


def code_of(fn, *a, **kw):
    try:
        fn(*a, **kw)
    except Exception as e:     # noqa: BLE001 -- the code is what is tested
        return getattr(e, "code", repr(e)), getattr(e, "fields", None)
    return None, None


# -- B1: floors that raise -------------------------------------------------------------------

class FloorTest(unittest.TestCase):
    def test_the_table(self):
        self.assertEqual(T.FLOORS, {"explore": 5.0, "review": 10.0, "analyze": 10.0,
                                    "implement": 10.0, "design": 10.0})
        self.assertEqual(T.floor("design", True), 20.0)
        self.assertEqual(T.floor("review", False), 10.0)

    def test_at_the_floor_nothing_moves(self):
        j = job([sh("explore")], 5.0)
        self.assertEqual(F.floored(j), (j, None))
        with tempfile.TemporaryDirectory() as tmp:
            p = plan(tmp, j)
        self.assertNotIn("raised", p)
        self.assertEqual((p["budget_usd"], p["shards"][0]["grant_usd"]), (5.0, 5.0))
        self.assertNotIn("raised", M.plan(p, lane()))

    def test_a_cent_under_is_raised_with_its_line(self):
        j = job([sh("explore"), sh("explore", "m")], 9.99)
        with tempfile.TemporaryDirectory() as tmp:
            p = plan(tmp, j)
        self.assertEqual(p["raised"], {"budget_usd": [9.99, 10.0]})
        self.assertEqual(p["budget_usd"], 10.0)
        self.assertEqual([s["grant_usd"] for s in p["shards"]], [5.0, 5.0])
        text = M.plan(p, lane())
        self.assertIn("  raised to its floors: budget $9.99 to $10.00 (explore $5, the other "
                      "types $10, a fable shard twice its type's)", text)
        self.assertLess(text.index("raised"), text.index("  01 explore"))

    def test_max_shard_raised(self):
        j = job([sh("review")], 50.0, max_shard_usd=9.99)
        raised_job, raised = F.floored(j)
        self.assertEqual(raised, {"max_shard_usd": [9.99, 10.0]})
        self.assertEqual((raised_job.budget_usd, raised_job.max_shard_usd), (50.0, 10.0))

    def test_a_fable_floor_is_twenty(self):
        j = job([sh("review", fable=True)], 19.99)
        with tempfile.TemporaryDirectory() as tmp:
            p = plan(tmp, j)
        self.assertEqual(p["raised"], {"budget_usd": [19.99, 20.0]})
        self.assertEqual(p["shards"][0]["grant_usd"], 20.0)
        self.assertIsNone(F.floored(job([sh("review", fable=True)], 20.0))[1])

    def test_mixed_floors_grant_each_its_floor(self):
        j = job([sh("explore", "a"), sh("design", "b"), sh("design", "c", fable=True)], 1.0)
        with tempfile.TemporaryDirectory() as tmp:
            p = plan(tmp, j)
        self.assertEqual(p["budget_usd"], 35.0)
        self.assertEqual([s["grant_usd"] for s in p["shards"]], [5.0, 10.0, 20.0])
        self.assertEqual(p["worst_usd"], 35.0)

    def test_never_refused_for_its_floors(self):
        j = job([sh("analyze")], 0.5, max_shard_usd=0.25)
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(code_of(plan, tmp, j), (None, None))


# -- B2: soft ceilings -----------------------------------------------------------------------

def seed_day(roots, usd, fid="seed"):
    from apilane import ledger
    ledger.reserve(roots, fanout=fid, budget_usd=usd, max_day_usd=1e6, session="none", pid=1,
                   pid_started=1)


def fake_shard(shard, grant_usd, fanout, number, **_kw):
    return F.ShardResult(shard.label, shard.type, "ok", 0.01, False, None, None, None)


def run(tmp, j, ln):
    seen = []
    r = F.run(j, lane=ln, roots=roots_in(tmp), session="s-1", claude="/x/claude",
              run_shard=fake_shard, wrap=lambda *a, **k: None, key=lambda: "k",
              ensure_probe=lambda c: {}, started=lambda pid: 1, check_dirs=lambda d, home: list(d),
              emit=lambda event, **f: seen.append((event, f)))
    return r, seen


class SoftTest(unittest.TestCase):
    def test_at_the_fanout_ceiling_silent(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = plan(tmp, job([sh("explore")], 20.0), lane(fanout=20.0))
        self.assertNotIn("warn", p)
        self.assertNotIn("warning", M.plan(p, lane(fanout=20.0)))

    def test_a_cent_over_warns_and_runs(self):
        ln = lane(fanout=20.0)
        with tempfile.TemporaryDirectory() as tmp:
            p = plan(tmp, job([sh("explore")], 20.01), ln)
            self.assertEqual([w["code"] for w in p["warn"]], ["soft.fanout"])
            text = M.plan(p, ln)
            self.assertIn("  warning: a budget of $20.01 is above the fan-out ceiling of $20.00; "
                          "it runs, up to the hard bound of $30.00", text)
            self.assertLess(text.index("warning"), text.index("  01 explore"))
            r, seen = run(tmp, job([sh("explore")], 20.01), ln)
            self.assertEqual(r.rc, 0)
            events = [e for e, _f in seen]
            self.assertLess(events.index("plan"), events.index("shard.end"))
            self.assertEqual(dict(seen)["reserved"]["warn"], ["soft.fanout"])
            with open(os.path.join(roots_in(tmp).state, "usage.jsonl")) as fh:
                first = json.loads(fh.readline())
            self.assertEqual(first["warn"], ["soft.fanout"])   # the run's record keeps it

    def test_one_and_a_half_times_warns_and_runs(self):
        ln = lane(fanout=20.0)
        with tempfile.TemporaryDirectory() as tmp:
            p = plan(tmp, job([sh("explore")], 30.0), ln)
            self.assertEqual([w["code"] for w in p["warn"]], ["soft.fanout"])
            self.assertEqual(run(tmp, job([sh("explore")], 30.0), ln)[0].rc, 0)

    def test_a_cent_past_refused_naming_the_hard_bound(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, fields = code_of(plan, tmp, job([sh("explore")], 30.01), lane(fanout=20.0))
        self.assertEqual((code, fields["hard_usd"]), ("budget.fanout", 30.0))
        self.assertIn("hard bound of $30.00, 1.5 times its ceiling of $20.00. Nothing ran",
                      M.say(code, **fields))

    def test_the_days_likewise(self):
        ln = lane(fanout=1000.0, day=20.0)
        for budget, want in ((10.0, None), (10.01, ["soft.day"]), (20.0, ["soft.day"]),
                             (20.01, "budget.day")):
            with tempfile.TemporaryDirectory() as tmp:
                seed_day(roots_in(tmp), 10.0)
                code, fields = code_of(plan, tmp, job([sh("explore")], budget), ln)
                if want == "budget.day":
                    self.assertEqual((code, fields["hard_usd"]), ("budget.day", 30.0))
                    self.assertIn("hard bound of $30.00, 1.5 times its ceiling of $20.00",
                                  M.say(code, **fields))
                    continue
                p = plan(tmp, job([sh("explore")], budget), ln)
                self.assertEqual([w["code"] for w in p.get("warn", [])] or None, want, budget)
                self.assertEqual(run(tmp, job([sh("explore")], budget, id="d"), ln)[0].rc, 0)

    def test_the_ledger_holds_the_hard_bound(self):
        from apilane import ledger
        with tempfile.TemporaryDirectory() as tmp:
            r = roots_in(tmp)
            ledger.reserve(r, fanout="a", budget_usd=30.0, max_day_usd=20.0, session="s",
                           pid=1, pid_started=1, soft=1.5)
            code, fields = code_of(ledger.reserve, r, fanout="b", budget_usd=0.01,
                                   max_day_usd=20.0, session="s", pid=1, pid_started=1, soft=1.5)
        self.assertEqual((code, fields["hard_usd"]), ("budget.day", 30.0))


if __name__ == "__main__":
    unittest.main()
