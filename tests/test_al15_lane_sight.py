#!/usr/bin/python3
"""tests/test_al15_lane_sight.py: the lane's line in `agents status`, and the fan-out list (packet
al15ab-lane-sight, S1 to S5).

Every place is handed in: roots under a temp home, the status tool's `api_rows` and `api_lane`
pointed at them, a made-up `alive`. No `claude` is started, no fan-out runs, nothing is read under
the account's home. Stdlib, 3.9.
"""
import calendar
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

REPO = os.path.realpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
LIB = os.path.join(REPO, "plugin", "lib")
sys.dont_write_bytecode = True
if LIB not in sys.path:
    sys.path.insert(0, LIB)
from apilane import cli, ledger  # noqa: E402

ON = "api:\n  enabled: true\n  max_day_usd: 100\n"
# The pin's (71115ab) `status` text for LaneOffTest's fixture, written by the pin's own tool (F3).
PIN_OFF = os.path.join(os.path.dirname(os.path.abspath(__file__)), "al15-off-status.txt")
PIN_KEYS = ["schema", "ok", "generated", "since_min", "agents"]


def roots_in(home):
    return types.SimpleNamespace(
        home=home, config=os.path.join(home, ".config", "agentik", "agents", "config.yaml"),
        state=os.path.join(home, ".local", "state", "agentik-agents", "api"),
        store=os.path.join(home, ".config", "agentik", "agents", "secrets",
                           "anthropic-api-key.sops.yaml"))


def alive_of(*pids):
    return lambda pid, started: pid in pids


