"""Scheduler skill: what a machine does next, and each model's learned parallel limit.

Called by the factory through `skills.load_script("scheduler", "schedule")`. `plan_next` is
pure: it reads only its argument, and uses `state.now` for the time.
"""
import json
import os
import tempfile
from pathlib import Path
from typing import Dict, Mapping, Sequence, Union

from agentik_routing.guard import MAX_PARALLEL
from agentik_routing.records import WaveRecord
from agentik_routing.types import (CodeWave, Idle, MachineState, ReadyBead, ReviewWave,
                                   Swap)

DEFAULT_LIMIT = 2
STARVATION_SECONDS = 1800
LIMITS_FILE = "limits.json"
FULL_WAVES_TO_RAISE = 3

Action = Union[CodeWave, ReviewWave, Swap, Idle]


def _oldest_first(beads: Sequence[ReadyBead]) -> list:
    return sorted(beads, key=lambda b: (b.ready_since, b.bead_id))


def plan_next(state: MachineState) -> Action:
    if state.in_flight:
        return Idle("wave in flight")
    if state.awaiting_review:
        return ReviewWave(tuple(state.awaiting_review))
    elsewhere = [b for b in state.ready
                 if b.model != state.loaded_model and b.model in state.servable_models]
    starving = [b for b in elsewhere if state.now - b.ready_since >= STARVATION_SECONDS]
    if starving:
        return Swap(_oldest_first(starving)[0].model)
    loaded = _oldest_first([b for b in state.ready if b.model == state.loaded_model])
    if loaded:
        limit = max(1, state.limits.get(state.loaded_model, DEFAULT_LIMIT))
        return CodeWave(state.loaded_model, tuple(b.bead_id for b in loaded[:limit]))
    if elsewhere:
        by_model: Dict[str, list] = {}
        for b in elsewhere:
            by_model.setdefault(b.model, []).append(b)
        best = min(by_model, key=lambda m: (-len(by_model[m]),
                                            min(b.ready_since for b in by_model[m]), m))
        return Swap(best)
    return Idle("no ready bead on a servable model")


def adjust_limit(model: str, limit: int, recent: Sequence[WaveRecord]) -> int:
    waves = [w for w in recent if w.model == model and w.kind == "code"]
    if not waves:
        return limit
    if waves[0].errors > 0:
        return max(1, limit - 1)
    last = waves[:FULL_WAVES_TO_RAISE]
    if len(last) == FULL_WAVES_TO_RAISE and all(
            w.parallel == limit and w.errors == 0 and len(w.bead_ids) == limit for w in last):
        return min(limit + 1, MAX_PARALLEL)
    return limit


def _check(limits: object) -> Dict[str, int]:
    if not isinstance(limits, dict):
        raise ValueError("limits must be a JSON object of model to int")
    for model, n in limits.items():
        if not isinstance(model, str) or type(n) is not int or n < 1:
            raise ValueError("bad limit %r for %r: want an int >= 1" % (n, model))
    return dict(limits)


def load_limits(state_dir: Path) -> Dict[str, int]:
    path = Path(state_dir) / LIMITS_FILE
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    try:
        data = json.loads(text)
    except ValueError as e:
        raise ValueError("%s is not valid JSON: %s" % (path, e))
    return _check(data)


def save_limits(state_dir: Path, limits: Mapping[str, int]) -> None:
    data = _check(dict(limits))
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(state_dir), prefix=".limits-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(data, sort_keys=True, indent=2) + "\n")
        os.replace(tmp, str(state_dir / LIMITS_FILE))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
