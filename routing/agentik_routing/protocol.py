"""The handoff protocol between the orchestrator (AI2O's runner) and the executor (Agentik).

The runner starts `agentik dispatch --batch <file> --socket <path>`. The batch file is one JSON
object; Agentik writes events to stdout as JSON lines and asks the runner questions over the
socket, one JSON line per request and per response. Every message carries
`"protocol": PROTOCOL_VERSION` and a `"type"`. Parsing is strict: unknown keys, wrong types and
out-of-range values raise `ProtocolError`, and nothing is ever half-parsed. See PROTOCOL.md.
"""
import functools
import json
import math
import re
import types
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple, TypeVar, Union

from .guard import MAX_PARALLEL
from .menu import MenuEntry
from .pools import (KEYED_PROVIDERS, PRICE_KEYS, PROVIDERS, RUNTIMES, Rung, _effort_problems,
                    _provider_problems)

PROTOCOL_VERSION = 1
BEAD_KINDS = ("code", "review", "fix")
FAIL_KINDS = ("attempt", "infra", "budget", "no_model", "give_up")
PRIOR_OUTCOMES = ("done", "failed_round", "interrupted")
ROLES = ("correctness", "design")
SEVERITIES = ("critical", "important", "minor")
NEEDS = ("model", "git_push")
MAX_MONEY = 1e12  # far above any real budget; refuses absurd values before float() overflows

# fullmatch everywhere: `$` alone would let a trailing newline through.
_ID = re.compile(r"(?!.*\.\.)[A-Za-z0-9_][A-Za-z0-9._-]*")
_REF = re.compile(r"(?!.*\.\.)[A-Za-z0-9_][A-Za-z0-9._/-]*")  # remotes and branches given to git
_BRANCH = re.compile(r"factory/[A-Za-z0-9_][A-Za-z0-9._-]*-[0-9]+")
_SHA = re.compile(r"[0-9a-f]{40}")
_URL = re.compile(r"https?://\S+")


class ProtocolError(ValueError):
    pass


_F = TypeVar("_F", bound=Callable[..., Any])


def _refusing(fn: _F) -> _F:
    """Whatever a hostile message trips inside a parser comes out as ProtocolError."""
    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except ProtocolError:
            raise
        except (TypeError, ValueError, OverflowError, RecursionError, KeyError,
                AttributeError) as e:
            raise ProtocolError("refused: %s" % type(e).__name__)
    return wrapper  # type: ignore


# -- batch ------------------------------------------------------------------------------------
@dataclass(frozen=True)
class RepoRef:
    path: str
    remote: str
    base: str


@dataclass(frozen=True)
class WorktreeRef:
    path: str
    branch: str


@dataclass(frozen=True)
class ReviewRef:
    commit: str
    roles: Tuple[str, ...]


@dataclass(frozen=True)
class Prior:
    model: str
    outcome: str


@dataclass(frozen=True)
class BeadWork:
    id: str
    attempt: int
    kind: str
    task: str
    context: Mapping[str, Any]
    worktree: WorktreeRef
    menu: Tuple[MenuEntry, ...]
    bead_cap_usd: Optional[float]
    prior: Tuple[Prior, ...]
    review: Optional[ReviewRef]


@dataclass(frozen=True)
class Batch:
    batch_id: str
    project: str
    repo: RepoRef
    beads: Tuple[BeadWork, ...]
    remaining_usd: Optional[float]
    parallel: int


# -- events -----------------------------------------------------------------------------------
@dataclass(frozen=True)
class Started:
    bead: str
    attempt: int
    model: str
    difficulty: int
    rung: str


@dataclass(frozen=True)
class Swapped:
    endpoint: str
    from_model: Optional[str]
    to_model: str
    seconds: float


@dataclass(frozen=True)
class Done:
    bead: str
    attempt: int
    model: str
    branch: str
    commit: str
    remote: str


@dataclass(frozen=True)
class Finding:
    severity: str
    file: str
    line: Optional[int]
    message: str


@dataclass(frozen=True)
class ReviewVerdict:
    bead: str
    role: str
    model: str
    passed: bool
    findings: Tuple[Finding, ...]


