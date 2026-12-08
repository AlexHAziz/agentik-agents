"""Coding run: one bead, one OpenCode session, in the worktree the runner made.

Ported from the AI2O factory's coder (OpenCode 1.18.23): `opencode run --model <id>/<model>
-- <prompt>` runs one non-interactive session in the current directory; the whole config is
inline in OPENCODE_CONFIG_CONTENT (no file is written); an unreachable endpoint makes OpenCode
retry rather than exit, hence the hard timeout and the process-group kill.

The agent's commits are not trusted: `fold_and_commit` soft-resets to the bead's base_sha,
restages everything and diffs against base_sha, checks the scope, and commits once. A
ConfigGuard snapshot is taken before OpenCode starts; if the clone's git config changed the run
ends `git_config_tampered` and no further git command is run in the clone.

This module never creates or removes the worktree and never pushes; on any non-ok outcome the
worktree stays as it is for the runner to remove. The attempt's OpenCode home is deleted on
every path. Keyed providers (anthropic, openai) reach their API only through the broker with a
per-bead token; no real key is ever in the agent's environment.
"""
import json
import os
import re
import shutil
import signal
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from agentik_routing.menu import MenuEntry
from agentik_routing.protocol import BeadWork

from .config import ExecConfig
from .safety import (GIT_IDENT, GIT_SAFE, TAMPERED, ConfigGuard, agent_env,  # noqa: F401
                     git_child_env)

OPENCODE_TIMEOUT = 3600
MAX_PROMPT_CHARS = 100000
_SHA = re.compile(r"[0-9a-f]{40}")
LOCAL_CONTEXT = 32768
KEYED_CONTEXT = 200000
# Never committed even if OpenCode leaves them behind.
EXCLUDE = (":(exclude).opencode",)
GATEWAY = {"anthropic": ("anthropic", "@ai-sdk/anthropic"),
           "openai": ("gateway", "@ai-sdk/openai-compatible")}

_live = set()  # type: Set[subprocess.Popen]
_live_lock = threading.Lock()
_stopping = threading.Event()  # set by stop_runs(): no new OpenCode starts, running ones unwind


@dataclass(frozen=True)
class BrokerAccess:
    base_url: str  # the broker root, no /v1
    token: str


@dataclass(frozen=True)
class CodeResult:
    outcome: str  # ok, run_failed, empty_diff, out_of_scope, left_branch, git_config_tampered
    commit: Optional[str]
    changed: Tuple[str, ...]
    log_path: Path
    reason: str = ""


def build_config(entry: MenuEntry, broker: Optional[BrokerAccess]) -> Dict[str, Any]:
    max_out = int(entry.effort["max_output_tokens"])
    if entry.provider == "local":
        pid, npm, context = "local", "@ai-sdk/openai-compatible", LOCAL_CONTEXT
        options = {"baseURL": entry.endpoint, "apiKey": "local-only", "timeout": 180000}
    elif entry.provider in GATEWAY:
        if broker is None:
            raise ValueError("provider %s needs broker access" % entry.provider)
        pid, npm = GATEWAY[entry.provider]
        context = KEYED_CONTEXT
        options = {"baseURL": broker.base_url.rstrip("/") + "/v1", "apiKey": broker.token,
                   "timeout": 180000}
    else:
        raise ValueError("unsupported provider %r" % entry.provider)
    return {
        "$schema": "https://opencode.ai/config.json",
        "enabled_providers": [pid],
        "share": "disabled",
        "autoupdate": False,
        "model": "%s/%s" % (pid, entry.model),
        "provider": {pid: {
            "npm": npm,
            "name": "agentik %s" % pid,
            "options": options,
            "models": {entry.model: {"name": entry.model, "tool_call": True,
                                     "limit": {"context": context, "output": max_out}}},
        }},
        "permission": {"*": "deny", "read": "allow", "edit": "allow", "glob": "allow",
                       "grep": "allow", "bash": "allow", "external_directory": "deny"},
    }


def build_prompt(bead: BeadWork) -> str:
    ctx = bead.context
    parts = [str(bead.task).strip(),
             "Allowed files (edit only these): " + ", ".join(ctx.get("files") or [])]
    run_cmds = ctx.get("run") or []
    if run_cmds:
        parts.append("Run these commands to check your work:\n" + "\n".join(run_cmds))
    base = "\n\n".join(parts)
    findings = ctx.get("findings") or []
    if findings:
        lines = ["%d. [%s] %s: %s" % (i, f.get("severity", "?"), f.get("file", "?"),
                                       f.get("message", ""))
                 for i, f in enumerate(findings, 1)]
        section = "\n\nFindings from review to fix:\n" + "\n".join(lines)
        room = MAX_PROMPT_CHARS - len(base)
        marker = "\n[findings truncated]"
        if len(section) > room:
            section = section[:max(room - len(marker), 0)] + marker
        base += section
    return base[:MAX_PROMPT_CHARS]


def _git(cwd: Path, *args: str, check: bool = True) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(["git"] + GIT_SAFE + list(args), cwd=str(cwd), capture_output=True,
                          text=True, check=check, env=git_child_env())


def _kill_group(proc: "subprocess.Popen") -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        pass


def stop_runs() -> None:
    """Called from the dispatcher's signal handler: kill every running OpenCode group; the
    threads running them, and any about to start one, then raise SystemExit. Call
    `resume_runs()` once they have all finished."""
    with _live_lock:
        _stopping.set()
        procs = list(_live)
    for proc in procs:
        _kill_group(proc)


