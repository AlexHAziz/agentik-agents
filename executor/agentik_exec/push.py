"""Push a bead's commit with credentials the runner hands over for this one push.

The runner holds the git token. We ask for it over the socket, put it in the environment of the
single `git push` process only, and let a throwaway GIT_ASKPASS helper (mode 0700, in its own
0700 temp dir, removed in `finally`) hand it to git. The helper script never contains the token:
it reads AGENTIK_ASKPASS_USER / AGENTIK_ASKPASS_PASS. Nothing is written to git config, the
worktree, an event or an exception message; git's stderr is redacted before it is reported.
"""
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from agentik_routing.protocol import BeadWork

from .link import LinkError, RunnerLink
from .safety import GIT_SAFE, SSH_VARS, git_child_env

PUSH_TIMEOUT = 300
ALLOW_LOCAL = "AGENTIK_EXEC_ALLOW_LOCAL_PUSH"
_SHA = re.compile(r"[0-9a-f]{40}\Z")
_USERINFO = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/\s@]*@")
_ASKPASS = """#!/bin/sh
case "$1" in
  Username*) printf '%s\\n' "$AGENTIK_ASKPASS_USER" ;;
  *) printf '%s\\n' "$AGENTIK_ASKPASS_PASS" ;;
esac
"""


class PushError(RuntimeError):
    """A push failed. The message never contains the token."""


def redact(text: str, *secrets: str) -> str:
    """text without the secrets and without any `scheme://user[:pw]@` userinfo."""
    for s in secrets:
        if s:
            text = text.replace(s, "***")
    return _USERINFO.sub(r"\1***@", text)


def _bad(value: object) -> bool:
    return (not isinstance(value, str) or not value
            or any(c in value for c in "\0\r\n"))


def _check_url(url: str) -> None:
    if url.startswith("https://"):
        rest = url[len("https://"):]
        host = rest.split("/", 1)[0]
        if "@" in host or not host or any(c.isspace() for c in url):
            raise PushError("credentials url must be a plain https:// url without userinfo")
        return
    if os.environ.get(ALLOW_LOCAL) == "1" and (url.startswith("file://") or url.startswith("/")):
        return
    raise PushError("credentials url must be https:// (got a non-https url)")


def push_branch(link: RunnerLink, bead: BeadWork, commit: str) -> None:
    """Push `commit` to refs/heads/<bead branch> (never forced) using one-time credentials."""
    if not isinstance(commit, str) or not _SHA.match(commit):
        raise PushError("commit must be 40 lowercase hex characters")
    try:
        data = link.credentials(bead.id, bead.attempt, "git_push")
    except LinkError as e:
        raise PushError("runner did not issue push credentials: %s" % e)
    if not isinstance(data, dict):
        raise PushError("credentials answer is not an object")
    for key in ("url", "username", "password"):
        if _bad(data.get(key)):
            raise PushError("credentials answer lacks a usable %s" % key)
    url, user, password = data["url"], data["username"], data["password"]
    try:
        _check_url(url)
        tmp = tempfile.mkdtemp(prefix="agentik-askpass-")
    except OSError as e:
        raise PushError("cannot create askpass directory: %s" % redact(str(e), password))
    try:
        os.chmod(tmp, 0o700)
        script = os.path.join(tmp, "askpass.sh")
        fd = os.open(script, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o700)
        with os.fdopen(fd, "w") as f:
            f.write(_ASKPASS)
        os.chmod(script, 0o700)
        env = {k: v for k, v in git_child_env().items() if k not in SSH_VARS}
        env.update({
            "GIT_ASKPASS": script,
            "AGENTIK_ASKPASS_USER": user,
            "AGENTIK_ASKPASS_PASS": password,
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_SSH_COMMAND": "false",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
        })
        # Push from a throwaway bare repo that borrows the clone's objects, so the clone's own
        # config (which the coder may have changed: pushInsteadOf, http.proxy, ...) is never read.
        # The repo is created and read before the credentials enter the environment.
        repo = os.path.join(tmp, "repo.git")
        benv = {k: v for k, v in env.items() if not k.startswith("AGENTIK_ASKPASS_")}
        try:
            common = subprocess.run(
                ["git"] + GIT_SAFE + ["rev-parse", "--git-common-dir"],
                cwd=str(Path(bead.worktree.path)), env=benv, stdin=subprocess.DEVNULL,
                capture_output=True, text=True, timeout=60, check=True).stdout.strip()
            objects = os.path.realpath(os.path.join(str(bead.worktree.path), common, "objects"))
            subprocess.run(["git", "init", "-q", "--bare", "--template=", repo], cwd=tmp,
                           env=benv, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           timeout=60, check=True)
            alt = os.path.join(repo, "objects", "info")
            os.makedirs(alt, exist_ok=True)
            with open(os.path.join(alt, "alternates"), "w") as f:
                f.write(objects + "\n")
        except (subprocess.SubprocessError, OSError) as e:
            raise PushError("cannot prepare push repository: %s" % redact(str(e), password, url))
        cmd = (["git", "--git-dir=" + repo] + GIT_SAFE
               + ["-c", "credential.helper=", "push", "--porcelain", "--",
                  url, "%s:refs/heads/%s" % (commit, bead.worktree.branch)])
        try:
            proc = subprocess.run(cmd, cwd=tmp, env=env,
                                  stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                  timeout=PUSH_TIMEOUT)
        except subprocess.TimeoutExpired:
            raise PushError("git push timed out after %ss" % PUSH_TIMEOUT)
        except OSError as e:
            raise PushError("git push could not run: %s" % redact(str(e), password, url))
        if proc.returncode != 0:
            detail = redact(((proc.stderr or "") + (proc.stdout or "")).strip(),
                            password, url)[-1500:]
            raise PushError("git push failed (exit %d): %s" % (proc.returncode, detail))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