@dataclass(frozen=True)
class Failed:
    bead: str
    attempt: int
    kind: str
    reason: str


@dataclass(frozen=True)
class BatchEnd:
    summary: str


Event = Union[Started, Swapped, Done, ReviewVerdict, Failed, BatchEnd]


# -- socket -----------------------------------------------------------------------------------
@dataclass(frozen=True)
class MachineStateReq:
    pass


@dataclass(frozen=True)
class CredentialsReq:
    bead: str
    attempt: int
    need: str


@dataclass(frozen=True)
class BudgetReq:
    bead: str


Request = Union[MachineStateReq, CredentialsReq, BudgetReq]


@dataclass(frozen=True)
class Response:
    ok: bool
    data: Dict[str, Any]
    error: Optional[str]


# -- field checks -----------------------------------------------------------------------------
def _fail(where: str, what: str) -> ProtocolError:
    return ProtocolError("%s: %s" % (where, what))


def _obj(v: Any, where: str, required: Tuple[str, ...], optional: Tuple[str, ...] = ()
         ) -> Mapping[str, Any]:
    if not isinstance(v, Mapping):
        raise _fail(where, "must be a JSON object")
    keys = set(v)
    missing = [k for k in required if k not in keys]
    if missing:
        raise _fail(where, "missing %s" % ", ".join(missing))
    extra = sorted(str(k) for k in keys - set(required) - set(optional))
    if extra:
        raise _fail(where, "unknown key %s" % ", ".join(extra))
    return v


def _str(v: Any, where: str, allow_empty: bool = False) -> str:
    if not isinstance(v, str) or (not allow_empty and not v):
        raise _fail(where, "must be a %sstring" % ("" if allow_empty else "non-empty "))
    return v


def _match(v: Any, where: str, rx: "re.Pattern", what: str) -> str:
    if not isinstance(v, str) or not rx.fullmatch(v):
        raise _fail(where, "must be %s" % what)
    return v


def _int(v: Any, where: str, lo: int, hi: Optional[int] = None) -> int:
    if hi is None:
        hi = 1 << 31
    if type(v) is not int or v < lo or v > hi:
        raise _fail(where, "must be an integer from %d%s" % (lo, " to %d" % hi if hi else " up"))
    return v


def _money(v: Any, where: str, nullable: bool = False) -> Optional[float]:
    if v is None and nullable:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not -1 < v <= MAX_MONEY \
            or not math.isfinite(v) or v < 0:
        raise _fail(where, "must be a finite number from 0 to %g" % MAX_MONEY)
    return float(v)


def _abs_path(v: Any, where: str) -> str:
    if not isinstance(v, str) or not v.startswith("/"):
        raise _fail(where, "must be an absolute path")
    return v


def _one_of(v: Any, where: str, allowed: Tuple[str, ...]) -> str:
    if v not in allowed or not isinstance(v, str):
        raise _fail(where, "must be one of %s" % ", ".join(allowed))
    return v


def _frozen(v: Any) -> Any:
    """Deep read-only copy of parsed JSON: dicts become mapping proxies, lists tuples."""
    if isinstance(v, Mapping):
        return types.MappingProxyType({k: _frozen(x) for k, x in v.items()})
    if isinstance(v, (list, tuple)):
        return tuple(_frozen(x) for x in v)
    return v


def _thawed(v: Any) -> Any:
    if isinstance(v, Mapping):
        return {k: _thawed(x) for k, x in v.items()}
    if isinstance(v, tuple):
        return [_thawed(x) for x in v]
    return v


def _header(d: Mapping[str, Any], want_type: str, where: str) -> None:
    if d.get("protocol") != PROTOCOL_VERSION or type(d.get("protocol")) is not int:
        raise _fail(where, "protocol must be %d" % PROTOCOL_VERSION)
    if d.get("type") != want_type:
        raise _fail(where, "type must be %r" % want_type)


# -- menu entries -----------------------------------------------------------------------------
_ENTRY_KEYS = ("rung_id", "model", "provider", "runtime", "effort", "capability", "cost",
               "prices", "endpoint")


