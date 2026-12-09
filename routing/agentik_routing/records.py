"""Outcome and wave records: the data the learned router and the skills' self-improvement read.

Two tables, `routing_outcomes` and `routing_waves`, live in whatever SQLite file the caller
passes (the factory's own per-project file) and are created if missing. Nothing else in that
file is touched. Each call opens its own connection. An attempt is stored as a JSON list in field
order; rows written before a field existed are shorter and load with that field as None.
"""
import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .pools import Pool

TIMEOUT = 30
LOWER_FAILURES = ("failed_round", "synthetic")


@dataclass(frozen=True)
class AttemptRecord:
    rung_id: str
    result: str  # accepted | failed_round | synthetic | infra
    wall_seconds: float
    wave_id: Optional[str]
    tokens_in: Optional[int] = None
    tokens_out: Optional[int] = None
    usd: Optional[float] = None  # dollars charged for the attempt, when the caller knows them


@dataclass(frozen=True)
class OutcomeRecord:
    bead_id: str
    plan_digest: str
    pool: str
    task_class: str
    difficulty: int
    assessor: str
    inputs: Mapping[str, Any]
    attempts: Tuple[AttemptRecord, ...]
    climb_choices: Tuple[str, ...]
    total_cost: float
    label: str
    passing_rung: Optional[str]
    finished_at: str


@dataclass(frozen=True)
class WaveRecord:
    wave_id: str
    machine: str
    model: str
    kind: str  # code | review | explore
    bead_ids: Tuple[str, ...]
    parallel: int
    started_at: str
    ended_at: str
    beads_ok: int
    errors: int
    swap_seconds: Optional[float]


def label_for(pool: Pool, attempts: Sequence[AttemptRecord]) -> Tuple[str, Optional[str]]:
    """(label, passing_rung): "exact" when an attempt on the rung directly below the first
    accepted rung failed or was synthetic-rejected (so the cheapest passing rung is known),
    "at_most" when the first accepted rung is only an upper bound, "unknown" with no accept.
    Raises ValueError when an attempt names a rung the pool does not have."""
    index = [pool.index(a.rung_id) for a in attempts]
    for i, a in enumerate(attempts):
        if a.result == "accepted":
            exact = any(b.result in LOWER_FAILURES and index[j] == index[i] - 1
                        for j, b in enumerate(attempts))
            return ("exact" if exact else "at_most"), a.rung_id
    return "unknown", None


_SCHEMA = """
CREATE TABLE IF NOT EXISTS routing_outcomes (
    bead_id TEXT PRIMARY KEY, plan_digest TEXT NOT NULL, pool TEXT NOT NULL,
    task_class TEXT NOT NULL, difficulty INTEGER NOT NULL, assessor TEXT NOT NULL,
    inputs TEXT NOT NULL, attempts TEXT NOT NULL, climb_choices TEXT NOT NULL,
    total_cost REAL NOT NULL, label TEXT NOT NULL, passing_rung TEXT,
    finished_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS routing_waves (
    wave_id TEXT PRIMARY KEY, machine TEXT NOT NULL, model TEXT NOT NULL, kind TEXT NOT NULL,
    bead_ids TEXT NOT NULL, parallel INTEGER NOT NULL, started_at TEXT NOT NULL,
    ended_at TEXT NOT NULL, beads_ok INTEGER NOT NULL, errors INTEGER NOT NULL,
    swap_seconds REAL);
"""


def _connect(db: Path) -> sqlite3.Connection:
    con = sqlite3.connect(str(db), timeout=TIMEOUT)
    con.executescript(_SCHEMA)
    return con


def write_outcome(db: Path, rec: OutcomeRecord) -> None:
    attempts = [[a.rung_id, a.result, a.wall_seconds, a.wave_id, a.tokens_in, a.tokens_out,
                 a.usd] for a in rec.attempts]
    row = (rec.bead_id, rec.plan_digest, rec.pool, rec.task_class, rec.difficulty, rec.assessor,
           json.dumps(dict(rec.inputs)), json.dumps(attempts), json.dumps(list(rec.climb_choices)),
           rec.total_cost, rec.label, rec.passing_rung, rec.finished_at)
    with closing(_connect(db)) as con, con:
        con.execute("INSERT OR REPLACE INTO routing_outcomes VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    row)


def outcomes(db: Path, since: Optional[str] = None) -> List[OutcomeRecord]:
    sql = "SELECT * FROM routing_outcomes"
    args = ()  # type: Tuple[Any, ...]
    if since is not None:
        sql += " WHERE finished_at >= ?"
        args = (since,)
    sql += " ORDER BY finished_at, bead_id"
    with closing(_connect(db)) as con:
        rows = con.execute(sql, args).fetchall()
    return [OutcomeRecord(r[0], r[1], r[2], r[3], r[4], r[5], json.loads(r[6]),
                          tuple(AttemptRecord(*a) for a in json.loads(r[7])),
                          tuple(json.loads(r[8])), r[9], r[10], r[11], r[12]) for r in rows]


def write_wave(db: Path, rec: WaveRecord) -> None:
    row = (rec.wave_id, rec.machine, rec.model, rec.kind, json.dumps(list(rec.bead_ids)),
           rec.parallel, rec.started_at, rec.ended_at, rec.beads_ok, rec.errors,
           rec.swap_seconds)
    with closing(_connect(db)) as con, con:
        con.execute("INSERT OR REPLACE INTO routing_waves VALUES (?,?,?,?,?,?,?,?,?,?,?)", row)


def waves(db: Path, model: Optional[str] = None, kind: Optional[str] = None) -> List[WaveRecord]:
    where, args = [], []  # type: List[str], List[Any]
    for col, val in (("model", model), ("kind", kind)):
        if val is not None:
            where.append("%s = ?" % col)
            args.append(val)
    sql = "SELECT * FROM routing_waves"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY started_at DESC, wave_id DESC"
    with closing(_connect(db)) as con:
        rows = con.execute(sql, args).fetchall()
    return [WaveRecord(r[0], r[1], r[2], r[3], tuple(json.loads(r[4])), r[5], r[6], r[7],
                       r[8], r[9], r[10]) for r in rows]


def summary(db: Path, since: Optional[str] = None,
            pool: Optional[str] = None) -> Dict[str, float]:
    """Outcome count, first-attempt accept rate and mean cost, over one pool when `pool` is given.

    Costs of different pools have different units, so without `pool` the outcomes must all come
    from one pool (ValueError otherwise). Leading `infra` attempts are not the model's, so the
    first attempt is the first non-infra one; a bead with only infra attempts is left out of
    the rate.
    """
    recs = [r for r in outcomes(db, since) if pool is None or r.pool == pool]
    if len({r.pool for r in recs}) > 1:
        raise ValueError("summary needs pool= when outcomes span pools")
    if not recs:
        return {"outcomes": 0, "first_attempt_accept_rate": 0.0, "mean_cost": 0.0}
    firsts = [next((a for a in r.attempts if a.result != "infra"), None) for r in recs]
    judged = [a for a in firsts if a is not None]
    rate = sum(1 for a in judged if a.result == "accepted") / len(judged) if judged else 0.0
    return {"outcomes": len(recs), "first_attempt_accept_rate": rate,
            "mean_cost": sum(r.total_cost for r in recs) / len(recs)}
