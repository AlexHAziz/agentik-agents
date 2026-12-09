"""Climber skill: after a failed review, stay on the same rung or climb the ladder.

Called by the factory through `skills.load_script("climber", "climb")`.
"""
from agentik_routing.pools import Pool, Rung
from agentik_routing.types import ClimbDecision, ReviewEvent

CLIMB_KINDS = ("failed_round", "empty_diff", "out_of_scope")
KINDS = CLIMB_KINDS + ("rebase_conflict",)


def decide(pool: Pool, current_rung_id: str, event: ReviewEvent) -> ClimbDecision:
    if event.kind not in KINDS:
        raise ValueError("unknown review event kind %r" % (event.kind,))
    if pool.index(current_rung_id) == len(pool.rungs) - 1:
        return ClimbDecision("stay", 0, "already on the top rung")
    if event.kind == "rebase_conflict":
        return ClimbDecision("stay", 0, "a rebase conflict is not a model failure")
    if (event.kind == "failed_round" and "critical" in event.severities
            and event.difficulty == 5):
        return ClimbDecision("climb", 2, "critical finding on a difficulty 5 task")
    return ClimbDecision("climb", 1, "%s: try the next rung" % event.kind)


def next_rung(pool: Pool, current_rung_id: str, decision: ClimbDecision) -> Rung:
    i = pool.index(current_rung_id)
    if decision.action == "climb":
        i = min(i + decision.steps, len(pool.rungs) - 1)
    return pool.rungs[i]
