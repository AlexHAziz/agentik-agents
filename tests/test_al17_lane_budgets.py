#!/usr/bin/python3
"""Packet al17-lane-budgets: floors that raise, soft ceilings, a month's pace, the day's dollars
for the band, and the docs that say so.

    python3 tests/test_al17_lane_budgets.py [Class]

No test starts the real claude or reads a key: the plan cases hand in a temp roots and a
stand-in check_dirs, the ledger cases write a temp state folder. Nothing reads the live state
root or user file.
"""
import datetime
import io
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



class DefaultsTest(unittest.TestCase):
    """The seat's ruling on build 1's open call: a lane with no ceilings set runs a $5 or $10 job."""

    def test_the_shipped_ceilings(self):
        from apilane import config
        self.assertEqual((config.DEFAULTS.max_fanout_usd, config.DEFAULTS.max_day_usd), (20.0, 50.0))

    def test_a_floored_job_runs_under_the_defaults(self):
        from apilane import config
        ln = config.DEFAULTS._replace(enabled=True)
        for kind in ("explore", "review", "analyze", "design"):   # implement needs a repo; its floor is $10 too
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as tmp:
                p = plan(tmp, job([sh(kind)], 0.01), ln=ln)
                self.assertEqual(p["budget_usd"], T.FLOORS[kind])
                self.assertNotIn("warn", p)
        with tempfile.TemporaryDirectory() as tmp:   # a fable review, $20, at the fan-out's ceiling
            p = plan(tmp, job([sh("review", fable=True)], 1.0), ln=ln)
            self.assertEqual((p["budget_usd"], p.get("warn")), (20.0, None))

    def test_the_readme_says_so(self):
        with open(os.path.join(REPO, "README.md")) as fh:
            readme = fh.read()
        self.assertIn("`max_fanout_usd` ($20 unless set) and `max_day_usd` ($50)", readme)
        self.assertIn("a lane with no ceilings set runs a $5 or $10 job", readme)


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


# -- B3: the month ---------------------------------------------------------------------------

MID = datetime.datetime(2026, 12, 16, tzinfo=datetime.timezone.utc)    # 15 of 31 days gone


def seed_at(roots, usd, fid, now=MID):
    from apilane import ledger
    ledger.reserve(roots, fanout=fid, budget_usd=usd, max_day_usd=1e6, session="none", pid=1,
                   pid_started=1, now=now)


def codes(p):
    return [(m["code"], m.get("level")) for m in p.get("month", [])]


