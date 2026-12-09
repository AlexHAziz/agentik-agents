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

RUNTIMES = ("opencode", "claude-code", "codex")
CLAUDE_LEVELS = ("low", "medium", "high", "max")
CODEX_EFFORTS = ("low", "medium", "high")
PROVIDERS = ("local", "anthropic", "openai", "codex")
KEYED_PROVIDERS = ("anthropic", "openai")
PRICE_KEYS = ("input_usd_per_mtok", "output_usd_per_mtok")
# Optional long-context prices: all three or none. Above the threshold (input tokens) a call is
# priced at the long prices. Pool files and the curator use them; the menu wire stays PRICE_KEYS.
LONG_PRICE_KEYS = ("long_above_input_tokens", "long_input_usd_per_mtok", "long_output_usd_per_mtok")
CLOUD_UNIT = "usd-per-attempt"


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
    provider: str = "local"
    prices: Optional[Mapping[str, float]] = None

    def __post_init__(self) -> None:
        # Read-only once built, so a skill script cannot change it after the guard has checked it.
        if isinstance(self.effort, Mapping):
            object.__setattr__(self, "effort", types.MappingProxyType(dict(self.effort)))
        if isinstance(self.prices, Mapping):
            object.__setattr__(self, "prices", types.MappingProxyType(dict(self.prices)))

    def _key(self) -> Tuple:
        prices = _effort_key(self.prices) if self.prices is not None else None
        return (self.id, self.model, self.runtime, _effort_key(self.effort), self.capability,
                self.cost, self.cost_source, self.cost_updated_at, self.provider, prices)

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
        prices = raw.get("prices")
        if prices is not None and not isinstance(prices, Mapping):
            raise PoolError("rung %d prices must be a JSON object" % i)
        rungs.append(Rung(raw["id"], raw["model"], raw["runtime"], dict(raw["effort"]),
                          raw["capability"], raw["cost"], raw["cost_source"],
                          raw["cost_updated_at"], raw.get("provider", "local"),
                          dict(prices) if prices is not None else None))
    return Pool(data["name"], data["unit"], data["cloud"], tuple(rungs))


def _rung_to_json(r: Rung) -> dict:
    d = {f: (dict(getattr(r, f)) if f == "effort" else getattr(r, f)) for f in _RUNG_FIELDS}
    if r.provider != "local":
        d["provider"] = r.provider
    if r.prices is not None:
        d["prices"] = dict(r.prices)
    return d


def pool_to_json(pool: Pool) -> dict:
    return {
        "name": pool.name,
        "unit": pool.unit,
        "cloud": pool.cloud,
        "rungs": [_rung_to_json(r) for r in pool.rungs],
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
    elif runtime == "codex":
        extra = sorted(keys - {"reasoning"})
        if extra:
            return ["%s: bad effort key %s for codex" % (label, ", ".join(extra))]
        if effort.get("reasoning") not in CODEX_EFFORTS:
            return ["%s: effort reasoning must be one of %s"
                    % (label, ", ".join(CODEX_EFFORTS))]
    return []


def _provider_problems(label: str, pool_cloud: Any, r: Rung) -> List[str]:
    p = r.provider
    if p not in PROVIDERS:
        return ["%s: unknown provider %r (want one of %s)" % (label, p, ", ".join(PROVIDERS))]
    problems = []  # type: List[str]
    if pool_cloud is not True and p != "local":
        problems.append("%s: a local pool may hold only local providers, not %r" % (label, p))
    if (p == "codex") != (r.runtime == "codex"):
        problems.append("%s: provider codex goes with runtime codex only" % label)
    if p not in KEYED_PROVIDERS and r.prices is not None:
        problems.append("%s: only anthropic and openai rungs carry prices" % label)
    if p in KEYED_PROVIDERS:
        if r.runtime != "opencode":
            problems.append("%s: provider %s needs runtime opencode" % (label, p))
        pr = r.prices
        if not isinstance(pr, Mapping):
            problems.append("%s: prices must be an object with %s" % (label, " and ".join(PRICE_KEYS)))
        else:
            keys = set(map(str, pr))
            allowed = set(PRICE_KEYS) | set(LONG_PRICE_KEYS)
            if not set(PRICE_KEYS) <= keys or keys - allowed:
                problems.append("%s: prices must hold exactly %s, plus optionally all of %s; "
                                "got %s" % (label, " and ".join(PRICE_KEYS),
                                            ", ".join(LONG_PRICE_KEYS), ", ".join(sorted(keys))))
            elif keys & set(LONG_PRICE_KEYS) and not set(LONG_PRICE_KEYS) <= keys:
                problems.append("%s: long-context prices need all of %s or none"
                                % (label, ", ".join(LONG_PRICE_KEYS)))
            else:
                bad = [k for k in keys if not (_is_num(pr[k]) and math.isfinite(pr[k])
                                               and pr[k] >= 0)]
                if "long_above_input_tokens" in keys:
                    t = pr["long_above_input_tokens"]
                    if type(t) is not int or t <= 0:
                        bad.append("long_above_input_tokens")
                if bad:
                    problems.append("%s: price values must be finite numbers >= 0 (and "
                                    "long_above_input_tokens a positive integer): %s"
                                    % (label, ", ".join(sorted(set(bad)))))
    return problems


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
    if pool.cloud is True and pool.unit != CLOUD_UNIT:
        problems.append("cloud pool unit must be %s" % CLOUD_UNIT)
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
        problems.extend(_provider_problems(label, pool.cloud, r))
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
    return problems
