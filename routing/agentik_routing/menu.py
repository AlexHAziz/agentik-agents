"""Model menus: the rungs of a pool that may be used right now, as offered to Agentik.

A menu is what the orchestrator hands the executor for one bead or batch. It holds the pool's
rungs the guard allows (settings, approvals, toggles, pauses), in pool order, and for a cloud
pool only those whose cost fits the remaining monthly budget. The per-bead approval threshold is
not applied here: a bead is never quietly offered only cheaper models.
"""
import math
import types
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional, Tuple

from .guard import Guard
from .pools import PRICE_KEYS, Pool, Rung


@dataclass(frozen=True)
class MenuEntry:
    rung_id: str
    model: str
    provider: str
    runtime: str
    effort: Mapping[str, Any]
    capability: int
    cost: float
    prices: Optional[Mapping[str, float]]
    endpoint: Optional[str]


@dataclass(frozen=True)
class Menu:
    pool: str
    unit: str
    entries: Tuple[MenuEntry, ...]

    def entry(self, model: str) -> Optional[MenuEntry]:
        return next((e for e in self.entries if e.model == model), None)


def _entry(r: Rung, endpoint: Optional[str]) -> MenuEntry:
    prices = (types.MappingProxyType({k: r.prices[k] for k in PRICE_KEYS})
              if r.prices is not None else None)
    return MenuEntry(r.id, r.model, r.provider, r.runtime, types.MappingProxyType(dict(r.effort)),
                     r.capability, r.cost, prices, endpoint)


def build_menu(pool: Pool, guard: Guard, remaining_usd: Optional[float],
               endpoint_for: Callable[[Rung], Optional[str]]) -> Menu:
    """The allowed rungs of `pool`; for a cloud pool, only those costing at most
    `remaining_usd`, which is then required."""
    if pool.cloud:
        if isinstance(remaining_usd, bool) or not isinstance(remaining_usd, (int, float)) \
                or not math.isfinite(remaining_usd) or remaining_usd < 0:
            raise ValueError("a cloud menu needs the remaining budget as a finite number >= 0")
    entries = []
    for r in pool.rungs:
        if not guard.allows_rung(pool, r.id):
            continue
        if pool.cloud and r.cost > remaining_usd:
            continue
        entries.append(_entry(r, endpoint_for(r)))
    return Menu(pool.name, pool.unit, tuple(entries))