class MonthTest(unittest.TestCase):
    KEY = 3100.0        # its pace on MID is $1,500

    def test_the_key_parsed_and_a_non_money_value_refused(self):
        from apilane import config
        with tempfile.TemporaryDirectory() as tmp:
            r = roots_in(tmp)
            os.makedirs(os.path.dirname(r.config))
            with open(r.config, "w") as fh:
                fh.write("api:\n  enabled: true\n  max_month_usd: 5500\n")
            self.assertEqual(config.lane(r).max_month_usd, 5500.0)
            self.assertIsNone(config.DEFAULTS.max_month_usd)
            for bad in ("lots", "0", "-5", "true"):
                with open(r.config, "w") as fh:
                    fh.write("api:\n  enabled: true\n  max_month_usd: %s\n" % bad)
                code, fields = code_of(config.lane, r)
                self.assertEqual((code, fields["why"]), (
                    "config.fault", "api.max_month_usd is a number of dollars above 0"), bad)

    def test_under_pace_silent(self):
        with tempfile.TemporaryDirectory() as tmp:
            seed_at(roots_in(tmp), 1500.0, "a")
            p = plan(tmp, job([sh("explore")], 5.0), lane(day=1e6, month=self.KEY), now=MID)
        self.assertEqual(codes(p), [])
        self.assertNotIn("note:", M.plan(p, lane()))

    def test_over_pace_warns_each_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            seed_at(roots_in(tmp), 1500.01, "a")
            p = plan(tmp, job([sh("explore")], 5.0), lane(day=1e6, month=self.KEY), now=MID)
            self.assertEqual(codes(p), [("month.pace", None)])
            self.assertIn("  note: this month's API spend, $1500.01, is past its pace of "
                          "$1500.00 ($3100.00 a month, 48% of it gone)", M.plan(p, lane()))
            again = plan(tmp, job([sh("explore")], 5.0), lane(day=1e6, month=self.KEY), now=MID)
            self.assertEqual(codes(again), [("month.pace", None)])
        self.assertEqual(codes(plan_none(month=None)), [])

    def test_80_and_100_once_a_day(self):
        from apilane import month
        ln = lane(fanout=1e6, day=1e6, month=self.KEY)
        with tempfile.TemporaryDirectory() as tmp:
            r = roots_in(tmp)
            seed_at(r, 2480.0, "a")                         # 80% of $3,100
            p = plan(tmp, job([sh("explore")], 5.0), ln, now=MID)
            self.assertEqual(codes(p), [("month.pace", None), ("month.level", 80)])
            self.assertIn("has passed 80% of its $3100.00", M.plan(p, ln))
            self.assertEqual(codes(plan(tmp, job([sh("explore")], 5.0), ln, now=MID)),
                             codes(p))                       # a dry run marks nothing
            month.mark(r, [80], now=MID)                      # what a run does once reserved
            self.assertEqual(codes(plan(tmp, job([sh("explore")], 5.0), ln, now=MID)),
                             [("month.pace", None)])
            seed_at(r, 620.0, "b")                           # 100%
            self.assertEqual(codes(plan(tmp, job([sh("explore")], 5.0), ln, now=MID)),
                             [("month.pace", None), ("month.level", 100)])
            month.mark(r, [100], now=MID)
            self.assertEqual(codes(plan(tmp, job([sh("explore")], 5.0), ln, now=MID)),
                             [("month.pace", None)])
            nxt = MID + datetime.timedelta(days=1)          # the next day says both again
            self.assertEqual([c for c in codes(plan(tmp, job([sh("explore")], 5.0), ln, now=nxt))
                              if c[0] == "month.level"], [("month.level", 80), ("month.level", 100)])

    def test_a_run_marks(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = roots_in(tmp)
            seed_at(r, 2480.0, "a", now=None)
            ln = lane(fanout=1e6, day=1e6, month=10.0)
            self.assertEqual(run(tmp, job([sh("explore")], 5.0), ln)[0].rc, 0)
            p = plan(tmp, job([sh("explore")], 5.0, id="b"), ln)
        self.assertNotIn("month.level", [c for c, _l in codes(p)])

    def test_the_ledger_keeps_the_month(self):
        from apilane import ledger
        with tempfile.TemporaryDirectory() as tmp:
            r = roots_in(tmp)
            seed_at(r, 7.0, "early", now=datetime.datetime(2026, 12, 1, tzinfo=datetime.timezone.utc))
            seed_at(r, 3.0, "late", now=datetime.datetime(2026, 12, 30, tzinfo=datetime.timezone.utc))
            m = ledger.month(r, now=datetime.datetime(2026, 12, 30, tzinfo=datetime.timezone.utc))
        self.assertEqual(m, {"month": "2026-12", "sum_usd": 10.0})


def plan_none(month):
    with tempfile.TemporaryDirectory() as tmp:
        seed_at(roots_in(tmp), 3000.0, "a")
        return plan(tmp, job([sh("explore")], 5.0), lane(day=1e6, month=month), now=MID)


# -- B4: the band's field --------------------------------------------------------------------

class BandTest(unittest.TestCase):
    def spend(self, tmp, key=None):
        with open(os.path.join(roots_in(tmp).state, "spend.json")) as fh:
            return json.load(fh)

    def test_zero_hidden_above_shown(self):
        from apilane import report
        with tempfile.TemporaryDirectory() as tmp:
            r = roots_in(tmp)
            seed_at(r, 0.0, "z")
            sp = self.spend(tmp)
            self.assertEqual((sp["schema"], sp["day"], sp["day_usd"]),
                             ("agentik.api.spend/1", "2026-12-16", 0.0))
            self.assertIsNone(report.band(sp, now=MID))
            seed_at(r, 3.4, "a")
            sp = self.spend(tmp)
            self.assertEqual(report.band(sp, now=MID), "$3.40 today")
            self.assertIsNone(report.band(sp, now=MID + datetime.timedelta(days=1)))
            self.assertIsNone(report.band({"day_usd": 3.4}, now=MID))

    def test_the_months_pace_beside_it(self):
        from apilane import report
        with tempfile.TemporaryDirectory() as tmp:
            r = roots_in(tmp)
            seed_at(r, 3.4, "a")
            sp = dict(self.spend(tmp), max_month_usd=3100.0)
            self.assertEqual(report.band(sp, now=MID), "$3.40 today")
            sp["month_usd"] = 1500.01
            self.assertEqual(report.band(sp, now=MID), "$3.40 today · month over pace")

    def test_a_run_writes_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            run(tmp, job([sh("explore")], 5.0), lane(month=5500.0))
            sp = self.spend(tmp)
        self.assertEqual((sp["day_usd"], sp["month_usd"], sp["max_month_usd"]), (0.01, 0.01, 5500.0))



# -- B5 and B6: the docs ---------------------------------------------------------------------

def readme():
    with open(os.path.join(REPO, "README.md")) as fh:
        return fh.read()


class DocsTest(unittest.TestCase):
    def test_the_session_start_line_within_its_bound(self):
        on = M.say("hook.on")
        self.assertLessEqual(len(on.encode()), 570)    # al16's bound: 450 at its pin, plus 120
        self.assertIn('"agentik agents fanout --help" gives the job form, floors, soft ceilings '
                      "and the month.", on)
        self.assertNotIn("$", on)                      # it names where the figures are, no figure
        self.assertTrue(on.startswith("api lane: on. Fan read-only work out"))

    def test_the_help_carries_the_figures(self):
        h = M.say("fanout.help")
        for words in ("explore $5; review, analyze, design and implement $10",
                      'a shard with "fable": true twice its type\'s', "a raise warns and is never refused",
                      "api.max_fanout_usd ($20 unless set)", "api.max_day_usd ($50)",
                      "up to 1.5 times the ceiling; past that it is refused",
                      "api.max_month_usd, when set, never\nrefuses", "passes its pace",
                      "80% and 100% of the key, once each a day"):
            self.assertIn(words, h)
        for kind in ("explore", "review", "analyze", "design", "implement"):   # the figures are the code's
            self.assertIn("%s $%d" % (kind, T.FLOORS[kind]) if kind == "explore" else kind, h)
        self.assertEqual({T.FLOORS[k] for k in T.FLOORS if k != "explore"}, {10.0})

    def test_the_readme_carries_the_figures(self):
        text = readme()
        for words in ("`explore` $5; `review`, `analyze`, `design` and `implement` $10; a "
                      '`"fable": true` shard twice its type\'s', "up to 1.5 times it",
                      "An optional `max_month_usd` never refuses", "80% and 100% of the key"):
            self.assertIn(words, text)

    def test_the_readmes_fable_effort_exact(self):
        text = readme()
        self.assertNotIn("higher effort", text)
        self.assertIn("it then runs on Fable at its type's effort, save that a type at high moves "
                      "to xhigh (`analyze`, `design` and `implement`; `review` stays at medium), "
                      "and at Fable's price.", text)
        for kind in ("analyze", "design", "implement"):    # the sentence is the code's
            self.assertEqual((T.effort(kind), T.effort(kind, True)), ("high", "xhigh"))
        self.assertEqual(T.effort("review", True), "medium")
        with open(os.path.join(REPO, "design", "readme", "source.md")) as fh:
            self.assertEqual(fh.read(), text)


# -- review 1: F1 to F4 ----------------------------------------------------------------------

def cli_run(tmp, obj, ln, flags):
    """`fanout JOB <flags>` through cli.fanout, the stub shard, no key, no claude: (rc, stdout,
    stderr lines, roots)."""
    from unittest import mock
    from apilane import cli
    roots = roots_in(tmp)

    def run_(j, **kw):
        kw.update(run_shard=fake_shard, wrap=lambda *a, **k: None, key=lambda: "k",
                  ensure_probe=lambda c: {}, check_dirs=lambda d, home: list(d))
        return F.run(j, **kw)

    real = cli.Parts()
    parts = pytypes.SimpleNamespace(
        parse=real.parse, alive=lambda *a, **k: False, started=lambda pid: 1,
        plan=lambda j, lane, roots: F.plan(j, lane=lane, roots=roots,
                                           check_dirs=lambda d, home: list(d)),
        find_claude=lambda: "/x/claude", run=run_, wrap=None, key_load=lambda r: "k",
        probe_ensure=None, build_argv=None, build_env=None)
    path = os.path.join(tmp, "job.json")
    with open(path, "w") as fh:
        json.dump(dict({"schema": J.SCHEMA, "id": "rv"}, **obj), fh)
    out, errs = io.StringIO(), []
    with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": ""}):
        rc = cli.fanout([path] + list(flags), roots, ln, parts, io.StringIO(), out, errs.append)
    return rc, out.getvalue(), errs, roots


def reserve_warns(roots, fid):
    with open(os.path.join(roots.state, "usage.jsonl")) as fh:
        return [json.loads(l).get("warn") for l in fh
                if '"reserve"' in l and '"%s"' % fid in l]


def start_of(roots, fid):
    from apilane import runs
    return (runs.read(roots, fid) or {}).get("start") or {}


class RaiseTest(unittest.TestCase):
    """Review 1 F1, the coordinator's ruling: a floor raise never refuses; past a bound it warns."""

    def test_defaults_four_reviews_at_a_dollar_run_with_the_warning(self):
        from apilane import config
        ln = config.DEFAULTS._replace(enabled=True)
        j = job([sh("review", str(n)) for n in range(4)], 1.0)
        with tempfile.TemporaryDirectory() as tmp:
            p = plan(tmp, j, ln=ln)
            self.assertEqual((p["budget_usd"], [w["code"] for w in p["warn"]]), (40.0, ["raise.fanout"]))
            text = M.plan(p, ln)
            self.assertIn("  warning: raised to its floors, $40.00, past the fan-out's hard bound "
                          "of $30.00", text)
            self.assertEqual(text.count("warning"), 1)                  # one line, not two
            self.assertLess(text.index("warning"), text.index("  01 review"))
            rc, _out, errs, roots = cli_run(tmp, {"budget_usd": 1.0, "shards": [
                sh("review", str(n)) for n in range(4)]}, ln, ["--yes"])
            self.assertEqual(rc, 0)
            said = "\n".join(errs)
            self.assertIn("raised to its floors, $40.00, past the fan-out's hard bound of $30.00", said)
            self.assertLess(said.index("past the fan-out's hard bound"), said.index("reserved"))
            self.assertEqual(reserve_warns(roots, "rv"), [["raise.fanout"]])
            self.assertEqual(start_of(roots, "rv").get("warn"), ["raise.fanout"])

    def test_owner_ceilings_sixteen_reviews_at_a_dollar_run(self):
        ln = lane(fanout=100.0, day=250.0)
        j = job([sh("review", str(n)) for n in range(16)], 1.0)
        with tempfile.TemporaryDirectory() as tmp:
            p = plan(tmp, j, ln=ln)
            self.assertEqual([w["code"] for w in p["warn"]], ["raise.fanout"])
            self.assertIn("raised to its floors, $160.00, past the fan-out's hard bound of $150.00",
                          M.plan(p, ln))
            r, seen = run(tmp, j, ln)
            self.assertEqual((r.rc, r.budget_usd), (0, 160.0))
            self.assertEqual(dict(seen)["reserved"]["warn"], ["raise.fanout"])
            fab = job([sh("review", str(n), fable=True) for n in range(8)], 1.0, id="fab")
            self.assertEqual(run(tmp, fab, ln)[0].rc, 0)               # $160 of fable reviews too

    def test_the_day_judged_as_asked(self):
        ln = lane(fanout=1000.0, day=20.0)
        with tempfile.TemporaryDirectory() as tmp:
            seed_day(roots_in(tmp), 25.0)
            p = plan(tmp, job([sh("review")], 1.0), ln)          # $1 on $25 fits $30; $10 does not
            self.assertEqual([w["code"] for w in p["warn"]], ["raise.day"])
            self.assertIn("raised to its floors, $10.00, on today's $25.00 past the day's hard bound "
                          "of $30.00", M.plan(p, ln))
            r, seen = run(tmp, job([sh("review")], 1.0), ln)
            self.assertEqual(r.rc, 0)
            self.assertIn("raise.day", dict(seen)["reserved"]["warn"])
            code, fields = code_of(plan, tmp, job([sh("review")], 5.01, id="x"), ln)
            self.assertEqual((code, fields["budget_usd"]), ("budget.day", 5.01))   # asked, past it

    def test_asked_past_the_hard_bound_still_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, fields = code_of(plan, tmp, job([sh("review")] * 2, 30.01), lane(fanout=20.0))
        self.assertEqual((code, fields["budget_usd"]), ("budget.fanout", 30.01))

    def test_help_and_readme_say_a_raise_warns(self):
        self.assertIn("a raise warns and is never refused,\npast any bound", M.say("fanout.help"))
        self.assertIn("a raise warns and is never refused, past any bound", readme())


class ShardFloorTest(unittest.TestCase):
    """Review 1 F2: with max_shard_usd given, every shard is granted at least its floor."""

    def grants(self, shards, budget, max_shard):
        """(the plan's grants, the run's): the run's are the pool's last reserves, the plan's
        worst case coming first."""
        from unittest import mock
        j = job(shards, budget, max_shard_usd=max_shard)
        granted = []
        orig = F.pools.BudgetPool.reserve

        def spy(pool, want):
            g = orig(pool, want)
            granted.append(round(g, 6))
            return g
        with tempfile.TemporaryDirectory() as tmp:
            p = plan(tmp, j)
            with mock.patch.object(F.pools.BudgetPool, "reserve", spy):
                r, _seen = run(tmp, j, lane())
        self.assertEqual(r.rc, 0)
        return [s["grant_usd"] for s in p["shards"]], granted[-len(shards):]

    def test_two_explores_under_max_shard(self):
        planned, ran = self.grants([sh("explore", "a"), sh("explore", "b")], 1.0, 8.0)
        self.assertEqual(planned, [5.0, 5.0])
        self.assertEqual(ran, [5.0, 5.0])

    def test_explore_and_review(self):
        for max_shard in (10.0, 6.0):
            with self.subTest(max_shard=max_shard):
                planned, ran = self.grants([sh("explore", "a"), sh("review", "b")], 1.0, max_shard)
                self.assertEqual(planned, [5.0, 10.0])
                self.assertEqual(ran, [5.0, 10.0])

    def test_room_above_the_floors_still_goes_to_max_shard(self):
        planned, _ran = self.grants([sh("explore", "a"), sh("explore", "b")], 30.0, 20.0)
        self.assertEqual(planned, [20.0, 10.0])
        planned, _ran = self.grants([sh("explore", "a"), sh("design", "b", fable=True)], 25.0, 20.0)
        self.assertEqual(planned, [5.0, 20.0])


class RaceTest(unittest.TestCase):
    """Review 1 F3: two fan-outs each plan a silent $50 of a $50 day; the second to reserve warns."""

    def test_two_reserves_at_once(self):
        from apilane import config, ledger
        ln = lane(fanout=100.0, day=50.0)
        with tempfile.TemporaryDirectory() as tmp:
            r = roots_in(tmp)
            seed_day(r, 40.0)
            pa = plan(tmp, job([sh("review")], 10.0, id="a"), ln)
            pb = plan(tmp, job([sh("review")], 10.0, id="b"), ln)
            self.assertEqual((pa.get("warn"), pb.get("warn")), (None, None))
            kw = dict(budget_usd=10.0, max_day_usd=50.0, session="s", pid=1, pid_started=1,
                      soft=config.SOFT, warn=[])
            self.assertEqual(ledger.reserve(r, fanout="a", **kw)["warn"], [])
            self.assertEqual(ledger.reserve(r, fanout="b", **kw)["warn"], ["soft.day"])
            self.assertEqual((reserve_warns(r, "a"), reserve_warns(r, "b")), ([None], [["soft.day"]]))

    def test_the_run_says_it_and_start_json_keeps_it(self):
        from unittest import mock
        from apilane import ledger
        real = ledger.reserve
        ln = lane(fanout=100.0, day=50.0)

        def first_another(roots, **kw):     # another fan-out reserves between this plan and its reserve
            if kw["fanout"] == "rv":
                real(roots, **dict(kw, fanout="other", warn=[]))
            return real(roots, **kw)
        with tempfile.TemporaryDirectory() as tmp:
            seed_day(roots_in(tmp), 40.0)
            with mock.patch.object(F.ledger, "reserve", first_another):
                rc, _out, errs, roots = cli_run(tmp, {"budget_usd": 10.0, "shards": [sh("review")]},
                                                ln, ["--yes"])
            self.assertEqual(rc, 0)
            said = "\n".join(errs)
            self.assertIn("warning: a budget of $10.00 on today's $50.00 passes the day's ceiling of "
                          "$50.00", said)
            self.assertLess(said.index("passes the day's ceiling"), said.index("reserved"))
            self.assertEqual(reserve_warns(roots, "rv"), [["soft.day"]])
            self.assertEqual(start_of(roots, "rv").get("warn"), ["soft.day"])


class JsonTest(unittest.TestCase):
    """Review 1 F4: --yes --json carries the raise, the warnings and the month's notices, and the
    month is marked said only as the JSON holds it."""

    def seeded(self, tmp):
        from apilane import config, ledger
        r = roots_in(tmp)
        ledger.reserve(r, fanout="old", budget_usd=90.0, max_day_usd=1e6, session="s", pid=1,
                       pid_started=1, soft=1.5)
        ledger.settle(r, fanout="old", spent_usd=45.0)      # today and the month at $45
        return config.DEFAULTS._replace(enabled=True, max_month_usd=50.0)

    def test_yes_json_carries_every_notice(self):
        from apilane import month
        with tempfile.TemporaryDirectory() as tmp:
            ln = self.seeded(tmp)
            plain = plan(tmp, job([sh("review", "a")], 1.0, id="rv"), ln)
            rc, out, errs, roots = cli_run(tmp, {"budget_usd": 1.0, "shards": [sh("review", "a")]},
                                           ln, ["--yes", "--json"])
            self.assertEqual(rc, 0)
            obj = json.loads(out.strip().splitlines()[-1])
            self.assertEqual(obj["raised"], {"budget_usd": [1.0, 10.0]})
            self.assertEqual([w["code"] for w in obj["warn"]], ["soft.day"])
            self.assertEqual(obj["warn"], plain["warn"])
            self.assertEqual(obj["month"], plain["month"])
            self.assertIn(("month.level", 80), [(m["code"], m.get("level")) for m in obj["month"]])
            self.assertEqual([c for c, f in month.notices(roots, ln) if c == "month.level"], [])

    def test_a_dry_run_json_marks_nothing(self):
        from apilane import month
        with tempfile.TemporaryDirectory() as tmp:
            ln = self.seeded(tmp)
            rc, out, _errs, roots = cli_run(tmp, {"budget_usd": 1.0, "shards": [sh("review", "a")]},
                                            ln, ["--dry-run", "--json"])
            self.assertEqual(rc, 0)
            self.assertIn("month", json.loads(out)["plan"])
            self.assertEqual([f["level"] for c, f in month.notices(roots, ln) if c == "month.level"], [80])

    def test_the_run_leaves_marking_to_its_caller(self):
        from apilane import month
        with tempfile.TemporaryDirectory() as tmp:
            ln = self.seeded(tmp)
            r = F.run(job([sh("review")], 1.0), lane=ln, roots=roots_in(tmp), session="s-1",
                      claude="/x/claude", run_shard=fake_shard, wrap=lambda *a, **k: None,
                      key=lambda: "k", ensure_probe=lambda c: {}, started=lambda pid: 1,
                      check_dirs=lambda d, home: list(d), mark=False)
            self.assertEqual(r.rc, 0)
            self.assertEqual([f["level"] for c, f in month.notices(roots_in(tmp), ln)
                              if c == "month.level"], [80])


if __name__ == "__main__":
    unittest.main()
