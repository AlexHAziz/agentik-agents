#!/usr/bin/python3
"""Handoff protocol between the orchestrator and Agentik: batches, events, socket messages.

    python3 tests/test_routing_protocol.py [Class]
"""
import copy
import json
import os
import sys
import unittest

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.realpath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "routing"))
from agentik_routing.protocol import (  # noqa: E402
    BEAD_KINDS, FAIL_KINDS, PRIOR_OUTCOMES, PROTOCOL_VERSION, ROLES, SEVERITIES, BatchEnd, BudgetReq,
    CredentialsReq, Done, Failed, Finding, MachineStateReq, ProtocolError, Response,
    ReviewVerdict, Started, Swapped, batch_from_json, batch_to_json, event_from_line,
    event_to_line, request_from_line, request_to_line, response_from_line, response_to_line)

SHA = "a" * 40
ENTRY = {"rung_id": "sonnet", "model": "claude-sonnet-5-5", "provider": "anthropic",
         "runtime": "opencode", "effort": {"max_output_tokens": 16384, "thinking": True},
         "capability": 4, "cost": 0.6,
         "prices": {"input_usd_per_mtok": 2.0, "output_usd_per_mtok": 10.0}, "endpoint": None}
LOCAL_ENTRY = {"rung_id": "coder", "model": "qwen3-coder", "provider": "local",
               "runtime": "opencode", "effort": {"max_output_tokens": 4096}, "capability": 2,
               "cost": 300.0, "prices": None, "endpoint": "http://127.0.0.1:8010/v1"}
GOOD_BATCH = {
    "protocol": 1, "type": "batch", "batch_id": "batch-1", "project": "scratch",
    "repo": {"path": "/srv/repos/scratch", "remote": "origin", "base": "main"},
    "beads": [
        {"id": "bd-1", "attempt": 1, "kind": "code", "task": "Add a greeting",
         "context": {"plan_excerpt": "Task 1", "files": ["hello.py"]},
         "worktree": {"path": "/srv/state/scratch/worktrees/bd-1-1", "branch": "factory/bd-1-1"},
         "menu": [LOCAL_ENTRY, ENTRY], "bead_cap_usd": 5.0, "prior": []},
        {"id": "bd-2", "attempt": 2, "kind": "review", "task": "Review bd-2",
         "context": {},
         "worktree": {"path": "/srv/state/scratch/worktrees/bd-2-2", "branch": "factory/bd-2-2"},
         "menu": [ENTRY], "bead_cap_usd": 2.5,
         "prior": [{"model": "claude-haiku-5-5", "outcome": "done"}],
         "review": {"commit": SHA, "roles": ["correctness", "design"]}},
    ],
    "remaining_usd": 112.4, "parallel": 2,
}

def mutate(doc, path, value):
    """A deep copy of `doc` with the dotted `path` set to `value`; None deletes the key."""
    d = copy.deepcopy(doc)
    parts = path.split(".")
    cur = d
    for p in parts[:-1]:
        cur = cur[int(p)] if isinstance(cur, list) else cur[p]
    last = parts[-1]
    if isinstance(cur, list):
        cur[int(last)] = value
    elif value is None:
        cur.pop(last, None)
    else:
        cur[last] = value
    return d


class ConstantTests(unittest.TestCase):
    def test_values(self):
        self.assertEqual(PROTOCOL_VERSION, 1)
        self.assertEqual(BEAD_KINDS, ("code", "review", "fix"))
        self.assertEqual(FAIL_KINDS, ("attempt", "infra", "budget", "no_model", "give_up"))
        self.assertEqual(ROLES, ("correctness", "design"))
        self.assertEqual(SEVERITIES, ("critical", "important", "minor"))


