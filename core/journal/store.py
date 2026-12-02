"""Durable local ownership and acceptance references for trusted supervisors."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import time


IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
DIGEST = re.compile(r"[0-9a-f]{64}")
TERMINAL = {"retired", "accepted"}
DDL = """
CREATE TABLE IF NOT EXISTS attempts (
    project TEXT NOT NULL, run_id TEXT NOT NULL, attempt_id TEXT NOT NULL,
    fence INTEGER NOT NULL, owner TEXT NOT NULL, status TEXT NOT NULL,
    reason TEXT, pid INTEGER, plan TEXT, cwd TEXT, cwd_dev INTEGER, cwd_ino INTEGER, output TEXT, effects TEXT,
    candidate_kind TEXT, candidate_id TEXT, candidate_sha256 TEXT, receipt_sha256 TEXT,
    updated REAL NOT NULL, PRIMARY KEY (project,run_id,attempt_id),
    UNIQUE(project,run_id,fence)
);
CREATE UNIQUE INDEX IF NOT EXISTS one_open ON attempts(project,run_id)
    WHERE status != 'retired';
CREATE TABLE IF NOT EXISTS events (
    project TEXT, run_id TEXT, attempt_id TEXT, seq INTEGER, digest TEXT NOT NULL,
    PRIMARY KEY(project,run_id,attempt_id,seq)
);
CREATE TABLE IF NOT EXISTS transitions (
    project TEXT, run_id TEXT, attempt_id TEXT, fence INTEGER, status TEXT,
    reason TEXT, at REAL
);
"""
PUBLIC = ("project", "run_id", "attempt_id", "fence", "owner", "status", "reason",
          "candidate_kind", "candidate_id", "candidate_sha256", "receipt_sha256", "plan", "pid")


def identifier(value):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise ValueError("invalid_identifier")
    return value


def sha256(value):
    if not isinstance(value, str) or not DIGEST.fullmatch(value):
        raise ValueError("invalid_digest")
    return value


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def public(row):
    return {key: row[key] for key in PUBLIC if row[key] is not None}


class Journal:
    def __init__(self, state, clock=time.time):
        root = Path(state)
        root.mkdir(mode=0o700, exist_ok=True)
        info = root.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) & 0o077):
            raise ValueError("private_state_required")
        self.root = root.resolve(strict=True)
        self.database = self.root / "supervisor.sqlite"
        self.clock = clock
        with self.transaction() as db:
            db.executescript(DDL)

    @contextmanager
    def transaction(self):
        db = sqlite3.connect(str(self.database), timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("PRAGMA fullfsync=ON")
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def latest(db, key):
        return db.execute("SELECT * FROM attempts WHERE project=? AND run_id=? "
                          "ORDER BY fence DESC LIMIT 1", key).fetchone()

    def current(self, db, project, run_id, attempt_id, fence):
        row = self.latest(db, (identifier(project), identifier(run_id)))
        if (row is None or row["attempt_id"] != identifier(attempt_id)
                or type(fence) is not int or row["fence"] != fence):
            raise ValueError("stale_fence")
        return row

    def status(self, project, run_id):
        with self.transaction() as db:
            row = self.latest(db, (identifier(project), identifier(run_id)))
            if row is None:
                raise ValueError("unknown_run")
            return public(row)

    def transition(self, db, row, status, reason=None, **fields):
        now = self.clock()
        fields.update(status=status, reason=reason, updated=now)
        key = (row["project"], row["run_id"], row["attempt_id"])
        db.execute("UPDATE attempts SET " + ", ".join(k + "=?" for k in fields)
                   + " WHERE project=? AND run_id=? AND attempt_id=?",
                   (*fields.values(), *key))
        db.execute("INSERT INTO transitions VALUES(?,?,?,?,?,?,?)",
                   (*key, row["fence"], status, reason, now))
        return public(self.latest(db, key[:2]))

    def claim(self, project, run_id, attempt_id, owner):
        key = (identifier(project), identifier(run_id))
        identifier(attempt_id)
        identifier(owner)
        with self.transaction() as db:
            old = self.latest(db, key)
            if old and old["attempt_id"] == attempt_id:
                if old["owner"] != owner:
                    raise ValueError("owner_mismatch")
                return public(old)
            if old and old["status"] != "retired":
                raise ValueError("run_owned")
            exists = db.execute("SELECT 1 FROM attempts WHERE project=? AND run_id=? "
                                "AND attempt_id=?", (*key, attempt_id)).fetchone()
            if exists:
                raise ValueError("attempt_reused")
            fence = old["fence"] + 1 if old else 1
            values = (*key, attempt_id, fence, owner, "intent", self.clock())
            db.execute("INSERT INTO attempts(project,run_id,attempt_id,fence,owner,status,updated) "
                       "VALUES(?,?,?,?,?,?,?)", values)
            return self.transition(db, self.latest(db, key), "intent")

    def cancel(self, **identity):
        with self.transaction() as db:
            row = self.current(db, **identity)
            status = row["status"]
            if status in TERMINAL or (status == "blocked" and row["reason"] == "cancelled"):
                return public(row)
            if status == "intent":
                return self.transition(db, row, "retired", "cancelled")
            return self.transition(db, row, "blocked", "cancelled")

    def event(self, seq, event, **identity):
        if type(seq) is not int or not 0 <= seq < 2**31:
            raise ValueError("invalid_sequence")
        if not isinstance(event, dict) or set(event) != {"type"} or event["type"] not in (
                "started", "progress", "handoff", "finished"):
            raise ValueError("invalid_event")
        digest = hashlib.sha256(canonical(event)).hexdigest()
        with self.transaction() as db:
            row = self.current(db, **identity)
            key = (row["project"], row["run_id"], row["attempt_id"], seq)
            seen = db.execute("SELECT digest FROM events WHERE project=? AND run_id=? "
                              "AND attempt_id=? AND seq=?", key).fetchone()
            if seen and digest == seen[0]:
                return public(row)
            if row["status"] in TERMINAL or row["status"] == "blocked":
                raise ValueError("attempt_fenced")
            if seen:
                return self.transition(db, row, "blocked", "conflicting_event")
            db.execute("INSERT INTO events VALUES(?,?,?,?,?)", (*key, digest))
            return public(row)

    def candidate(self, candidate_kind, candidate_id, candidate_sha256, **identity):
        sha256(candidate_sha256)
        if candidate_kind == "file":
            if candidate_id != candidate_sha256:
                raise ValueError("invalid_file_identity")
        elif candidate_kind == "git":
            if not isinstance(candidate_id, str) or not re.fullmatch(
                    r"(?:[0-9a-f]{40}|[0-9a-f]{64})", candidate_id):
                raise ValueError("invalid_git_identity")
        else:
            raise ValueError("invalid_candidate_kind")
        fields = dict(candidate_kind=candidate_kind, candidate_id=candidate_id,
                      candidate_sha256=candidate_sha256)
        with self.transaction() as db:
            row = self.current(db, **identity)
            if row["status"] in {"candidate", "verified", "accepted"}:
                if all(row[k] == v for k, v in fields.items()):
                    return public(row)
                raise ValueError("candidate_changed")
            if row["status"] not in {"running", "launching", "intent"}:
                raise ValueError("attempt_fenced")
            return self.transition(db, row, "candidate", **fields)

    def verified(self, proof, **identity):
        """Trusted caller supplies successful AG-06 release projection, never worker output."""
        if not isinstance(proof, dict) or proof.get("status") != "PASS":
            raise ValueError("unverified_candidate")
        for k in ("receipt_sha256", "policy_sha256", "verifier_sha256", "authorization_sha256"):
            sha256(proof.get(k))
        if not isinstance(proof.get("verifier"), str) or not proof["verifier"]:
            raise ValueError("missing_verifier")
        with self.transaction() as db:
            row = self.current(db, **identity)
            keys = ("project", "run_id", "attempt_id", "candidate_kind", "candidate_id",
                    "candidate_sha256")
            if any(row[k] is None or proof.get(k) != row[k] for k in keys):
                raise ValueError("receipt_scope_mismatch")
            if row["status"] in {"verified", "accepted"}:
                if proof["receipt_sha256"] == row["receipt_sha256"]:
                    return public(row)
                raise ValueError("different_receipt")
            if row["status"] != "candidate":
                raise ValueError("attempt_fenced")
            return self.transition(db, row, "verified", receipt_sha256=proof["receipt_sha256"])

    def publish(self, **identity):
        with self.transaction() as db:
            row = self.current(db, **identity)
            if row["status"] == "accepted":
                return public(row)
            if row["status"] != "verified":
                raise ValueError("no_current_verification")
            return self.transition(db, row, "accepted")
