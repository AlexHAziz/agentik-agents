"""Register a scoped project edit, dispatch the local worker, and accept an independent review."""
import argparse
import ctypes
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "release"))
sys.path.insert(0, str(REPO / "adapters/openhands"))
import rig
from project_edit_common import (MAX_SOURCE, MAX_TASK, MAX_OUTPUT, anchor_from_task,
                                 apply_draft, decode_model_draft, valid_model_tag)
from protocol import MAX_FILE, decode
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


def source_entry(repo, base, name, make_new=False, extensions=(".ts", ".tsx")):
    if not scoped.checker.COMMIT.fullmatch(base):
        raise ValueError("full_git_revision_required")
    if len(name) > 256 or not name.endswith(extensions) or any(
            not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", part) or part.endswith(".") or part.lower() == ".git"
            for part in name.split("/")):
        raise ValueError("invalid_source_path")
    git = scoped.checker.trusted_git
    if git(repo, "cat-file", "-t", base).strip() != b"commit":
        raise ValueError("invalid_base")
    row = git(repo, "ls-tree", "-z", base, "--", name)
    if make_new:
        if row:
            raise ValueError("new_path_already_exists")
        parent = name.rpartition("/")[0]
        if parent and not git(repo, "ls-tree", "-z", base, "--", parent).startswith(b"040000 tree "):
            raise ValueError("new_path_requires_tracked_parent_directory")
        # A case-sensitive Git tree can still target a case-insensitive worktree.
        siblings = git(repo, "ls-tree", "-z", "--name-only", base + ":" + parent if parent else base)
        if name.rsplit("/", 1)[-1].lower().encode() in {item.lower() for item in siblings.split(b"\0")}:
            raise ValueError("new_path_case_collision")
        return "100644", None
    meta, _, tracked = row.partition(b"\t")
    fields = meta.split()
    if len(fields) != 3 or fields[:2] not in ([b"100644", b"blob"], [b"100755", b"blob"]) or tracked != os.fsencode(name) + b"\0":
        raise ValueError("expected_regular_tracked_file")
    blob = fields[2].decode("ascii")
    if int(git(repo, "cat-file", "-s", blob)) > MAX_SOURCE:
        raise ValueError("source_too_large")
    return fields[0].decode("ascii"), git(repo, "cat-file", "blob", blob)


def bundle_inputs(repo, base, tracked, new, task):
    paths = sorted(tracked + new)
    if not 2 <= len(paths) <= 8 or len(set(name.lower() for name in paths)) != len(paths):
        raise ValueError("bundle_requires_distinct_paths")
    entries, scope = [], []
    for name in paths:
        mode, data = source_entry(repo, base, name, name in new, (".ts", ".tsx", ".sh"))
        content = data.decode() if data is not None else None
        if content is not None and "\0" in content:
            raise ValueError("expected_text_source")
        entries.append({"path": name, "mode": mode, "content": content})
        scope.append({"path": name, "mode": mode, "source_sha256": file_hash(data) if data is not None else None})
    tasks = decode(task)
    if not isinstance(tasks, dict) or set(tasks) != {"files"} or not isinstance(tasks["files"], list):
        raise ValueError("invalid_bundle_task")
    requested = []
    for entry in tasks["files"]:
        if (not isinstance(entry, dict) or set(entry) - {"path", "task", "draft", "draft_model", "draft_format"}
                or not isinstance(entry.get("path"), str) or not isinstance(entry.get("task"), str)
                or not entry["task"].strip() or "\0" in entry["task"] or len(entry["task"].encode()) > MAX_TASK
                or type(entry.get("draft", False)) is not bool
                or ("draft_format" in entry and (not entry.get("draft") or entry["draft_format"] not in ("json", "fenced")))
                or ("draft_model" in entry and (not entry.get("draft") or not valid_model_tag(entry["draft_model"])))):
            raise ValueError("invalid_bundle_task")
        requested.append(entry["path"])
    if sorted(requested) != paths:
        raise ValueError("bundle_task_scope_mismatch")
    source = scoped.encoded({"version": 1, "files": entries})
    if len(source) > MAX_FILE:
        raise ValueError("bundle_too_large")
    return source, {"files": scope}


def is_bundle(reg):
    return "files" in reg


