"""Pool curator skill: measured local costs, inventory suggestions, guarded pool-file writes.

Called by the factory through `skills.load_script("pool-curator", "curate")`. Nothing here
touches the network. Every write to a pool file goes through `Guard.check_pool_update`.
"""
import json
import os
import statistics
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import List, Mapping, Sequence

from agentik_routing.guard import Guard, Verdict
from agentik_routing.pools import Pool, load_pool, pool_to_json
from agentik_routing.records import OutcomeRecord
from agentik_routing.types import Suggestion


def measure_costs(pool: Pool, history: Sequence[OutcomeRecord], now_iso: str,
                  min_samples: int = 5, window: int = 20) -> Pool:
    """Re-cost each rung from the newest `window` non-infra attempts, if there are enough.

    A local pool is costed in wall seconds. A cloud pool is costed in dollars from each attempt's
    tokens and the rung's prices; attempts without tokens are skipped.

    `history` is oldest first, as `records.outcomes` returns it.
    """
    prices = {r.id: r.prices for r in pool.rungs}
    samples = {r.id: [] for r in pool.rungs}  # type: dict
    for o in history:
        if o.pool != pool.name:
            continue
        for a in o.attempts:
            if a.result == "infra" or a.rung_id not in samples:
                continue
            if not pool.cloud:
                samples[a.rung_id].append(a.wall_seconds)
            elif (a.tokens_in is not None and a.tokens_out is not None
                  and prices[a.rung_id]):
                p = prices[a.rung_id]
                pin, pout = p["input_usd_per_mtok"], p["output_usd_per_mtok"]
                if a.tokens_in > p.get("long_above_input_tokens", float("inf")):
                    pin, pout = p["long_input_usd_per_mtok"], p["long_output_usd_per_mtok"]
                samples[a.rung_id].append((a.tokens_in * pin + a.tokens_out * pout) / 1e6)
    rungs = []
    for r in pool.rungs:
        newest = samples[r.id][-window:] if window > 0 else []
        if len(newest) >= min_samples:
            if pool.cloud:
                cost = round(statistics.median(newest), 4)
                source = "measured: median usd per attempt (n=%d)" % len(newest)
            else:
                cost = round(statistics.median(newest), 1)
                source = "measured: median wall seconds per attempt (n=%d)" % len(newest)
            r = replace(r, cost=cost, cost_source=source, cost_updated_at=now_iso)
        rungs.append(r)
    return replace(pool, rungs=tuple(rungs))


def recost(path: Path, history: Sequence[OutcomeRecord], now_iso: str, guard: Guard,
           suggestions_path: Path) -> Verdict:
    """Measure the pool file's costs and write them if the guard accepts.

    A refusal (such as one measurement putting a rung out of order) leaves the file as it was and
    appends an `out_of_order` suggestion carrying the guard's reason, so the user hears of it.
    """
    path = Path(path)
    verdict = update_pool_file(path, measure_costs(load_pool(path), history, now_iso), guard)
    if not verdict.ok:
        append_suggestions(suggestions_path,
                           [Suggestion("out_of_order", "*", verdict.reason, now_iso)])
    return verdict


def inventory_report(pool: Pool, served: Mapping[str, Sequence[str]],
                     now_iso: str) -> List[Suggestion]:
    """Suggestions only: pool models no machine serves, and (local pools) served models in no rung."""
    machines = {}  # type: dict
    for machine, models in served.items():
        for m in models:
            machines.setdefault(m, set()).add(machine)
    out = []  # type: List[Suggestion]
    seen = set()
    for r in pool.rungs:
        if r.model not in machines and r.model not in seen:
            seen.add(r.model)
            out.append(Suggestion("missing", r.model,
                                  "in pool %s but no machine serves it" % pool.name, now_iso))
    if not pool.cloud:
        in_pool = {r.model for r in pool.rungs}
        for m in sorted(machines):
            if m not in in_pool:
                out.append(Suggestion("new_local_model", m,
                                      "served by %s but in no rung of pool %s"
                                      % (", ".join(sorted(machines[m])), pool.name), now_iso))
    return out


def update_pool_file(path: Path, new: Pool, guard: Guard) -> Verdict:
    """Write `new` to `path` only if the guard accepts it. OSError from reading `path` escapes."""
    path = Path(path)
    verdict = guard.check_pool_update(load_pool(path), new)
    if not verdict.ok:
        return verdict
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(pool_to_json(new), f, indent=2)
            f.write("\n")
        os.replace(tmp, str(path))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return verdict


def append_suggestions(path: Path, items: Sequence[Suggestion]) -> int:
    """Append JSON lines, skipping any (kind, model, detail) already present. Returns the count."""
    path = Path(path)
    known = set()
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                d = json.loads(line)
                known.add((d["kind"], d["model"], d["detail"]))
            except (ValueError, KeyError, TypeError):
                continue
    lines = []
    for s in items:
        key = (s.kind, s.model, s.detail)
        if key in known:
            continue
        known.add(key)
        lines.append(json.dumps({"kind": s.kind, "model": s.model, "detail": s.detail,
                                 "created_at": s.created_at}))
    if lines:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(str(path), "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    return len(lines)