def _entry_from(v: Any, where: str) -> MenuEntry:
    """A menu entry obeys the same rules as the pool rung it came from."""
    d = _obj(v, where, _ENTRY_KEYS)
    if not isinstance(d["effort"], Mapping):
        raise _fail(where + ".effort", "must be a JSON object")
    prices = d["prices"]
    if prices is not None:
        p = _obj(prices, where + ".prices", PRICE_KEYS)
        prices = {k: _money(p[k], where + ".prices." + k) for k in PRICE_KEYS}
    cost = _money(d["cost"], where + ".cost")
    if not cost > 0:
        raise _fail(where + ".cost", "must be above 0")
    endpoint = d["endpoint"]
    if endpoint is not None:
        _match(endpoint, where + ".endpoint", _URL, "an http(s) URL")
    rung = Rung(_str(d["rung_id"], where + ".rung_id"), _str(d["model"], where + ".model"),
                _one_of(d["runtime"], where + ".runtime", RUNTIMES), dict(d["effort"]),
                _int(d["capability"], where + ".capability", 1, 5), cost, "menu", None,
                _one_of(d["provider"], where + ".provider", PROVIDERS), prices)
    problems = _effort_problems(where, rung.runtime, rung.effort) \
        + _provider_problems(where, True, rung)
    if problems:
        raise ProtocolError(problems[0])
    return MenuEntry(rung.id, rung.model, rung.provider, rung.runtime, _frozen(d["effort"]),
                     rung.capability, cost,
                     types.MappingProxyType(prices) if prices is not None else None, endpoint)


def _paid(menu: Tuple[MenuEntry, ...]) -> bool:
    return any(e.provider in KEYED_PROVIDERS for e in menu)


def _entry_to(e: MenuEntry) -> Dict[str, Any]:
    return {"rung_id": e.rung_id, "model": e.model, "provider": e.provider,
            "runtime": e.runtime, "effort": _thawed(e.effort), "capability": e.capability,
            "cost": e.cost, "prices": dict(e.prices) if e.prices is not None else None,
            "endpoint": e.endpoint}


# -- batch parse / dump -----------------------------------------------------------------------
_BEAD_KEYS = ("id", "attempt", "kind", "task", "context", "worktree", "menu", "bead_cap_usd",
              "prior")
_BATCH_KEYS = ("protocol", "type", "batch_id", "project", "repo", "beads", "remaining_usd",
               "parallel")


def _branch_of(branch: Any, bead: Any, attempt: Any, where: str) -> None:
    """A branch names exactly its own bead and attempt: factory/<bead>-<attempt>."""
    if isinstance(bead, str) and type(attempt) is int and \
            branch != "factory/%s-%d" % (bead, attempt):
        raise _fail(where, "must be factory/%s-%d" % (bead, attempt))


def _bead_from(v: Any, where: str) -> BeadWork:
    d = _obj(v, where, _BEAD_KEYS, ("review",))
    kind = _one_of(d["kind"], where + ".kind", BEAD_KINDS)
    if not isinstance(d["context"], Mapping):
        raise _fail(where + ".context", "must be a JSON object")
    wt = _obj(d["worktree"], where + ".worktree", ("path", "branch"))
    if not isinstance(d["menu"], list):
        raise _fail(where + ".menu", "must be a list")
    menu = tuple(_entry_from(e, "%s.menu.%d" % (where, i)) for i, e in enumerate(d["menu"]))
    if len({e.rung_id for e in menu}) != len(menu) or len({e.model for e in menu}) != len(menu):
        raise _fail(where + ".menu", "must not repeat a rung or a model")
    cap = _money(d["bead_cap_usd"], where + ".bead_cap_usd", nullable=True)
    if cap is None and _paid(menu):
        raise _fail(where + ".bead_cap_usd", "is required when the menu holds a metered model")
    if not isinstance(d["prior"], list):
        raise _fail(where + ".prior", "must be a list")
    prior = []
    for i, p in enumerate(d["prior"]):
        po = _obj(p, "%s.prior.%d" % (where, i), ("model", "outcome"))
        outcome = _str(po["outcome"], "%s.prior.%d.outcome" % (where, i))
        if outcome not in PRIOR_OUTCOMES:
            raise _fail("%s.prior.%d.outcome" % (where, i),
                        "must be one of %s" % ", ".join(PRIOR_OUTCOMES))
        prior.append(Prior(_str(po["model"], "%s.prior.%d.model" % (where, i)), outcome))
    review = None
    if kind == "review":
        if "review" not in d:
            raise _fail(where, "a review bead needs review")
        r = _obj(d["review"], where + ".review", ("commit", "roles"))
        roles = r["roles"]
        if not isinstance(roles, list) or not roles or \
                not all(isinstance(x, str) for x in roles) or len(set(roles)) != len(roles):
            raise _fail(where + ".review.roles", "must be a non-empty list without repeats")
        review = ReviewRef(_match(r["commit"], where + ".review.commit", _SHA,
                                  "40 lowercase hex characters"),
                           tuple(_one_of(x, where + ".review.roles", ROLES) for x in roles))
    elif "review" in d:
        raise _fail(where, "only a review bead may carry review")
    _branch_of(wt["branch"], d["id"], d["attempt"], where + ".worktree.branch")
    return BeadWork(
        _bead_id(d["id"], where + ".id"),
        _int(d["attempt"], where + ".attempt", 1), kind, _str(d["task"], where + ".task"),
        _frozen(d["context"]),
        WorktreeRef(_abs_path(wt["path"], where + ".worktree.path"),
                    _match(wt["branch"], where + ".worktree.branch", _BRANCH,
                           "factory/<bead>-<attempt>")),
        menu, cap, tuple(prior), review)