def artifact(reg):
    return "candidate.json" if is_bundle(reg) else CANDIDATE


def source_name(reg):
    return "source-bundle.json" if is_bundle(reg) else "source.ts"


def review_location(root, path):
    review = operator_path(path)
    if root == review or root in review.parents or review.is_symlink():
        raise ValueError("review_must_be_outside_worker_state")
    scoped.private_directory(review.parent)
    return review


def check_registration(meta, reg):
    for file, key, limit in ((source_name(reg), "source_sha256", MAX_FILE if is_bundle(reg) else MAX_SOURCE),
                             ("task.md", "task_sha256", MAX_FILE if is_bundle(reg) else MAX_TASK),
                             ("verification-plan", "plan_sha256", MAX_REPORT)):
        if file_hash(contents(meta / file, limit)) != reg[key]:
            raise ValueError("changed_registered_input")


def register(args, journal, meta, area, epoch):
    repo = args.repo.resolve(strict=True)
    bundle = len(args.path) != 1 or bool(args.new_path)
    task = contents(args.task, MAX_FILE if bundle else MAX_TASK)
    if bundle:
        source, scope = bundle_inputs(repo, args.base, args.path, args.new_path, task)
    else:
        _, source = source_entry(repo, args.base, args.path[0])
        scope = {"path": args.path[0]}
    plan = contents(args.plan, MAX_REPORT)
    reviewer = identifier(args.reviewer)
    review = review_location(args.root, args.review_file)
    if not source or not task.strip() or not plan.strip():
        raise ValueError("empty_registered_input")
    reg = {"project": args.project, "run_id": args.run_id, "attempt_id": args.attempt_id,
           "epoch": epoch, "base": args.base, **scope,
           "source_sha256": file_hash(source), "task_sha256": file_hash(task),
           "plan_sha256": file_hash(plan), "reviewer": reviewer, "review_file": str(review)}
    current = journal.claim(args.project, args.run_id, args.attempt_id, owner=PROFILE)
    # Pin the grant before staging components. An identical retry completes any interrupted staging.
    scoped.immutable(meta / "registration.json", scoped.encoded(reg))
    scoped.immutable(meta / source_name(reg), source)
    scoped.immutable(meta / "task.md", task)
    scoped.immutable(meta / "verification-plan", plan)
    return {**reg, **current, "candidate_path": str(area / artifact(reg)), "metadata": str(meta)}


def bundle_hashes(raw, reg):
    proposed = decode(raw)
    if (not isinstance(proposed, dict) or set(proposed) != {"version", "files"}
            or type(proposed["version"]) is not int or proposed["version"] != 1
            or not isinstance(proposed["files"], list) or len(proposed["files"]) != len(reg["files"])
            or raw != scoped.encoded(proposed)):
        raise ValueError("invalid_candidate_bundle")
    hashes = {}
    for entry, grant in zip(proposed["files"], reg["files"]):
        if (not isinstance(entry, dict) or set(entry) != {"path", "mode", "content"}
                or entry["path"] != grant["path"] or entry["mode"] != grant["mode"]
                or not isinstance(entry["content"], str) or "\0" in entry["content"]):
            raise ValueError("candidate_bundle_scope_mismatch")
        data = entry["content"].encode()
        digest = file_hash(data)
        if len(data) > MAX_OUTPUT or digest == grant["source_sha256"] or (not data and grant["source_sha256"] is None):
            raise ValueError("invalid_or_unchanged_member")
        hashes[entry["path"]] = digest
    return hashes


def model_actions(calls):
    return (isinstance(calls, list) and bool(calls)
            and all(isinstance(call, dict) and call.get("status") == 200 for call in calls)
            and any(type(call.get("tool_calls")) is int and call["tool_calls"] > 0 for call in calls))