class BatchTests(unittest.TestCase):
    def test_batch_round_trip(self):
        b = batch_from_json(GOOD_BATCH)
        self.assertEqual(batch_to_json(b), GOOD_BATCH)
        self.assertEqual(b.beads[1].review.commit, SHA)
        self.assertEqual(b.beads[1].review.roles, ("correctness", "design"))
        self.assertEqual(b.beads[0].menu[1].model, "claude-sonnet-5-5")
        self.assertEqual(b.beads[1].prior[0].model, "claude-haiku-5-5")
        self.assertEqual(b.repo.base, "main")
        json.dumps(batch_to_json(b))

    def test_batch_rejects_bad_values(self):
        cases = [
            ("protocol", None), ("protocol", 2), ("type", "batches"),
            ("repo.path", "relative/path"), ("repo.remote", ""),
            ("beads.0.worktree.branch", "main"),
            ("beads.0.worktree.branch", "factory/bd-1"),      # not this bead's attempt
            ("beads.0.worktree.branch", "factory/bd-9-1"),    # another bead's branch
            ("beads.0.worktree.path", "wt"),
            ("beads.0.attempt", 0), ("beads.0.attempt", True), ("beads.0.attempt", "1"),
            ("beads.0.kind", "deploy"), ("beads.0.task", ""), ("beads.0.id", "bd 1"),
            ("beads.0.context", ["x"]), ("beads.0.bead_cap_usd", -1),
            ("beads.0.menu.0.provider", "bedrock"),
            ("beads.0.menu.1.prices", {"input_usd_per_mtok": 1}),
            ("beads.0.menu.0.endpoint", "ftp://x"),
            ("beads.0.menu.0.capability", 6),
            ("beads.1.review.commit", "abc123"), ("beads.1.review.commit", "A" * 40),
            ("beads.1.review.roles", ["style"]), ("beads.1.review.roles", []),
            ("beads.1.prior", [{"model": "m"}]),
            ("beads", []),
            ("parallel", 0), ("parallel", 9), ("remaining_usd", -1),
            ("remaining_usd", float("inf")),
            ("extra_key", 1), ("beads.0.extra", 1),
        ]
        for path, value in cases:
            with self.subTest(path=path, value=value):
                with self.assertRaises(ProtocolError):
                    batch_from_json(mutate(GOOD_BATCH, path, value))

    def test_prior_outcome_must_be_known(self):
        with self.assertRaises(ProtocolError) as cm:
            batch_from_json(mutate(GOOD_BATCH, "beads.0.prior",
                                   [{"model": "m", "outcome": "ok"}]))
        self.assertIn("beads.0.prior.0.outcome", str(cm.exception))

    def test_prior_outcomes_accepted(self):
        for o in PRIOR_OUTCOMES:
            with self.subTest(outcome=o):
                b = batch_from_json(mutate(GOOD_BATCH, "beads.0.prior",
                                           [{"model": "m", "outcome": o}]))
                self.assertEqual(b.beads[0].prior[0].outcome, o)

    def test_required_keys_missing(self):
        for path in ("batch_id", "repo", "beads.0.menu", "beads.0.prior", "remaining_usd"):
            with self.subTest(path=path):
                with self.assertRaises(ProtocolError):
                    batch_from_json(mutate(GOOD_BATCH, path, None))

    def test_nulls_allowed_where_optional(self):
        d = copy.deepcopy(GOOD_BATCH)
        d["beads"] = [copy.deepcopy(GOOD_BATCH["beads"][0])]
        d["beads"][0]["menu"] = [LOCAL_ENTRY]
        d["beads"][0]["bead_cap_usd"] = None
        d["remaining_usd"] = None
        b = batch_from_json(d)
        self.assertIsNone(b.remaining_usd)
        self.assertIsNone(b.beads[0].bead_cap_usd)

    def test_review_bead_requires_review_and_code_bead_forbids_it(self):
        with self.assertRaises(ProtocolError):
            batch_from_json(mutate(GOOD_BATCH, "beads.1.review", None))
        with self.assertRaises(ProtocolError):
            batch_from_json(mutate(GOOD_BATCH, "beads.0.review",
                                   {"commit": SHA, "roles": ["correctness"]}))

    def test_non_mapping_rejected(self):
        for bad in ([], "batch", None, 1):
            with self.assertRaises(ProtocolError):
                batch_from_json(bad)


def _with(path, value):
    """GOOD_BATCH with an explicit value (None kept as JSON null) at a dotted path."""
    d = copy.deepcopy(GOOD_BATCH)
    parts = path.split(".")
    cur = d
    for p in parts[:-1]:
        cur = cur[int(p)] if isinstance(cur, list) else cur[p]
    if isinstance(cur, list):
        cur[int(parts[-1])] = value
    else:
        cur[parts[-1]] = value
    return d


