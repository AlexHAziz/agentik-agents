"""Register one tracked project edit, dispatch the local worker, and accept an independent review."""
import argparse
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "release"))
sys.path.insert(0, str(REPO / "adapters/openhands"))
import rig
from project_edit_common import MAX_SOURCE, MAX_TASK, MAX_OUTPUT
from protocol import decode
from store import Journal, identifier
import scoped


CANDIDATE = "candidate.ts"
PROFILE = rig.PROJECT_EDIT_PROFILE
MAX_REPORT = 1024 * 1024
WORKER = REPO / "adapters" / "openhands" / "project_edit.py"


def operator_path(path):
    """Resolve macOS temporary-directory aliases while rejecting a symlink at the leaf."""
    return path.parent.resolve(strict=True) / path.name


def contents(path, limit):
    return scoped.checker.read_file(operator_path(path), limit)


def file_hash(data):
    return scoped.checker.sha(data)


def private_chain(root, *parts):
    for part in parts:
        root = scoped.private_directory(root / part)
    return root


def tracked_source(repo, base, name):
    if not scoped.checker.COMMIT.fullmatch(base):
        raise ValueError("full_git_revision_required")
    if not name.endswith((".ts", ".tsx")) or any(
            not re.fullmatch(r"[A-Za-z0-9._-]+", part) or part in (".", "..", ".git")
            for part in name.split("/")):
        raise ValueError("invalid_source_path")
    git = scoped.checker.trusted_git
    if git(repo, "cat-file", "-t", base).strip() != b"commit":
        raise ValueError("invalid_base")
    row = git(repo, "ls-tree", "-z", base, "--", name)
    meta, _, tracked = row.partition(b"\t")
    fields = meta.split()
    if len(fields) != 3 or fields[:2] not in ([b"100644", b"blob"], [b"100755", b"blob"]) or tracked != os.fsencode(name) + b"\0":
        raise ValueError("expected_regular_tracked_file")
    blob = fields[2].decode("ascii")
    if int(git(repo, "cat-file", "-s", blob)) > MAX_SOURCE:
        raise ValueError("source_too_large")
    return git(repo, "cat-file", "blob", blob)


def review_location(root, path):
    review = operator_path(path)
    if root == review or root in review.parents or review.is_symlink():
        raise ValueError("review_must_be_outside_worker_state")
    scoped.private_directory(review.parent)
    return review


def check_registration(meta, reg):
    for file, key, limit in (("source.ts", "source_sha256", MAX_SOURCE),
                             ("task.md", "task_sha256", MAX_TASK),
                             ("verification-plan", "plan_sha256", MAX_REPORT)):
        if file_hash(contents(meta / file, limit)) != reg[key]:
            raise ValueError("changed_registered_input")


def register(args, journal, meta, area, epoch):
    source = tracked_source(args.repo.resolve(strict=True), args.base, args.path)
    task = contents(args.task, MAX_TASK)
    plan = contents(args.plan, MAX_REPORT)
    reviewer = identifier(args.reviewer)
    review = review_location(args.root, args.review_file)
    if not source or not task.strip() or not plan.strip():
        raise ValueError("empty_registered_input")
    reg = {"project": args.project, "run_id": args.run_id, "attempt_id": args.attempt_id,
           "epoch": epoch, "base": args.base, "path": args.path,
           "source_sha256": file_hash(source), "task_sha256": file_hash(task),
           "plan_sha256": file_hash(plan), "reviewer": reviewer, "review_file": str(review)}
    current = journal.claim(args.project, args.run_id, args.attempt_id, owner=PROFILE)
    # Pin the grant before staging components. An identical retry completes any interrupted staging.
    scoped.immutable(meta / "registration.json", scoped.encoded(reg))
    scoped.immutable(meta / "source.ts", source)
    scoped.immutable(meta / "task.md", task)
    scoped.immutable(meta / "verification-plan", plan)
    return {**reg, **current, "candidate_path": str(area / CANDIDATE), "metadata": str(meta)}


