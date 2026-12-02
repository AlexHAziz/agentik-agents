"""Submit a pinned Relay queue row or land its independently verified Git candidate."""
import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "core/supervisor"))
from manage import request
from store import Journal, identifier


SCHEMA = """
CREATE TABLE IF NOT EXISTS managed_projects (
 project TEXT PRIMARY KEY, root TEXT UNIQUE NOT NULL, binary TEXT NOT NULL, binary_sha TEXT NOT NULL,
 receipts TEXT NOT NULL, token TEXT UNIQUE NOT NULL, mode TEXT NOT NULL, generation INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS managed_rows (
 project TEXT, generation INTEGER, rowid_text TEXT, run_id TEXT, attempt_id TEXT, fence INTEGER,
 base TEXT NOT NULL, queue_sha TEXT NOT NULL, stage TEXT NOT NULL, merged TEXT,
 PRIMARY KEY(project,generation,rowid_text));
"""


def digest(path):
    with Path(path).open("rb") as f:
        h = hashlib.sha256()
        for block in iter(lambda: f.read(65536), b""):
            h.update(block)
        return h.hexdigest()


@contextmanager
def exclusive(j, project):
    identifier(project)
    with (j.root / (project + ".queue-lock")).open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def relay(p, op, *args):
    if digest(p["binary"]) != p["binary_sha"]:
        raise ValueError("relay_binary_changed")
    proc = subprocess.run([p["binary"], "managed-row", op, p["token"], *args],
                          cwd=p["root"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    if proc.returncode:
        raise ValueError("relay_refused_" + op)
    return json.loads(proc.stdout)


def setup(j, project, root, binary, receipts):
    root = str(Path(root).resolve(strict=True))
    binary = str(Path(binary).resolve(strict=True))
    receipts = str(Path(receipts).resolve(strict=True))
    if not (Path(root) / ".git").is_dir():
        raise ValueError("main_worktree_required")
    token = hashlib.sha256(os.fsencode(j.root) + b"\0" + project.encode()).hexdigest()
    with j.transaction() as db:
        p = db.execute("SELECT * FROM managed_projects WHERE project=?", (project,)).fetchone()
        registration = (root, binary, digest(binary), receipts, token)
        if p is None:
            db.execute("INSERT INTO managed_projects VALUES(?,?,?,?,?,?,'enabling',1)",
                       (project, *registration))
        elif tuple(p[k] for k in ("root","binary","binary_sha","receipts","token")) != registration:
            raise ValueError("registration_changed")
        elif p["mode"] == "legacy":
            db.execute("UPDATE managed_projects SET mode='enabling',generation=generation+1 WHERE project=?",
                       (project,))
        elif p["mode"] == "restoring":
            raise ValueError("finish_rollback")
        p = db.execute("SELECT * FROM managed_projects WHERE project=?", (project,)).fetchone()
    relay(p, "enable")
    with j.transaction() as db:
        db.execute("UPDATE managed_projects SET mode='managed' WHERE project=?", (project,))
    return {"project": project, "mode": "managed", "generation": p["generation"]}


def lookup(db, p, row):
    return db.execute("SELECT * FROM managed_rows WHERE project=? AND generation=? AND rowid_text=?",
                      (p["project"], p["generation"], identifier(row))).fetchone()


def identity(r):
    return {key: r[key] for key in ("project", "run_id", "attempt_id", "fence")}


def submit(j, p, row):
    facts = relay(p, "inspect", identifier(row))
    with j.transaction() as db:
        prev = lookup(db, p, row)
        if prev and (prev["base"],prev["queue_sha"]) != (facts["base"],facts["queue_sha256"]):
            raise ValueError("stale_queue_submission")
    # A deterministic run ID allows crash replay between claim and insertion.
    key = f'{p["generation"]}:{row}'.encode()
    run = "relay-" + hashlib.sha256(key).hexdigest()[:40]
    claim = j.claim(p["project"], run, "attempt-1", "relay")
    with j.transaction() as db:
        db.execute("INSERT OR IGNORE INTO managed_rows VALUES(?,?,?,?,?,?,?,?,?,NULL)",
                   (p["project"],p["generation"],row,run,"attempt-1",claim["fence"],
                    facts["base"],facts["queue_sha256"],"queued"))
    return dict(claim, row=row, base=facts["base"])


def land(j, p, row, run_id, attempt_id, fence):
    with j.transaction() as db:
        r = lookup(db,p,row)
        if not r:
            raise ValueError("unknown_row")
        if (r["run_id"], r["attempt_id"], r["fence"]) != (run_id, attempt_id, fence) or type(fence) is not int:
            raise ValueError("stale_submission")
        if r["stage"] == "landed":
            return {"row":row,"merged":r["merged"],"status":"landed"}
        if r["stage"] == "landing":
            raise ValueError("uncertain_landing_requires_reconciliation")
        if r["stage"] != "queued":
            raise ValueError("row_fenced")
    ident = identity(r)
    proof_cmd = [sys.executable,"-I","-B",str(ROOT/"core/receipts/scoped.py"),"release",
                 "--root",p["receipts"],"--project",p["project"],
                 "--run-id",r["run_id"],"--attempt-id",r["attempt_id"]]
    proc = subprocess.run(proof_cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    if proc.returncode:
        raise ValueError("project_release_refused")
    proof = json.loads(proc.stdout)
    if proof["candidate_kind"] != "git":
        raise ValueError("git_candidate_required")
    # The worker's candidate must already be registered against this exact attempt.
    facts = relay(p, "inspect", row)
    if (facts["base"] != r["base"] or facts["head"] != proof["candidate_id"]
            or facts["queue_sha256"] != r["queue_sha"] or facts["merge"] != "merge-on-green"):
        raise ValueError("queue_or_revision_changed")
    j.verified(proof, **ident)
    j.publish(**ident)
    key = (p["project"],p["generation"],row)
    with j.transaction() as db:
        db.execute("UPDATE managed_rows SET stage='landing' WHERE project=? AND generation=? AND rowid_text=?",key)
    # If interrupted from here through the final transaction, leave a durable uncertain entry.
    result = relay(p,"land",row,r["base"],proof["candidate_id"],r["queue_sha"])
    with j.transaction() as db:
        db.execute("UPDATE managed_rows SET stage='landed',merged=? "
                   "WHERE project=? AND generation=? AND rowid_text=?", (result["merged"],*key))
    return dict(result, status="landed", receipt_sha256=proof["receipt_sha256"])


def reconcile(j, p, row):
    """Resolve an interrupted Git side effect by comparing the actual merge parents."""
    with j.transaction() as db:
        item = lookup(db, p, row)
        if not item or item["stage"] != "landing":
            raise ValueError("no_uncertain_landing")
        attempt = j.current(db, **identity(item))
    facts = relay(p, "inspect", row)  # includes the native account lock and the clean-root check
    tip = facts["base"]
    if tip == item["base"]:
        stage, merged = "fenced", None
    else:
        args = ["/usr/bin/git", "-C", p["root"], "rev-list", "--parents", "-n", "1", tip]
        parents = subprocess.check_output(args, stderr=subprocess.DEVNULL, text=True).split()
        if parents != [tip, item["base"], attempt["candidate_id"]]:
            raise ValueError("git_history_requires_operator_review")
        stage, merged = "landed", tip
    with j.transaction() as db:
        db.execute("UPDATE managed_rows SET stage=?,merged=? "
                   "WHERE project=? AND generation=? AND rowid_text=?",
                   (stage, merged, p["project"], p["generation"], row))
    return {"row":row,"status":stage,"merged":merged}


def rollback(j, p):
    with j.transaction() as db:
        db.execute("UPDATE managed_projects SET mode='restoring' WHERE project=?", (p["project"],))
        rows = db.execute("SELECT * FROM managed_rows WHERE project=? AND generation=?",
                          (p["project"],p["generation"])).fetchall()
    for r in rows:
        if r["stage"] == "landing":
            # The controller may have died while Relay was committing. Never launch or land again.
            # Restoring the legacy owner requires accounting for that Git side effect first.
            raise ValueError("uncertain_landing_requires_reconciliation")
        if r["stage"] != "landed":
            j.cancel(**identity(r))
    relay(p, "restore")
    with j.transaction() as db:
        db.execute("UPDATE managed_projects SET mode='legacy' WHERE project=?", (p["project"],))
        db.execute("UPDATE managed_rows SET stage='fenced' WHERE project=? AND generation=? "
                   "AND stage='queued'", (p["project"],p["generation"]))
    return {"project":p["project"],"mode":"legacy","generation":p["generation"]}


def dispatch(j, project, op, data):
    with exclusive(j,project):
        with j.transaction() as db:
            db.executescript(SCHEMA)
            p = db.execute("SELECT * FROM managed_projects WHERE project=?",(project,)).fetchone()
        if op == "enable":
            return setup(j,project,**data)
        if op == "status":
            return {"project":project,"mode":p["mode"] if p else "legacy",
                    "generation":p["generation"] if p else 0}
        if not p or p["mode"] not in {"managed","restoring"}:
            raise ValueError("legacy_owner")
        if op == "rollback":
            return rollback(j,p)
        if op == "reconcile":
            return reconcile(j,p,**data)
        if p["mode"] != "managed":
            raise ValueError("owner_transition_in_progress")
        return {"submit":submit,"land":land}[op](j,p,**data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("operation",choices=["enable","submit","land","status","rollback","reconcile"])
    args = parser.parse_args()
    try:
        result = dispatch(Journal(args.state),args.project,args.operation,request(sys.stdin.buffer))
        print(json.dumps(result))
        return 0
    except (OSError, TypeError, KeyError, sqlite3.Error, ValueError) as error:
        reason = str(error)
        print(json.dumps({"status":"BLOCKED","reason":reason if reason.isidentifier() else "invalid_request_or_state"}))
        return 2


if __name__ == "__main__":
    sys.exit(main())
