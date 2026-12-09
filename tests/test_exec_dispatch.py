#!/usr/bin/python3
"""Executor dispatch, end to end: `executor/agentik dispatch` against the fakes.

Each test starts a fake runner socket, a fake chat server and a local bare remote, writes the
batch file and runs the launcher as a subprocess; stdout is parsed with event_from_line, so any
line that is not a protocol event fails the test. The launcher's `python3` is pointed at the
interpreter running this file, so a run under python3.9 checks the CLI under 3.9 too.

    python3 tests/test_exec_dispatch.py [Class]
"""
import dataclasses
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections import namedtuple
from pathlib import Path

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.realpath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "routing"))
sys.path.insert(0, os.path.join(REPO, "executor"))
sys.path.insert(0, HERE)
from agentik_exec.safety import GIT_IDENT  # noqa: E402
from agentik_routing.menu import MenuEntry  # noqa: E402
from agentik_routing.protocol import event_from_line  # noqa: E402
from fakes.fake_chat import FakeChat  # noqa: E402
from fakes.fake_runner import FakeRunner  # noqa: E402
from test_exec_choose import OPUS, QWEN_CODER, SONNET  # noqa: E402

LAUNCHER = os.path.join(REPO, "executor", "agentik")
FAKES = os.path.join(HERE, "fakes")
QWEN_GENERAL = MenuEntry("general", "qwen36-35b", "local", "opencode",
                         {"max_output_tokens": 8192}, 3, 80.0, None, "http://127.0.0.1:8010/v1")
CODEX = MenuEntry("codex", "gpt-codex", "codex", "codex", {"reasoning": "high"}, 4, 0.5,
                  None, None)
PASS = '{"verdict":"pass","findings":[]}'
BROKER_TOK = "BROKER-TOK"
PUSH_TOK = "PUSH-TOK"

Out = namedtuple("Out", "code stdout stderr events")


def git(cwd, *args):
    return subprocess.run(["git"] + GIT_IDENT + ["-c", "commit.gpgsign=false"] + list(args),
                          cwd=str(cwd), check=True, capture_output=True, text=True).stdout.strip()


def ls_remote(remote, branch):
    cp = subprocess.run(["git", "rev-parse", "--verify", "-q", "refs/heads/" + branch],
                        cwd=str(remote), capture_output=True, text=True)
    return cp.stdout.strip() or None


def entry_json(e):
    return {"rung_id": e.rung_id, "model": e.model, "provider": e.provider,
            "runtime": e.runtime, "effort": dict(e.effort), "capability": e.capability,
            "cost": e.cost, "prices": dict(e.prices) if e.prices is not None else None,
            "endpoint": e.endpoint}


def _alive(pid):
    """True while pid exists and is not a zombie (a container's init may not reap)."""
    try:
        with open("/proc/%d/stat" % pid) as fh:
            return fh.read().rsplit(")", 1)[1].split()[0] != "Z"
    except FileNotFoundError:
        return False
    except OSError:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True


