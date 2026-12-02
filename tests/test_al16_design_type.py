#!/usr/bin/python3
"""Packet al16-design-type: review and implement on Opus, a `design` type, a shard's request
for Fable, and the docs that say so.

    python3 tests/test_al16_design_type.py [Class]

No test starts the real claude or reads a key: the run cases start the lane's fake CLI
(tests/fake-claude) through test_al1_run's World, with a stand-in wall and key; the plan cases
hand in a temp roots and a stand-in check_dirs. Nothing reads the live state root or user file.
"""
import hashlib
import json
import os
import re
import sys
import tempfile
import types as pytypes
import unittest

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.realpath(__file__))
REPO = os.path.dirname(HERE)
LIB = os.path.join(REPO, "plugin", "lib")
sys.path.insert(0, LIB)
sys.path.insert(0, HERE)
from apilane import argv as A  # noqa: E402
from apilane import cli as CLI  # noqa: E402
from apilane import fanout as F  # noqa: E402
from apilane import job as J  # noqa: E402
from apilane import messages as M  # noqa: E402
from apilane import types as T  # noqa: E402
# al17 B1: this suite's jobs sit under the floors and test the pool and the ceilings at the
# pin's sums, so the floors are zero here; tests/test_al17_lane_budgets.py tests them.
from apilane import types as _floors  # noqa: E402
_floors.FLOORS.update(dict.fromkeys(_floors.FLOORS, 0.0))
import test_al1_run as al1  # noqa: E402

OPUS, SONNET, FABLE = "claude-opus-5-5", "claude-sonnet-5-5", "claude-fable-5-2"
HOOK_AT_PIN = 450       # len(messages.say("hook.on")) at main 94c7c1c, in bytes


def newest(prices, family):
    """The newest model of a family in PRICES: the highest version, read as numbers."""
    rows = [m for m in prices if re.match(r"^claude-%s-\d+(-\d+)?\Z" % family, m)]
    return max(rows, key=lambda m: tuple(int(x) for x in m.split("-")[2:]))


def shard(kind, fable=None, label="l", prompt="p"):
    s = pytypes.SimpleNamespace(label=label, type=kind, prompt=prompt)
    if fable is not None:
        s.fable = fable
    return s


def build(s, ceiling=0.5 / 1.35):
    return A.build(s, claude="/opt/x/claude", dirs=["/w"], ceiling_usd=ceiling, run_dir="/r")


def flag(argv, name):
    return argv[argv.index(name) + 1]


def job(shards, **kw):
    obj = {"schema": J.SCHEMA, "id": "al16", "budget_usd": 1.0, "shards": shards}
    obj.update(kw)
    return obj


def code_of(fn, *a, **kw):
    try:
        fn(*a, **kw)
    except Exception as e:     # noqa: BLE001 -- the code is what is tested
        return getattr(e, "code", repr(e)), getattr(e, "fields", None)
    return None, None


# -- T1: each type's model -------------------------------------------------------------------

class ModelsTest(unittest.TestCase):
    def test_each_types_model(self):
        got = {n: t.model for n, t in T.TYPES.items()}
        self.assertEqual(got, {"review": OPUS, "explore": SONNET, "analyze": OPUS,
                               "implement": OPUS, "design": OPUS})

    def test_newest_of_each_family(self):
        prices = al1.load_prices()
        self.assertEqual(newest(prices, "opus"), OPUS)
        self.assertEqual(newest(prices, "sonnet"), SONNET)
        self.assertEqual(newest(prices, "fable"), FABLE)
        self.assertEqual(T.FABLE, FABLE)
        for name in ("review", "analyze", "implement", "design"):
            self.assertEqual(T.TYPES[name].model, newest(prices, "opus"), name)
        self.assertEqual(T.TYPES["explore"].model, newest(prices, "sonnet"))

    def test_efforts_unchanged(self):
        self.assertEqual(T.EFFORT, {"review": "medium", "explore": "low", "analyze": "high",
                                    "implement": "high", "design": "high"})

    def test_argv_carries_the_model(self):
        for name, model, effort in (("review", OPUS, "medium"), ("implement", OPUS, "high"),
                                    ("explore", SONNET, "low"), ("analyze", OPUS, "high")):
            a = build(shard(name))
            self.assertEqual((flag(a, "--model"), flag(a, "--effort")), (model, effort), name)


# -- T2: the design type ---------------------------------------------------------------------

