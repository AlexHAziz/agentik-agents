"""Coding run: one bead, one OpenCode session, in the worktree the runner made.

Ported from the AI2O factory's coder (OpenCode 1.18.23): `opencode run --model <id>/<model>
-- <prompt>` runs one non-interactive session in the current directory; the whole config is
inline in OPENCODE_CONFIG_CONTENT (no file is written); an unreachable endpoint makes OpenCode
retry rather than exit, hence the hard timeout and the process-group kill.

The agent's commits are not trusted: `fold_and_commit` soft-resets to the bead's base_sha,
restages everything and diffs against base_sha, checks the scope, and commits once. A
ConfigGuard snapshot is taken before OpenCode starts; if the clone's git config changed the run
ends `git_config_tampered` and no further git command is run in the clone. The clone's refs are
snapshotted too: any ref outside refs/heads/factory/ and refs/remotes/ that the run created,
moved or deleted ends it `left_branch`.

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
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from agentik_routing.menu import MenuEntry
from agentik_routing.protocol import BeadWork

from .config import ExecConfig
from .safety import (GIT_IDENT, GIT_SAFE, TAMPERED, ConfigGuard, agent_env,  # noqa: F401
                     git_child_env)

OPENCODE_TIMEOUT = 3600
# The prompt is one argv element and Linux caps one at MAX_ARG_STRLEN (131072 bytes), so the
# cap counts UTF-8 bytes: 100000 characters of multibyte text would not fit.
MAX_PROMPT_BYTES = 100000
NO_GIT_LINE = "Do not commit, push or change branches; the executor commits for you."
_SHA = re.compile(r"[0-9a-f]{40}")
LOCAL_CONTEXT = 32768
KEYED_CONTEXT = 200000
# Never committed even if OpenCode leaves them behind.
EXCLUDE = (":(exclude).opencode",)
GATEWAY = {"anthropic": ("anthropic", "@ai-sdk/anthropic"),
           "openai": ("gateway", "@ai-sdk/openai-compatible")}

_live = set()  # type: Set[subprocess.Popen]
_live_lock = threading.Lock()
_stopping = threading.Event()  # set by stop_runs(): no new group starts, running ones unwind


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


def nbytes(text: str) -> int:
    return len(text.encode("utf-8"))


def cap_bytes(text: str, limit: int, marker: str = "") -> str:
    """text in at most `limit` UTF-8 bytes: unchanged if it fits, else cut on a character
    boundary and ending with `marker`."""
    data = text.encode("utf-8")
    if len(data) <= limit:
        return text
    room = max(limit - nbytes(marker), 0)
    out = data[:room].decode("utf-8", "ignore") + marker
    return out.encode("utf-8")[:max(limit, 0)].decode("utf-8", "ignore")


def build_prompt(bead: BeadWork) -> str:
    """The coder's prompt, at most MAX_PROMPT_BYTES: the task, the allowed files, the check
    commands and the no-git line first; review findings (fix beads), then the fenced plan
    excerpt, each in the room left."""
    ctx = bead.context
    parts = [str(bead.task).strip(),
             "Allowed files (edit only these): " + ", ".join(ctx.get("files") or [])]
    run_cmds = ctx.get("run") or []
    if run_cmds:
        parts.append("Run these commands to check your work:\n" + "\n".join(run_cmds))
    parts.append(NO_GIT_LINE)
    base = cap_bytes("\n\n".join(parts), MAX_PROMPT_BYTES, "\n[prompt truncated]")
    findings = ctx.get("findings") or []
    if findings:
        lines = ["%d. [%s] %s: %s" % (i, f.get("severity", "?"), f.get("file", "?"),
                                       f.get("message", ""))
                 for i, f in enumerate(findings, 1)]
        section = "\n\nFindings from review to fix:\n" + "\n".join(lines)
        base += cap_bytes(section, MAX_PROMPT_BYTES - nbytes(base), "\n[findings truncated]")
    excerpt = ctx.get("plan_excerpt")
    if isinstance(excerpt, str) and excerpt.strip():
        base += _plan_section(excerpt.strip("\n"), MAX_PROMPT_BYTES - nbytes(base))
    return cap_bytes(base, MAX_PROMPT_BYTES)


def _plan_section(excerpt: str, room: int) -> str:
    """The plan excerpt in a backtick fence longer than any backtick run inside it, cut to fit
    `room` bytes; empty if not even a cut excerpt fits."""
    runs = re.findall(r"`+", excerpt)
    fence = "`" * max(3, max((len(r) for r in runs), default=0) + 1)
    head = "\n\nPlan excerpt (background for the task):\n%s\n" % fence
    tail = "\n" + fence
    marker = "\n[plan excerpt truncated]"
    left = room - nbytes(head) - nbytes(tail)
    if left <= nbytes(marker):
        return ""
    return head + cap_bytes(excerpt, left, marker) + tail


def _git(cwd: Path, *args: str, check: bool = True) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(["git"] + GIT_SAFE + list(args), cwd=str(cwd), capture_output=True,
                          text=True, check=check, env=git_child_env())


def _kill_group(proc: "subprocess.Popen") -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        pass


def stop_runs() -> None:
    """Called from the dispatcher's signal handler: kill every running group (OpenCode, Codex,
    swap, git push); the
    threads running them, and any about to start one, then raise SystemExit. Call
    `resume_runs()` once they have all finished."""
    with _live_lock:
        _stopping.set()
        procs = list(_live)
    for proc in procs:
        _kill_group(proc)


def resume_runs() -> None:
    _stopping.clear()


def run_group(argv: List[str], cwd: Path, env: Dict[str, str], out: Any, label: str,
              timeout: float, err: Any = subprocess.STDOUT) -> bool:
    """Run argv in its own process group, stdout (and by default stderr) to the open binary
    file `out`; True when it exits 0 in time. The group is always killed afterwards, also when
    SystemExit or KeyboardInterrupt unwinds us, or stop_runs() is called from another thread
    (then SystemExit is raised here too). Shared by the OpenCode, Codex and swap runs."""
    return run_group_rc(argv, cwd, env, out, label, timeout, err) == 0


def run_group_rc(argv: List[str], cwd: Path, env: Dict[str, str], out: Any, label: str,
                 timeout: float, err: Any = subprocess.STDOUT) -> Optional[int]:
    """run_group, but the exit status: None when it timed out. Used by the push too, so a stop
    or a timeout kills git and every helper it started (git-remote-https holds the token)."""
    with _live_lock:
        if _stopping.is_set():
            raise SystemExit("executor stopping")
        proc = subprocess.Popen(argv, cwd=str(cwd), env=env, stdout=out, stderr=err,
                                stdin=subprocess.DEVNULL, start_new_session=True)
        _live.add(proc)
    try:
        try:
            rc = proc.wait(timeout=timeout)  # type: Optional[int]
        except subprocess.TimeoutExpired:
            out.write(("\n[agentik] %s timed out\n" % label).encode("utf-8"))
            out.flush()
            rc = None
    finally:
        _kill_group(proc)  # no backgrounded child may keep writing
        proc.wait()
        with _live_lock:
            _live.discard(proc)
    if _stopping.is_set():  # killed by stop_runs(): unwind, do not fail the run
        raise SystemExit("executor stopping")
    return rc


def stopping(stop: Optional[threading.Event] = None) -> bool:
    """True once stop_runs() was called or `stop` is set."""
    return _stopping.is_set() or (stop is not None and stop.is_set())


def _run_opencode(opencode: str, model_id: str, prompt: str, cwd: Path, env: Dict[str, str],
                  log_path: Path) -> bool:
    with open(str(log_path), "ab") as log:
        return run_group([opencode, "run", "--model", model_id, "--", prompt], cwd, env, log,
                         "opencode", OPENCODE_TIMEOUT)


# Refs the coder's run may create, move or delete: the bead branches and remote-tracking refs.
FREE_REFS = ("refs/heads/factory/", "refs/remotes/")
REASON_MAX = 300


def ref_snapshot(wt: Path) -> Dict[str, str]:
    """refname -> "<object name> <symref target>" for every ref the checkout sees (Agentik's
    own git). The target is empty for an ordinary ref, so a ref that becomes or stops being a
    symref, or whose target changes, counts as moved even when it resolves to the same object
    (`git symbolic-ref refs/heads/main refs/heads/factory/<bead>` would otherwise pass and then
    follow the fold's commit). HEAD is not listed; the branch check covers it."""
    out = _git(wt, "for-each-ref", "--format=%(objectname) %(refname) %(symref)").stdout
    snap = {}  # type: Dict[str, str]
    for line in out.splitlines():
        sha, _, rest = line.partition(" ")
        name, _, target = rest.partition(" ")
        if name:
            snap[name] = "%s %s" % (sha, target)
    return snap


def moved_refs(before: Dict[str, str], after: Dict[str, str]) -> List[str]:
    """Refs outside FREE_REFS that were created, deleted or moved between the snapshots."""
    return sorted(r for r in set(before) | set(after)
                  if not r.startswith(FREE_REFS) and before.get(r) != after.get(r))


def moved_reason(names: List[str]) -> str:
    """The left_branch reason for moved refs: names only, at most REASON_MAX characters."""
    text = "refs changed outside factory/*: " + ", ".join(names)
    return text if len(text) <= REASON_MAX else text[:REASON_MAX - 3] + "..."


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


def run_coding(cfg: ExecConfig, bead: BeadWork, home_name: str,
               launch: Callable[[Path, Path, Path, Path], Optional[str]],
               secret: Optional[str] = None, passthrough: Tuple[type, ...] = ()) -> CodeResult:
    """The runtime-independent coding session: validate the context, snapshot the git config,
    call `launch(wt, home, attempt_dir, log_path)` (it runs the agent and returns None, or the
    reason the run failed), check for tampering, then fold and commit. Exceptions listed in
    `passthrough` propagate (after cleanup); `secret` is redacted from the log on every path;
    the attempt's home is deleted on every path."""
    wt = Path(bead.worktree.path)
    branch = bead.worktree.branch
    stem = "%s-%d" % (bead.id, bead.attempt)
    log_dir = Path(cfg.log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / (stem + ".log")
    home = Path(cfg.log_dir).parent / home_name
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
    # A parsed batch's context is frozen: its lists are tuples.
    if not isinstance(files, (list, tuple)) or not all(isinstance(f, str) for f in files):
        return done("run_failed", "context.files must be a list of strings")

    guard = None  # type: Optional[ConfigGuard]
    refs = None  # type: Optional[Dict[str, str]]
    try:
        guard = ConfigGuard(wt)
        refs = ref_snapshot(wt)  # before untrusted code runs
        failure = launch(wt, home, attempt_dir, log_path)
        tampered = guard.changed()
        if tampered:
            # Restore nothing and run no more git here: a planted config would run in it.
            return done(TAMPERED, ", ".join(tampered))
        # The repo is untouched apart from factory/* branches: any other ref the run created,
        # moved or deleted (a scratch branch, a moved main, a deleted operator branch, a tag,
        # a replace ref) fails the attempt, and nothing is committed or pushed.
        moved = moved_refs(refs, ref_snapshot(wt))
        if moved:
            return done("left_branch", moved_reason(moved))
        if failure is not None:
            return done("run_failed", failure)
        outcome, commit, changed, reason = fold_and_commit(
            wt, branch, base_sha, list(files),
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
        except Exception:  # the guard could not check: fail closed
            tampered = ["(config guard failed)"]
        # A passthrough exception (e.g. CodexLimit) follows a finished untrusted run: report
        # tampering first, so no later git command runs in a tampered checkout, then refs moved
        # outside factory/* (an unreadable ref list counts as moved).
        if isinstance(exc, tuple(passthrough)) and not tampered:
            moved = []  # type: List[str]
            if refs is not None:
                try:
                    moved = moved_refs(refs, ref_snapshot(wt))
                except Exception:
                    moved = ["(ref list unreadable)"]
            if not moved:
                raise
            return done("left_branch", moved_reason(moved))
        return CodeResult(TAMPERED if tampered else "run_failed", None, (), log_path,
                          "unexpected %s" % type(exc).__name__)
    finally:
        if secret:  # every exit, including a stop: the agent may have echoed it
            _redact(log_path, secret)
        shutil.rmtree(str(attempt_dir), ignore_errors=True)


def run_coder(cfg: ExecConfig, bead: BeadWork, entry: MenuEntry,
              broker: Optional[BrokerAccess]) -> CodeResult:
    def launch(wt: Path, home: Path, attempt_dir: Path, log_path: Path) -> Optional[str]:
        config = build_config(entry, broker)
        env = agent_env(home, attempt_dir, config)
        ran = _run_opencode(cfg.opencode, config["model"], build_prompt(bead), wt, env, log_path)
        return None if ran else "opencode failed or timed out"

    return run_coding(cfg, bead, "opencode-home", launch,
                      secret=broker.token if broker is not None else None)
