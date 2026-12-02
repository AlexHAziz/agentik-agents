"""Run a declared set of project edits on the local model and publish one complete snapshot."""
import argparse
import http.client
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

from project_edit import MODEL, PORT, digest, execute, model_id, read_regular
from project_edit_common import MAX_OUTPUT, MAX_SOURCE, MAX_SPAN, MAX_TASK, anchor_from_task, apply_draft, decode_model_draft, unique_keys, valid_model_tag
from run import Blocked, IMAGE

MAX_BUNDLE = 1048576
CANDIDATE = "candidate.json"


def encoded(data):
    return (json.dumps(data, sort_keys=True, separators=(",", ":")) + "\n").encode()


def decode(raw):
    return json.loads(raw.decode("utf-8"), object_pairs_hook=unique_keys)


def load_inputs(source_bytes, task_bytes):
    bundle = decode(source_bytes)
    tasks = decode(task_bytes)
    if (not isinstance(bundle, dict) or set(bundle) != {"version","files"} or type(bundle["version"]) is not int
            or bundle["version"] != 1 or not isinstance(tasks, dict) or set(tasks) != {"files"}
            or not isinstance(bundle["files"], list) or not isinstance(tasks["files"], list)
            or not 2 <= len(bundle["files"]) <= 8 or len(tasks["files"]) != len(bundle["files"])):
        raise ValueError("invalid_bundle")
    members = {}
    for row in bundle["files"]:
        if not isinstance(row, dict) or set(row) != {"mode","path","content"}:
            raise ValueError("invalid_bundle_member")
        path, content = row["path"], row["content"]
        if (not isinstance(path, str) or len(path) > 500 or any(
                not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", part) or part in (".","..",".git")
                for part in path.split("/")) or row["mode"] not in ("100644","100755")
                or (content is not None and (not isinstance(content, str) or "\0" in content
                                             or len(content.encode()) > MAX_SOURCE))):
            raise ValueError("invalid_bundle_member")
        members[path] = row
    if (len({key.casefold() for key in members}) != len(bundle["files"])
            or list(members) != sorted(members) or encoded(bundle) != source_bytes):
        raise ValueError("noncanonical_source_bundle")
    instructions = {}
    for row in tasks["files"]:
        if (not isinstance(row, dict) or set(row) - {"path","task","draft","draft_model","draft_format"}
                or not isinstance(row.get("path"), str) or row["path"] not in members
                or row["path"] in instructions or not isinstance(row.get("task"), str)
                or not row["task"].strip() or "\0" in row["task"] or len(row["task"].encode()) > MAX_TASK
                or type(row.get("draft", False)) is not bool
                or ("draft_format" in row and (not row.get("draft") or row["draft_format"] not in ("json","fenced")))
                or ("draft_model" in row and (not row.get("draft") or not valid_model_tag(row["draft_model"])))):
            raise ValueError("invalid_bundle_task")
        anchor_from_task(members[row["path"]]["content"] or "", row["task"])
        instructions[row["path"]] = row
    return members, instructions


def task_context(name, instructions, members, completed):
    # Keep each model turn bounded. Always name all peers and include whole files when they fit.
    budget = 6000
    notes = []
    for path, member in members.items():
        if path == name:
            continue
        label = "staged" if path in completed else "baseline"
        text = completed.get(path, member["content"])
        notes.append(f"{path} ({label})")
        if text is not None and len(text.encode()) <= budget:
            notes.append(text)
            budget -= len(text.encode())
    return instructions + "\n\nTarget file: " + name + "\nOther declared files:\n" + "\n".join(notes)


def local_draft_digest(port, name):
    if not valid_model_tag(name):
        raise Blocked("invalid_local_draft_model")
    pin = model_id(port, name)
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=12)
    try:
        conn.request("POST", "/api/show", json.dumps({"model":name}).encode(), {"Content-Type":"application/json"})
        response = conn.getresponse()
        raw = response.read(MAX_BUNDLE+1)
        if response.status != 200 or len(raw) > MAX_BUNDLE:
            raise Blocked("local_model_info_unavailable")
        info = decode(raw)
        if info.get("remote_model") or info.get("remote_host") or not info.get("model_info"):
            raise Blocked("local_model_weights_unconfirmed")
        return pin
    finally:
        conn.close()