@_refusing
def batch_from_json(doc: Any) -> Batch:
    d = _obj(doc, "batch", _BATCH_KEYS)
    _header(d, "batch", "batch")
    repo = _obj(d["repo"], "batch.repo", ("path", "remote", "base"))
    if not isinstance(d["beads"], list) or not d["beads"]:
        raise _fail("batch.beads", "must be a non-empty list")
    beads = tuple(_bead_from(b, "batch.beads.%d" % i) for i, b in enumerate(d["beads"]))
    remaining = _money(d["remaining_usd"], "batch.remaining_usd", nullable=True)
    if remaining is None and any(_paid(b.menu) for b in beads):
        raise _fail("batch.remaining_usd", "is required when a menu holds a metered model")
    return Batch(
        _str(d["batch_id"], "batch.batch_id"), _str(d["project"], "batch.project"),
        RepoRef(_abs_path(repo["path"], "batch.repo.path"),
                _match(repo["remote"], "batch.repo.remote", _REF, "a remote name"),
                _match(repo["base"], "batch.repo.base", _REF, "a branch name")),
        beads, remaining, _int(d["parallel"], "batch.parallel", 1, MAX_PARALLEL))


def _bead_to(b: BeadWork) -> Dict[str, Any]:
    d = {"id": b.id, "attempt": b.attempt, "kind": b.kind, "task": b.task,
         "context": _thawed(b.context),
         "worktree": {"path": b.worktree.path, "branch": b.worktree.branch},
         "menu": [_entry_to(e) for e in b.menu], "bead_cap_usd": b.bead_cap_usd,
         "prior": [{"model": p.model, "outcome": p.outcome} for p in b.prior]}
    if b.review is not None:
        d["review"] = {"commit": b.review.commit, "roles": list(b.review.roles)}
    return d


def batch_to_json(b: Batch) -> Dict[str, Any]:
    doc = {"protocol": PROTOCOL_VERSION, "type": "batch", "batch_id": b.batch_id,
           "project": b.project,
           "repo": {"path": b.repo.path, "remote": b.repo.remote, "base": b.repo.base},
           "beads": [_bead_to(x) for x in b.beads], "remaining_usd": b.remaining_usd,
           "parallel": b.parallel}
    batch_from_json(doc)  # never emit what the other side would refuse
    return doc