def run_evidence(meta, reg, candidate):
    raw = contents(meta / "runtime" / "run.json", MAX_REPORT)
    run = decode(raw)
    checks = {"status": "CANDIDATE", "source_sha256": reg["source_sha256"], "task_sha256": reg["task_sha256"],
              "model": "llama3.2:3b", "openhands_sdk": "1.65.0", "tool_action": "replace_text",
              "network": "none", "model_route": "loopback-only"}
    if not isinstance(run, dict) or any(run.get(key) != expected for key, expected in checks.items()):
        raise ValueError("unconfirmed_local_worker")
    reported = run.get("candidate")
    if not isinstance(reported, dict) or reported.get("path") != CANDIDATE or reported.get("sha256") != candidate:
        raise ValueError("runtime_candidate_mismatch")
    calls = run.get("model_calls")
    if not isinstance(calls, list) or not calls or any(not isinstance(c, dict) or c.get("status") != 200 for c in calls):
        raise ValueError("missing_local_inference")
    if not any(type(c.get("tool_calls")) is int and c["tool_calls"] > 0 for c in calls):
        raise ValueError("no_model_tool_action")
    if file_hash(contents(meta / "runtime" / CANDIDATE, MAX_OUTPUT)) != candidate:
        raise ValueError("worker_snapshot_mismatch")
    return file_hash(raw)


def accept(args, journal, meta, area, reg, row, identity):
    if row["status"] not in ("candidate", "verified", "accepted"):
        raise ValueError("no_eligible_candidate")
    candidate = file_hash(contents(area / CANDIDATE, MAX_OUTPUT))
    if candidate == reg["source_sha256"] or candidate != row["candidate_sha256"]:
        raise ValueError("changed_or_empty_edit")
    runtime_hash = run_evidence(meta, reg, candidate)
    archived = meta / "independent-review.json"
    review_source = archived if archived.exists() else review_location(args.root, Path(reg["review_file"]))
    review = contents(review_source, MAX_REPORT)
    report = decode(review)
    binding = {k: reg[k] for k in ("project", "run_id", "attempt_id", "reviewer", "base", "path", "source_sha256", "plan_sha256")}
    binding.update(status="PASS", candidate_sha256=candidate)
    if not isinstance(report, dict) or any(report.get(k) != v for k, v in binding.items()):
        raise ValueError("independent_review_does_not_match")
    scoped.immutable(meta / "independent-review.json", review)
    rig.scope(args, "authorize", "--kind", "file", "--path", CANDIDATE, "--expected-id", candidate)
    rig.scope(args, "verify")
    proof = rig.scope(args, "release")
    journal.verified(proof=proof, **identity)
    accepted = {**binding, "task_sha256": reg["task_sha256"], "review_sha256": file_hash(review),
                "runtime_sha256": runtime_hash, "project_receipt_sha256": proof["receipt_sha256"],
                "registration_sha256": file_hash(scoped.encoded(reg)), "fence": identity["fence"]}
    scoped.immutable(meta / "acceptance.json", scoped.encoded(accepted))
    result = journal.publish(**identity)
    frozen = scoped.state(args.root / "projects", args.project, args.run_id, args.attempt_id) / (candidate + ".bin")
    return {**result, "acceptance": str(meta / "acceptance.json"), "snapshot": str(frozen)}


