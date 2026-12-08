"""The dispatcher: run every bead of a batch and report each one as checked protocol events.

Two phases, each on at most `batch.parallel` worker threads:

1. **prepare**, in batch order: check the worktree (it exists and is on the bead's branch), then
   choose the model. Code and fix beads are first assessed for difficulty, by chat on the
   cheapest menu entry when that entry is a local model already loaded (no swap is made for an
   assessment) or a keyed model (through the broker); otherwise, and on any link or chat error,
   the router's fallback rule applies. A bead that cannot go on gets its `failed` event here.
2. **run**, the prepared beads ordered by `order_for_swaps`: non-local first, then the local
   model already loaded, then each other local model once. Per bead: `started` (code and fix
   only), `ensure_loaded`, model credentials when keyed, the coder or reviewer (OpenCode or
   Codex by runtime), the push after an `ok` coder outcome, then `done` or the verdicts.

Every bead ends with exactly one terminal event (`done`, `failed`, or a verdict per review role).
No exception escapes a bead, except SystemExit: `run_group` raises it after
`opencode_run.stop_runs()` so a SIGTERM unwinds the workers, and `push_branch` raises it when a
stop comes before the push starts (the push itself runs in a group stop_runs() kills); dispatch
then raises `Stopped` after one STOP_GRACE for all the workers.

A `failed` reason is one short line: the exception type or outcome and a short message, never a
token, a URL with userinfo or raw subprocess output. Push detail goes to the bead's log file.
"""
import queue
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set

from agentik_routing.menu import MenuEntry
from agentik_routing.pools import KEYED_PROVIDERS
from agentik_routing.protocol import Batch, BeadWork, Done, Failed, Started

from . import review_run
from .choose import assess_bead, choose_coder, choose_reviewer
from .codex_run import CodexLimit, review_codex, run_codex
from .config import ExecConfig
from .link import EventSink, LinkError, RunnerLink
from .opencode_run import BrokerAccess, run_coder
from .push import PushError, push_branch, redact
from .safety import GIT_SAFE, TAMPERED, git_child_env
from .swaps import SwapError, ensure_loaded, is_loaded, order_for_swaps

_SHA = re.compile(r"[0-9a-f]{40}")
ASSESS_TIMEOUT = 300  # an assessment is advisory: a slow one falls back rather than waits
REASON_MAX = 300
STOP_GRACE = 5.0  # after a stop, how long the workers get to unwind (log redaction, cleanup)
WAIT_TICK = 0.1


class Stopped(Exception):
    """dispatch was told to stop (the CLI's SIGTERM handler); no batch_end may follow."""


class _Infra(Exception):
    """A bead cannot run for a reason outside the attempt; the message is the reason."""


@dataclass(frozen=True)
class _Ready:
    bead: BeadWork
    entry: MenuEntry
    difficulty: int


def _stderr(text: str) -> None:
    sys.stderr.write("agentik: %s\n" % text)
    sys.stderr.flush()


def loaded_by_endpoint(state: Mapping[str, Any]) -> Dict[str, str]:
    """endpoint -> the first loaded model, for the servers that are up (PROTOCOL.md
    machine_state data)."""
    out = {}  # type: Dict[str, str]
    for s in state.get("servers") or ():
        if not isinstance(s, Mapping) or s.get("up") is not True:
            continue
        endpoint, models = s.get("endpoint"), s.get("loaded")
        if isinstance(endpoint, str) and isinstance(models, list) and models \
                and isinstance(models[0], str):
            out[endpoint] = models[0]
    return out