# -- lines ------------------------------------------------------------------------------------
def _dump(d: Mapping[str, Any]) -> str:
    return json.dumps(d, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _load(line: Any, where: str) -> Mapping[str, Any]:
    if not isinstance(line, str):
        raise _fail(where, "must be a line of text")
    try:
        d = json.loads(line)
    except (ValueError, RecursionError) as e:
        raise _fail(where, "not JSON: %s" % type(e).__name__)
    if not isinstance(d, dict):
        raise _fail(where, "must be a JSON object")
    if d.get("protocol") != PROTOCOL_VERSION or type(d.get("protocol")) is not int:
        raise _fail(where, "protocol must be %d" % PROTOCOL_VERSION)
    return d


_EVENT_KEYS = {
    "started": ("bead", "attempt", "model", "difficulty", "rung"),
    "swapped": ("endpoint", "from", "to", "seconds"),
    "done": ("bead", "attempt", "model", "branch", "commit", "remote"),
    "verdict": ("bead", "role", "model", "verdict", "findings"),
    "failed": ("bead", "attempt", "kind", "reason"),
    "batch_end": ("summary",),
}


def _finding_from(v: Any, where: str) -> Finding:
    f = _obj(v, where, ("severity", "file", "line", "message"))
    line = f["line"]
    if line is not None:
        _int(line, where + ".line", 1)
    return Finding(_one_of(f["severity"], where + ".severity", SEVERITIES),
                   _str(f["file"], where + ".file", allow_empty=True), line,
                   _str(f["message"], where + ".message"))


def _bead_id(v: Any, where: str) -> str:
    return _match(v, where, _ID, "a bead id (letters, digits, '.', '_' or '-', no '..')")


def _event_from_dict(d: Mapping[str, Any]) -> Event:
    t = d.get("type")
    if not isinstance(t, str) or t not in _EVENT_KEYS:
        raise _fail("event", "unknown type %r" % (t,))
    w = "event." + t
    d = _obj(d, w, ("protocol", "type") + _EVENT_KEYS[t])
    if t == "started":
        return Started(_bead_id(d["bead"], w + ".bead"), _int(d["attempt"], w + ".attempt", 1),
                       _str(d["model"], w), _int(d["difficulty"], w + ".difficulty", 1, 5),
                       _str(d["rung"], w))
    if t == "swapped":
        frm = d["from"]
        if frm is not None:
            _str(frm, w + ".from")
        secs = _money(d["seconds"], w + ".seconds")
        return Swapped(_match(d["endpoint"], w + ".endpoint", _URL, "an http(s) URL"), frm,
                       _str(d["to"], w + ".to"), secs)
    if t == "done":
        _branch_of(d["branch"], d["bead"], d["attempt"], w + ".branch")
        return Done(_bead_id(d["bead"], w + ".bead"), _int(d["attempt"], w + ".attempt", 1),
                    _str(d["model"], w),
                    _match(d["branch"], w + ".branch", _BRANCH, "factory/<bead>-<attempt>"),
                    _match(d["commit"], w + ".commit", _SHA, "40 lowercase hex characters"),
                    _match(d["remote"], w + ".remote", _REF, "a remote name"))
    if t == "verdict":
        if not isinstance(d["findings"], list):
            raise _fail(w + ".findings", "must be a list")
        verdict = _one_of(d["verdict"], w + ".verdict", ("pass", "fail"))
        return ReviewVerdict(_bead_id(d["bead"], w + ".bead"), _one_of(d["role"], w + ".role", ROLES),
                             _str(d["model"], w), verdict == "pass",
                             tuple(_finding_from(f, "%s.findings.%d" % (w, i))
                                   for i, f in enumerate(d["findings"])))
    if t == "failed":
        return Failed(_bead_id(d["bead"], w + ".bead"), _int(d["attempt"], w + ".attempt", 1),
                      _one_of(d["kind"], w + ".kind", FAIL_KINDS),
                      _str(d["reason"], w + ".reason", allow_empty=True))
    return BatchEnd(_str(d["summary"], w + ".summary", allow_empty=True))


@_refusing
def event_from_line(line: str) -> Event:
    return _event_from_dict(_load(line, "event"))


def _event_dict(e: Event) -> Dict[str, Any]:
    head = {"protocol": PROTOCOL_VERSION}
    if type(e) is Started:
        body = {"type": "started", "bead": e.bead, "attempt": e.attempt, "model": e.model,
                "difficulty": e.difficulty, "rung": e.rung}
    elif type(e) is Swapped:
        body = {"type": "swapped", "endpoint": e.endpoint, "from": e.from_model,
                "to": e.to_model, "seconds": e.seconds}
    elif type(e) is Done:
        body = {"type": "done", "bead": e.bead, "attempt": e.attempt, "model": e.model,
                "branch": e.branch, "commit": e.commit, "remote": e.remote}
    elif type(e) is ReviewVerdict:
        body = {"type": "verdict", "bead": e.bead, "role": e.role, "model": e.model,
                "verdict": "pass" if e.passed is True else "fail",
                "findings": [{"severity": f.severity, "file": f.file, "line": f.line,
                              "message": f.message} for f in e.findings]}
        if type(e.passed) is not bool:
            raise _fail("event.verdict.passed", "must be true or false")
    elif type(e) is Failed:
        body = {"type": "failed", "bead": e.bead, "attempt": e.attempt, "kind": e.kind,
                "reason": e.reason}
    elif type(e) is BatchEnd:
        body = {"type": "batch_end", "summary": e.summary}
    else:
        raise _fail("event", "unknown event %s" % type(e).__name__)
    head.update(body)
    return head


def event_to_line(e: Event) -> str:
    d = _event_dict(e)
    _event_from_dict(d)  # never emit what the other side would refuse
    return _dump(d)


# -- socket requests and responses ------------------------------------------------------------
def _request_dict(r: Request) -> Dict[str, Any]:
    if type(r) is MachineStateReq:
        return {"protocol": PROTOCOL_VERSION, "type": "machine_state"}
    if type(r) is CredentialsReq:
        return {"protocol": PROTOCOL_VERSION, "type": "credentials", "bead": r.bead,
                "attempt": r.attempt, "need": r.need}
    if type(r) is BudgetReq:
        return {"protocol": PROTOCOL_VERSION, "type": "budget", "bead": r.bead}
    raise _fail("request", "unknown request %s" % type(r).__name__)


def request_to_line(r: Request) -> str:
    return _dump(_request_dict(r))


@_refusing
def request_from_line(line: str) -> Request:
    d = _load(line, "request")
    t = d.get("type")
    if not isinstance(t, str):
        raise _fail("request", "type must be a string")
    if t == "machine_state":
        _obj(d, "request.machine_state", ("protocol", "type"))
        return MachineStateReq()
    if t == "credentials":
        d = _obj(d, "request.credentials", ("protocol", "type", "bead", "attempt", "need"))
        return CredentialsReq(_bead_id(d["bead"], "request.credentials.bead"),
                              _int(d["attempt"], "request.credentials.attempt", 1),
                              _one_of(d["need"], "request.credentials.need", NEEDS))
    if t == "budget":
        d = _obj(d, "request.budget", ("protocol", "type", "bead"))
        return BudgetReq(_bead_id(d["bead"], "request.budget.bead"))
    raise _fail("request", "unknown type %r" % (t,))


def response_to_line(r: Response) -> str:
    d = {"protocol": PROTOCOL_VERSION, "type": "response", "ok": r.ok, "data": r.data,
         "error": r.error}
    _response_from_dict(d)
    return _dump(d)


def _response_from_dict(d: Mapping[str, Any]) -> Response:
    d = _obj(d, "response", ("protocol", "type", "ok", "data", "error"))
    _header(d, "response", "response")
    if type(d["ok"]) is not bool:
        raise _fail("response.ok", "must be true or false")
    if not isinstance(d["data"], Mapping):
        raise _fail("response.data", "must be a JSON object")
    err = d["error"]
    if d["ok"]:
        if err is not None:
            raise _fail("response.error", "must be null when ok")
    else:
        _str(err, "response.error")
    return Response(d["ok"], dict(d["data"]), err)


@_refusing
def response_from_line(line: str) -> Response:
    return _response_from_dict(_load(line, "response"))


__all__ = [n for n in dir() if not n.startswith("_") and n not in (
    "functools", "json", "math", "re", "types", "dataclass", "Any", "Callable", "Dict", "List",
    "Mapping", "Optional", "Tuple", "TypeVar", "Union", "Rung", "MenuEntry", "MAX_PARALLEL",
    "KEYED_PROVIDERS", "PRICE_KEYS", "PROVIDERS", "RUNTIMES")]
