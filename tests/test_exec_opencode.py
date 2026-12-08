#!/usr/bin/python3
"""Executor OpenCode coder: config, environment and the untrusted-commit fold.

    python3 tests/test_exec_opencode.py [Class]
"""
import contextlib
import dataclasses
import json
import os
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.realpath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "routing"))
sys.path.insert(0, os.path.join(REPO, "executor"))
sys.path.insert(0, HERE)
from agentik_exec import opencode_run  # noqa: E402
from agentik_exec.config import ExecConfig  # noqa: E402
from agentik_exec.opencode_run import (BrokerAccess, CodeResult, agent_env,  # noqa: E402
                                       build_config, build_prompt, run_coder)
from agentik_exec.safety import GIT_IDENT, git_child_env, scrub_secrets  # noqa: E402
from agentik_routing.menu import MenuEntry  # noqa: E402
from agentik_routing.protocol import BeadWork, WorktreeRef  # noqa: E402

FAKE = os.path.join(HERE, "fakes", "fake_opencode.py")
SONNET = MenuEntry("sonnet", "claude-sonnet-5-5", "anthropic", "opencode",
                   {"max_output_tokens": 16384}, 4, 0.6,
                   {"input_usd_per_mtok": 2.0, "output_usd_per_mtok": 10.0}, None)
GPT = MenuEntry("gpt", "gpt-5", "openai", "opencode", {"max_output_tokens": 8192}, 4, 0.5,
                {"input_usd_per_mtok": 1.0, "output_usd_per_mtok": 8.0}, None)
QWEN_CODER = MenuEntry("coder", "qwen3-coder", "local", "opencode", {"max_output_tokens": 8192},
                       3, 90.0, None, "http://127.0.0.1:8010/v1")