class _ServerGate:
    """Within this process, one local model per server at a time: a bead on another model of
    the same endpoint waits until the beads using the loaded one are done, so a swap never
    pulls a model out from under a running coder or reviewer."""

    def __init__(self, stop: threading.Event):
        self._cond = threading.Condition()
        self._model = {}  # type: Dict[Optional[str], str]
        self._users = {}  # type: Dict[Optional[str], int]
        self._stop = stop

    def enter(self, entry: MenuEntry) -> None:
        if entry.provider != "local":
            return
        ep = entry.endpoint
        with self._cond:
            while self._users.get(ep) and self._model.get(ep) != entry.model:
                if self._stop.is_set():
                    raise SystemExit("executor stopping")
                self._cond.wait(WAIT_TICK)
            self._model[ep] = entry.model
            self._users[ep] = self._users.get(ep, 0) + 1

    def leave(self, entry: MenuEntry) -> None:
        if entry.provider != "local":
            return
        with self._cond:
            self._users[entry.endpoint] -= 1
            self._cond.notify_all()


def _each(items: Sequence[Any], fn: Callable[[Any], Any], parallel: int,
          stop: threading.Event) -> List[Any]:
    """fn over items on at most `parallel` daemon threads, results in item order. Raises
    Stopped once `stop` is set, after giving the workers STOP_GRACE seconds to unwind."""
    results = [None] * len(items)  # type: List[Any]
    todo = queue.Queue()  # type: queue.Queue
    for pair in enumerate(items):
        todo.put(pair)

    def work() -> None:
        while not stop.is_set():
            try:
                i, item = todo.get_nowait()
            except queue.Empty:
                return
            try:
                results[i] = fn(item)
            except SystemExit:  # stop_runs(): unwind without an event
                return

    threads = [threading.Thread(target=work, name="agentik-bead-%d" % n, daemon=True)
               for n in range(min(parallel, len(items)))]
    for t in threads:
        t.start()
    for t in threads:
        while t.is_alive() and not stop.is_set():
            t.join(WAIT_TICK)
    if stop.is_set():
        end = time.monotonic() + STOP_GRACE  # one grace for all the workers together
        for t in threads:
            t.join(max(0.0, end - time.monotonic()))
        raise Stopped()
    return results