class HostileTests(unittest.TestCase):
    """Everything a parser refuses comes out as ProtocolError, never another exception."""

    def assertRefused(self, fn, arg):
        try:
            fn(arg)
        except ProtocolError:
            return
        except Exception as e:  # noqa: BLE001 - the point is the exception type
            self.fail("%s raised %s, not ProtocolError" % (fn.__name__, type(e).__name__))
        self.fail("%s accepted %r" % (fn.__name__, arg if len(repr(arg)) < 200 else "<big>"))

    def test_unhashable_and_odd_types(self):
        self.assertRefused(event_from_line, '{"protocol":1,"type":[]}')
        self.assertRefused(request_from_line, '{"protocol":1,"type":{}}')
        self.assertRefused(batch_from_json, _with("beads.1.review.roles", [{}]))
        self.assertRefused(batch_from_json, _with("beads.1.review.roles", [["correctness"]]))

    def test_huge_numbers(self):
        big = 10 ** 400
        for path in ("remaining_usd", "beads.0.bead_cap_usd", "beads.0.menu.1.cost",
                     "beads.0.menu.1.prices.input_usd_per_mtok", "beads.0.attempt"):
            with self.subTest(path=path):
                self.assertRefused(batch_from_json, _with(path, big))
        self.assertRefused(event_from_line, '{"protocol":1,"type":"swapped","endpoint":'
                           '"http://h/v1","from":null,"to":"m","seconds":' + str(big) + '}')

    def test_deep_nesting(self):
        deep = "[" * 100000 + "]" * 100000
        self.assertRefused(event_from_line,
                           '{"protocol":1,"type":"batch_end","summary":' + deep + '}')
        self.assertRefused(response_from_line, '{"protocol":1,"type":"response","ok":true,'
                           '"data":{"x":' + deep + '},"error":null}')

    def test_trailing_newlines_in_patterned_values(self):
        self.assertRefused(batch_from_json, _with("beads.1.review.commit", SHA + "\n"))
        self.assertRefused(batch_from_json, _with("beads.0.menu.0.endpoint", "http://x\n"))
        self.assertRefused(event_from_line, json.dumps(
            {"protocol": 1, "type": "done", "bead": "b", "attempt": 1, "model": "m",
             "branch": "factory/b-1", "commit": SHA + "\n", "remote": "origin"}))

    def test_menu_entries_follow_pool_rules(self):
        cases = [
            ("beads.0.menu.0.effort", {"max_output_tokens": 1, "evil": "x"}),
            ("beads.0.menu.0.effort", {}),
            ("beads.0.menu.0.effort", {"max_output_tokens": -1}),
            ("beads.0.menu.0.effort", {"max_output_tokens": "8"}),
            ("beads.0.menu.0.runtime", "claude-code"),          # local provider, wrong effort
            ("beads.0.menu.1.prices", None),                     # keyed provider needs prices
            ("beads.0.menu.0.prices", {"input_usd_per_mtok": 1.0,
                                       "output_usd_per_mtok": 1.0}),  # local carries none
            ("beads.0.menu", [LOCAL_ENTRY, LOCAL_ENTRY]),        # duplicate entry
        ]
        for path, value in cases:
            with self.subTest(path=path, value=value):
                self.assertRefused(batch_from_json, _with(path, value))
        codex = {"rung_id": "codex", "model": "gpt-codex", "provider": "codex",
                 "runtime": "codex", "effort": {"reasoning": "high",
                                                "sandbox": "danger-full-access"},
                 "capability": 4, "cost": 0.7, "prices": None, "endpoint": None}
        self.assertRefused(batch_from_json, _with("beads.0.menu", [codex]))

    def test_paid_menus_need_caps(self):
        self.assertRefused(batch_from_json, _with("beads.0.bead_cap_usd", None))
        self.assertRefused(batch_from_json, _with("remaining_usd", None))

    def test_git_facing_strings_are_ref_safe(self):
        for path, value in (("repo.remote", "--upload-pack=evil"), ("repo.base", "-x"),
                            ("repo.base", "main..x"), ("repo.remote", "origin\n")):
            with self.subTest(path=path, value=value):
                self.assertRefused(batch_from_json, _with(path, value))
        self.assertRefused(event_from_line, json.dumps(
            {"protocol": 1, "type": "done", "bead": "b", "attempt": 1, "model": "m",
             "branch": "factory/b-1", "commit": SHA, "remote": "--upload-pack=evil"}))

    def test_bead_ids_are_safe_everywhere(self):
        for bad in ("..", "-x", ".x", "a..b"):
            with self.subTest(bad=bad):
                d = _with("beads.0.id", bad)
                d["beads"][0]["worktree"]["branch"] = "factory/%s-1" % bad
                self.assertRefused(batch_from_json, d)
        self.assertRefused(event_from_line, json.dumps(
            {"protocol": 1, "type": "failed", "bead": "../x", "attempt": 1, "kind": "attempt",
             "reason": ""}))
        self.assertRefused(request_from_line,
                           '{"protocol":1,"type":"budget","bead":"../x"}')


