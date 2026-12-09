"""Codex adapter: a second coder and reviewer runtime next to OpenCode.

Codex runs under the user's own sign-in, which lives in `cfg.codex_home` (CODEX_HOME); it never
goes through the API key broker, so no token is involved. `run_codex` runs

    codex exec --json --sandbox workspace-write --skip-git-repo-check -m <model>
        -c model_reasoning_effort=<effort.reasoning> -- <prompt>

in the bead's worktree and then goes through the same untrusted-commit fold as OpenCode
(`opencode_run.run_coding`: ConfigGuard, scope check, one commit). `review_codex` runs the same
command with `--sandbox read-only`, one fresh run per review role, and parses the last agent
message like the chat reviewers do (`review_run.judge`).

The flags and the JSON event shape are pinned only against tests/fakes/fake_codex.py; P4's
runbook checks them against the real CLI version it pins. Events are read from stdout, one JSON
object per line: `item.completed` events with `item.type == "agent_message"` carry the reply,
and `error` / `turn.failed` events carry a message. A message containing "usage limit" or
"rate limit" (any case) raises CodexLimit, whose text is only that message: nothing from the
environment goes into it.
"""
import json
import shutil
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from agentik_routing.menu import MenuEntry
from agentik_routing.protocol import ROLES, BeadWork, ReviewVerdict

from . import review_run
from .config import ExecConfig
from .opencode_run import (MAX_PROMPT_BYTES, CodeResult, build_prompt, cap_bytes, nbytes,
                          run_coding, run_group)
from .safety import agent_env

CODEX_TIMEOUT = 3600
NO_HOME = "codex_home not configured"
_LIMIT_WORDS = ("usage limit", "rate limit")
_MAX_MESSAGE = 300


class CodexLimit(Exception):
    """Codex reported a usage or rate limit; the message is the CLI's own error text."""


def _home_ok(cfg: ExecConfig) -> bool:
    return cfg.codex_home is not None and Path(cfg.codex_home).is_dir()


def _argv(cfg: ExecConfig, entry: MenuEntry, sandbox: str, prompt: str) -> List[str]:
    argv = [cfg.codex, "exec", "--json", "--sandbox", sandbox, "--skip-git-repo-check",
            "-m", entry.model]
    reasoning = entry.effort.get("reasoning")
    if reasoning:
        argv += ["-c", "model_reasoning_effort=%s" % reasoning]
    return argv + ["--", prompt]


def _env(cfg: ExecConfig, home: Path, attempt_dir: Path) -> Dict[str, str]:
    env = agent_env(home, attempt_dir)  # no OpenCode config, no OPENCODE_*/CODEX_*, no SSH
    env["CODEX_HOME"] = str(cfg.codex_home)
    return env


def _events(path: Path) -> List[Dict[str, Any]]:
    out = []  # type: List[Dict[str, Any]]
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return out
    for line in text.splitlines():
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            out.append(obj)
    return out


def _error_message(ev: Dict[str, Any]) -> Optional[str]:
    if ev.get("type") == "error":
        msg = ev.get("message")
    elif ev.get("type") == "turn.failed":
        err = ev.get("error")
        msg = err.get("message") if isinstance(err, dict) else err
    else:
        return None
    return msg if isinstance(msg, str) else None


def _check_limit(events: List[Dict[str, Any]]) -> None:
    for ev in events:
        msg = _error_message(ev)
        if msg is not None and any(w in msg.lower() for w in _LIMIT_WORDS):
            raise CodexLimit(msg[:_MAX_MESSAGE])


def _last_message(events: List[Dict[str, Any]]) -> str:
    text = ""
    for ev in events:
        item = ev.get("item")
        if ev.get("type") == "item.completed" and isinstance(item, dict) \
                and item.get("type") == "agent_message" and isinstance(item.get("text"), str):
            text = item["text"]
    return text


def _exec(cfg: ExecConfig, entry: MenuEntry, sandbox: str, prompt: str, wt: Path,
          home: Path, attempt_dir: Path, events_path: Path, err: Any) -> bool:
    """One codex run: stdout (the JSON events) to events_path, stderr to `err`."""
    attempt_dir.mkdir(parents=True, exist_ok=True)
    with open(str(events_path), "ab") as out:
        return run_group(_argv(cfg, entry, sandbox, prompt), wt, _env(cfg, home, attempt_dir),
                         out, "codex", CODEX_TIMEOUT, err=err)


def run_codex(cfg: ExecConfig, bead: BeadWork, entry: MenuEntry) -> CodeResult:
    def launch(wt: Path, home: Path, attempt_dir: Path, log_path: Path) -> Optional[str]:
        if not _home_ok(cfg):
            return NO_HOME
        events_path = attempt_dir / "events.jsonl"  # removed with the attempt dir
        with open(str(log_path), "ab") as log:
            ran = _exec(cfg, entry, "workspace-write", build_prompt(bead), wt, home,
                        attempt_dir, events_path, log)
            log.write(events_path.read_bytes() if events_path.exists() else b"")
        _check_limit(_events(events_path))
        return None if ran else "codex failed or timed out"

    return run_coding(cfg, bead, "codex-home", launch, passthrough=(CodexLimit,))


def review_codex(cfg: ExecConfig, bead: BeadWork, entry: MenuEntry) -> List[ReviewVerdict]:
    if bead.review is None:
        return []
    # The prompt is one argv element: system prompt + user text in MAX_PROMPT_BYTES, the diff
    # cut to make room.
    wanted = [r for r in bead.review.roles if r in ROLES]
    system_max = max([nbytes(review_run.role_system(r)) for r in wanted] or [0])
    roles, user, problem = review_run.read_inputs(bead, entry, None,
                                                  MAX_PROMPT_BYTES - system_max - 2)
    if problem is None and not _home_ok(cfg):
        problem = NO_HOME
    if problem is not None:
        return review_run.bad_input(bead, roles, entry, problem)
    wt = Path(bead.worktree.path)
    tmp = Path(tempfile.mkdtemp(prefix="agentik-codex-review-"))
    try:
        out = []  # type: List[ReviewVerdict]
        for role in roles:
            prompt = cap_bytes(review_run.role_system(role) + "\n\n" + user, MAX_PROMPT_BYTES)

            def ask() -> str:
                events_path = tmp / "events.jsonl"
                if events_path.exists():
                    events_path.unlink()
                with open(str(tmp / "stderr.log"), "wb") as err:
                    ran = _exec(cfg, entry, "read-only", prompt, wt, tmp / "home", tmp / "attempt",
                                events_path, err)
                events = _events(events_path)
                _check_limit(events)
                if not ran:
                    raise RuntimeError("codex failed or timed out")
                return _last_message(events)

            out.append(review_run.judge(bead, role, entry, ask, None, (CodexLimit,)))
        return out
    finally:
        shutil.rmtree(str(tmp), ignore_errors=True)
