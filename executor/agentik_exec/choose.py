"""Choosing models from the menu: coder, reviewer and the difficulty assessment.

The executor picks only from `bead.menu`. It never downgrades to fit a cap: an over-cap pick is
returned with a `budget` failure so the runner can approve it later.
"""
from dataclasses import dataclass
from typing import Callable, Mapping, Optional, Sequence

from agentik_routing import skills
from agentik_routing.menu import MenuEntry
from agentik_routing.pools import KEYED_PROVIDERS, Pool, Rung
from agentik_routing.protocol import BeadWork, Failed
from agentik_routing.types import ReviewEvent, TaskInfo

_ROUTER = skills.load_script("router", "route")
_CLIMBER = skills.load_script("climber", "climb")
_RUBRIC = skills.evolvable_section(skills.read_skill("router"))

REVIEWER_MIN_CAPABILITY = 4
GIVE_UP_FAILURES = 2


@dataclass(frozen=True)
class Choice:
    entry: Optional[MenuEntry]
    difficulty: int
    failure: Optional[Failed]


def _failed(bead: BeadWork, kind: str, reason: str) -> Failed:
    return Failed(bead.id, bead.attempt, kind, reason)


def _no_model(bead: BeadWork) -> Choice:
    return Choice(None, 0, _failed(bead, "no_model", "the menu for this bead is empty"))


def _strongest(menu: Sequence[MenuEntry]) -> MenuEntry:
    return menu[-1]


def _capped(bead: BeadWork, entry: MenuEntry, difficulty: int) -> Choice:
    cap = bead.bead_cap_usd
    if entry.provider in KEYED_PROVIDERS and cap is not None and entry.cost > cap:
        reason = "picked %s at $%s, cap $%s" % (entry.model, entry.cost, cap)
        return Choice(entry, difficulty, _failed(bead, "budget", reason))
    return Choice(entry, difficulty, None)


def _task_info(bead: BeadWork) -> TaskInfo:
    ctx = bead.context
    title = bead.task.strip().splitlines()[0] if bead.task.strip() else ""
    return TaskInfo(title, bead.task, tuple(ctx.get("files") or ()), tuple(ctx.get("run") or ()))


def assess_bead(bead: BeadWork, chat: Optional[Callable[[str, str], str]]) -> int:
    """Difficulty 1-5. The router swallows chat errors and falls back, so this never fails."""
    return _ROUTER.assess(_task_info(bead), _RUBRIC, chat).difficulty


def _pool_from_menu(bead: BeadWork) -> Pool:
    # Built directly, not through pool_from_json/validate_pool: the menu was already cut by the
    # runner's guard, and the climber only reads order and ids. cloud=True just names the unit.
    rungs = tuple(Rung(e.rung_id, e.model, e.runtime, dict(e.effort), e.capability, e.cost,
                       "menu", None, e.provider, dict(e.prices) if e.prices else None)
                  for e in bead.menu)
    return Pool("menu", "usd-per-attempt", True, rungs)


def _first_capable(menu: Sequence[MenuEntry], need: int) -> MenuEntry:
    for e in menu:
        if e.capability >= need:
            return e
    return _strongest(menu)


def choose_coder(bead: BeadWork, difficulty: int) -> Choice:
    menu = bead.menu
    if not menu:
        return _no_model(bead)
    current = None
    if bead.kind == "fix" and bead.prior:
        current = next((e for e in menu if e.model == bead.prior[-1].model), None)
    if current is None:
        return _capped(bead, _first_capable(menu, difficulty), difficulty)
    if bead.prior[-1].outcome == "interrupted":
        # the last attempt never used a round, so its model was not judged: try it again
        return _capped(bead, current, difficulty)
    # spec choice 9: giving up belongs to the executor, because the climber has no stop today.
    # Only attempts that used a review round count; an interrupted attempt says nothing about the model.
    on_model = [p for p in bead.prior if p.model == current.model and p.outcome != "interrupted"]
    if (current is _strongest(menu) and len(on_model) >= GIVE_UP_FAILURES
            and all(p.outcome == "failed_round" for p in on_model[-GIVE_UP_FAILURES:])):
        return Choice(current, difficulty, _failed(
            bead, "give_up", "%s is the strongest model on the menu and failed twice" % current.model))
    findings = bead.context.get("findings") or ()
    # A parsed batch's context is frozen: each finding is a mapping proxy, not a dict.
    severities = tuple(str(f.get("severity", "")) for f in findings if isinstance(f, Mapping))
    pool = _pool_from_menu(bead)
    decision = _CLIMBER.decide(pool, current.rung_id, ReviewEvent("failed_round", severities, difficulty))
    rung = _CLIMBER.next_rung(pool, current.rung_id, decision)
    entry = next(e for e in menu if e.rung_id == rung.id)
    return _capped(bead, entry, difficulty)


def choose_reviewer(bead: BeadWork) -> Choice:
    if not bead.menu:
        return _no_model(bead)
    # spec choice 9: the reviewer may be the coder's own model. Reviews carry no difficulty.
    return _capped(bead, _first_capable(bead.menu, REVIEWER_MIN_CAPABILITY), 0)
