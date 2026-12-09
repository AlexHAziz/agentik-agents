#!/usr/bin/python3
"""Routing records: outcome and wave rows, rubric labels, and a shared SQLite file.

    python3 tests/test_routing_records.py [Class]

Every case works in a temp directory.
"""
import os
import sqlite3
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.realpath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "routing"))
from agentik_routing import records as R  # noqa: E402
from agentik_routing.pools import load_pool  # noqa: E402

POOL = load_pool(os.path.join(REPO, "routing", "skills", "pool-curator", "references",
                              "pools", "local.json"))


def att(rung, result, wave=None):
    return R.AttemptRecord(rung, result, 12.5, wave)


def outcome(bead="b1", finished="2026-12-06T10:00:00Z", attempts=None, cost=1.0):
    attempts = attempts if attempts is not None else (att("coder", "accepted", "w1"),)
    return R.OutcomeRecord(
        bead_id=bead, plan_digest="abc123", pool="local", task_class="code", difficulty=2,
        assessor="fallback", inputs={"files": 3, "paths": ["a.py", "b.py"]},
        attempts=tuple(attempts), climb_choices=("stay",), total_cost=cost,
        label="at_most", passing_rung="coder", finished_at=finished)


def wave(wid="w1", model="m1", kind="code", started="2026-12-06T09:00:00Z"):
    return R.WaveRecord(wid, "mac-studio", model, kind, ("b1", "b2"), 2, started,
                        "2026-12-06T09:30:00Z", 2, 0, None)


class LabelTests(unittest.TestCase):
    def test_label_exact(self):
        self.assertEqual(R.label_for(POOL, [att("coder", "failed_round"),
                                            att("general", "accepted")]), ("exact", "general"))

    def test_label_at_most(self):
        self.assertEqual(R.label_for(POOL, [att("general", "accepted")]), ("at_most", "general"))
        self.assertEqual(R.label_for(POOL, [att("general", "failed_round"),
                                            att("general", "accepted")]), ("at_most", "general"))

    def test_label_unknown(self):
        self.assertEqual(R.label_for(POOL, []), ("unknown", None))
        self.assertEqual(R.label_for(POOL, [att("coder", "failed_round"),
                                            att("general", "infra")]), ("unknown", None))

    def test_label_ignores_infra_and_synthetic_for_exactness(self):
        self.assertEqual(R.label_for(POOL, [att("coder", "infra"), att("general", "accepted")]),
                         ("at_most", "general"))
        self.assertEqual(R.label_for(POOL, [att("coder", "synthetic"),
                                            att("general", "accepted")]), ("exact", "general"))

    def test_label_skipped_rung_is_at_most(self):
        # "general" sits between coder and deep and was never tried: the floor is not known.
        self.assertEqual(R.label_for(POOL, [att("coder", "failed_round"),
                                            att("deep", "accepted")]), ("at_most", "deep"))
        self.assertEqual(R.label_for(POOL, [att("general", "failed_round"),
                                            att("deep", "accepted")]), ("exact", "deep"))

    def test_label_unknown_rung_raises(self):
        with self.assertRaises(ValueError):
            R.label_for(POOL, [att("nope", "accepted")])


class StoreTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "factory.db"

    def test_outcome_round_trip_and_replace(self):
        a = outcome(attempts=(att("coder", "failed_round", "w1"), att("general", "accepted", "w2")))
        R.write_outcome(self.db, a)
        self.assertEqual(R.outcomes(self.db), [a])
        b = outcome(cost=9.0)
        R.write_outcome(self.db, b)
        self.assertEqual(R.outcomes(self.db), [b])

    def test_tokens_round_trip(self):
        a = outcome(attempts=(R.AttemptRecord("coder", "accepted", 1.0, None, 10, 20),))
        R.write_outcome(self.db, a)
        self.assertEqual(R.outcomes(self.db), [a])

    def test_usd_round_trip(self):
        a = outcome(attempts=(R.AttemptRecord("coder", "accepted", 1.0, None, 10, 20, 0.0123),
                              R.AttemptRecord("coder", "failed_round", 1.0, None)))
        R.write_outcome(self.db, a)
        self.assertEqual(R.outcomes(self.db), [a])
        self.assertEqual(R.outcomes(self.db)[0].attempts[0].usd, 0.0123)
        self.assertIsNone(R.outcomes(self.db)[0].attempts[1].usd)

    def test_rows_written_before_usd_load_with_usd_none(self):
        R.write_outcome(self.db, outcome())
        con = sqlite3.connect(str(self.db))
        with con:
            con.execute("UPDATE routing_outcomes SET attempts = ?",
                        ('[["coder", "accepted", 1.0, null, 10, 20], ["coder", "infra", 2.0, null]]',))
        con.close()
        got = R.outcomes(self.db)[0].attempts
        self.assertEqual([a.usd for a in got], [None, None])
        self.assertEqual((got[0].tokens_in, got[0].tokens_out), (10, 20))

    def test_since_filter(self):
        old = outcome("old", "2026-12-01T00:00:00Z")
        new = outcome("new", "2026-12-05T00:00:00Z")
        R.write_outcome(self.db, new)
        R.write_outcome(self.db, old)
        self.assertEqual([o.bead_id for o in R.outcomes(self.db)], ["old", "new"])
        self.assertEqual([o.bead_id for o in R.outcomes(self.db, since="2026-12-05T00:00:00Z")],
                         ["new"])

    def test_wave_round_trip_and_filters(self):
        w1 = wave("w1", "m1", "code", "2026-12-06T09:00:00Z")
        w2 = wave("w2", "m2", "review", "2026-12-06T11:00:00Z")
        w3 = R.WaveRecord("w3", "pc", "m1", "explore", ("b3",), 1, "2026-12-06T10:00:00Z",
                          "2026-12-06T10:05:00Z", 1, 1, 42.5)
        for w in (w1, w2, w3):
            R.write_wave(self.db, w)
        self.assertEqual(R.waves(self.db), [w2, w3, w1])
        self.assertEqual(R.waves(self.db, model="m1"), [w3, w1])
        self.assertEqual(R.waves(self.db, kind="review"), [w2])
        self.assertEqual(R.waves(self.db, model="m1", kind="code"), [w1])

    def test_reads_on_missing_db_are_empty(self):
        self.assertEqual(R.outcomes(self.db), [])
        self.assertEqual(R.waves(self.db), [])

    def test_summary(self):
        R.write_outcome(self.db, outcome("a", cost=1.0))
        R.write_outcome(self.db, outcome("b", cost=2.0))
        R.write_outcome(self.db, outcome("c", cost=3.0, attempts=(
            att("coder", "failed_round"), att("general", "accepted"))))
        s = R.summary(self.db)
        self.assertEqual(s["outcomes"], 3)
        self.assertAlmostEqual(s["first_attempt_accept_rate"], 2 / 3)
        self.assertAlmostEqual(s["mean_cost"], 2.0)

    def test_summary_pool_filter(self):
        R.write_outcome(self.db, outcome("a", cost=1.0))
        R.write_outcome(self.db, replace(outcome("b", cost=500.0), pool="cloud"))
        s = R.summary(self.db, pool="local")
        self.assertEqual((s["outcomes"], s["mean_cost"]), (1, 1.0))
        self.assertEqual(R.summary(self.db, pool="cloud")["mean_cost"], 500.0)

    def test_summary_mixed_pools_needs_pool(self):
        R.write_outcome(self.db, outcome("a"))
        R.write_outcome(self.db, replace(outcome("b"), pool="cloud"))
        with self.assertRaises(ValueError):
            R.summary(self.db)

    def test_summary_skips_leading_infra(self):
        R.write_outcome(self.db, outcome("a", attempts=(
            att("coder", "infra"), att("coder", "accepted"))))
        R.write_outcome(self.db, outcome("b", attempts=(
            att("coder", "infra"), att("coder", "failed_round"), att("general", "accepted"))))
        R.write_outcome(self.db, outcome("c", attempts=(att("coder", "infra"),)))
        s = R.summary(self.db)
        self.assertAlmostEqual(s["first_attempt_accept_rate"], 0.5)
        self.assertEqual(s["outcomes"], 3)

    def test_summary_empty_and_since(self):
        empty = {"outcomes": 0, "first_attempt_accept_rate": 0.0, "mean_cost": 0.0}
        self.assertEqual(R.summary(self.db), empty)
        R.write_outcome(self.db, outcome("a", "2026-12-01T00:00:00Z"))
        self.assertEqual(R.summary(self.db, since="2026-12-02T00:00:00Z"), empty)

    def test_shares_a_db_with_other_tables(self):
        con = sqlite3.connect(str(self.db))
        con.execute("CREATE TABLE beads (id TEXT PRIMARY KEY, title TEXT)")
        con.execute("INSERT INTO beads VALUES ('b1', 'keep me')")
        con.commit()
        con.close()
        R.write_outcome(self.db, outcome())
        R.write_wave(self.db, wave())
        con = sqlite3.connect(str(self.db))
        self.addCleanup(con.close)
        self.assertEqual(con.execute("SELECT id, title FROM beads").fetchall(),
                         [("b1", "keep me")])
        self.assertEqual(len(R.outcomes(self.db)), 1)
        self.assertEqual(len(R.waves(self.db)), 1)


if __name__ == "__main__":
    unittest.main()