def verify_draft(meta, entry, index, instructions, original, draft_models):
    expected = f"draft-{index:02d}.json"
    drafts = [call for call in entry["model_calls"] if call.get("role") == "draft"]
    if len(drafts) != 1 or drafts[0].get("response_file") != expected:
        raise ValueError("missing_gpu_draft")
    model = instructions.get("draft_model", "llama3.2:3b")
    call = drafts[0]
    if (draft_models is not None or "draft_model" in instructions or "draft_format" in instructions
            or "model" in call or "model_digest" in call):
        digest = call.get("model_digest")
        if (call.get("model") != model or not isinstance(digest, str) or not scoped.checker.SHA256.fullmatch(digest)
                or not isinstance(draft_models, dict) or draft_models.get(model) != digest
                or (model == "llama3.2:3b" and entry["model_digest"] != digest)):
            raise ValueError("gpu_draft_model_mismatch")
    raw = contents(meta / "runtime" / expected, MAX_FILE)
    response = decode(raw)
    if (file_hash(raw) != drafts[0].get("response_sha256") or response["model"] != model
            or response["done"] is not True or response.get("done_reason") == "length"):
        raise ValueError("invalid_gpu_draft")
    draft_format = instructions.get("draft_format", "json")
    if call.get("draft_format", "json") != draft_format:
        raise ValueError("gpu_draft_format_mismatch")
    text = decode_model_draft(response["message"]["content"], entry["path"], draft_format)
    old = original or ""
    result = apply_draft(old, anchor_from_task(old, instructions["task"]), text)
    if file_hash(text.encode()) != drafts[0].get("draft_sha256") or file_hash(result.encode()) != entry["candidate_sha256"]:
        raise ValueError("gpu_draft_mismatch")


def bundle_evidence(meta, run, reg, hashes):
    members = run.get("files")
    if not isinstance(members, list) or len(members) != len(reg["files"]):
        raise ValueError("incomplete_model_evidence")
    tasks = {entry["path"]: (index, entry) for index, entry in
             enumerate(decode(contents(meta / "task.md", MAX_FILE))["files"])}
    sources = decode(contents(meta / source_name(reg), MAX_FILE))["files"]
    draft_models = run.get("draft_models")
    if draft_models is not None:
        expected = {spec.get("draft_model", "llama3.2:3b") for _, spec in tasks.values() if spec.get("draft")}
        if not isinstance(draft_models, dict) or set(draft_models) != expected:
            raise ValueError("draft_inventory_scope_mismatch")
    model_digest = run.get("model_digest")
    if not isinstance(model_digest, str) or not scoped.checker.SHA256.fullmatch(model_digest):
        raise ValueError("missing_local_model_digest")
    for member, grant, source in zip(members, reg["files"], sources):
        path = grant["path"]
        index, instructions = tasks[path]
        wanted = {**grant, "candidate_sha256": hashes[path], "task_sha256": file_hash(instructions["task"].encode()),
                  "openhands_sdk": "1.65.0", "model_digest": model_digest,
                  "tool_action": "apply_draft" if instructions.get("draft") else "replace_text"}
        if (not isinstance(member, dict) or any(member.get(key) != value for key, value in wanted.items())
                or not model_actions(member.get("model_calls"))
                or not any(call.get("role") == "tool" and type(call.get("tool_calls")) is int
                           and call["tool_calls"] > 0 and call.get("edit_check") == "valid_edit"
                           for call in member["model_calls"])):
            raise ValueError("unconfirmed_bundle_member")
        if instructions.get("draft"):
            verify_draft(meta, member, index, instructions, source["content"], draft_models)


def run_evidence(meta, reg, candidate, hashes):
    raw = contents(meta / "runtime" / "run.json", MAX_REPORT)
    run = decode(raw)
    checks = {"status": "CANDIDATE", "source_sha256": reg["source_sha256"], "task_sha256": reg["task_sha256"],
              "model": "llama3.2:3b", "openhands_sdk": "1.65.0", "tool_action": "edit_bundle" if is_bundle(reg) else "replace_text",
              "network": "none", "model_route": "loopback-only"}
    if not isinstance(run, dict) or any(run.get(key) != expected for key, expected in checks.items()):
        raise ValueError("unconfirmed_local_worker")
    reported = run.get("candidate")
    if not isinstance(reported, dict) or reported.get("path") != artifact(reg) or reported.get("sha256") != candidate:
        raise ValueError("runtime_candidate_mismatch")
    if is_bundle(reg):
        bundle_evidence(meta, run, reg, hashes)
    elif not model_actions(run.get("model_calls")):
        raise ValueError("missing_local_inference")
    if file_hash(contents(meta / "runtime" / artifact(reg), MAX_FILE if is_bundle(reg) else MAX_OUTPUT)) != candidate:
        raise ValueError("worker_snapshot_mismatch")
    return file_hash(raw)