class EventTests(unittest.TestCase):
    def test_event_round_trips(self):
        for e in (Started("b1", 1, "claude-haiku-5-5", 2, "haiku"),
                  Done("b1", 1, "claude-haiku-5-5", "factory/b1-1", SHA, "origin"),
                  ReviewVerdict("b1", "correctness", "claude-sonnet-5-5", False,
                                (Finding("important", "a.py", 3, "off by one"),
                                 Finding("minor", "", None, "naming"))),
                  ReviewVerdict("b1", "design", "claude-opus-5-5", True, ()),
                  Failed("b1", 1, "give_up", "climber stopped"),
                  Swapped("http://127.0.0.1:8010/v1", "qwen3-coder", "qwen36-35b", 41.5),
                  Swapped("http://127.0.0.1:8010/v1", None, "qwen36-35b", 0),
                  BatchEnd("1 done")):
            with self.subTest(e=e):
                self.assertEqual(event_from_line(event_to_line(e)), e)

    def test_wire_names(self):
        v = json.loads(event_to_line(ReviewVerdict("b", "correctness", "m", True, ())))
        self.assertEqual(v["verdict"], "pass")
        self.assertNotIn("passed", v)
        s = json.loads(event_to_line(Swapped("http://h/v1", "a", "b", 1.0)))
        self.assertEqual((s["from"], s["to"], s["type"]), ("a", "b", "swapped"))
        self.assertEqual(s["protocol"], 1)

    def test_event_line_is_single_line_json(self):
        line = event_to_line(Failed("b1", 1, "attempt", "multi\nline reason"))
        self.assertNotIn("\n", line)
        self.assertEqual(event_from_line(line + "\n").reason, "multi\nline reason")

    def test_event_rejects(self):
        base = '"protocol":1,'
        for bad in (
                '{' + base + '"type":"failed","bead":"b","attempt":1,"kind":"oops","reason":""}',
                '{' + base + '"type":"done","bead":"b","attempt":1,"model":"m",'
                '"branch":"factory/b-1","commit":"xyz","remote":"origin"}',
                '{' + base + '"type":"done","bead":"b","attempt":1,"model":"m",'
                '"branch":"main","commit":"' + SHA + '","remote":"origin"}',
                '{' + base + '"type":"done","bead":"b","attempt":2,"model":"m",'
                '"branch":"factory/b-1","commit":"' + SHA + '","remote":"origin"}',
                '{' + base + '"type":"verdict","bead":"b","role":"correctness","model":"m",'
                '"verdict":"maybe","findings":[]}',
                '{' + base + '"type":"verdict","bead":"b","role":"correctness","model":"m",'
                '"verdict":"fail","findings":[{"severity":"blocker","file":"","line":null,'
                '"message":"x"}]}',
                '{' + base + '"type":"started","bead":"b","attempt":1,"model":"m",'
                '"difficulty":9,"rung":"r"}',
                '{' + base + '"type":"started","bead":"b","attempt":1,"model":"m",'
                '"difficulty":2,"rung":"r","extra":1}',
                '{"protocol":2,"type":"batch_end","summary":""}',
                '{' + base + '"type":"teleport"}',
                'not json', '[]', ''):
            with self.subTest(bad=bad):
                with self.assertRaises(ProtocolError):
                    event_from_line(bad)

    def test_event_to_line_validates(self):
        with self.assertRaises(ProtocolError):
            event_to_line(Failed("b1", 1, "nope", "x"))


class SocketTests(unittest.TestCase):
    def test_requests_round_trip(self):
        for r in (MachineStateReq(), CredentialsReq("b1", 2, "git_push"),
                  CredentialsReq("b1", 1, "model"), BudgetReq("b1")):
            with self.subTest(r=r):
                self.assertEqual(request_from_line(request_to_line(r)), r)

    def test_requests_reject(self):
        with self.assertRaises(ProtocolError):
            request_from_line(request_to_line(CredentialsReq("b1", 2, "root")))
        with self.assertRaises(ProtocolError):
            request_from_line('{"protocol":1,"type":"budget"}')
        with self.assertRaises(ProtocolError):
            request_from_line('{"protocol":1,"type":"done"}')

    def test_responses_round_trip(self):
        for resp in (Response(True, {"remaining_usd": 4.2}, None),
                     Response(False, {}, "no such bead")):
            with self.subTest(resp=resp):
                self.assertEqual(response_from_line(response_to_line(resp)), resp)
        with self.assertRaises(ProtocolError):
            response_from_line('{"protocol":1,"type":"response","ok":true,"data":[],"error":null}')
        with self.assertRaises(ProtocolError):
            response_from_line('{"protocol":1,"type":"response","ok":false,"data":{},"error":null}')


if __name__ == "__main__":
    unittest.main()
