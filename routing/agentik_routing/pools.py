"""Model pools: a ladder of rungs, cheapest first, and the rules a pool file must meet.

The pool-curator skill rewrites pool files, so the fixed guard calls `validate_pool` before it
trusts one. `validate_pool` returns every problem found and never raises; `pool_from_json`
checks shape only and raises `PoolError`.
"""
import json
import math
import types
from dataclasses import dataclass
from pathlib import Path
from typing import Any, List, Mapping, Optional, Tuple

from .settings import Settings

RUNTIMES = ("opencode", "claude-code")
CLAUDE_LEVELS = ("low", "medium", "high", "max")


class PoolError(ValueError):
    pass


def _effort_key(effort: Any) -> Tuple:
    if isinstance(effort, Mapping):
        return tuple(sorted(((str(k), repr(v)) for k, v in effort.items())))
    return (repr(effort),)


@dataclass(frozen=True, eq=False)
class Rung:
    id: str
    model: str
    runtime: str
    effort: Mapping[str, Any]
    capability: int
    cost: float
    cost_source: str
    cost_updated_at: Optional[str]

    def __post_init__(self) -> None:
        # Read-only once built, so a skill script cannot change it after the guard has checked it.
        if isinstance(self.effort, Mapping):
            object.__setattr__(self, "effort", types.MappingProxyType(dict(self.effort)))

    def _key(self) -> Tuple:
        return (self.id, self.model, self.runtime, _effort_key(self.effort), self.capability,
                self.cost, self.cost_source, self.cost_updated_at)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Rung) and self._key() == other._key()

    def __hash__(self) -> int:
        return hash(repr(self._key()))


@dataclass(frozen=True)
class Pool:
    name: str
    unit: str
    cloud: bool
    rungs: Tuple[Rung, ...]

    def index(self, rung_id: str) -> int:
        for i, r in enumerate(self.rungs):
            if r.id == rung_id:
                return i
        raise PoolError("no rung %r in pool %r" % (rung_id, self.name))

    def rung(self, rung_id: str) -> Rung:
        return self.rungs[self.index(rung_id)]


_RUNG_FIELDS = ("id", "model", "runtime", "effort", "capability", "cost", "cost_source",
                "cost_updated_at")


def pool_from_json(data: Mapping) -> Pool:
    """Build a Pool from parsed JSON. Shape only: values are checked by `validate_pool`."""
    if not isinstance(data, Mapping):
        raise PoolError("a pool must be a JSON object")
    for key in ("name", "unit", "cloud", "rungs"):
        if key not in data:
            raise PoolError("pool is missing %r" % key)
    if not isinstance(data["name"], str) or not isinstance(data["unit"], str):
        raise PoolError("pool name and unit must be strings")
    if not isinstance(data["cloud"], bool):
        raise PoolError("pool cloud must be true or false")
    if not isinstance(data["rungs"], list):
        raise PoolError("pool rungs must be a list")
    rungs = []
    for i, raw in enumerate(data["rungs"]):
        if not isinstance(raw, Mapping):
            raise PoolError("rung %d must be a JSON object" % i)
        for f in _RUNG_FIELDS:
            if f not in raw:
                raise PoolError("rung %d is missing %r" % (i, f))
        if not isinstance(raw["effort"], Mapping):
            raise PoolError("rung %d effort must be a JSON object" % i)
        rungs.append(Rung(raw["id"], raw["model"], raw["runtime"], dict(raw["effort"]),
                          raw["capability"], raw["cost"], raw["cost_source"],
                          raw["cost_updated_at"]))
    return Pool(data["name"], data["unit"], data["cloud"], tuple(rungs))


def pool_to_json(pool: Pool) -> dict:
    return {
        "name": pool.name,
        "unit": pool.unit,
        "cloud": pool.cloud,
        "rungs": [{f: (dict(getattr(r, f)) if f == "effort" else getattr(r, f))
                   for f in _RUNG_FIELDS} for r in pool.rungs],
    }


def load_pool(path: Any) -> Pool:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except ValueError as e:
        raise PoolError("%s is not valid JSON: %s" % (path, e))
    return pool_from_json(data)


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _effort_problems(label: str, runtime: Any, effort: Any) -> List[str]:
    if not isinstance(effort, Mapping):
        return ["%s: effort must be a mapping" % label]
    keys = set(map(str, effort))
    if runtime == "opencode":
        extra = sorted(keys - {"max_output_tokens", "thinking"})
        if extra:
            return ["%s: bad effort key %s for opencode" % (label, ", ".join(extra))]
        mot = effort.get("max_output_tokens")
        if not _is_int(mot) or mot <= 0:
            return ["%s: effort max_output_tokens must be a positive integer" % label]
        if "thinking" in effort and not isinstance(effort["thinking"], bool):
            return ["%s: effort thinking must be true or false" % label]
    elif runtime == "claude-code":
        extra = sorted(keys - {"level"})
        if extra:
            return ["%s: bad effort key %s for claude-code" % (label, ", ".join(extra))]
        if effort.get("level") not in CLAUDE_LEVELS:
            return ["%s: effort level must be one of %s" % (label, ", ".join(CLAUDE_LEVELS))]
    return []


def validate_pool(pool: Pool, settings: Settings) -> List[str]:
    """Every problem with `pool`, as strings; an empty list means valid. Never raises."""
    try:
        return _validate(pool, settings)
    except Exception as e:  # a file the checks cannot even read is not valid
        return ["pool could not be checked: %s: %s" % (type(e).__name__, e)]


def _validate(pool: Pool, settings: Settings) -> List[str]:
    problems = []  # type: List[str]
    rungs = list(pool.rungs)
    if not rungs:
        problems.append("pool has no rungs")
    seen_ids = set()
    seen_keys = {}
    prev = None
    for i, r in enumerate(rungs):
        label = "rung %d (%s)" % (i, r.id)
        if not isinstance(r.id, str) or not r.id:
            problems.append("%s: id must be a non-empty string" % label)
        elif r.id in seen_ids:
            problems.append("%s: duplicate rung id" % label)
        else:
            seen_ids.add(r.id)
        if not isinstance(r.model, str) or not r.model:
            problems.append("%s: model must be a non-empty string" % label)
        if r.runtime not in RUNTIMES:
            problems.append("%s: unknown runtime %r (want one of %s)"
                            % (label, r.runtime, ", ".join(RUNTIMES)))
        else:
            problems.extend(_effort_problems(label, r.runtime, r.effort))
        cap_ok = _is_int(r.capability) and 1 <= r.capability <= 5
        if not cap_ok:
            problems.append("%s: capability must be an integer from 1 to 5" % label)
        cost_ok = _is_num(r.cost) and math.isfinite(r.cost) and r.cost > 0
        if not cost_ok:
            problems.append("%s: cost must be a finite number above 0" % label)
        if prev is not None:
            pi, p = prev
            if cost_ok and _is_num(p.cost) and r.cost < p.cost:
                problems.append("%s: order: cost is below rung %d (%s)" % (label, pi, p.id))
            if cap_ok and _is_int(p.capability) and r.capability < p.capability:
                problems.append("%s: order: capability is below rung %d (%s)" % (label, pi, p.id))
        prev = (i, r)
        key = (r.model, r.runtime, _effort_key(r.effort))
        if key in seen_keys:
            problems.append("%s: identical to rung %d (same model, runtime and effort)"
                            % (label, seen_keys[key]))
        else:
            seen_keys[key] = i
        if pool.cloud and r.model not in settings.approved_paid_models:
            problems.append("%s: model %r is not approved in settings" % (label, r.model))
    return problems