def load_tool(path=os.path.join(LIB, "claude-agents"), name="claude_agents_al15"):
    loader = importlib.machinery.SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def stamp(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


class Home(unittest.TestCase):
    def setUp(self):
        self.home = os.path.realpath(tempfile.mkdtemp(prefix="al15-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        self.roots = roots_in(self.home)
        self.alive = alive_of()

    def write(self, path, obj):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            if isinstance(obj, str):
                fh.write(obj)
            else:
                json.dump(obj, fh)

    def config(self, text):
        self.write(self.roots.config, text)

    def spend(self, usd):
        ledger.reserve(self.roots, fanout="rv-day", budget_usd=20.0, max_day_usd=100.0,
                       session="s-abc", pid=1, pid_started="t1")
        ledger.settle(self.roots, fanout="rv-day", spent_usd=usd)

    def live(self, session, fanout, running, pid=100, **kw):
        rec = {"schema": "agentik.api.live/1", "fanout": fanout, "pid": pid, "pid_started": "t0",
               "session": session, "budget_usd": 2.0, "spent_usd": 0.0, "queued": 0,
               "running": [], "ok": 0, "failed": 0, "beat": "2026-11-30T10:00:00Z", "ended": None}
        rec.update(kw)
        rec["running"] = []
        for run, rpid, kind in running:
            self.write(os.path.join(self.roots.state, "runs", run, "run.json"), {
                "schema": "agentik.api.run/1", "id": run, "pid": rpid, "pid_started": "t",
                "type": kind, "model": "claude-x", "label": "find the retry", "session": session,
                "fanout": fanout, "state": "running"})     # no start: elapsed reads `-`
            rec["running"].append({"run": run, "type": kind})
        self.write(os.path.join(self.roots.state, "live", session, fanout + ".json"), rec)


class Tool(Home):
    """The status tool, its two lane readers pointed at the temp roots."""

    def setUp(self):
        super().setUp()
        sessions = os.path.join(self.home, "sessions")
        os.mkdir(sessions)
        env = {"CLAUDE_AGENTS_SESSIONS_DIR": sessions, "AGENTROUTE_LOG": os.path.join(self.home, "none")}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def point(self, mod, lane=True):
        real_rows = mod.api_rows
        fixed = real_rows(roots=self.roots, alive=self.alive)
        mod.api_rows = lambda: [dict(r) for r in fixed]
        if lane:
            real_lane = mod.api_lane
            mod.api_lane = lambda rows: real_lane(rows, roots=self.roots)
        return mod

    def capture(self, mod, argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(mod.main(argv), 0)
        return out.getvalue()

    def text(self):
        return self.capture(self.point(load_tool()), ["status"])

    def doc(self):
        return json.loads(self.capture(self.point(load_tool()), ["status", "--json"]))


class LaneLineTest(Tool):
    """S1: one line above the table while the lane is on, zero included."""

    def setUp(self):
        super().setUp()
        self.config(ON)
        self.spend(15.74)

    def test_zero(self):
        lines = self.text().splitlines()
        self.assertEqual(lines[0], "api lane: 0 running · $15.74 of $100.00 today")
        self.assertTrue(lines[1].startswith("id "), lines[1])

    def test_one_fanout(self):
        self.alive = alive_of(100, 11, 12)
        self.live("s1", "fa", [("fa-01", 11, "explore"), ("fa-02", 12, "review"),
                               ("fa-03", 13, "explore")])
        self.assertEqual(self.text().splitlines()[0],
                         "api lane: 2 running (1 explore, 1 review) in 1 fan-out · $15.74 of $100.00 today")

    def test_two_fanouts(self):
        self.alive = alive_of(100, 11, 12, 21)
        self.live("s1", "fa", [("fa-01", 11, "explore"), ("fa-02", 12, "review")])
        self.live("s9", "fb", [("fb-01", 21, "explore")], pid=200)
        lines = self.text().splitlines()
        self.assertEqual(lines[0],
                         "api lane: 3 running (2 explore, 1 review) in 2 fan-outs · $15.74 of $100.00 today")
        self.assertEqual(sum(1 for line in lines if " api " in line), 3)

    def test_control_type(self):
        """F2: a type name passes through the table's own sanitising."""
        self.alive = alive_of(100, 11)
        self.live("s1", "fa", [("fa-01", 11, "re\x1b[2Jview\nFAKE ROW")])
        lines = self.text().splitlines()
        self.assertEqual(lines[0],
                         "api lane: 1 running (1 re?[2Jview?FAKE ROW) in 1 fan-out · $15.74 of $100.00 today")
        self.assertTrue(lines[1].startswith("id "), lines[1])


class LaneOffTest(Tool):
    """S2: off, absent or faulted, the line is not printed and the table is the pin's."""

    def setUp(self):
        super().setUp()
        self.alive = alive_of(100, 11)
        self.live("s1", "fa", [("fa-01", 11, "explore")])

    def without_lane(self, argv):
        mod = self.point(load_tool(), lane=False)
        mod.api_lane = lambda rows: None
        return self.capture(mod, argv)

    def assert_off(self):
        text = self.text()
        self.assertFalse(text.startswith("api lane"), text)
        self.assertEqual(text, self.without_lane(["status"]))
        self.assertEqual(sum(1 for line in text.splitlines() if " api " in line), 1)
        return text

    def test_off(self):
        with open(PIN_OFF, encoding="utf-8") as fh:
            pin = fh.read()
        self.assertEqual(self.assert_off(), pin)     # no file: the defaults, off
        self.config("api:\n  enabled: false\n")
        self.assertEqual(self.assert_off(), pin)

    def test_faults(self):
        self.config("api:\n\tenabled: true\n")  # a tab: config.fault
        self.assert_off()
        self.config(ON)
        self.write(os.path.join(self.roots.state, "usage.jsonl"), "not json\n")
        self.assert_off()

    def test_absent(self):
        alone = os.path.join(self.home, "alone")
        os.mkdir(alone)
        shutil.copy(os.path.join(LIB, "claude-agents"), alone)
        self.config(ON)
        bare = load_tool(os.path.join(alone, "claude-agents"), "claude_agents_al15_bare")
        self.assertIsNone(bare.api_lane([], roots=self.roots))


class LaneJsonTest(Tool):
    """S3: `api_lane` only while the lane is on; no other key changes."""

    def test_on_and_off(self):
        self.alive = alive_of(100, 11, 12)
        self.live("s1", "fa", [("fa-01", 11, "explore"), ("fa-02", 12, "review")])
        off = self.doc()
        self.assertEqual(list(off), PIN_KEYS)
        self.config(ON)
        self.spend(15.74)
        on = self.doc()
        self.assertEqual(list(on), PIN_KEYS + ["api_lane"])
        self.assertEqual(on["api_lane"], {"running": 2, "by_type": {"explore": 1, "review": 1},
                                          "fanouts": 1, "spent_today_usd": 15.74,
                                          "day_ceiling_usd": 100.0})
        strip = lambda rows: [dict(r, elapsed_s=None) for r in rows]
        self.assertEqual(strip(on["agents"]), strip(off["agents"]))


NOW = float(calendar.timegm((2026, 11, 30, 15, 0, 0)))


def row(**kw):
    r = {"id": "rv-auth", "state": "ended", "tag": None, "session": None, "pid": 1,
         "started": None, "ended": None, "rc": 0, "budget_usd": 2.0, "spent_usd": 0.41,
         "queued": 0, "running": [], "shards_ok": 0, "shards_failed": 0,
         "shards_done": None, "shards_total": None}
    r.update(kw)
    return r


class ListTest(Home):
    """S4 and S5: the list's order, and each line's start, shards, duration and session."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict(os.environ, {"TZ": "UTC"})
        patcher.start()
        time.tzset()
        self.addCleanup(time.tzset)
        self.addCleanup(patcher.stop)

    def test_lines(self):
        line = cli.status_line(row(started="2026-11-30T14:05:00Z", ended="2026-11-30T14:09:10Z",
                                   shards_done=6, shards_total=6, session="1a2b3c4d-5e6f-7a8b"),
                               now=NOW)
        self.assertEqual(line, "rv-auth ended  14:05  6/6  4m  $0.41 of $2.00  session 1a2b3c4d  tag -")
        line = cli.status_line(row(started="2026-11-28T09:30:00Z", ended="2026-11-28T10:32:00Z",
                                   shards_done=2, shards_total=3, tag="t1"), now=NOW)
        self.assertEqual(line, "rv-auth ended  Nov 28 09:30  2/3  1h02m  $0.41 of $2.00  session -  tag t1")
        line = cli.status_line(row(id="rv-x", state="running", started="2026-11-30T14:58:00Z",
                                   running=[{"run": "rv-x-01", "type": "review"},
                                            {"run": "rv-x-02", "type": "explore"}],
                                   queued=1, spent_usd=0.1, shards_done=2, shards_total=5,
                                   session="none"), now=NOW)
        self.assertEqual(line, "rv-x running  14:58  2/5  2m  2 running (1 explore, 1 review), "
                               "1 queued  $0.10 of $2.00  session none  tag -")
        line = cli.status_line(row(state="lost", started="2026-11-30T14:00:00Z"), now=NOW)
        self.assertEqual(line, "rv-auth lost  14:00  -  -  0 running  $0.41 of $2.00  session -  tag -")
        line = cli.status_line(row(started=None, ended="2026-11-30T14:00:00Z"), now=NOW)
        self.assertEqual(line, "rv-auth ended  -  -  -  $0.41 of $2.00  session -  tag -")
        line = cli.status_line(row(started="not a time", ended=7), now=NOW)
        self.assertEqual(line, "rv-auth ended  -  -  -  $0.41 of $2.00  session -  tag -")

    def plant(self, fid, start=None, end=None, pid=4000, live=None, at=True, ended=False):
        d = os.path.join(self.roots.state, "fanouts", fid)
        rec = {"schema": "agentik.fanout.start/1", "id": fid, "pid": pid, "pid_started": "t",
               "session": "s-abc", "tag": None, "budget_usd": 2.0}
        if at is True:
            rec["at"] = stamp(start)
        elif at is not False:
            rec["at"] = at                      # a raw value, as a record may hold one
        self.write(os.path.join(d, "start.json"), rec)
        if end is not None:
            shards = [{"label": "a", "type": "explore", "state": "ok"},
                      {"label": "b", "type": "explore", "state": "empty"}]
            self.write(os.path.join(d, "fanout.json"), {
                "schema": "agentik.fanout/1", "id": fid, "rc": 0, "session": "s-abc",
                "spent_usd": 0.2, "budget_usd": 2.0, "shards": shards, "tag": None,
                "ended": stamp(end) if ended is False else ended})   # else a raw value
        if live is not None:
            self.live("s-abc", fid, live, pid=pid, queued=1, ok=1)

    def status(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        parts = types.SimpleNamespace(alive=self.alive)
        rc = cli.main(["fanout", "status"] + list(argv), roots=self.roots, parts=parts,
                      stdout=out, stderr=err)
        self.assertEqual(rc, 0, err.getvalue())
        return out.getvalue()

    def test_order(self):
        now = time.time()
        self.alive = alive_of(4242, 4243)
        self.plant("aa-old", now - 3 * 86400, now - 3 * 86400 + 60)
        self.plant("bb-new", now - 3600, now - 3600 + 240)
        self.plant("cc-run", now - 2 * 86400, pid=4242, live=[("cc-run-01", 4243, "explore")])
        self.plant("dd-none", end=now - 60, at=False)
        lines = self.status("--all").splitlines()
        self.assertEqual([l.split()[0] for l in lines], ["cc-run", "bb-new", "aa-old", "dd-none"])
        self.assertIn(" 1/3 ", lines[0])
        self.assertIn("1 running (1 explore), 1 queued", lines[0])
        self.assertIn(" 2/2  4m  $0.20 of $2.00", lines[1])
        self.assertNotIn("running", lines[1])
        self.assertTrue(lines[3].startswith("dd-none ended  -  2/2  -  $0.20"), lines[3])
        doc = json.loads(self.status("--all", "--json"))
        rows = {r["id"]: r for r in doc["runs"]}
        self.assertEqual([r["id"] for r in doc["runs"]], ["cc-run", "bb-new", "aa-old", "dd-none"])
        self.assertEqual((rows["cc-run"]["shards_done"], rows["cc-run"]["shards_total"]), (1, 3))
        self.assertEqual((rows["bb-new"]["shards_done"], rows["bb-new"]["shards_total"]), (2, 2))
        self.assertEqual(rows["bb-new"]["started"], stamp(now - 3600))
        self.assertEqual(rows["bb-new"]["ended"], stamp(now - 3600 + 240))
        self.assertIsNone(rows["dd-none"]["started"])

    BAD = [1e20, -1e18, float("nan"), float("inf"), float("-inf")]

    def test_bad_starts(self):
        """F1: a start `localtime` cannot take, or no finite number, reads `-` and never raises."""
        for at in self.BAD:
            line = cli.status_line(row(started=at, ended="2026-11-30T14:00:00Z",
                                       shards_done=1, shards_total=1), now=NOW)
            self.assertEqual(line, "rv-auth ended  -  1/1  -  $0.41 of $2.00  session -  tag -", at)
        line = cli.status_line(row(started="2026-11-30T14:00:00Z", ended=float("nan")), now=NOW)
        self.assertEqual(line, "rv-auth ended  14:00  -  -  $0.41 of $2.00  session -  tag -")

    def test_bad_starts_listed(self):
        """F1 through `fanout status --all`: one bad record hides no run, and sorts last."""
        now = time.time()
        self.plant("aa-good", now - 3600, now - 3600 + 60)
        for i, at in enumerate(self.BAD):
            self.plant("bb-bad%d" % i, end=now - 60, at=at)
        lines = self.status("--all").splitlines()
        self.assertEqual([l.split()[0] for l in lines],
                         ["aa-good"] + ["bb-bad%d" % i for i in range(len(self.BAD))])
        for l in lines[1:]:
            self.assertTrue(l.split()[1:5] == ["ended", "-", "2/2", "-"], l)
        doc = json.loads(self.status("--all", "--json"))
        self.assertEqual(len(doc["runs"]), 1 + len(self.BAD))

    def test_future_start(self):
        """F4: a start more than a day past now (here in milliseconds) is no start, sorted last."""
        now = time.time()
        self.plant("aa-good", now - 3600, now - 3600 + 60)
        self.plant("bb-ms", end=now - 60, at=1764547200000)
        self.plant("cc-none", end=now - 120, at=False)
        lines = self.status("--all").splitlines()
        self.assertEqual([l.split()[0] for l in lines], ["aa-good", "bb-ms", "cc-none"])
        self.assertTrue(lines[1].startswith("bb-ms ended  -  2/2  -  $0.20"), lines[1])
        line = cli.status_line(row(started=NOW + 86400 + 60, ended=NOW + 86400 + 120), now=NOW)
        self.assertEqual(line, "rv-auth ended  -  -  -  $0.41 of $2.00  session -  tag -")
        line = cli.status_line(row(started=NOW + 3600, ended=NOW + 3660), now=NOW)
        self.assertEqual(line, "rv-auth ended  16:00  -  1m  $0.41 of $2.00  session -  tag -")


    # Review 2's value: valid JSON, read by `json.loads` as an int no float can hold.
    BIG = int("1" + "0" * 400)

    def forms(self):
        """Every form of `fanout status` (review 2, F1): this session's, by id, and `--all`, each
        as text and as JSON; each must exit 0 (`status`) and list both runs."""
        out = {}
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "s-abc"}):
            for name, argv in [("mine", []), ("all", ["--all"]), ("id", ["bb-odd"])]:
                out[name] = self.status(*argv)
                out[name + "-json"] = json.loads(self.status(*(argv + ["--json"])))
        return out

    def test_unfloatable(self):
        """F1 (review 2): a start or an end no float can hold, a string, NaN or infinite is none,
        in every form, and never raises."""
        now = time.time()
        for value in [self.BIG, -self.BIG, "not a time", float("nan"), float("inf")]:
            for where in ("start", "end"):
                with self.subTest(value=str(value)[:12], where=where):
                    shutil.rmtree(self.roots.state, True)
                    self.plant("aa-good", now - 3600, now - 3600 + 60)
                    if where == "start":
                        self.plant("bb-odd", end=now - 60, at=value)
                        want = ["bb-odd", "ended", "-", "2/2", "-", "$0.20"]
                    else:
                        self.plant("bb-odd", now - 7200, end=0, ended=value)
                        want = ["bb-odd", "ended", time.strftime("%H:%M", time.localtime(now - 7200))
                                if time.localtime(now - 7200)[:3] == time.localtime(now)[:3]
                                else None, "2/2", "-", "$0.20"]
                    out = self.forms()
                    lines = out["all"].splitlines()
                    self.assertEqual([l.split()[0] for l in lines], ["aa-good", "bb-odd"])
                    self.assertEqual(sorted(l.split()[0] for l in out["mine"].splitlines()),
                                     ["aa-good", "bb-odd"])
                    self.assertEqual(out["id"], lines[1] + "\n")
                    got = lines[1].split()
                    if want[2] is None:                 # another day: `Mon DD HH:MM`
                        got[2:5] = [" ".join(got[2:5])]
                        want[2] = time.strftime("%b %d %H:%M", time.localtime(now - 7200))
                    self.assertEqual(got[:6], want, lines[1])
                    self.assertEqual([r["id"] for r in out["all-json"]["runs"]],
                                     ["aa-good", "bb-odd"])
                    self.assertEqual(len(out["mine-json"]["runs"]), 2)
                    self.assertEqual(out["id-json"]["runs"][0]["id"], "bb-odd")

    def test_absurd_end(self):
        """F2 (review 2): an end before its start, or more than a day past now, is no end."""
        start = "2026-11-30T14:00:00Z"
        for ended in [1e300, NOW + 86400 + 60, "2026-11-30T13:59:00Z", -5.0]:
            line = cli.status_line(row(started=start, ended=ended, shards_done=1, shards_total=1),
                                   now=NOW)
            self.assertEqual(line, "rv-auth ended  14:00  1/1  -  $0.41 of $2.00  session -  tag -",
                             ended)
        line = cli.status_line(row(started=start, ended=NOW + 3600), now=NOW)
        self.assertEqual(line, "rv-auth ended  14:00  -  2h00m  $0.41 of $2.00  session -  tag -")
        now = time.time()
        self.plant("bb-odd", now - 600, end=0, ended=1e300)
        line = self.status("bb-odd")
        self.assertEqual(line.split()[3:5], ["2/2", "-"], line)


if __name__ == "__main__":
    unittest.main(verbosity=1)