class _Dispatch:
    def __init__(self, batch: Batch, cfg: ExecConfig, link: RunnerLink, sink: EventSink,
                 stop: threading.Event, log: Callable[[str], None]):
        self.batch, self.cfg, self.link, self.sink = batch, cfg, link, sink
        self.stop, self._log = stop, log
        self.gate = _ServerGate(stop)
        self._lock = threading.Lock()
        self._tokens = set()  # type: Set[str]
        self.failed = 0

    # -- reporting ------------------------------------------------------------------------
    def clean(self, text: str) -> str:
        with self._lock:
            tokens = sorted(self._tokens, key=len, reverse=True)
        text = redact(str(text), *tokens)
        first = text.strip().splitlines()[0] if text.strip() else ""
        return first[:REASON_MAX]

    def log(self, text: str) -> None:
        self._log(self.clean(text))

    def fail(self, bead: BeadWork, kind: str, reason: str) -> None:
        reason = self.clean(reason)
        with self._lock:
            self.failed += 1
        self.sink.emit(Failed(bead.id, bead.attempt, kind, reason))
        self.log("%s failed (%s): %s" % (bead.id, kind, reason))

    def fail_exc(self, bead: BeadWork, exc: Exception) -> None:
        if isinstance(exc, CodexLimit):
            reason = "limit: %s" % exc
        elif isinstance(exc, PushError):
            # The head only ("git push failed (exit 1)"): git's own output, already redacted
            # by push.py, goes to the bead's log, not into the event. Split on ": ", not ":",
            # so a head that names "https://" stays whole.
            self.note(bead, "push: %s" % exc)
            reason = "push failed: %s" % str(exc).split(": ", 1)[0]
        elif isinstance(exc, (LinkError, SwapError, _Infra)):
            reason = str(exc)
        else:
            reason = "%s: %s" % (type(exc).__name__, exc)
        self.fail(bead, "infra", reason)

    def note(self, bead: BeadWork, text: str) -> None:
        """Append a line to the bead's log file (best effort)."""
        with self._lock:
            tokens = list(self._tokens)
        try:
            log_dir = Path(self.cfg.log_dir)
            log_dir.mkdir(parents=True, exist_ok=True)
            with open(str(log_dir / ("%s-%d.log" % (bead.id, bead.attempt))), "a",
                      encoding="utf-8") as fh:
                fh.write("[agentik] %s\n" % redact(text, *tokens))
        except OSError:
            pass

    # -- runner access --------------------------------------------------------------------
    def broker(self, bead: BeadWork, entry: MenuEntry) -> Optional[BrokerAccess]:
        """Model credentials for a keyed entry (PROTOCOL.md credentials data), else None."""
        if entry.provider not in KEYED_PROVIDERS:
            return None
        data = self.link.credentials(bead.id, bead.attempt, "model")
        token, base = data.get("token"), data.get("base_url")
        if isinstance(token, str) and token:
            with self._lock:
                self._tokens.add(token)
        if not isinstance(token, str) or not token or any(c.isspace() for c in token):
            raise LinkError("model credentials lack a usable token")
        if not isinstance(base, str) or not base.startswith(("http://", "https://")) \
                or any(c.isspace() for c in base):
            raise LinkError("model credentials lack a usable base_url")
        return BrokerAccess(base, token)

    # -- phase 1 --------------------------------------------------------------------------
    def check_worktree(self, bead: BeadWork) -> None:
        """The worktree exists and is on the bead's branch; for code and fix beads with a
        well-formed base_sha, that commit is in the clone (a malformed one is the coder
        adapter's run_failed)."""
        wt, branch = Path(bead.worktree.path), bead.worktree.branch
        if not wt.is_dir():
            raise _Infra("worktree %s is missing" % wt)

        def git(*args: str, what: str) -> "subprocess.CompletedProcess[str]":
            try:
                return subprocess.run(["git"] + GIT_SAFE + list(args), cwd=str(wt),
                                      capture_output=True, text=True, errors="replace",
                                      timeout=60, stdin=subprocess.DEVNULL, env=git_child_env())
            except (OSError, subprocess.SubprocessError) as e:
                raise _Infra("cannot read the worktree's %s (%s)" % (what, type(e).__name__))

        cp = git("branch", "--show-current", what="branch")
        if cp.returncode != 0:
            raise _Infra("worktree %s is not a git checkout" % wt)
        current = cp.stdout.strip()
        if current != branch:
            raise _Infra("worktree is on branch %r, not %s" % (current[:100], branch))
        base_sha = bead.context.get("base_sha")
        if bead.kind in ("code", "fix") and isinstance(base_sha, str) \
                and _SHA.fullmatch(base_sha):
            if git("cat-file", "-e", "--end-of-options", base_sha + "^{commit}",
                   what="base_sha").returncode != 0:
                raise _Infra("base_sha not in clone")

    def assess_chat(self, bead: BeadWork) -> Optional[Callable[[str, str], str]]:
        """The assessment chat on the cheapest entry, or None for the fallback rule."""
        if not bead.menu:
            return None
        entry = min(bead.menu, key=lambda e: e.cost)
        try:
            if entry.provider == "local":
                if not is_loaded(self.link.machine_state(), entry):
                    return None  # never swap for an assessment
                broker = None
            elif entry.provider in KEYED_PROVIDERS:
                broker = self.broker(bead, entry)
            else:
                return None
        except LinkError as e:
            self.log("%s assessment uses the fallback rule: %s" % (bead.id, e))
            return None
        return lambda system, user: review_run.chat(entry, broker, system, user,
                                                    timeout=ASSESS_TIMEOUT)

    def assess(self, bead: BeadWork) -> int:
        try:
            return assess_bead(bead, self.assess_chat(bead))
        except Exception as e:  # advisory: never fails the bead
            self.log("%s assessment uses the fallback rule: %s" % (bead.id, type(e).__name__))
            return assess_bead(bead, None)

    def prepare(self, bead: BeadWork) -> Optional[_Ready]:
        try:
            self.check_worktree(bead)
            if bead.kind == "review":
                choice = choose_reviewer(bead)
            else:
                choice = choose_coder(bead, self.assess(bead))
            if choice.failure is not None:
                self.fail(bead, choice.failure.kind, choice.failure.reason)
                return None
            assert choice.entry is not None
            return _Ready(bead, choice.entry, choice.difficulty)
        except Exception as e:
            self.fail_exc(bead, e)
            return None

    # -- phase 2 --------------------------------------------------------------------------
    def run(self, ready: _Ready) -> None:
        bead, entry = ready.bead, ready.entry
        try:
            self.gate.enter(entry)
            try:
                if bead.kind == "review":
                    self.review(bead, entry)
                else:
                    self.code(bead, entry, ready.difficulty)
            finally:
                self.gate.leave(entry)
        except Exception as e:
            self.fail_exc(bead, e)

    def code(self, bead: BeadWork, entry: MenuEntry, difficulty: int) -> None:
        self.sink.emit(Started(bead.id, bead.attempt, entry.model, difficulty, entry.rung_id))
        self.log("%s started on %s (difficulty %d)" % (bead.id, entry.model, difficulty))
        ensure_loaded(self.cfg, self.link, entry, self.sink)
        if entry.runtime == "codex":
            result = run_codex(self.cfg, bead, entry)  # Codex never gets broker credentials
        elif entry.runtime == "opencode":
            result = run_coder(self.cfg, bead, entry, self.broker(bead, entry))
        else:
            raise _Infra("runtime %s has no coder adapter" % entry.runtime)
        if result.outcome != "ok":
            kind = "infra" if result.outcome == TAMPERED else "attempt"
            reason = result.outcome + (": " + result.reason if result.reason else "")
            self.fail(bead, kind, reason)
            return
        commit = result.commit
        if not commit:
            raise _Infra("coder reported ok without a commit")
        push_branch(self.link, bead, commit, self.stop)  # only ever after an ok outcome
        self.sink.emit(Done(bead.id, bead.attempt, entry.model, bead.worktree.branch, commit,
                            self.batch.repo.remote))
        self.log("%s done: %s" % (bead.id, commit))

    def review(self, bead: BeadWork, entry: MenuEntry) -> None:
        ensure_loaded(self.cfg, self.link, entry, self.sink)
        if entry.runtime == "codex":
            verdicts = review_codex(self.cfg, bead, entry)
        elif entry.runtime == "opencode":
            verdicts = review_run.review(bead, entry, self.broker(bead, entry))
        else:
            raise _Infra("runtime %s has no reviewer adapter" % entry.runtime)
        if not verdicts:
            raise _Infra("review produced no verdict")
        for v in verdicts:
            self.sink.emit(v)
        self.log("%s reviewed by %s: %s" % (bead.id, entry.model, ", ".join(
            "%s %s" % (v.role, "pass" if v.passed else "fail") for v in verdicts)))


def dispatch(batch: Batch, cfg: ExecConfig, link: RunnerLink, sink: EventSink,
             stop: Optional[threading.Event] = None,
             log: Optional[Callable[[str], None]] = None) -> int:
    """Run every bead of `batch`; the number of beads that ended `failed`. Raises Stopped
    (and emits nothing more) once `stop` is set."""
    stop = stop if stop is not None else threading.Event()
    d = _Dispatch(batch, cfg, link, sink, stop, log or _stderr)
    try:
        loaded = loaded_by_endpoint(link.machine_state())
    except LinkError as e:
        d.log("machine state unavailable, no loaded-first preference: %s" % e)
        loaded = {}
    prepared = _each(batch.beads, d.prepare, batch.parallel, stop)
    ready = [r for r in prepared if r is not None]
    by_bead = {id(r.bead): r for r in ready}
    ordered = order_for_swaps([(r.bead, r.entry) for r in ready], loaded=loaded)
    _each([by_bead[id(b)] for b, _ in ordered], d.run, batch.parallel, stop)
    return d.failed