def operate(args):
    keys = [identifier(getattr(args, k)) for k in ("project", "run_id", "attempt_id")]
    root = scoped.private_directory(args.root)
    journal = Journal(root / "journal")
    with rig.lock(root, args.project):
        with journal.transaction() as db:
            rig.state_tables(db)
            if args.op == "register":
                saved = db.execute("SELECT form FROM registrations WHERE project=? AND adapter=?",
                                   (args.project, PROFILE)).fetchone()
                if saved is not None and saved["form"] != "project-task":
                    raise ValueError("conflicting_profile_registration")
            mode = db.execute("SELECT mode,epoch FROM projects WHERE project=?", (args.project,)).fetchone()
            if mode is None and args.op == "register":
                epoch = 1
            elif mode is None:
                raise ValueError("unknown_project")
            else:
                epoch = mode["epoch"]
                if mode["mode"] != "managed" and args.op == "register" and args.opt_in:
                    epoch += 1
                elif mode["mode"] != "managed" and args.op != "status":
                    raise ValueError("project_not_managed")
        if args.op == "register":
            rig.scope(args, "init")
        meta = private_chain(root, "project-tasks", *keys)
        area = private_chain(root / "projects" / "work", *keys)
        if args.op == "register":
            result = register(args, journal, meta, area, epoch)
            with journal.transaction() as db:
                if mode is None or mode["mode"] != "managed":
                    db.execute("INSERT INTO projects VALUES(?, 'managed', ?) ON CONFLICT(project) "
                               "DO UPDATE SET mode='managed', epoch=excluded.epoch", (args.project, epoch))
                db.execute("INSERT OR IGNORE INTO registrations VALUES(?,?,?,?)",
                           (args.project, PROFILE, "project-task", "{}"))
            return result
        reg = json.loads(contents(meta / "registration.json", 16384))
        row = journal.status(args.project, args.run_id)
        ident = rig.identity(args, row)
        if row["owner"] != PROFILE:
            raise ValueError("different_dispatch_owner")
        if args.op == "status":
            return {**reg, **row, "candidate_path": str(area / CANDIDATE), "metadata": str(meta)}
        if reg["epoch"] != epoch:
            raise ValueError("attempt_fenced")
        if args.op == "recover":
            if row["status"] == "verified":
                check_registration(meta, reg)
                return accept(args, journal, meta, area, reg, row, ident)
            # The runtime must have flushed its evidence before the output can be accepted.
            return rig.control(REPO / "core/supervisor/manage.py", "--state", journal.root, "recover", payload=ident)
        if args.op == "retire":
            if row["status"] in ("running", "launching", "accepted", "verified"):
                raise ValueError("attempt_requires_reconciliation")
            row = journal.cancel(**ident)
            if row["status"] == "blocked":
                return rig.control(REPO / "core/supervisor/manage.py", "--state", journal.root, "reconcile",
                                   payload={**ident, "disposition": "stopped_effects_accounted"})
            return row
        check_registration(meta, reg)
        if args.op == "accept":
            return accept(args, journal, meta, area, reg, row, ident)
        if row["status"] != "intent":
            return row
        argv = [sys.executable, "-B", str(WORKER), "--source", str(meta / "source.ts"),
                "--task", str(meta / "task.md"), "--workspace", str(area), "--evidence", str(meta / "runtime")]
        request = {**ident, "argv": argv, "cwd": str(area), "output": CANDIDATE,
                   "effects": "artifact_only", "env": {"PATH": "/usr/local/bin:/opt/homebrew/bin:" + os.defpath}}
    return rig.control(REPO / "core/supervisor/manage.py", "--state", journal.root, "launch", payload=request)


def main(argv=None):
    p = argparse.ArgumentParser(prog="rig.py project-task", description=__doc__)
    p.add_argument("--root", required=True, type=Path)
    for name in ("project", "run-id", "attempt-id"):
        p.add_argument("--" + name, required=True)
    subs = p.add_subparsers(dest="op", required=True)
    reg = subs.add_parser("register", help="opt in a new project and seal one task and review location")
    reg.add_argument("--opt-in", action="store_true", help="enable managed work in a previously observed or rolled-back project")
    for name in ("repo", "task", "plan", "review-file"):
        reg.add_argument("--" + name, required=True, type=Path)
    for name in ("base", "path", "reviewer"):
        reg.add_argument("--" + name, required=True)
    for op in ("dispatch", "status", "accept", "retire", "recover"):
        subs.add_parser(op)
    args = p.parse_args(argv)
    try:
        args.root = operator_path(args.root)
        result = operate(args)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, subprocess.SubprocessError) as exc:
        code = str(exc)
        result = {"status": "BLOCKED", "reason": code if code.isidentifier() else "invalid_task_or_state"}
        print(json.dumps(result, sort_keys=True))
        return 2
    print(json.dumps(result, sort_keys=True))
    return 2 if result["status"] in ("blocked", "retired") and args.op != "retire" else 0


if __name__ == "__main__":
    sys.exit(main())
