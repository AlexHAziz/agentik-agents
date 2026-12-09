"""Decision types shared by the router, climber, scheduler and pool curator.

All are frozen dataclasses so a proposal cannot be changed after the guard has checked it.
"""
from dataclasses import dataclass
from typing import FrozenSet, Mapping, Optional, Tuple

TASK_CLASSES = ("bugfix", "feature", "refactor", "migration", "docs", "test", "unknown")


@dataclass(frozen=True)
class TaskInfo:
    title: str
    body: str
    files: Tuple[str, ...]
    run: Tuple[str, ...]


@dataclass(frozen=True)
class Assessment:
    difficulty: int
    task_class: str
    reason: str
    assessor: str  # "model" or "fallback"


@dataclass(frozen=True)
class ReviewEvent:
    kind: str  # failed_round, empty_diff, out_of_scope or rebase_conflict
    severities: Tuple[str, ...]
    difficulty: int


@dataclass(frozen=True)
class ClimbDecision:
    action: str  # stay, climb or stop
    steps: int
    reason: str


@dataclass(frozen=True)
class ReadyBead:
    bead_id: str
    model: str
    ready_since: float


@dataclass(frozen=True)
class MachineState:
    machine: str
    loaded_model: Optional[str]
    servable_models: FrozenSet[str]
    ready: Tuple[ReadyBead, ...]
    awaiting_review: Tuple[str, ...]
    limits: Mapping[str, int]
    now: float
    in_flight: Tuple[str, ...] = ()  # beads coding or under review on this machine right now


@dataclass(frozen=True)
class CodeWave:
    model: str
    bead_ids: Tuple[str, ...]


@dataclass(frozen=True)
class ReviewWave:
    bead_ids: Tuple[str, ...]


@dataclass(frozen=True)
class Swap:
    model: str


@dataclass(frozen=True)
class Idle:
    reason: str


@dataclass(frozen=True)
class Suggestion:
    kind: str
    model: str
    detail: str
    created_at: str
