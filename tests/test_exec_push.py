#!/usr/bin/python3
"""Executor push: one-time askpass credentials from the runner.

    python3 tests/test_exec_push.py [Class]
"""
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.realpath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "routing"))
sys.path.insert(0, os.path.join(REPO, "executor"))
sys.path.insert(0, HERE)
from agentik_exec import opencode_run, push  # noqa: E402
from agentik_exec.link import RunnerLink  # noqa: E402
from agentik_exec.push import PushError, push_branch  # noqa: E402
from agentik_exec.safety import GIT_IDENT  # noqa: E402
from agentik_routing.protocol import BeadWork, WorktreeRef  # noqa: E402
from fakes.fake_runner import FakeRunner  # noqa: E402

TOKEN = "SECRET-TOKEN"
AT = chr(64)


def git(cwd, *args):
    return subprocess.run(["git"] + GIT_IDENT + list(args),
                          cwd=str(cwd), check=True, capture_output=True, text=True).stdout.strip()


def ls_remote(remote, branch):
    out = git(remote, "rev-parse", "--verify", "-q", "refs/heads/" + branch)
    return out


class PushBase(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.tmp = Path(self._td.name)
        self.remote, self.clone = self.tmp / "remote.git", self.tmp / "clone"
        git(self.tmp, "init", "-q", "--bare", str(self.remote))
        git(self.tmp, "clone", "-q", str(self.remote), str(self.clone))
        (self.clone / "README").write_text("hi\n")
        git(self.clone, "add", "README")
        git(self.clone, "commit", "-q", "-m", "base")
        base = git(self.clone, "rev-parse", "HEAD")
        self.wt = self.tmp / "wt"
        git(self.clone, "worktree", "add", "-q", "-b", "factory/bd-1-1", str(self.wt), base)
        (self.wt / "x.py").write_text("x = 1\n")
        git(self.wt, "add", "x.py")
        git(self.wt, "commit", "-q", "-m", "work")
        self.commit = git(self.wt, "rev-parse", "HEAD")
        self.bead = BeadWork("bd-1", 1, "code", "t", {}, WorktreeRef(str(self.wt), "factory/bd-1-1"),
                             (), None, (), None)
        self.fake = FakeRunner({"credentials": {"url": "file://" + str(self.remote),
                                                "username": "x-access-token",
                                                "password": TOKEN}})
        self.fake.__enter__()
        self.addCleanup(self.fake.__exit__, None, None, None)
        self.link = RunnerLink(self.fake.path)
        self._old = dict(os.environ)
        os.environ["AGENTIK_EXEC_ALLOW_LOCAL_PUSH"] = "1"
        self.addCleanup(self._restore)

    def _restore(self):
        os.environ.clear()
        os.environ.update(self._old)

    def creds(self, **kw):
        self.fake.answers["credentials"].update(kw)


class PushTests(PushBase):
    def test_push_lands_commit_on_bead_branch(self):
        push_branch(self.link, self.bead, self.commit)
        self.assertEqual(ls_remote(self.remote, "factory/bd-1-1"), self.commit)
        self.assertEqual(self.fake.requests[0].need, "git_push")

    def test_absolute_path_accepted_when_local_allowed(self):
        self.creds(url=str(self.remote))
        push_branch(self.link, self.bead, self.commit)
        self.assertEqual(ls_remote(self.remote, "factory/bd-1-1"), self.commit)

    def test_token_never_left_behind(self):
        before = set(Path(tempfile.gettempdir()).glob("agentik-askpass-*"))
        push_branch(self.link, self.bead, self.commit)
        after = set(Path(tempfile.gettempdir()).glob("agentik-askpass-*"))
        self.assertEqual(after - before, set())
        self.assertNotIn(TOKEN, git(self.clone, "config", "--list"))
        self.assertNotIn(TOKEN, git(self.wt, "config", "--list"))

    def test_askpass_dir_removed_after_failure(self):
        before = set(Path(tempfile.gettempdir()).glob("agentik-askpass-*"))
        self.creds(url="file:///nonexistent/remote.git")
        with self.assertRaises(PushError):
            push_branch(self.link, self.bead, self.commit)
        self.assertEqual(set(Path(tempfile.gettempdir()).glob("agentik-askpass-*")) - before,
                         set())

    def test_refused_credentials_raise_push_error(self):
        self.fake.refuse["credentials"] = "no such bead"
        with self.assertRaises(PushError):
            push_branch(self.link, self.bead, self.commit)

    def test_rejects_non_https_url(self):
        os.environ.pop("AGENTIK_EXEC_ALLOW_LOCAL_PUSH")
        with self.assertRaises(PushError):
            push_branch(self.link, self.bead, self.commit)
        with self.assertRaises(PushError):
            self.creds(url=str(self.remote))
            push_branch(self.link, self.bead, self.commit)

    def test_rejects_userinfo_and_other_schemes(self):
        for url in ("https://u:" + TOKEN + AT + "example.invalid/r.git", "http://example.invalid/r.git",
                    "ssh://git" + AT + "example.invalid/r.git", "-oProxyCommand=x", "relative/path"):
            self.creds(url=url)
            with self.assertRaises(PushError) as cm:
                push_branch(self.link, self.bead, self.commit)
            self.assertNotIn(TOKEN, str(cm.exception))
        self.assertEqual(subprocess.run(["git", "-C", str(self.remote), "branch"],
                                        capture_output=True, text=True).stdout, "")

    def test_rejects_malformed_answers(self):
        good = dict(self.fake.answers["credentials"])
        for bad in ({k: v for k, v in good.items() if k != "password"},
                    dict(good, username=3), dict(good, url=None), dict(good, password=""),
                    dict(good, password="a\nb")):
            self.fake.answers["credentials"] = bad
            with self.assertRaises(PushError):
                push_branch(self.link, self.bead, self.commit)

    def test_rejects_non_dict_answer(self):
        class Stub:
            def credentials(self, *a):
                return ["not", "a", "dict"]
        with self.assertRaises(PushError):
            push_branch(Stub(), self.bead, self.commit)

    def test_rejects_bad_commit_before_asking_runner(self):
        for c in ("HEAD", "abc", self.commit[:39], self.commit.upper() + "0", "--force"):
            with self.assertRaises(PushError):
                push_branch(self.link, self.bead, c)
        self.assertEqual(self.fake.requests, [])

    def test_push_error_reason_has_no_token(self):
        self.creds(url="file:///nonexistent/remote.git")
        with self.assertRaises(PushError) as cm:
            push_branch(self.link, self.bead, self.commit)
        self.assertNotIn(TOKEN, str(cm.exception))

    def test_network_failure_reason_has_no_token_or_userinfo(self):
        self.creds(url="https://127.0.0.1:1/r.git")
        with self.assertRaises(PushError) as cm:
            push_branch(self.link, self.bead, self.commit)
        self.assertNotIn(TOKEN, str(cm.exception))

    def test_never_forces(self):
        other = self.tmp / "other"
        git(self.tmp, "clone", "-q", str(self.remote), str(other))
        git(other, "checkout", "-q", "-b", "factory/bd-1-1")
        (other / "y").write_text("y\n")
        git(other, "add", "y")
        git(other, "commit", "-q", "-m", "diverge")
        git(other, "push", "-q", "origin", "factory/bd-1-1")
        diverged = git(self.remote, "rev-parse", "refs/heads/factory/bd-1-1")
        with self.assertRaises(PushError):
            push_branch(self.link, self.bead, self.commit)
        self.assertEqual(git(self.remote, "rev-parse", "refs/heads/factory/bd-1-1"), diverged)

    def test_local_pushinsteadof_cannot_redirect(self):
        evil = self.tmp / "evil.git"
        git(self.tmp, "init", "-q", "--bare", str(evil))
        real = "file://" + str(self.remote)
        git(self.clone, "config", "url.file://%s.pushInsteadOf" % evil, real)
        push_branch(self.link, self.bead, self.commit)
        self.assertEqual(ls_remote(self.remote, "factory/bd-1-1"), self.commit)
        self.assertEqual(subprocess.run(["git", "-C", str(evil), "branch"],
                                        capture_output=True, text=True).stdout, "")

    def test_local_http_proxy_config_not_read(self):
        git(self.clone, "config", "http.proxy", "http://127.0.0.1:1")
        git(self.clone, "config", "http.sslVerify", "false")
        push_branch(self.link, self.bead, self.commit)
        self.assertEqual(ls_remote(self.remote, "factory/bd-1-1"), self.commit)

    def test_redact_removes_password_and_userinfo(self):
        text = ("fatal: https://x-access-token:" + TOKEN + AT + "h/r.git failed " + TOKEN
                + " and https://bob" + AT + "h/z")
        out = push.redact(text, TOKEN)
        self.assertNotIn(TOKEN, out)
        self.assertNotIn("x-access-token", out)
        self.assertNotIn("bob", out)

    def test_askpass_script_and_env(self):
        seen = {}
        real = subprocess.run
        real_group = push.run_group_rc

        def spy(cmd, cwd, env, out, label, timeout, **kw):  # the git push process group
            seen["env"] = dict(env)
            seen["dir"] = os.path.dirname(env["GIT_ASKPASS"])
            seen["dirmode"] = stat.S_IMODE(os.stat(seen["dir"]).st_mode)
            seen["mode"] = stat.S_IMODE(os.stat(env["GIT_ASKPASS"]).st_mode)
            seen["script"] = Path(env["GIT_ASKPASS"]).read_text()
            seen["user"] = real([env["GIT_ASKPASS"], "Username for 'https://h': "], env=env,
                                capture_output=True, text=True).stdout
            seen["pass"] = real([env["GIT_ASKPASS"], "Password for 'https://h': "], env=env,
                                capture_output=True, text=True).stdout
            seen["cmd"] = cmd
            return real_group(cmd, cwd, env, out, label, timeout, **kw)

        os.environ["SSH_AUTH_SOCK"] = "/tmp/agent"
        os.environ["GITHUB_TOKEN"] = "other"
        os.environ.update(GIT_SSL_NO_VERIFY="1", GIT_PROXY_COMMAND="/bin/x",
                          GIT_CONFIG_PARAMETERS="'http.proxy'='http://127.0.0.1:1'",
                          GIT_TRACE="1", GIT_DIR="/nowhere")
        push.run_group_rc = spy
        try:
            push_branch(self.link, self.bead, self.commit)
        finally:
            push.run_group_rc = real_group
        self.assertEqual((seen["dirmode"], seen["mode"]), (0o700, 0o700))
        self.assertNotIn(TOKEN, seen["script"])
        self.assertEqual((seen["user"], seen["pass"]), ("x-access-token\n", TOKEN + "\n"))
        env = seen["env"]
        self.assertEqual(env["GIT_TERMINAL_PROMPT"], "0")
        self.assertEqual(env["GIT_SSH_COMMAND"], "false")
        self.assertEqual((env["GIT_CONFIG_NOSYSTEM"], env["GIT_CONFIG_GLOBAL"]), ("1", "/dev/null"))
        for k in ("SSH_AUTH_SOCK", "GITHUB_TOKEN", "SSH_ASKPASS"):
            self.assertNotIn(k, env)
        # no inherited GIT_* variable: only the ones push sets itself
        self.assertEqual(sorted(k for k in env if k.startswith("GIT_")),
                         ["GIT_ASKPASS", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM",
                          "GIT_NO_REPLACE_OBJECTS", "GIT_SSH_COMMAND", "GIT_TERMINAL_PROMPT"])
        cmd = seen["cmd"]
        self.assertEqual(cmd[0], "git")
        self.assertIn("credential.helper=", cmd)
        self.assertIn("--", cmd)
        self.assertNotIn("--force", cmd)
        self.assertNotIn("-f", cmd)
        self.assertEqual(cmd[-1], "%s:refs/heads/factory/bd-1-1" % self.commit)
        self.assertEqual([k for k, v in env.items() if TOKEN in v], ["AGENTIK_ASKPASS_PASS"])


def _gone(pid):
    """True once pid is gone or a zombie nobody has reaped."""
    try:
        with open("/proc/%d/stat" % pid) as fh:
            return fh.read().rsplit(")", 1)[1].split()[0] == "Z"
    except OSError:
        return True


class PushStopTests(PushBase):
    """The push honours a stop and runs in its own process group (stop or timeout kill it all)."""

    def askpass_dirs(self):
        return set(Path(tempfile.gettempdir()).glob("agentik-askpass-*"))

    def slow_remote(self, seconds):
        """A pre-receive hook on the remote: records its pid, then sleeps."""
        self.hook_pid = self.tmp / "hook.pid"
        hook = self.remote / "hooks" / "pre-receive"
        hook.write_text("#!/bin/sh\necho $$ > '%s'\nexec sleep %d\n" % (self.hook_pid, seconds))
        hook.chmod(0o755)

    def wait_for_hook(self):
        for _ in range(200):
            if self.hook_pid.exists() and self.hook_pid.read_text().strip():
                return int(self.hook_pid.read_text())
            time.sleep(0.05)
        self.fail("the push never reached the remote hook")

    def test_stop_before_credentials_asks_for_nothing(self):
        stop = threading.Event()
        stop.set()
        with self.assertRaises(SystemExit):
            push_branch(self.link, self.bead, self.commit, stop)
        self.assertEqual(self.fake.requests, [])

    def test_stop_after_credentials_pushes_nothing(self):
        stop = threading.Event()
        link = self.link

        class Stub:
            def credentials(self, *a):
                answer = link.credentials(*a)
                stop.set()
                return answer
        before = self.askpass_dirs()
        with self.assertRaises(SystemExit):
            push_branch(Stub(), self.bead, self.commit, stop)
        self.assertIsNone(subprocess.run(
            ["git", "rev-parse", "--verify", "-q", "refs/heads/factory/bd-1-1"],
            cwd=str(self.remote), capture_output=True, text=True).stdout.strip() or None)
        self.assertEqual(self.askpass_dirs() - before, set())

    def test_stop_runs_kills_the_whole_push_group(self):
        self.slow_remote(30)
        before = self.askpass_dirs()
        errs = []

        def go():
            try:
                push_branch(self.link, self.bead, self.commit)
            except BaseException as e:  # noqa: B036 - SystemExit is the point
                errs.append(e)
        th = threading.Thread(target=go)
        t0 = time.monotonic()
        th.start()
        pid = self.wait_for_hook()
        opencode_run.stop_runs()
        th.join(20)
        opencode_run.resume_runs()
        self.assertLess(time.monotonic() - t0, 15)
        self.assertEqual([type(e) for e in errs], [SystemExit])
        time.sleep(0.3)
        self.assertTrue(_gone(pid), "the remote side of the push still runs")
        self.assertEqual(self.askpass_dirs() - before, set())
        self.assertIsNone(subprocess.run(
            ["git", "rev-parse", "--verify", "-q", "refs/heads/factory/bd-1-1"],
            cwd=str(self.remote), capture_output=True, text=True).stdout.strip() or None)

    def test_timeout_kills_the_whole_push_group(self):
        self.slow_remote(30)
        old = push.PUSH_TIMEOUT
        push.PUSH_TIMEOUT = 1
        self.addCleanup(setattr, push, "PUSH_TIMEOUT", old)
        t0 = time.monotonic()
        with self.assertRaises(PushError) as cm:
            push_branch(self.link, self.bead, self.commit)
        self.assertLess(time.monotonic() - t0, 15)
        self.assertIn("timed out", str(cm.exception))
        pid = int(self.hook_pid.read_text())
        time.sleep(0.3)
        self.assertTrue(_gone(pid), "the remote side of the push still runs")


if __name__ == "__main__":
    unittest.main()