def accept(args, journal, meta, area, reg, row, identity):
    if row["status"] not in ("candidate", "verified", "accepted"):
        raise ValueError("no_eligible_candidate")
    raw = contents(area / artifact(reg), MAX_FILE if is_bundle(reg) else MAX_OUTPUT)
    hashes = bundle_hashes(raw, reg) if is_bundle(reg) else None
    candidate = file_hash(raw)
    if candidate == reg["source_sha256"] or candidate != row["candidate_sha256"]:
        raise ValueError("changed_or_empty_edit")
    runtime_hash = run_evidence(meta, reg, candidate, hashes)
    archived = meta / "independent-review.json"
    review_source = archived if archived.exists() else review_location(args.root, Path(reg["review_file"]))
    review = contents(review_source, MAX_REPORT)
    report = decode(review)
    binding = {k: reg[k] for k in ("project", "run_id", "attempt_id", "reviewer", "base", "source_sha256", "plan_sha256")}
    if is_bundle(reg):
        binding.update(files=reg["files"], file_sha256=hashes)
    else:
        binding["path"] = reg["path"]
    binding.update(status="PASS", candidate_sha256=candidate)
    if not isinstance(report, dict) or any(report.get(k) != v for k, v in binding.items()):
        raise ValueError("independent_review_does_not_match")
    scoped.immutable(meta / "independent-review.json", review)
    rig.scope(args, "authorize", "--kind", "file", "--path", artifact(reg), "--expected-id", candidate)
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


def publish_directory(stage, destination):
    # Unlike POSIX rename, these no-replace operations preserve even an empty destination.
    libc = ctypes.CDLL(None, use_errno=True)
    src, dest = os.fsencode(stage), os.fsencode(destination)
    if sys.platform == "darwin":
        result = libc.renamex_np(src, dest, 4)  # RENAME_EXCL
    elif sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
        result = libc.renameat2(-100, src, -100, dest, 1)  # AT_FDCWD and RENAME_NOREPLACE
    else:
        raise ValueError("exclusive_directory_publish_unavailable")
    if result != 0:
        errno = ctypes.get_errno()
        raise OSError(errno, os.strerror(errno), destination)


def export(args, reg, row):
    if row["status"] != "accepted" or not is_bundle(reg):
        raise ValueError("accepted_bundle_required")
    digest = row["candidate_sha256"]
    source = scoped.state(args.root / "projects", args.project, args.run_id, args.attempt_id) / (digest + ".bin")
    raw = contents(source, MAX_FILE)
    if file_hash(raw) != digest:
        raise ValueError("accepted_snapshot_mismatch")
    hashes = bundle_hashes(raw, reg)
    destination = operator_path(args.directory)
    if args.root == destination or args.root in destination.parents:
        raise ValueError("export_outside_project_state")
    with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        stage = Path(temp) / "files"
        stage.mkdir(mode=0o700)
        for entry in decode(raw)["files"]:
            path = stage / entry["path"]
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as output:
                output.write(entry["content"].encode())
                os.fchmod(output.fileno(), int(entry["mode"], 8) & 0o777)
        publish_directory(stage, destination)
    return {**row, "directory": str(destination), "file_sha256": hashes}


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
                elif mode["mode"] != "managed" and args.op not in ("status", "export"):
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
            return {**reg, **row, "candidate_path": str(area / artifact(reg)), "metadata": str(meta)}
        if args.op == "export":
            return export(args, reg, row)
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
        argv = [sys.executable, "-B", str(WORKER.with_name("project_bundle.py") if is_bundle(reg) else WORKER),
                "--source", str(meta / source_name(reg)),
                "--task", str(meta / "task.md"), "--workspace", str(area), "--evidence", str(meta / "runtime")]
        request = {**ident, "argv": argv, "cwd": str(area), "output": artifact(reg),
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
    reg.add_argument("--path", action="append", default=[], help="tracked file to edit; repeat for a bundle")
    reg.add_argument("--new-path", action="append", default=[], help="absent file to create in a bundle")
    for name in ("base", "reviewer"):
        reg.add_argument("--" + name, required=True)
    out = subs.add_parser("export", help="write the accepted files and modes into one new directory")
    out.add_argument("--directory", required=True, type=Path)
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