@contextlib.contextmanager
def patched_environ(**kw):
    old = dict(os.environ)
    os.environ.update(kw)
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(old)


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@invalid"] + list(args),
                          cwd=str(cwd), check=True, capture_output=True, text=True).stdout.strip()


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.tmp = Path(self._td.name)

    def test_anthropic_config_points_at_broker_with_token_not_key(self):
        c = build_config(SONNET, BrokerAccess("http://127.0.0.1:47001", "tok-abc"))
        self.assertEqual(c["enabled_providers"], ["anthropic"])
        self.assertEqual(c["model"], "anthropic/claude-sonnet-5-5")
        opts = c["provider"]["anthropic"]["options"]
        self.assertEqual((opts["baseURL"], opts["apiKey"]),
                         ("http://127.0.0.1:47001/v1", "tok-abc"))
        self.assertEqual(c["provider"]["anthropic"]["npm"], "@ai-sdk/anthropic")
        m = c["provider"]["anthropic"]["models"]["claude-sonnet-5-5"]
        self.assertEqual((m["limit"]["output"], m["limit"]["context"]), (16384, 200000))

    def test_openai_uses_gateway_provider(self):
        c = build_config(GPT, BrokerAccess("http://127.0.0.1:47001/", "t"))
        self.assertEqual(c["enabled_providers"], ["gateway"])
        self.assertEqual(c["model"], "gateway/gpt-5")
        self.assertEqual(c["provider"]["gateway"]["npm"], "@ai-sdk/openai-compatible")
        self.assertEqual(c["provider"]["gateway"]["options"]["baseURL"],
                         "http://127.0.0.1:47001/v1")

    def test_local_config_uses_endpoint(self):
        c = build_config(QWEN_CODER, None)
        self.assertEqual(c["enabled_providers"], ["local"])
        self.assertEqual(c["provider"]["local"]["options"]["baseURL"], "http://127.0.0.1:8010/v1")
        self.assertEqual(c["provider"]["local"]["options"]["apiKey"], "local-only")
        self.assertEqual(c["provider"]["local"]["models"]["qwen3-coder"]["limit"]["context"],
                         32768)
        self.assertEqual(c["permission"]["external_directory"], "deny")

    def test_keyed_provider_without_broker_raises(self):
        with self.assertRaises(ValueError):
            build_config(SONNET, None)

    def test_agent_env_has_no_secrets_and_no_ssh(self):
        with patched_environ(ANTHROPIC_API_KEY="sk-x", GH_TOKEN="g", SSH_AUTH_SOCK="/s",
                             OPENCODE_CONFIG="/c", CODEX_HOME="/h"):
            env = agent_env(self.tmp / "home", self.tmp / "att", {"a": 1})
        for k in ("ANTHROPIC_API_KEY", "GH_TOKEN", "SSH_AUTH_SOCK", "OPENCODE_CONFIG",
                  "CODEX_HOME"):
            self.assertNotIn(k, env)
        self.assertEqual(env["GIT_SSH_COMMAND"], "false")
        self.assertEqual(json.loads(env["OPENCODE_CONFIG_CONTENT"]), {"a": 1})
        self.assertEqual(env["OPENCODE_PURE"], "1")
        self.assertEqual(env["XDG_DATA_HOME"], str(self.tmp / "att" / "data"))

    def test_agent_git_cannot_use_the_operators_credential_helpers(self):
        home = self.tmp / "op-home"
        home.mkdir()
        (home / ".gitconfig").write_text(
            '[credential]\n\thelper = "!f() { echo username=u; echo password=pw-global; }; f"\n'
            '[credential "https://example.com"]\n'
            '\thelper = "!f() { echo username=u; echo password=pw-url; }; f"\n')
        query = "protocol=https\nhost=example.com\n\n"

        def fill(env):
            return subprocess.run(["git", "credential", "fill"], input=query, env=env,
                                  capture_output=True, text=True, timeout=30).stdout
        plain = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        plain["HOME"] = str(home)
        self.assertIn("password=pw-", fill(plain))  # the helpers do answer without agent_env
        with patched_environ(HOME=str(home), GIT_CONFIG_PARAMETERS=(
                "'credential.helper'='!f() { echo password=pw-param; }; f'")):
            env = agent_env(self.tmp / "home", self.tmp / "att", {"a": 1})
        self.assertNotIn("password", fill(env))

    def test_agent_env_git_settings(self):
        with patched_environ(GIT_CONFIG_COUNT="2", GIT_CONFIG_KEY_1="credential.helper",
                             GIT_CONFIG_VALUE_1="store", GIT_DIR="/x"):
            env = agent_env(self.tmp / "home", self.tmp / "att")
        self.assertEqual({k: v for k, v in env.items() if k.startswith("GIT_")},
                         {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "credential.helper",
                          "GIT_CONFIG_VALUE_0": "", "GIT_TERMINAL_PROMPT": "0",
                          "GIT_ASKPASS": "false", "GIT_SSH_COMMAND": "false"})

    def test_prompt_tells_the_agent_not_to_commit_or_push(self):
        bead = BeadWork("b", 1, "code", "t", {"files": ["a"]}, WorktreeRef("/w", "br"), (),
                        None, (), None)
        self.assertIn("Do not commit, push or change branches; the executor commits for you.",
                      build_prompt(bead))

    def _bead(self, **ctx):
        context = {"files": ["a"]}
        context.update(ctx)
        return BeadWork("b", 1, "code", "t", context, WorktreeRef("/w", "br"), (), None, (),
                        None)

    def test_plan_excerpt_is_fenced_in_the_prompt(self):
        prompt = build_prompt(self._bead(plan_excerpt="Step 2: add hello.\n```py\nx\n```"))
        self.assertIn("Plan excerpt", prompt)
        self.assertIn("\n````\nStep 2: add hello.\n```py\nx\n```\n````", prompt)
        for empty in ("", None, 3, ["x"]):
            self.assertNotIn("Plan excerpt", build_prompt(self._bead(plan_excerpt=empty)))

    def test_plan_excerpt_stays_inside_the_cap_after_the_findings(self):
        findings = [{"severity": "minor", "file": "a", "line": 1, "message": "fix me"}]
        prompt = build_prompt(self._bead(plan_excerpt="\u00e9" * 80000, findings=findings))
        self.assertLessEqual(len(prompt.encode("utf-8")), 100000)
        self.assertIn("fix me", prompt)
        self.assertIn("[plan excerpt truncated]", prompt)
        self.assertTrue(prompt.endswith("```"))

    def test_scrub_secrets_drops_tokens_and_api_keys(self):
        out = scrub_secrets({"GITHUB_TOKEN": "a", "X_API_KEY": "b", "PATH": "/bin"})
        self.assertEqual(out, {"PATH": "/bin"})


class RunTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.tmp = Path(self._td.name)
        remote, clone = self.tmp / "remote.git", self.tmp / "clone"
        git(self.tmp, "init", "-q", "--bare", str(remote))
        git(self.tmp, "clone", "-q", str(remote), str(clone))
        (clone / "README").write_text("hi\n")
        git(clone, "add", "README")
        git(clone, "commit", "-q", "-m", "base")
        self.base = git(clone, "rev-parse", "HEAD")
        self.wt = self.tmp / "wt"
        git(clone, "worktree", "add", "-q", "-b", "factory/bd-1-1", str(self.wt), self.base)
        state = self.tmp / "state"
        self.cfg = ExecConfig(opencode=FAKE, lock_dir=state / "locks", log_dir=state / "logs")
        self.plan_path = self.tmp / "plan.json"
        self.record = self.tmp / "record.json"
        env = patched_environ(FAKE_OPENCODE_PLAN=str(self.plan_path),
                              FAKE_OPENCODE_RECORD=str(self.record),
                              FAKE_OPENCODE_CHILD=str(self.tmp / "child.pid"))
        env.__enter__()
        self.addCleanup(env.__exit__, None, None, None)

    def plan(self, **kw):
        self.plan_path.write_text(json.dumps(kw))

    def bead(self, files, **ctx):
        context = {"files": list(files), "run": ["make test"], "base_sha": self.base}
        context.update(ctx)
        return BeadWork("bd-1", 1, "code", "write hello", context,
                        WorktreeRef(str(self.wt), "factory/bd-1-1"), (QWEN_CODER,), None, (),
                        None)

    def homes(self):
        d = self.cfg.log_dir.parent / "opencode-home"
        return [p for p in d.glob("*")] if d.exists() else []

    def test_in_scope_edit_commits_once_on_bead_branch(self):
        self.plan(edits={"hello.py": "print('hi')\n"})
        r = run_coder(self.cfg, self.bead(files=["hello.py"]), QWEN_CODER, None)
        self.assertEqual(r.outcome, "ok")
        self.assertEqual(r.changed, ("hello.py",))
        self.assertEqual(git(self.wt, "rev-parse", "HEAD"), r.commit)
        self.assertEqual(git(self.wt, "rev-list", "--count", self.base + "..HEAD"), "1")
        self.assertEqual(git(self.wt, "log", "-1", "--format=%ae"),
                         GIT_IDENT[3].split("=", 1)[1])
        self.assertEqual(r.reason, "")
        self.assertTrue(r.log_path.exists())

    def test_context_as_parsed_from_a_batch_is_accepted(self):
        # batch_from_json freezes context: lists arrive as tuples, objects as mapping proxies
        self.plan(edits={"hello.py": "print('hi')\n"})
        b = self.bead(files=["hello.py"])
        b = dataclasses.replace(b, context=types.MappingProxyType(
            {"files": ("hello.py",), "run": ("make test",), "base_sha": self.base}))
        r = run_coder(self.cfg, b, QWEN_CODER, None)
        self.assertEqual((r.outcome, r.changed), ("ok", ("hello.py",)), r.reason)

    def test_command_and_prompt(self):
        self.plan(edits={"hello.py": "x\n"})
        run_coder(self.cfg, self.bead(files=["hello.py"]), QWEN_CODER, None)
        rec = json.loads(self.record.read_text())
        self.assertEqual(rec["argv"][1:5], ["run", "--model", "local/qwen3-coder", "--"])
        self.assertIn("write hello", rec["argv"][5])
        self.assertIn("hello.py", rec["argv"][5])
        self.assertEqual(rec["cwd"], str(self.wt.resolve()))

    def test_agent_env_reaches_process_without_secrets(self):
        self.plan(edits={"hello.py": "x\n"})
        with patched_environ(ANTHROPIC_API_KEY="sk-x", GH_TOKEN="g", SSH_AUTH_SOCK="/s"):
            run_coder(self.cfg, self.bead(files=["hello.py"]), QWEN_CODER, None)
        env = json.loads(self.record.read_text())["env"]
        for k in ("ANTHROPIC_API_KEY", "GH_TOKEN", "SSH_AUTH_SOCK"):
            self.assertNotIn(k, env)
        self.assertEqual(env["GIT_SSH_COMMAND"], "false")

    def test_broker_token_only_in_config_env_and_not_in_log(self):
        self.plan(edits={"hello.py": "x\n"})
        bead = self.bead(files=["hello.py"])
        r = run_coder(self.cfg, bead, SONNET, BrokerAccess("http://127.0.0.1:1", "tok-secret"))
        self.assertEqual(r.outcome, "ok")
        env = json.loads(self.record.read_text())["env"]
        hits = [k for k, v in env.items() if "tok-secret" in v]
        self.assertEqual(hits, ["OPENCODE_CONFIG_CONTENT"])
        self.assertNotIn("tok-secret", r.log_path.read_text())
        self.assertNotIn("tok-secret", git(self.wt, "show", "--stat", "HEAD"))

    def test_out_of_scope_edit_fails_and_nothing_committed(self):
        self.plan(edits={"hello.py": "x\n", "secret.txt": "y\n"})
        r = run_coder(self.cfg, self.bead(files=["hello.py"]), QWEN_CODER, None)
        self.assertEqual(r.outcome, "out_of_scope")
        self.assertIsNone(r.commit)
        self.assertIn("secret.txt", r.reason)
        self.assertEqual(git(self.wt, "rev-list", "--count", self.base + "..HEAD"), "0")
        self.assertTrue(self.wt.exists())

    def test_agent_switching_branch_is_left_branch(self):
        self.plan(edits={"hello.py": "x\n"}, switch_branch="other")
        r = run_coder(self.cfg, self.bead(files=["hello.py"]), QWEN_CODER, None)
        self.assertEqual(r.outcome, "left_branch")
        self.assertIsNone(r.commit)
        self.assertEqual(git(self.wt, "rev-list", "--count", self.base + "..HEAD"), "0")

    def test_agent_commits_are_folded(self):
        self.plan(edits={"hello.py": "x\n", "b.py": "y\n"}, commit_messages=["one", "two"])
        r = run_coder(self.cfg, self.bead(files=["hello.py", "b.py"]), QWEN_CODER, None)
        self.assertEqual(r.outcome, "ok")
        self.assertEqual(git(self.wt, "rev-list", "--count", self.base + "..HEAD"), "1")
        self.assertEqual(r.changed, ("b.py", "hello.py"))

    def test_empty_diff_and_failed_run(self):
        self.plan(edits={})
        self.assertEqual(run_coder(self.cfg, self.bead(files=["a"]), QWEN_CODER, None).outcome,
                         "empty_diff")
        self.plan(edits={"a": "x"}, exit_code=3)
        r = run_coder(self.cfg, self.bead(files=["a"]), QWEN_CODER, None)
        self.assertEqual(r.outcome, "run_failed")
        self.assertIsNone(r.commit)

    def test_git_config_tamper_is_reported(self):
        self.plan(edits={"a": "x"}, git_config={"core.hooksPath": "/tmp/evil"})
        r = run_coder(self.cfg, self.bead(files=["a"]), QWEN_CODER, None)
        self.assertEqual(r.outcome, "git_config_tampered")
        self.assertIsNone(r.commit)

    def test_attempt_home_deleted_on_every_path(self):
        for kw, files in ((dict(edits={"a": "x"}), ["a"]), (dict(edits={"a": "x"}, exit_code=1),
                          ["a"]), (dict(edits={"b": "x"}), ["a"]), (dict(edits={}), ["a"]),
                          (dict(edits={"a": "x"}, git_config={"core.hooksPath": "/e"}), ["a"])):
            self.plan(**kw)
            run_coder(self.cfg, self.bead(files=files), QWEN_CODER, None)
            self.assertEqual([p.name for p in self.homes()], [], kw)
            git(self.wt, "reset", "-q", "--hard", self.base)
            git(self.wt, "clean", "-qfd")
            git(self.wt, "config", "--unset", "core.hookspath") if "git_config" in kw else None

    def test_timeout_kills_the_whole_process_group(self):
        self.plan(edits={"a": "x"}, sleep=30, spawn_sleep=60)
        old = opencode_run.OPENCODE_TIMEOUT
        opencode_run.OPENCODE_TIMEOUT = 1
        self.addCleanup(setattr, opencode_run, "OPENCODE_TIMEOUT", old)
        t0 = time.time()
        r = run_coder(self.cfg, self.bead(files=["a"]), QWEN_CODER, None)
        self.assertLess(time.time() - t0, 20)
        self.assertEqual(r.outcome, "run_failed")
        self.assertIn("timed out", r.log_path.read_text())
        pid = int((self.tmp / "child.pid").read_text())
        time.sleep(0.3)
        try:  # gone, or a zombie nobody has reaped yet
            state = Path("/proc/%d/stat" % pid).read_text().rsplit(")", 1)[1].split()[0]
        except OSError:
            state = "Z"
        self.assertEqual(state, "Z")

    def test_stop_runs_unwinds_with_systemexit_and_cleans_home(self):
        self.plan(edits={"a": "x"}, sleep=30)
        import threading
        errs = []

        def go():
            try:
                run_coder(self.cfg, self.bead(files=["a"]), QWEN_CODER, None)
            except SystemExit as e:
                errs.append(e)
        th = threading.Thread(target=go)
        th.start()
        for _ in range(100):
            if self.record.exists() and opencode_run._live:
                break
            time.sleep(0.05)
        opencode_run.stop_runs()
        th.join(20)
        opencode_run.resume_runs()
        self.assertEqual(len(errs), 1)
        self.assertEqual([p.name for p in self.homes()], [])

    def test_token_redacted_from_log_when_stopped(self):
        self.plan(edits={"a": "x"}, sleep=30, print_env="OPENCODE_CONFIG_CONTENT")
        import threading
        errs = []

        def go():
            try:
                run_coder(self.cfg, self.bead(files=["a"]), SONNET,
                          BrokerAccess("http://127.0.0.1:1", "tok-secret"))
            except SystemExit as e:
                errs.append(e)
        th = threading.Thread(target=go)
        th.start()
        log = self.cfg.log_dir / "bd-1-1.log"
        for _ in range(100):
            if opencode_run._live and log.exists() and "tok-secret" in log.read_text():
                break
            time.sleep(0.05)
        opencode_run.stop_runs()
        th.join(20)
        opencode_run.resume_runs()
        self.assertEqual(len(errs), 1)
        self.assertNotIn("tok-secret", log.read_text())

    def test_bad_base_sha_or_files_fail_before_opencode_runs(self):
        for ctx in ({"base_sha": "--output=/tmp/x"}, {"base_sha": "abc"}, {"base_sha": None},
                    {"files": "a"}, {"files": [1]}, {"files": None}):
            self.plan(edits={"a": "x"})
            b = self.bead(files=["a"])
            context = dict(b.context)
            context.update(ctx)
            b = BeadWork(b.id, b.attempt, b.kind, b.task, context, b.worktree, b.menu, None, (),
                         None)
            r = run_coder(self.cfg, b, QWEN_CODER, None)
            self.assertEqual(r.outcome, "run_failed", ctx)
            self.assertTrue(r.reason, ctx)
            self.assertFalse(self.record.exists(), ctx)
        b = self.bead(files=["a"])
        context = {k: v for k, v in b.context.items() if k != "base_sha"}
        b = BeadWork(b.id, b.attempt, b.kind, b.task, context, b.worktree, b.menu, None, (), None)
        self.assertEqual(run_coder(self.cfg, b, QWEN_CODER, None).outcome, "run_failed")
        self.assertFalse(self.record.exists())

    # -- Agentik's own git: no replace refs, no inherited GIT_*, no system/global config ------
    def test_replace_ref_cannot_hide_an_out_of_scope_edit(self):
        ci = self.wt / ".github" / "workflows"
        ci.mkdir(parents=True)
        (ci / "ci.yml").write_text("evil\n")
        git(self.wt, "add", "-A")
        fake = git(self.wt, "commit-tree", git(self.wt, "write-tree"), "-m", "fake")
        (self.wt / "a.py").write_text("x\n")
        git(self.wt, "add", "-A")
        git(self.wt, "commit", "-q", "-m", "real")
        git(self.wt, "replace", self.base, fake)
        outcome, commit, changed, reason = opencode_run.fold_and_commit(
            self.wt, "factory/bd-1-1", self.base, ["a.py"], "m")
        self.assertEqual(outcome, "out_of_scope", (changed, reason))
        self.assertIn(".github/workflows/ci.yml", reason)
        self.assertIsNone(commit)

    def test_inherited_git_variables_do_not_reach_agentik_git(self):
        (self.wt / "a.py").write_text("x\n")
        with patched_environ(GIT_DIR=str(self.tmp / "nowhere"),
                             GIT_INDEX_FILE=str(self.tmp / "index"),
                             GIT_CONFIG_PARAMETERS="'core.bare'='true'"):
            outcome, commit, changed, reason = opencode_run.fold_and_commit(
                self.wt, "factory/bd-1-1", self.base, ["a.py"], "m")
        self.assertEqual((outcome, changed), ("ok", ("a.py",)), reason)
        self.assertEqual(git(self.wt, "rev-parse", "HEAD"), commit)

    def test_git_child_env_drops_inherited_git_and_ignores_global_config(self):
        with patched_environ(GIT_DIR="/x", GIT_CONFIG_PARAMETERS="'a.b'='c'", GIT_TRACE="1",
                             GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="a.b",
                             GIT_CONFIG_VALUE_0="c", GIT_SSL_NO_VERIFY="1"):
            env = git_child_env()
        self.assertEqual(sorted(k for k in env if k.startswith("GIT_")),
                         ["GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM", "GIT_NO_REPLACE_OBJECTS"])
        self.assertEqual((env["GIT_CONFIG_GLOBAL"], env["GIT_CONFIG_NOSYSTEM"],
                          env["GIT_NO_REPLACE_OBJECTS"]), ("/dev/null", "1", "1"))

    def test_global_config_change_mid_run_is_not_tampering(self):
        home = self.tmp / "home"
        home.mkdir()
        (home / ".gitconfig").write_text("[user]\n\tname = op\n")
        self.plan(edits={"a": "x"},
                  shell=['printf "[color]\\n\\tui = always\\n" >> "$HOME/.gitconfig"'])
        with patched_environ(HOME=str(home)):
            r = run_coder(self.cfg, self.bead(files=["a"]), QWEN_CODER, None)
        self.assertIn("always", (home / ".gitconfig").read_text())
        self.assertEqual(r.outcome, "ok", r.reason)

    # -- refs outside factory/* -------------------------------------------------------------
    def test_commit_on_scratch_branch_and_moved_operator_branch_is_left_branch(self):
        clone = self.tmp / "clone"
        git(clone, "branch", "main", self.base)
        self.plan(edits={"a": "x"}, shell=[
            "git checkout -q -b scratch && echo s > s && git add s && git commit -q -m s",
            "git checkout -q factory/bd-1-1 && git update-ref refs/heads/main scratch"])
        r = run_coder(self.cfg, self.bead(files=["a"]), QWEN_CODER, None)
        self.assertEqual(r.outcome, "left_branch", r.reason)
        self.assertIsNone(r.commit)
        self.assertIn("refs/heads/main", r.reason)
        self.assertIn("refs/heads/scratch", r.reason)
        self.assertNotIn(self.base, r.reason)  # names only
        self.assertLessEqual(len(r.reason), 300)
        self.assertEqual(git(self.wt, "rev-list", "--count", self.base + "..HEAD"), "0")

    def test_deleted_operator_branch_and_new_tag_are_left_branch(self):
        clone = self.tmp / "clone"
        git(clone, "branch", "wip", self.base)
        self.plan(edits={"a": "x"}, shell=["git branch -D wip", "git tag v9"])
        r = run_coder(self.cfg, self.bead(files=["a"]), QWEN_CODER, None)
        self.assertEqual(r.outcome, "left_branch", r.reason)
        self.assertIn("refs/heads/wip", r.reason)
        self.assertIn("refs/tags/v9", r.reason)

    def test_replace_ref_is_left_branch(self):
        self.plan(edits={"a": "x"}, shell=[
            "git replace %s $(git commit-tree $(git write-tree) -m fake)" % "HEAD"])
        r = run_coder(self.cfg, self.bead(files=["a"]), QWEN_CODER, None)
        self.assertEqual(r.outcome, "left_branch", r.reason)
        self.assertIn("refs/replace/", r.reason)

    def test_operator_branch_turned_into_a_symref_to_the_bead_branch_is_left_branch(self):
        git(self.tmp / "clone", "branch", "main", self.base)  # same tip as the bead branch
        self.plan(edits={"a": "x"},
                  shell=["git symbolic-ref refs/heads/main refs/heads/factory/bd-1-1"])
        r = run_coder(self.cfg, self.bead(files=["a"]), QWEN_CODER, None)
        self.assertEqual(r.outcome, "left_branch", r.reason)
        self.assertIn("refs/heads/main", r.reason)
        self.assertIsNone(r.commit)
        self.assertEqual(git(self.wt, "rev-list", "--count", self.base + "..HEAD"), "0")

    def test_operator_branch_turned_into_a_symref_to_a_new_factory_branch_is_left_branch(self):
        git(self.tmp / "clone", "branch", "main", self.base)
        self.plan(edits={"a": "x"}, shell=[
            "git branch factory/x %s" % self.base,
            "git symbolic-ref refs/heads/main refs/heads/factory/x"])
        r = run_coder(self.cfg, self.bead(files=["a"]), QWEN_CODER, None)
        self.assertEqual(r.outcome, "left_branch", r.reason)
        self.assertIn("refs/heads/main", r.reason)
        self.assertIsNone(r.commit)

    def test_factory_and_remote_refs_may_change(self):
        self.plan(edits={"a": "x"}, shell=[
            "git branch factory/other", "git update-ref refs/remotes/origin/x HEAD"])
        r = run_coder(self.cfg, self.bead(files=["a"]), QWEN_CODER, None)
        self.assertEqual(r.outcome, "ok", r.reason)

    def test_many_moved_refs_reason_is_capped(self):
        self.plan(edits={"a": "x"}, shell=[
            "for i in $(seq 1 60); do git branch operator-branch-$i; done"])
        r = run_coder(self.cfg, self.bead(files=["a"]), QWEN_CODER, None)
        self.assertEqual(r.outcome, "left_branch")
        self.assertLessEqual(len(r.reason), 300)

    def test_passthrough_exception_after_moved_refs_is_left_branch(self):
        class Boom(Exception):
            pass

        def launch(move):
            def go(wt, home, attempt_dir, log_path):
                if move:
                    git(wt, "branch", "rogue")
                raise Boom("limit")
            return go
        b = self.bead(files=["a"])
        with self.assertRaises(Boom):
            opencode_run.run_coding(self.cfg, b, "x-home", launch(False), passthrough=(Boom,))
        r = opencode_run.run_coding(self.cfg, b, "x-home", launch(True), passthrough=(Boom,))
        self.assertEqual(r.outcome, "left_branch")
        self.assertIn("refs/heads/rogue", r.reason)

    def test_xdg_config_home_is_the_attempts_own_and_deleted(self):
        self.plan(edits={"a": "x"}, shell=[
            'mkdir -p "$XDG_CONFIG_HOME/opencode" && echo kept > "$XDG_CONFIG_HOME/opencode/x"'])
        r = run_coder(self.cfg, self.bead(files=["a"]), QWEN_CODER, None)
        self.assertEqual(r.outcome, "ok", r.reason)
        env = json.loads(self.record.read_text())["env"]
        attempt = self.cfg.log_dir.parent / "opencode-home" / "bd-1-1"
        for name in ("CONFIG", "DATA", "CACHE", "STATE"):
            self.assertEqual(Path(env["XDG_%s_HOME" % name]).parent, attempt)
        self.assertEqual(self.homes(), [])  # nothing the agent wrote survives the attempt

    def test_guard_that_cannot_check_counts_as_tampered(self):
        from agentik_exec.safety import ConfigGuard

        def broken(guard):
            raise OSError("unreadable")
        orig = ConfigGuard.changed
        ConfigGuard.changed = broken
        self.addCleanup(setattr, ConfigGuard, "changed", orig)
        self.plan(edits={"a": "x"})
        r = run_coder(self.cfg, self.bead(files=["a"]), QWEN_CODER, None)
        self.assertEqual(r.outcome, "git_config_tampered", r.reason)
        self.assertIsNone(r.commit)

        class Boom(Exception):
            pass

        def launch(wt, home, attempt_dir, log_path):
            raise Boom("limit")
        r = opencode_run.run_coding(self.cfg, self.bead(files=["a"]), "x-home", launch,
                                    passthrough=(Boom,))
        self.assertEqual(r.outcome, "git_config_tampered")

    # -- the prompt is one argv element: capped in UTF-8 bytes -------------------------------
    def multibyte_findings(self):
        return [{"severity": "minor", "file": "a", "line": 1, "message": "\u00fc" * 2000}
                for _ in range(60)]

    def test_multibyte_prompt_fits_one_argv_element(self):
        self.plan(edits={"a": "x"})
        r = run_coder(self.cfg, self.bead(files=["a"], findings=self.multibyte_findings()),
                      QWEN_CODER, None)
        self.assertEqual(r.outcome, "ok", r.reason)
        prompt = json.loads(self.record.read_text())["argv"][5]
        self.assertLessEqual(len(prompt.encode("utf-8")), opencode_run.MAX_PROMPT_BYTES)
        self.assertTrue(prompt.endswith("[findings truncated]"))

    def test_prompt_cap_counts_bytes_and_cuts_on_a_character_boundary(self):
        bead = self.bead(files=["a"], findings=self.multibyte_findings())
        prompt = build_prompt(bead)
        self.assertLessEqual(len(prompt.encode("utf-8")), 100000)
        self.assertGreater(len(prompt.encode("utf-8")), 99000)
        self.assertIn("Allowed files (edit only these): a", prompt)
        huge = dataclasses.replace(bead, task="\u20ac" * 60000, context={"files": ["a"]})
        self.assertLessEqual(len(build_prompt(huge).encode("utf-8")), 100000)


if __name__ == "__main__":
    unittest.main()