class DesignTypeTest(unittest.TestCase):
    def test_the_row(self):
        t = T.TYPES["design"]
        self.assertEqual((t.name, t.model, t.tools, t.schema, t.writes),
                         ("design", OPUS, T.TOOLS, None, False))
        self.assertEqual(T.EFFORT["design"], "high")

    def test_the_role(self):
        role = T.ROLES["design"]
        for words in ("design for the question asked", "file:line", "two or three options",
                      "costs and risks", "one recommendation", "reason", "refuter",
                      "not known", "Do not edit"):
            self.assertIn(words, role)
        self.assertTrue(role.endswith(T.TOOL_LIMITS))

    def test_validates(self):
        j = J.from_obj(job([{"type": "design", "prompt": "how should the cache expire?"}]))
        self.assertEqual(j.shards[0].type, "design")
        self.assertIsNone(j.repo)
        short = J.from_argv(["--budget-usd", "1", "--profile", "design", "q"])
        self.assertEqual(short.shards[0].type, "design")

    def test_reads_only(self):
        a = build(shard("design"))
        self.assertEqual(flag(a, "--tools"), "Read,Grep,Glob")
        allowed = a[a.index("--allowedTools") + 1:a.index("--disallowedTools")]
        self.assertEqual(allowed, ["Read", "Grep", "Glob"])
        denied = a[a.index("--disallowedTools") + 1:a.index("--permission-mode")]
        self.assertEqual(denied, A.deny_reads())
        self.assertNotIn("--json-schema", a)

    def test_argv_opus_high(self):
        a = build(shard("design"))
        self.assertEqual((flag(a, "--model"), flag(a, "--effort")), (OPUS, "high"))
        self.assertEqual(flag(a, "--append-system-prompt"), T.ROLES["design"])

    def test_plan_names_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = plan(tmp, [{"type": "design", "prompt": "q"}])
        self.assertEqual((p["shards"][0]["type"], p["shards"][0]["model"]), ("design", OPUS))


# -- T3: the request for Fable ---------------------------------------------------------------

def roots_in(tmp):
    home = os.path.join(tmp, "home")
    os.makedirs(home, exist_ok=True)
    return pytypes.SimpleNamespace(
        home=home, config=os.path.join(home, ".config/agentik/agents/config.yaml"),
        state=os.path.join(home, ".local/state/agentik-agents/api"),
        store=os.path.join(home, ".config/agentik/agents/secrets/k.sops.yaml"))


LANE = pytypes.SimpleNamespace(enabled=True, max_fanout_usd=2.0, max_day_usd=10.0,
                               console_limit_usd=5.0, proxy=None, ca_file=None, write_repos=())


def plan(tmp, shards, budget=1.0):
    j = J.from_obj(job(shards, budget_usd=budget))
    return F.plan(j, lane=LANE, roots=roots_in(tmp), check_dirs=lambda d, home: list(d))


