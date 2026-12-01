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
import subprocess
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
        self.assert_off()                       # no file: the defaults, off
        self.config("api:\n  enabled: false\n")
        text = self.assert_off()
        base = merge_base()
        if base is None:
            self.skipTest("on main: no pin to compare")
        pin = os.path.join(self.home, "pin")
        os.mkdir(pin)
        with open(os.path.join(pin, "claude-agents"), "wb") as fh:
            fh.write(git("show", "%s:plugin/lib/claude-agents" % base))
        old = load_tool(os.path.join(pin, "claude-agents"), "claude_agents_al15_pin")
        old.api_rows = self.point(load_tool()).api_rows
        self.assertEqual(self.capture(old, ["status"]), text)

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


def git(*argv):
    return subprocess.run(["git", *argv], cwd=REPO, check=True, capture_output=True).stdout


def merge_base():
    try:
        head = git("rev-parse", "HEAD").decode().strip()
        base = git("merge-base", "HEAD", "main").decode().strip()
    except subprocess.CalledProcessError:
        return None
    return None if base == head else base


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

    def plant(self, fid, start=None, end=None, pid=4000, live=None, at=True):
        d = os.path.join(self.roots.state, "fanouts", fid)
        rec = {"schema": "agentik.fanout.start/1", "id": fid, "pid": pid, "pid_started": "t",
               "session": "s-abc", "tag": None, "budget_usd": 2.0}
        if at:
            rec["at"] = stamp(start)
        self.write(os.path.join(d, "start.json"), rec)
        if end is not None:
            shards = [{"label": "a", "type": "explore", "state": "ok"},
                      {"label": "b", "type": "explore", "state": "empty"}]
            self.write(os.path.join(d, "fanout.json"), {
                "schema": "agentik.fanout/1", "id": fid, "rc": 0, "session": "s-abc",
                "spent_usd": 0.2, "budget_usd": 2.0, "shards": shards, "tag": None,
                "ended": stamp(end)})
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


if __name__ == "__main__":
    unittest.main(verbosity=1)