def request_draft(port, path, source, task, anchor, evidence, name, pin, draft_format="json"):
    if local_draft_digest(port, name) != pin:
        raise Blocked("draft_model_changed")
    purpose = "exact replacement for the selected span" if anchor else "entire new contents of the file"
    schema = {"type":"object", "properties":{"replacement":{"type":"string"}}, "required":["replacement"]}
    if draft_format == "fenced":
        framing = ("Return exactly one fenced source block. Place three backticks on the opening and closing "
                   "lines. Write the literal source between them, with its actual line breaks and original escapes. "
                   "No JSON, escaping for JSON, or surrounding prose.")
    else:
        framing = ("Return code in the JSON replacement string. Use real line breaks in the decoded string, "
                   "no Markdown or explanatory prose.")
    prompt = f"Write the {purpose} for {path}. {framing}\nTask:\n{task}\n\nOriginal file:\n{source}"
    payload = {"model":name, "messages":[{"role":"user","content":prompt}], "stream":False,
               "options":{"num_ctx":8192,"temperature":0,"num_predict":4096}}
    if draft_format == "json":
        payload["format"] = schema
    request = json.dumps(payload).encode()
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=160)
    start = time.monotonic()
    try:
        conn.request("POST", "/api/chat", request, {"Content-Type":"application/json"})
        response = conn.getresponse()
        raw = response.read(MAX_BUNDLE + 1)
        if response.status != 200 or len(raw) > MAX_BUNDLE:
            raise Blocked("local_draft_provider_error")
        data = decode(raw)
        if data["model"] != name or data.get("done") is not True or data.get("done_reason") == "length":
            raise Blocked("incomplete_local_draft")
        if local_draft_digest(port, name) != pin:
            raise Blocked("draft_model_changed")
        # Keep the provider's complete reply even when its source block fails decoding.
        publish(evidence, raw)
        draft = decode_model_draft(data["message"]["content"], path, draft_format)
        if len(draft.encode()) > (MAX_SPAN if anchor is not None else MAX_OUTPUT):
            raise Blocked("invalid_local_draft")
        log = {"role":"draft", "draft_format":draft_format, "model":name, "model_digest":pin, "status":200, "tool_calls":0, "draft_sha256":digest(draft.encode()),
               "request_sha256":digest(request), "response_sha256":digest(raw),
               "response_file":evidence.name, "milliseconds":round((time.monotonic()-start)*1000)}
        for key in ("prompt_eval_count","eval_count"):
            if type(data.get(key)) is int:
                log[key] = data[key]
        return draft, log
    finally:
        conn.close()


def run_member(member, spec, task, port, evidence, report, pins):
    original = member["content"] or ""
    selection = anchor_from_task(original, task)
    draft = None
    if spec.get("draft"):
        name = spec.get("draft_model", MODEL)
        draft, call = request_draft(port, member["path"], original, task, selection, evidence, name, pins[name],
                                    spec.get("draft_format", "json"))
        report["model_calls"].append(call)
        apply_draft(original, selection, draft)
    with tempfile.TemporaryDirectory(prefix="project-bundle-") as temp:
        root = Path(temp).resolve()
        staged = root/"input"
        work = root/"work"
        staged.mkdir()
        work.mkdir()
        files = {"source.ts":original, "task.md":task}
        if draft is not None:
            files["gpu-draft"] = draft
        for name, contents in files.items():
            (staged/name).write_bytes(contents.encode())
            (staged/name).chmod(0o444)
        return execute(work, staged, original, task, report, port, draft)