class FableTest(unittest.TestCase):
    def test_the_key_reaches_the_shard(self):
        for kind in ("review", "analyze", "design"):
            j = J.from_obj(job([{"type": kind, "prompt": "p", "fable": True}]))
            self.assertIs(j.shards[0].fable, True, kind)
        j = J.from_obj(job([{"type": "implement", "prompt": "p", "fable": True}], repo="/x"))
        self.assertIs(j.shards[0].fable, True)
        j = J.from_obj(job([{"type": "review", "prompt": "p"}]))
        self.assertIs(j.shards[0].fable, False)
        self.assertIs(J.Shard("l", "review", "p").fable, False)

    def test_explore_refused_with_its_reason(self):
        c, fields = code_of(J.from_obj, job([{"type": "explore", "prompt": "p", "fable": True}]))
        self.assertEqual((c, fields), ("job.fable", {"type": "explore"}))
        text = M.say(c, **fields)
        self.assertIn("explore", text)
        self.assertIn("Sonnet", text)
        self.assertIn("Nothing ran", text)
        j = J.from_obj(job([{"type": "explore", "prompt": "p", "fable": False}]))
        self.assertIs(j.shards[0].fable, False)

    def test_a_non_boolean_refused(self):
        for bad in ("true", 1, 0, None, [], {}, "yes"):
            c, fields = code_of(J.from_obj, job([{"type": "review", "prompt": "p", "fable": bad}]))
            self.assertEqual((c, fields), ("job.shape", {"field": "shards[0].fable", "why": "kind"}),
                             repr(bad))

    def test_model_stays_refused(self):
        c, fields = code_of(J.from_argv, ["--budget-usd", "1", "--model", FABLE, "p"])
        self.assertEqual((c, fields), ("job.flag", {"flag": "--model"}))
        c, fields = code_of(J.from_obj, job([{"type": "review", "prompt": "p", "model": FABLE}]))
        self.assertEqual((c, fields), ("job.shape", {"field": "shards[0].model", "why": "unknown"}))
        c, fields = code_of(J.from_obj, job([{"type": "review", "prompt": "p"}], model=FABLE))
        self.assertEqual((c, fields), ("job.shape", {"field": "model", "why": "unknown"}))

    def test_model_and_effort(self):
        want = {"review": "medium", "analyze": "xhigh", "design": "xhigh", "implement": "xhigh"}
        for kind, effort in want.items():
            self.assertEqual((T.model(kind, True), T.effort(kind, True)), (FABLE, effort), kind)
            self.assertEqual((T.model(kind), T.effort(kind)),
                             (T.TYPES[kind].model, T.EFFORT[kind]), kind)
        self.assertEqual(T.NO_FABLE, ("explore",))

    def test_argv(self):
        for kind, effort in (("review", "medium"), ("design", "xhigh"), ("analyze", "xhigh"),
                             ("implement", "xhigh")):
            a = build(shard(kind, fable=True), ceiling=0.37)
            self.assertEqual((flag(a, "--model"), flag(a, "--effort")), (FABLE, effort), kind)
            self.assertEqual(a.count("--model"), 1)
            self.assertEqual(flag(a, "--max-budget-usd"), "0.3700")
            plain = build(shard(kind, fable=False), ceiling=0.37)
            self.assertEqual(flag(plain, "--model"), T.TYPES[kind].model)
            strip = [x for i, x in enumerate(a) if a[i - 1] not in ("--model", "--effort")]
            self.assertEqual(strip, [x for i, x in enumerate(plain)
                                     if plain[i - 1] not in ("--model", "--effort")])

    def test_dry_run_worst_case(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = plan(tmp, [{"label": "hard", "type": "design", "prompt": "q", "fable": True},
                           {"label": "easy", "type": "explore", "prompt": "q"}], budget=1.0)
        hard, easy = p["shards"]
        self.assertEqual((hard["model"], easy["model"]), (FABLE, SONNET))
        self.assertEqual(hard["grant_usd"], 0.5)
        self.assertAlmostEqual(hard["ceiling_usd"], 0.5 / 1.35, places=6)
        self.assertEqual(p["worst_usd"], 1.0)
        self.assertIn(FABLE, al1.load_prices())    # the CLI holds the ceiling at Fable's rates
        text = M.plan(p, LANE)
        self.assertIn("  01 design   %-24s grant $0.50, ceiling $0.37  hard" % FABLE, text)
        self.assertIn("worst case $1.00", text)
        # the shard's argv holds that very ceiling, at Fable's model
        a = build(J.from_obj(job([{"type": "design", "prompt": "q", "fable": True}])).shards[0],
                  ceiling=hard["ceiling_usd"])
        self.assertEqual((flag(a, "--model"), flag(a, "--max-budget-usd")),
                         (FABLE, "%.4f" % (0.5 / 1.35)))

    def test_detach_keeps_it(self):
        j = J.from_obj(job([{"label": "a", "type": "review", "prompt": "p", "fable": True},
                            {"label": "b", "type": "review", "prompt": "p"}]))
        obj = CLI.job_obj(j)
        self.assertEqual(obj["shards"][0].get("fable"), True)
        self.assertNotIn("fable", obj["shards"][1])
        self.assertEqual(J.from_obj(json.loads(json.dumps(obj))), j)


class FableRunTest(al1.World):
    def run_fable(self, kind="review"):
        run = al1.mod("run")
        claude = al1.mod("argv").find_claude(self.bin)
        s = pytypes.SimpleNamespace(label="hard", type=kind, fable=True,
                                    prompt="fake-mode: cost\nfake-record: %s\n" % self.rec)
        return run.run_shard(s, grant_usd=0.5, fanout="f1", number=1, session="sess-1",
                             roots=self.roots, lane=self.lane, claude=claude, dirs=[self.work],
                             timeout_sec=30, wrap=self.stand_in, key=self.key)

    def test_the_record_names_the_model(self):
        r = self.run_fable()
        self.assertEqual((r.state, r.type, r.model), ("ok", "review", FABLE))
        with open(os.path.join(self.roots.state, "runs", "f1-01", "run.json")) as fh:
            rec = json.load(fh)
        self.assertEqual((rec["type"], rec["model"]), ("review", FABLE))
        argv = self.wraps[0][0]
        self.assertEqual((flag(argv, "--model"), flag(argv, "--effort")), (FABLE, "medium"))


# -- T4: the docs ----------------------------------------------------------------------------

class DocsTest(unittest.TestCase):
    def test_help(self):
        h = M.say("fanout.help")
        for words in ("review", "explore", "analyze", "design", "implement", "Opus", "Sonnet",
                      "Fable", '"fable": true', "really complex"):
            self.assertIn(words, h)
        self.assertIn('"shards": [{"label", "type", "prompt", "fable"}]', h)

    def test_session_start_line(self):
        on = M.say("hook.on")
        self.assertIn("design", on)
        self.assertIn('"fable": true', on)
        self.assertLessEqual(len(on.encode()), HOOK_AT_PIN + 120)
        self.assertTrue(on.startswith("api lane: on. Fan read-only work out"))

    def test_job_type_names_every_type(self):
        text = M.say("job.type", type="nosuch")
        for name in T.TYPES:
            self.assertIn(name, text)

    def test_readme(self):
        with open(os.path.join(REPO, "README.md"), "rb") as fh:
            readme = fh.read()
        with open(os.path.join(REPO, "design", "readme", "source.md"), "rb") as fh:
            self.assertEqual(fh.read(), readme)
        text = readme.decode()
        for words in ("`design`", '"fable": true', "really complex", "Opus", "Sonnet", "Fable"):
            self.assertIn(words, text)
        sums = {}
        with open(os.path.join(REPO, "design", "readme", "rendered.sha256")) as fh:
            for line in fh.read().splitlines():
                digest, name = line.split("  ", 1)
                sums[name] = digest
        want = hashlib.sha256(readme).hexdigest()
        self.assertEqual(sums, {"design/readme/source.md": want, "README.md": want})


if __name__ == "__main__":
    unittest.main()
