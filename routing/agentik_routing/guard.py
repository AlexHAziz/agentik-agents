"""The fixed guard: every proposal from an evolving skill passes through here.

It checks proposals against the user's settings, never mutates a pool, reads no file, and fails
closed: anything it cannot positively allow is refused. It imports nothing from the skills.
Each refusal appends one JSON line to `log_path` when one is set.
"""
import json
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, FrozenSet, Mapping, Optional, Sequence

from .pools import Pool, Rung, validate_pool
from .settings import Settings
from .types import CodeWave, Idle, ReviewWave, Swap

MAX_PARALLEL = 8
LOCAL_UNIT = "machine-seconds-per-attempt"
LOCAL_RUNTIME = "opencode"


@dataclass(frozen=True)
class Verdict:
    ok: bool
    reason: str


_OK = Verdict(True, "ok")


class Guard:
    def __init__(self, settings: Settings, log_path: Optional[Path] = None,
                 paused: FrozenSet[str] = frozenset()):
        if type(paused) is not frozenset or any(type(m) is not str for m in paused):
            raise TypeError("paused must be a frozenset of model names")
        self.settings = settings
        self.log_path = Path(log_path) if log_path is not None else None
        self.paused = paused

    # -- refusals -------------------------------------------------------------------------
    def _refuse(self, check: str, reason: str, detail: Dict[str, Any]) -> Verdict:
        if self.log_path is not None:
            line = json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "check": check,
                               "reason": reason, "detail": detail}, sort_keys=True)
            try:
                self.log_path.parent.mkdir(parents=True, exist_ok=True)
                with open(str(self.log_path), "a", encoding="utf-8") as f:
                    f.write(line + "\n")
            except OSError as e:  # never turns a refusal into an allow, but is not silent
                sys.stderr.write("agentik-routing guard: could not write refusal log: %s\n" % e)
        return Verdict(False, reason)

    # -- rungs ----------------------------------------------------------------------------
    @staticmethod
    def _locality_reason(pool: Pool) -> Optional[str]:
        """A pool's own `cloud` flag is not trusted: a rung is paid unless its pool is local,
        and a local pool holds only opencode rungs under the local unit."""
        if pool.cloud:
            if pool.unit == LOCAL_UNIT:
                return "cloud pool %r must not use the local unit" % (pool.name,)
            return None
        if pool.unit != LOCAL_UNIT:
            return "local pool %r must use unit %s" % (pool.name, LOCAL_UNIT)
        bad = [r.id for r in pool.rungs if r.runtime != LOCAL_RUNTIME]
        if bad:
            return "local pool %r may hold only %s rungs, not %s" % (
                pool.name, LOCAL_RUNTIME, ", ".join(map(str, bad)))
        return None

    def _rung_reason(self, pool: Pool, rung_id: str) -> Optional[str]:
        s = self.settings
        if pool.cloud and not s.cloud_enabled:
            return "cloud disabled in settings"
        locality = self._locality_reason(pool)
        if locality:
            return locality
        problems = validate_pool(pool, s)
        if problems:
            return "pool %r is invalid: %s" % (pool.name, problems[0])
        rung = next((r for r in pool.rungs if r.id == rung_id), None)
        if rung is None:
            return "unknown rung %r in pool %r" % (rung_id, pool.name)
        if rung.model in s.disabled_models:
            return "model %r is disabled in settings" % (rung.model,)
        if rung.model in self.paused:
            return "model %r is paused" % (rung.model,)
        if pool.cloud:
            if rung.model not in s.approved_paid_models:
                return "model %r is not approved in settings" % (rung.model,)
            if not s.paid_budget_usd > 0:
                return "paid budget is 0"
        return None

    def check_rung(self, pool: Pool, rung_id: str) -> Verdict:
        try:
            reason = self._rung_reason(pool, rung_id)
            detail = {"pool": pool.name, "rung": rung_id}
        except Exception as e:
            reason, detail = "rung could not be checked: %s" % type(e).__name__, {"rung": "?"}
        if reason is None:
            return _OK
        return self._refuse("rung", reason, _json_safe(detail))

    def allows_rung(self, pool: Pool, rung_id: str) -> bool:
        """check_rung without the refusal log, for callers that filter a whole pool."""
        try:
            return self._rung_reason(pool, rung_id) is None
        except Exception:
            return False

    def _allowed_rungs(self, pool: Pool) -> Sequence[Rung]:
        return tuple(r for r in pool.rungs if self._rung_reason(pool, r.id) is None)

    def best_allowed(self, pool: Pool, min_capability: int,
                     usable: Callable[[Rung], bool]) -> Optional[Rung]:
        """The first allowed, usable rung with capability >= min_capability; failing that, the
        top allowed, usable rung; None when no rung is both."""
        try:
            cands = [r for r in self._allowed_rungs(pool) if usable(r)]
        except Exception:
            return None
        for r in cands:
            if r.capability >= min_capability:
                return r
        return cands[-1] if cands else None

    # -- actions --------------------------------------------------------------------------
    def _model_allowed(self, model: Any, pools: Sequence[Pool]) -> bool:
        for pool in pools:
            if any(r.model == model for r in self._allowed_rungs(pool)):
                return True
        return False

    @staticmethod
    def _shape_reason(action: Any) -> Optional[str]:
        """Exact builtin types only: look-alike objects can lie to == and len()."""
        if type(action) is not Idle:
            if type(action) in (CodeWave, Swap) and type(action.model) is not str:
                return "action model must be a str"
            if type(action) in (CodeWave, ReviewWave):
                ids = action.bead_ids
                if type(ids) is not tuple or any(type(b) is not str for b in ids):
                    return "action bead_ids must be a tuple of str"
        return None

    def _action_reason(self, action: Any, pools: Sequence[Pool],
                       limits: Mapping[str, int]) -> Optional[str]:
        if type(action) not in (CodeWave, ReviewWave, Swap, Idle):
            return "unknown action type %s" % type(action).__name__
        shape = self._shape_reason(action)
        if shape:
            return shape
        if isinstance(action, (ReviewWave, Idle)):
            return None
        if isinstance(action, Swap):
            if not self._model_allowed(action.model, pools):
                return "model %r is not in an allowed pool" % (action.model,)
            return None
        if isinstance(action, CodeWave):
            if not self._model_allowed(action.model, pools):
                return "model %r is not in an allowed pool" % (action.model,)
            n = len(action.bead_ids)
            if n < 1:
                return "wave has no beads"
            if n > MAX_PARALLEL:
                return "wave of %d is over limit %d (hard cap)" % (n, MAX_PARALLEL)
            if action.model in limits:
                cap = limits[action.model]
                if isinstance(cap, bool) or not isinstance(cap, int):
                    return "limit for %r is not an integer" % (action.model,)
                if n > cap:
                    return "wave of %d is over limit %d for %r" % (n, cap, action.model)
            return None
        return "unknown action type %s" % type(action).__name__  # unreachable: shape-checked

    def check_action(self, action: Any, pools: Sequence[Pool],
                     limits: Mapping[str, int]) -> Verdict:
        try:
            reason = self._action_reason(action, pools, limits)
        except Exception as e:
            reason = "action could not be checked: %s" % type(e).__name__
        if reason is None:
            return _OK
        detail = {"action": type(action).__name__}
        model = getattr(action, "model", None)
        if type(model) is str:
            detail["model"] = model
        return self._refuse("action", reason, detail)

    # -- pool updates ---------------------------------------------------------------------
    def check_pool_update(self, old: Optional[Pool], new: Pool) -> Verdict:
        try:
            reason = None  # type: Optional[str]
            if new.cloud != (old.cloud if old is not None else False):
                reason = "cloud flag cannot be changed by an update"
            elif self._locality_reason(new):
                reason = self._locality_reason(new)
            else:
                problems = validate_pool(new, self.settings)
                if problems:
                    reason = "pool %r is invalid: %s" % (new.name, "; ".join(problems))
                elif new.cloud:
                    # An update may keep a rung the user has not approved, but never add one.
                    held = {r.model for r in old.rungs} if old is not None else set()
                    added = [r.model for r in new.rungs if r.model not in held
                             and r.model not in self.settings.approved_paid_models]
                    if added:
                        reason = "model %r is not approved in settings" % (added[0],)
            name = new.name if isinstance(new.name, str) else "?"
        except Exception as e:
            reason, name = "pool update could not be checked: %s" % type(e).__name__, "?"
        if reason is None:
            return _OK
        return self._refuse("pool_update", reason, {"pool": name})


def _json_safe(d: Dict[str, Any]) -> Dict[str, Any]:
    return {str(k): (v if isinstance(v, (str, int, float, bool)) or v is None else repr(v))
            for k, v in d.items()}