class DispatchBase(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.tmp = Path(os.path.realpath(self._td.name))
        self.remote, self.clone = self.tmp / "remote.git", self.tmp / "clone"
        git(self.tmp, "init", "-q", "--bare", str(self.remote))
        git(self.tmp, "clone", "-q", str(self.remote), str(self.clone))
        (self.clone / "README").write_text("hi\n")
        git(self.clone, "add", "README")
        git(self.clone, "commit", "-q", "-m", "base")
        self.base = git(self.clone, "rev-parse", "HEAD")
        self.chat = FakeChat()
        self.chat.__enter__()
        self.addCleanup(self.chat.__exit__, None, None, None)
        self.endpoint = self.chat.url + "/v1"
        self.state = self.tmp / "state"
        self.plan_path = self.tmp / "plan.json"
        self.codex_plan = self.tmp / "codex-plan.json"
        self.record = self.tmp / "record.json"
        self.loaded_file = self.tmp / "loaded"
        self.swap_log = self.tmp / "swaps.log"
        self.codex_home = self.tmp / "codex-auth"
        self.codex_home.mkdir()
        # `python3` for the launcher is this interpreter (3.9 or current).
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        os.symlink(sys.executable, str(self.bin / "python3"))
        self.config = {"opencode": os.path.join(FAKES, "fake_opencode.py"),
                       "codex": os.path.join(FAKES, "fake_codex.py"),
                       "codex_home": str(self.codex_home),
                       "lock_dir": str(self.state / "locks"),
                       "log_dir": str(self.state / "logs"),
                       "swap": {self.endpoint: [sys.executable,
                                                os.path.join(FAKES, "fake_swap.py"),
                                                str(self.loaded_file), str(self.swap_log),
                                                "{model}"]}}

    # -- batch building -------------------------------------------------------------------
    def _worktree(self, bead_id, attempt=1):
        wt = self.tmp / "wt" / ("%s-%d" % (bead_id, attempt))
        git(self.clone, "worktree", "add", "-q", "-b", "factory/%s-%d" % (bead_id, attempt),
            str(wt), self.base)
        return wt

    def code_bead(self, bead_id, files, worktree_missing=False, kind="code"):
        branch = "factory/%s-1" % bead_id
        wt = self.tmp / "wt" / ("%s-1" % bead_id)
        if not worktree_missing:
            wt = self._worktree(bead_id)
        return {"id": bead_id, "attempt": 1, "kind": kind, "task": "write %s" % bead_id,
                "context": {"files": list(files), "run": ["make test"], "base_sha": self.base,
                            "plan_excerpt": "step"},
                "worktree": {"path": str(wt), "branch": branch}, "prior": []}

    def review_bead(self, bead_id, roles):
        b = self.code_bead(bead_id, ["a.py"], kind="review")
        wt = Path(b["worktree"]["path"])
        (wt / "a.py").write_text("x = 2\n")
        git(wt, "add", "a.py")
        git(wt, "commit", "-q", "-m", "work")
        b["review"] = {"commit": git(wt, "rev-parse", "HEAD"), "roles": list(roles)}
        return b

    def batch(self, beads, menu=(), cap=None, parallel=1):
        """Beads share one menu unless a bead dict already carries its own."""
        for b in beads:
            entries = b.pop("_menu", menu)
            b["menu"] = [entry_json(self._local(e)) for e in entries]
            b["bead_cap_usd"] = cap
        paid = any(e["provider"] in ("anthropic", "openai") for b in beads for e in b["menu"])
        return {"protocol": 1, "type": "batch", "batch_id": "batch-1", "project": "scratch",
                "repo": {"path": str(self.clone), "remote": "origin", "base": "master"},
                "beads": beads, "remaining_usd": 100.0 if paid else None,
                "parallel": parallel}

    def _local(self, e):
        return dataclasses.replace(e, endpoint=self.endpoint) if e.provider == "local" else e

    # -- running --------------------------------------------------------------------------
    def _env(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("AGENTIK_", "FAKE_"))}
        env.update(FAKE_OPENCODE_PLAN=str(self.plan_path), FAKE_OPENCODE_RECORD=str(self.record),
                   FAKE_CODEX_PLAN=str(self.codex_plan),
                   AGENTIK_EXEC_ALLOW_LOCAL_PUSH="1",  # test only: the remote is a local path
                   PATH=str(self.bin) + os.pathsep + env.get("PATH", ""))
        return env

    def _machine_state(self):
        loaded = self.loaded_file.read_text() if self.loaded_file.exists() else ""
        return {"servers": [{"endpoint": self.endpoint, "loaded": [loaded] if loaded else [],
                             "up": True}], "hosts": []}

    def _spawn(self, batch_text, socket_path, config=None):
        bf = self.tmp / "batch.json"
        bf.write_text(batch_text)
        cf = self.tmp / "config.json"
        cf.write_text(json.dumps(self.config if config is None else config))
        return subprocess.Popen([LAUNCHER, "dispatch", "--batch", str(bf), "--socket",
                                 str(socket_path), "--config", str(cf)],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                env=self._env())

    def _finish(self, proc):
        stdout, stderr = proc.communicate(timeout=120)
        events = [event_from_line(line) for line in stdout.splitlines()]
        return Out(proc.returncode, stdout, stderr, events)

    def run_cli(self, batch, opencode_plan=None, codex_plan=None, loaded=None, creds=None,
                kill_runner_after=None, difficulty_reply=None, chat_reply=None,
                term_after=None, term_on=None):
        self.plan_path.write_text(json.dumps(opencode_plan or {}))
        self.codex_plan.write_text(json.dumps(codex_plan or {}))
        if loaded:
            self.loaded_file.write_text(loaded)
        if difficulty_reply is not None:
            self.chat.reply(json.dumps({"difficulty": difficulty_reply, "class": "feature",
                                        "reason": "r"}))
        elif chat_reply is not None:
            self.chat.reply(chat_reply)
        answers = {"model": {"base_url": self.chat.url, "token": BROKER_TOK},
                   "git_push": {"url": "file://" + str(self.remote),
                                "username": "x-access-token", "password": PUSH_TOK}}
        answers.update(creds or {})
        fr = FakeRunner({})

        def counted(answer):
            if kill_runner_after is not None and len(fr.requests) >= kill_runner_after:
                fr.stop()
            return answer

        fr.answers["machine_state"] = lambda: counted(self._machine_state())
        fr.answers["credentials"] = lambda req: counted(answers[req.need])
        with fr:
            self.runner = fr
            if kill_runner_after == 0:
                fr.stop()
            proc = self._spawn(json.dumps(batch), fr.path)
            if term_after is not None:
                self._wait_for_opencode(proc)
                time.sleep(term_after)
                proc.send_signal(signal.SIGTERM)
            if term_on is not None:  # SIGTERM once the file exists
                deadline = time.monotonic() + 60
                while not term_on.exists() and proc.poll() is None \
                        and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertTrue(term_on.exists(), "never reached %s" % term_on)
                proc.send_signal(signal.SIGTERM)
            return self._finish(proc)

    def run_cli_raw(self, text, config=None):
        with FakeRunner({}) as fr:
            return self._finish(self._spawn(text, fr.path, config))

    def _wait_for_opencode(self, proc):
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and proc.poll() is None:
            if self._record() is not None:
                return
            time.sleep(0.05)
        self.fail("fake opencode never started")

    # -- inspection -----------------------------------------------------------------------
    def _record(self):
        try:
            return json.loads(self.record.read_text())
        except (OSError, ValueError):
            return None

    def recorded_opencode_env(self):
        return self._record()["env"]

    def fake_opencode_still_running(self):
        pid = self._record()["pid"]
        deadline = time.monotonic() + 5
        while _alive(pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        return _alive(pid)

    def _text_under(self, root):
        out = []
        for dirpath, _, names in os.walk(str(root)):
            for n in names:
                try:
                    out.append(Path(dirpath, n).read_text(encoding="utf-8", errors="replace"))
                except OSError:
                    pass
        return "\n".join(out)

    def log_text(self):
        return self._text_under(self.state)

    def worktree_text(self):
        return self._text_under(self.tmp / "wt") + self._text_under(self.clone / ".git")

    def kinds(self, out):
        return [type(e).__name__ for e in out.events]


class DispatchTests(DispatchBase):
    def test_code_bead_end_to_end_with_local_model(self):
        out = self.run_cli(self.batch([self.code_bead("bd-1", files=["hello.py"])],
                                      menu=[QWEN_CODER]),
                           opencode_plan={"edits": {"hello.py": "print('hi')\n"}},
                           loaded="qwen3-coder")
        self.assertEqual(self.kinds(out), ["Started", "Done", "BatchEnd"], out.stderr)
        started, done = out.events[0], out.events[1]
        self.assertEqual((started.model, started.rung), ("qwen3-coder", "coder"))
        self.assertEqual((done.branch, done.remote), ("factory/bd-1-1", "origin"))
        self.assertEqual(ls_remote(self.remote, "factory/bd-1-1"), done.commit)
        self.assertEqual(out.events[-1].summary, "1 beads, 0 failed")
        self.assertEqual(out.code, 0)
        # assessment chatted to the loaded local model, with no swap
        self.assertEqual([r.json["model"] for r in self.chat.requests], ["qwen3-coder"])
        self.assertFalse(self.swap_log.exists())

    def test_keyed_model_gets_broker_token_and_it_never_leaks(self):
        out = self.run_cli(self.batch([self.code_bead("bd-2", files=["a.py"])], menu=[SONNET],
                                      cap=5),
                           opencode_plan={"edits": {"a.py": "x\n"}},
                           creds={"model": {"base_url": "http://127.0.0.1:1",
                                            "token": BROKER_TOK}})
        self.assertEqual(self.kinds(out), ["Started", "Done", "BatchEnd"], out.stderr)
        env = self.recorded_opencode_env()
        self.assertEqual(json.loads(env["OPENCODE_CONFIG_CONTENT"])
                         ["provider"]["anthropic"]["options"]["apiKey"], BROKER_TOK)
        for blob in (out.stdout, out.stderr, self.log_text(), self.worktree_text()):
            self.assertNotIn(BROKER_TOK, blob)
            self.assertNotIn(PUSH_TOK, blob)
        # the coder's environment holds the broker token only inside its inline config
        self.assertNotIn(PUSH_TOK, json.dumps(env))
        self.assertEqual([k for k, v in env.items() if BROKER_TOK in v],
                         ["OPENCODE_CONFIG_CONTENT"])
        needs = [r.need for r in self.runner.requests if type(r).__name__ == "CredentialsReq"]
        self.assertEqual(needs, ["model", "model", "git_push"])  # assess, coder, push

    def test_missing_worktree_fails_that_bead_only(self):
        out = self.run_cli(self.batch([self.code_bead("bd-3", files=["a"], worktree_missing=True),
                                       self.code_bead("bd-4", files=["a"])], menu=[QWEN_CODER]),
                           opencode_plan={"edits": {"a": "x"}}, loaded="qwen3-coder")
        fails = [e for e in out.events if type(e).__name__ == "Failed"]
        self.assertEqual([(f.bead, f.kind) for f in fails], [("bd-3", "infra")])
        self.assertIn("worktree", fails[0].reason)
        self.assertEqual([e.bead for e in out.events if type(e).__name__ == "Done"], ["bd-4"])
        self.assertEqual(type(out.events[-1]).__name__, "BatchEnd")
        self.assertEqual(out.events[-1].summary, "2 beads, 1 failed")
        self.assertEqual(out.code, 0)

    def test_worktree_on_another_branch_fails_infra(self):
        b = self.code_bead("bd-10", files=["a"])
        git(b["worktree"]["path"], "checkout", "-q", "-b", "elsewhere")
        out = self.run_cli(self.batch([b], menu=[QWEN_CODER]),
                           opencode_plan={"edits": {"a": "x"}}, loaded="qwen3-coder")
        self.assertEqual([(type(e).__name__, getattr(e, "kind", None)) for e in out.events],
                         [("Failed", "infra"), ("BatchEnd", None)])
        self.assertIn("branch", out.events[0].reason)
        self.assertIsNone(self._record())  # the coder never ran

    def test_unknown_base_sha_fails_infra_before_the_coder_runs(self):
        b = self.code_bead("bd-21", files=["a"])
        b["context"]["base_sha"] = "f" * 40
        out = self.run_cli(self.batch([b], menu=[QWEN_CODER]),
                           opencode_plan={"edits": {"a": "x"}}, loaded="qwen3-coder")
        self.assertEqual([(type(e).__name__, getattr(e, "kind", None)) for e in out.events],
                         [("Failed", "infra"), ("BatchEnd", None)])
        self.assertEqual(out.events[0].reason, "base_sha not in clone")
        self.assertIsNone(self._record())  # the coder never ran

    def test_push_reason_keeps_a_url_scheme_whole(self):
        out = self.run_cli(self.batch([self.code_bead("bd-22", files=["a"])], menu=[QWEN_CODER]),
                           opencode_plan={"edits": {"a": "x"}}, loaded="qwen3-coder",
                           creds={"git_push": {"url": "http://example.invalid/r.git",
                                               "username": "u", "password": PUSH_TOK}})
        self.assertEqual(self.kinds(out), ["Started", "Failed", "BatchEnd"])
        self.assertEqual(out.events[1].reason,
                         "push failed: credentials url must be https:// (got a non-https url)")

    def test_socket_gone_mid_batch_fails_infra_and_still_ends(self):
        out = self.run_cli(self.batch([self.code_bead("bd-5", files=["a"])], menu=[SONNET],
                                      cap=5),
                           opencode_plan={"edits": {"a": "x"}}, kill_runner_after=0)
        self.assertEqual([(type(e).__name__, getattr(e, "kind", None)) for e in out.events],
                         [("Started", None), ("Failed", "infra"), ("BatchEnd", None)])
        self.assertEqual(out.code, 0)

    def test_socket_gone_before_push_fails_infra(self):
        # machine_state and the two model credentials are answered, then the runner is gone
        out = self.run_cli(self.batch([self.code_bead("bd-11", files=["a"])], menu=[SONNET],
                                      cap=5),
                           opencode_plan={"edits": {"a": "x"}}, kill_runner_after=3)
        self.assertEqual([(type(e).__name__, getattr(e, "kind", None)) for e in out.events],
                         [("Started", None), ("Failed", "infra"), ("BatchEnd", None)])
        self.assertIsNone(ls_remote(self.remote, "factory/bd-11-1"))

    def test_over_cap_and_empty_menu(self):
        out = self.run_cli(self.batch([self.code_bead("bd-6", files=["a"])], menu=[OPUS],
                                      cap=0.1),
                           difficulty_reply=5)
        self.assertEqual(out.events[0].kind, "budget")
        self.assertEqual(self.chat.requests[-1].path, "/v1/messages")  # assessed via broker
        self.assertEqual(self.chat.requests[-1].headers["x-api-key"], BROKER_TOK)
        out = self.run_cli(self.batch([self.code_bead("bd-7", files=["a"])], menu=[]))
        self.assertEqual(out.events[0].kind, "no_model")
        self.assertEqual(self.kinds(out), ["Failed", "BatchEnd"])

    def test_out_of_scope_edit_fails_attempt_and_pushes_nothing(self):
        out = self.run_cli(self.batch([self.code_bead("bd-12", files=["a.py"])],
                                      menu=[QWEN_CODER]),
                           opencode_plan={"edits": {"b.py": "x\n"}}, loaded="qwen3-coder")
        self.assertEqual(self.kinds(out), ["Started", "Failed", "BatchEnd"])
        self.assertEqual(out.events[1].kind, "attempt")
        self.assertTrue(out.events[1].reason.startswith("out_of_scope"), out.events[1].reason)
        self.assertIsNone(ls_remote(self.remote, "factory/bd-12-1"))

    def test_codex_limit_fails_infra_with_limit_reason(self):
        out = self.run_cli(self.batch([self.code_bead("bd-13", files=["a.py"])], menu=[CODEX]),
                           codex_plan={"error": "You've hit your usage limit."})
        self.assertEqual(self.kinds(out), ["Started", "Failed", "BatchEnd"])
        self.assertEqual(out.events[1].kind, "infra")
        self.assertTrue(out.events[1].reason.startswith("limit: "), out.events[1].reason)

    def test_review_bead_emits_one_verdict_per_role(self):
        out = self.run_cli(self.batch([self.review_bead("bd-8", roles=["correctness", "design"])],
                                      menu=[QWEN_GENERAL]),
                           chat_reply=PASS, loaded="qwen36-35b")
        self.assertEqual([e.role for e in out.events if type(e).__name__ == "ReviewVerdict"],
                         ["correctness", "design"])
        self.assertTrue(all(e.passed for e in out.events if type(e).__name__ == "ReviewVerdict"))
        self.assertEqual(self.kinds(out)[-1], "BatchEnd")
        self.assertNotIn("Started", self.kinds(out))

    def test_loaded_model_runs_first_then_one_swap(self):
        general = self.code_bead("bd-14", files=["a"])
        general["_menu"] = [QWEN_GENERAL]
        coder = self.code_bead("bd-15", files=["a"])
        coder["_menu"] = [QWEN_CODER]
        out = self.run_cli(self.batch([general, coder]), opencode_plan={"edits": {"a": "x"}},
                           loaded="qwen3-coder")
        self.assertEqual([(type(e).__name__, getattr(e, "bead", None)) for e in out.events],
                         [("Started", "bd-15"), ("Done", "bd-15"), ("Started", "bd-14"),
                          ("Swapped", None), ("Done", "bd-14"), ("BatchEnd", None)])
        self.assertEqual(self.swap_log.read_text().split(), ["qwen36-35b"])
        # only the loaded model was asked to assess; the other bead used the fallback rule
        self.assertEqual([r.json["model"] for r in self.chat.requests], ["qwen3-coder"])

    def test_parallel_runs_same_model_together_and_swaps_only_after_they_finish(self):
        beads = []
        for bead_id, entry in (("bd-17", QWEN_CODER), ("bd-18", QWEN_GENERAL),
                               ("bd-19", QWEN_CODER)):
            b = self.code_bead(bead_id, files=["a"])
            b["_menu"] = [entry]
            beads.append(b)
        out = self.run_cli(self.batch(beads, parallel=2),
                           opencode_plan={"edits": {"a": "x"}, "sleep": 1},
                           loaded="qwen3-coder")
        seq = [(type(e).__name__, getattr(e, "bead", None)) for e in out.events]
        self.assertEqual(sorted(seq), sorted([
            ("Started", "bd-17"), ("Started", "bd-19"), ("Done", "bd-17"), ("Done", "bd-19"),
            ("Started", "bd-18"), ("Swapped", None), ("Done", "bd-18"), ("BatchEnd", None)]),
            out.stderr)
        # both beads on the loaded model ran at once: two starts before either finished
        self.assertEqual({b for k, b in seq[:2]}, {"bd-17", "bd-19"})
        self.assertEqual([k for k, _ in seq[:2]], ["Started", "Started"])
        # the other model's bead started, and the swap happened, only after both were done
        last_x_done = max(seq.index(("Done", "bd-17")), seq.index(("Done", "bd-19")))
        self.assertGreater(seq.index(("Started", "bd-18")), last_x_done)
        self.assertGreater(seq.index(("Swapped", None)), last_x_done)
        self.assertEqual(self.swap_log.read_text().split(), ["qwen36-35b"])
        self.assertEqual(out.events[-1].summary, "3 beads, 0 failed")

    def test_bad_batch_exits_2_with_no_stdout(self):
        out = self.run_cli_raw('{"protocol": 1, "type": "batch"}')
        self.assertEqual((out.code, out.stdout), (2, ""))
        out = self.run_cli_raw('not json')
        self.assertEqual((out.code, out.stdout), (2, ""))

    def test_bad_config_exits_2_with_no_stdout(self):
        batch = json.dumps(self.batch([self.code_bead("bd-16", files=["a"])], menu=[QWEN_CODER]))
        out = self.run_cli_raw(batch, config={"opencode": "x", "surprise": 1})
        self.assertEqual((out.code, out.stdout), (2, ""))

    def test_sigterm_kills_coder_and_exits_143(self):
        out = self.run_cli(self.batch([self.code_bead("bd-9", files=["a"])], menu=[QWEN_CODER]),
                           opencode_plan={"sleep": 30}, loaded="qwen3-coder", term_after=1.0)
        self.assertEqual(out.code, 143, out.stderr)
        self.assertFalse(any(type(e).__name__ == "BatchEnd" for e in out.events))
        self.assertFalse(self.fake_opencode_still_running())

    def test_sigterm_during_push_leaves_nothing_on_the_remote(self):
        marker = self.tmp / "hook.pid"
        hook = self.remote / "hooks" / "pre-receive"
        hook.write_text("#!/bin/sh\necho $$ > '%s'\nexec sleep 3\n" % marker)
        hook.chmod(0o755)
        askpass_before = set(Path(tempfile.gettempdir()).glob("agentik-askpass-*"))
        out = self.run_cli(self.batch([self.code_bead("bd-20", files=["a"])], menu=[QWEN_CODER]),
                           opencode_plan={"edits": {"a": "x"}}, loaded="qwen3-coder",
                           term_on=marker)
        self.assertEqual(out.code, 143, out.stderr)
        self.assertEqual(self.kinds(out), ["Started"])
        pid = int(marker.read_text())
        deadline = time.monotonic() + 8  # past the hook's sleep: a surviving push would land
        while time.monotonic() < deadline and _alive(pid):
            time.sleep(0.1)
        time.sleep(1)
        self.assertFalse(_alive(pid), "the push outlived the executor")
        self.assertIsNone(ls_remote(self.remote, "factory/bd-20-1"))
        self.assertEqual(set(Path(tempfile.gettempdir()).glob("agentik-askpass-*"))
                         - askpass_before, set())


class EachTests(unittest.TestCase):
    def test_stop_grace_is_one_deadline_for_all_workers(self):
        from agentik_exec import dispatch as dmod
        old = dmod.STOP_GRACE
        dmod.STOP_GRACE = 0.5
        self.addCleanup(setattr, dmod, "STOP_GRACE", old)
        stop = threading.Event()
        threading.Timer(0.2, stop.set).start()
        t0 = time.monotonic()
        with self.assertRaises(dmod.Stopped):
            dmod._each(list(range(4)), lambda i: time.sleep(10), 4, stop)
        # four stuck workers: one 0.5 s grace in all, not 0.5 s each
        self.assertLess(time.monotonic() - t0, 1.5)


if __name__ == "__main__":
    unittest.main()