def make_candidate(members, instructions, port, evidence, report):
    completed = {}
    for index, (name, spec) in enumerate(instructions.items()):
        member = members[name]
        task = task_context(name, spec["task"], members, completed)
        original = member["content"]
        detail = {"path":name, "mode":member["mode"], "model_digest":report["model_digest"],
                  "source_sha256":None if original is None else digest(original.encode()),
                  "task_sha256":digest(spec["task"].encode()), "effective_task_sha256":digest(task.encode()),
                  "model_calls":[]}
        report["files"].append(detail)
        raw = run_member(member, spec, task, port, evidence/f"draft-{index:02d}.json", detail, report["draft_models"])
        if not raw or len(raw) > MAX_OUTPUT or (original is not None and raw == original.encode()):
            raise Blocked("unchanged_or_oversize_member")
        detail["candidate_sha256"] = digest(raw)
        report["model_calls"].extend(detail["model_calls"])
        completed[name] = raw.decode()
    report["files"].sort(key=lambda row:row["path"])
    candidate = encoded({"version":1,"files":[dict(row,content=completed[path]) for path,row in members.items()]})
    if len(candidate) > MAX_BUNDLE:
        raise Blocked("candidate_bundle_too_large")
    return candidate


def publish(path, raw):
    # Both names reside on the same filesystem. Observers see either no file or the entire result.
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
            tmp.chmod(0o400)
            os.link(tmp, path)
        finally:
            tmp.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("source", "task", "workspace", "evidence"):
        parser.add_argument("--"+key, type=Path, required=True)
    parser.add_argument("--port", type=int, default=PORT)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535 or args.workspace.is_symlink() or not args.workspace.is_dir():
        parser.error("invalid port or workspace")
    workspace = args.workspace.resolve(strict=True)
    evidence = args.evidence.parent.resolve(strict=True)/args.evidence.name
    if workspace == evidence or workspace in evidence.parents or any(workspace.iterdir()):
        parser.error("use an empty workspace and a separate new evidence path")
    try:
        evidence.mkdir(mode=0o700)
    except OSError:
        parser.error("evidence destination must be new")
    start = time.monotonic()
    report = {"status":"BLOCKED","image":IMAGE,"model":MODEL,"network":"none","model_route":"loopback-only",
              "model_calls":[],"files":[]}
    try:
        src = read_regular(args.source, MAX_BUNDLE)
        task = read_regular(args.task, MAX_BUNDLE)
        members, specs = load_inputs(src, task)
        report.update(source_sha256=digest(src), task_sha256=digest(task), model_digest=model_id(args.port))
        names = sorted({spec.get("draft_model", MODEL) for spec in specs.values() if spec.get("draft")})
        report["draft_models"] = {name:local_draft_digest(args.port, name) for name in names}
        candidate = make_candidate(members, specs, args.port, evidence, report)
        if read_regular(args.source, MAX_BUNDLE) != src or read_regular(args.task, MAX_BUNDLE) != task:
            raise Blocked("approved_inputs_changed")
        if any(workspace.iterdir()) or model_id(args.port) != report["model_digest"]:
            raise Blocked("workspace_or_model_changed")
        if any(local_draft_digest(args.port, name) != pin for name,pin in report["draft_models"].items()):
            raise Blocked("draft_model_changed")
        publish(evidence/CANDIDATE, candidate)
        report.update(status="CANDIDATE", openhands_sdk="1.65.0", tool_action="edit_bundle",
                      candidate={"path":CANDIDATE,"bytes":len(candidate),"sha256":digest(candidate)})
        report["elapsed_ms"] = round((time.monotonic()-start)*1000)
        publish(evidence/"run.json", encoded(report))
        publish(workspace/CANDIDATE, candidate)
    except (Blocked, OSError, ValueError, TypeError, KeyError, IndexError, AttributeError,
            http.client.HTTPException, subprocess.SubprocessError) as error:
        report["status"] = "BLOCKED"
        report["reason"] = str(error) if isinstance(error, Blocked) or str(error).isidentifier() else "invalid_input_or_runtime_error"
        report["elapsed_ms"] = round((time.monotonic()-start)*1000)
        if not (evidence/"run.json").exists():
            publish(evidence/"run.json", encoded(report))
    print(json.dumps(report,sort_keys=True))
    return 0 if report["status"] == "CANDIDATE" else 2


if __name__ == "__main__":
    sys.exit(main())
