"""Router skill: score a task's difficulty and pick the starting rung.

Called by the factory through `skills.load_script("router", "route")`.
"""
import json
import re
from typing import Callable, Optional

from agentik_routing.guard import Guard
from agentik_routing.pools import Pool, Rung
from agentik_routing.settings import Settings
from agentik_routing.types import TASK_CLASSES, Assessment, TaskInfo

BODY_LIMIT = 6000
RISKY_PATH = re.compile(r"(?i)(auth|secur|secret|crypt|migrat|permission)")
FENCE = re.compile(r"^\s*```[A-Za-z]*\s*\n(.*?)\n\s*```\s*$", re.S)


def fallback_assessment(task: TaskInfo) -> Assessment:
    risky = len(task.files) > 4 or any(RISKY_PATH.search(f) for f in task.files)
    return Assessment(4 if risky else 2, "unknown",
                      "fallback rule: %s" % ("wide or sensitive change" if risky else "small change"),
                      "fallback")


def _user_text(task: TaskInfo) -> str:
    parts = ["Title: " + task.title, "Body:", task.body[:BODY_LIMIT], "Files:"]
    parts += list(task.files)
    parts.append("Run commands:")
    parts += list(task.run)
    parts.append('Reply with JSON only: {"difficulty": 1-5, "class": "...", "reason": "..."}')
    return "\n".join(parts)


def _parse(text: str) -> Optional[Assessment]:
    m = FENCE.match(text)
    data = json.loads(m.group(1) if m else text.strip())
    if not isinstance(data, dict):
        return None
    d, c, r = data.get("difficulty"), data.get("class"), data.get("reason")
    if type(d) is not int or not 1 <= d <= 5:
        return None
    if not isinstance(c, str) or c not in TASK_CLASSES or not isinstance(r, str):
        return None
    return Assessment(d, c, r, "model")


def assess(task: TaskInfo, rubric: str,
           chat: Optional[Callable[[str, str], str]]) -> Assessment:
    if chat is None:
        return fallback_assessment(task)
    try:
        result = _parse(chat(rubric, _user_text(task)))
    except Exception:  # a failing or junk assessor costs accuracy, never blocks the bead
        result = None
    return result or fallback_assessment(task)


def pick_rung(pool: Pool, difficulty: int, usable: Callable[[Rung], bool]) -> Optional[Rung]:
    return Guard(Settings()).best_allowed(pool, difficulty, usable)