def resume_runs() -> None:
    _stopping.clear()


def _run_opencode(opencode: str, model_id: str, prompt: str, cwd: Path, env: Dict[str, str],
                  log_path: Path) -> bool:
    """Run OpenCode in its own process group; the group is always killed afterwards, also when
    SystemExit or KeyboardInterrupt unwinds us, or stop_runs() is called from another thread
    (then SystemExit is raised here too)."""
    with open(str(log_path), "ab") as log:
        with _live_lock:
            if _stopping.is_set():
                raise SystemExit("executor stopping")
            proc = subprocess.Popen([opencode, "run", "--model", model_id, "--", prompt],
                                    cwd=str(cwd), env=env, stdout=log, stderr=subprocess.STDOUT,
                                    stdin=subprocess.DEVNULL, start_new_session=True)
            _live.add(proc)
        try:
            try:
                ok = proc.wait(timeout=OPENCODE_TIMEOUT) == 0
            except subprocess.TimeoutExpired:
                log.write(b"\n[agentik] opencode timed out\n")
                ok = False
        finally:
            _kill_group(proc)  # no backgrounded child may keep writing
            proc.wait()
            with _live_lock:
                _live.discard(proc)
        if _stopping.is_set():  # killed by stop_runs(): unwind, do not fail the run
            raise SystemExit("executor stopping")
        return ok


def fold_and_commit(wt: Path, branch: str, base_sha: str, allowed: List[str],
                    message: str) -> Tuple[str, Optional[str], Tuple[str, ...], str]:
    """The untrusted-commit fold: returns (outcome, commit, changed, reason). Runs only after
    the ConfigGuard check. Nothing is committed unless the outcome is ok."""
    current = _git(wt, "branch", "--show-current").stdout.strip()
    if current != branch:
        return "left_branch", None, (), "worktree left its branch (now %r)" % current
    _git(wt, "reset", "-q", "--soft", base_sha)
    _git(wt, "add", "-A", "--", ".", *EXCLUDE)
    changed = tuple(p for p in _git(wt, "diff", "--cached", "--name-only", "--no-renames", "-z",
                                    base_sha, "--").stdout.split("\0") if p)
    if not changed:
        return "empty_diff", None, (), "no changes"
    outside = [p for p in changed if p not in set(allowed)]
    if outside:
        return "out_of_scope", None, changed, "out of scope: " + ", ".join(outside)
    _git(wt, *GIT_IDENT, "commit", "-q", "--no-verify", "-m", message)
    return "ok", _git(wt, "rev-parse", "HEAD").stdout.strip(), changed, ""


def _redact(path: Path, secret: str) -> None:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
        if secret in text:
            path.write_text(text.replace(secret, "[redacted]"), encoding="utf-8")
    except OSError:
        pass


def run_coder(cfg: ExecConfig, bead: BeadWork, entry: MenuEntry,
              broker: Optional[BrokerAccess]) -> CodeResult:
    wt = Path(bead.worktree.path)
    branch = bead.worktree.branch
    stem = "%s-%d" % (bead.id, bead.attempt)
    log_dir = Path(cfg.log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / (stem + ".log")
    home = Path(cfg.log_dir).parent / "opencode-home"
    attempt_dir = home / stem
    log_path.write_text("", encoding="utf-8")

    def note(text: str) -> None:
        with open(str(log_path), "a", encoding="utf-8") as fh:
            fh.write("[agentik] %s\n" % text)

    def done(outcome: str, reason: str, commit: Optional[str] = None,
             changed: Tuple[str, ...] = ()) -> CodeResult:
        if reason:
            note("%s: %s" % (outcome, reason))
        return CodeResult(outcome, commit, changed, log_path, reason)

    base_sha = bead.context.get("base_sha")
    files = bead.context.get("files")
    if not isinstance(base_sha, str) or not _SHA.fullmatch(base_sha):
        return done("run_failed", "context.base_sha must be 40 hex characters")
    if not isinstance(files, list) or not all(isinstance(f, str) for f in files):
        return done("run_failed", "context.files must be a list of strings")

    guard = None  # type: Optional[ConfigGuard]
    try:
        config = build_config(entry, broker)
        guard = ConfigGuard(wt)
        env = agent_env(home, attempt_dir, config)
        ran = _run_opencode(cfg.opencode, config["model"], build_prompt(bead), wt, env, log_path)
        tampered = guard.changed()
        if tampered:
            # Restore nothing and run no more git here: a planted config would run in it.
            return done(TAMPERED, ", ".join(tampered))
        if not ran:
            return done("run_failed", "opencode failed or timed out")
        outcome, commit, changed, reason = fold_and_commit(
            wt, branch, base_sha, files,
            "agentik: %s (attempt %d)" % (bead.id, bead.attempt))
        return done(outcome, reason, commit, changed)
    except BaseException as exc:
        try:
            note("unexpected %s" % type(exc).__name__)
        except Exception:
            pass
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            raise
        try:
            tampered = guard.changed() if guard is not None else []
        except Exception:
            tampered = []
        return CodeResult(TAMPERED if tampered else "run_failed", None, (), log_path,
                          "unexpected %s" % type(exc).__name__)
    finally:
        if broker is not None:  # every exit, including a stop: the agent may have echoed it
            _redact(log_path, broker.token)
        shutil.rmtree(str(attempt_dir), ignore_errors=True)
