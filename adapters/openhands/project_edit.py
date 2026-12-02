"""Generate one edit to a project source file through OpenHands on the local GPU."""
import argparse
import base64
import hashlib
import http.client
import json
import os
from pathlib import Path
import secrets
import stat
import subprocess
import sys
import tempfile
import time

from project_edit_common import MAX_OUTPUT, MAX_SOURCE, MAX_TASK, anchor_from_task, apply_draft, replace_once
from run import Blocked, IMAGE, frames

MODEL = "llama3.2:3b"
PORT = 27342
WORKER = Path(__file__).resolve().with_name("project_edit_worker.py")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_regular(path, limit):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        meta = os.fstat(stream.fileno())
        if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1 or meta.st_size > limit:
            raise Blocked("invalid_input_or_artifact")
        data = stream.read(limit + 1)
        if not data or len(data) != meta.st_size:
            raise Blocked("invalid_input_or_artifact")
        return data


def model_id(port, name=MODEL):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=8)
    try:
        conn.request("GET", "/api/tags")
        response = conn.getresponse()
        data = response.read(131073)
        if response.status != 200 or len(data) > 131072:
            raise Blocked("local_model_inventory_unavailable")
        for model in json.loads(data)["models"]:
            if model["name"] == name:
                if model.get("remote_model") or model.get("remote_host"):
                    raise Blocked("remote_model_forbidden")
                value = model["digest"]
                if len(value) == 64 and all(ch in "0123456789abcdef" for ch in value):
                    return value
        raise Blocked("local_model_not_installed")
    finally:
        conn.close()


def inspect_proposal(source, calls, anchor=None, draft=None):
    if not isinstance(calls, list) or len(calls) != 1:
        return "expected_one_tool_call", None
    function = calls[0].get("function") if isinstance(calls[0], dict) else None
    tool = "replace_text" if draft is None else "apply_draft"
    if not isinstance(function, dict) or function.get("name") != tool:
        return "wrong_tool_or_wrapper", None
    args = function.get("arguments")
    try:
        if isinstance(args, str):
            args = json.loads(args)
    except ValueError:
        return "invalid_argument_json", None
    if not isinstance(args, dict):
        return "arguments_not_object", None
    if draft is not None:
        # The SDK executor ignores every argument. Replay the same fixed, model-authored draft.
        try:
            edited = apply_draft(source, anchor, draft)
        except (ValueError, UnicodeError) as error:
            return str(error), None
        baseline = source if anchor is None else anchor
        return "valid_edit", (digest(edited.encode()), {"old_sha256":digest(baseline.encode()),
                                                         "new_sha256":digest(draft.encode())})
    if anchor is None:
        if not isinstance(args.get("old"), str) or not isinstance(args.get("new"), str):
            return "missing_old_new_strings", None
        old, new = args["old"], args["new"]
    else:
        if not isinstance(args.get("replacement"), str):
            return "missing_replacement_string", None
        old, new = anchor, args["replacement"]
    try:
        edited = replace_once(source, old, new)
    except UnicodeError:
        return "invalid_unicode", None
    except ValueError as error:
        return str(error), None
    return "valid_edit", (digest(edited.encode()), {"old_sha256":digest(old.encode()), "new_sha256":digest(new.encode())})


def infer(encoded, port, source, task, report, proposals, draft=None):
    request = json.loads(base64.b64decode(encoded, validate=True))
    if request.get("model") != MODEL or not isinstance(request.get("messages"), list):
        raise Blocked("unexpected_profile")
    tool_name = "replace_text" if draft is None else "apply_draft"
    tool_list = request.get("tools")
    if (not isinstance(tool_list, list) or len(tool_list) != 1 or tool_list[0].get("type") != "function"
            or tool_list[0].get("function", {}).get("name") != tool_name):
        raise Blocked("unexpected_tools")
    content = []
    for message in request["messages"]:
        if message.get("role") != "user":
            continue
        body = message.get("content")
        if isinstance(body, str):
            content.append(body)
        elif isinstance(body, list):
            content.extend(part["text"] for part in body if isinstance(part, dict) and isinstance(part.get("text"), str))
    if not any(source in item and task in item and (draft is None or draft in item) for item in content):
        raise Blocked("approved_input_missing_from_model_request")
    fields = ("model", "messages", "tools", "tool_choice", "temperature", "max_tokens", "max_completion_tokens")
    payload = {key:request[key] for key in fields if key in request}
    payload["stream"] = False
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=55)
    start = time.monotonic()
    try:
        conn.request("POST", "/v1/chat/completions", json.dumps(payload).encode(),
                     {"Content-Type":"application/json"})
        response = conn.getresponse()
        data = response.read(1_000_001)
        if response.status != 200 or len(data) > 1_000_000:
            raise Blocked("local_provider_error")
        reply = json.loads(data)
        if reply.get("model") != MODEL:
            raise Blocked("wrong_local_model")
        calls = reply["choices"][0]["message"].get("tool_calls") or []
        classification, proposal = inspect_proposal(source, calls, anchor_from_task(source, task), draft)
        if proposal is not None:
            sha, edits = proposal
            proposals[sha] = edits
        usage = reply.get("usage", {})
        report["model_calls"].append({"role":"tool", "status":200, "tool_calls":len(calls), "edit_check":classification,
            "milliseconds":round((time.monotonic() - start) * 1000),
            **{key:usage[key] for key in ("prompt_tokens","completion_tokens") if type(usage.get(key)) is int}})
        return json.dumps({"status":200,"body":base64.b64encode(data).decode()}).encode() + b"\n"
    finally:
        conn.close()


def execute(workspace, staged, source, task, report, port, draft=None):
    name = "agentik-project-edit-" + secrets.token_hex(10)
    argv = ["docker","run","--rm","-i","--name",name,"--pull=never","--network=none",
            "--read-only","--cap-drop=ALL","--security-opt=no-new-privileges","--log-driver=none",
            "--pids-limit=128","--memory=2g","--cpus=2","--tmpfs","/tmp:rw,mode=1777,size=192m",
            "-e","HOME=/tmp","-e","XDG_CACHE_HOME=/tmp/cache","-e","OPENHANDS_SUPPRESS_BANNER=1",
            "-e","ALLOW_SHORT_CONTEXT_WINDOWS=1","-e","LITELLM_LOCAL_MODEL_COST_MAP=true",
            "-e","PYTHONDONTWRITEBYTECODE=1"]
    for path, target, suffix in ((WORKER.parent, "/worker", ",readonly"), (staged, "/input", ",readonly"),
                                 (workspace, "/work", "")):
        if "," in str(path):
            raise Blocked("invalid_mount_path")
        argv.extend(["--mount", f"type=bind,source={path},target={target}{suffix}"])
    argv.extend(["--entrypoint","python",IMAGE,"-u","/worker/project_edit_worker.py"])
    proposals = {}
    observed = False
    process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        for line in frames(process.stdout, time.monotonic() + 190):
            tag, _, value = line.partition(b" ")
            if tag == b"SDK" and value == b"1.65.0":
                report["openhands_sdk"] = "1.65.0"
            elif tag == b"MODEL":
                if not report.get("openhands_sdk") or sum(c.get("role") != "draft" for c in report["model_calls"]) >= 3:
                    raise Blocked("unexpected_model_request")
                answer = infer(value, port, source, task, report, proposals, draft)
                process.stdin.write(answer)
                process.stdin.flush()
            elif tag == b"EDIT" and value == b"observed":
                observed = True
            elif tag == b"ERROR":
                raise Blocked("sdk_failed_to_edit")
        if process.wait(timeout=15) or not observed:
            raise Blocked("incomplete_tool_run")
    finally:
        if process.poll() is None:
            stop = subprocess.run(["docker","rm","-f",name], capture_output=True, timeout=30)
            if stop.returncode and process.poll() is None:
                raise Blocked("container_stop_unconfirmed")
        process.wait(timeout=15)
        process.stdin.close()
        process.stdout.close()
    if sorted(p.name for p in workspace.iterdir()) != ["candidate.ts"]:
        raise Blocked("unexpected_file_set")
    data = read_regular(workspace / "candidate.ts", MAX_OUTPUT)
    sha = digest(data)
    if sha not in proposals or sha == report["source_sha256"]:
        raise Blocked("artifact_differs_from_model_tool_result")
    report["tool_action"] = "replace_text" if draft is None else "apply_draft"
    report["model_edit"] = proposals[sha]
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("source","task","workspace","evidence"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--port", type=int, default=PORT, help="Local SSH forward to the GPU Ollama instance.")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535 or args.workspace.is_symlink() or not args.workspace.is_dir():
        parser.error("invalid port or workspace")
    workspace = args.workspace.resolve(strict=True)
    evidence = args.evidence.parent.resolve(strict=True) / args.evidence.name
    if workspace == evidence or workspace in evidence.parents or any(workspace.iterdir()):
        parser.error("use an empty workspace and a separate new evidence path")
    try:
        evidence.mkdir(mode=0o700)
    except OSError:
        parser.error("evidence destination must be new")
    report = {"status":"BLOCKED","image":IMAGE,"model":MODEL,"network":"none",
              "model_route":"loopback-only","model_calls":[]}
    start = time.monotonic()
    try:
        src = read_regular(args.source, MAX_SOURCE)
        task = read_regular(args.task, MAX_TASK)
        try:
            selected = anchor_from_task(src.decode(), task.decode())
        except ValueError:
            raise Blocked("invalid_task_or_source") from None
        report.update(source_sha256=digest(src), task_sha256=digest(task), model_digest=model_id(args.port))
        if selected is not None:
            report["selection_sha256"] = digest(selected.encode())
        with tempfile.TemporaryDirectory(prefix="engagement-edit-input-") as temp:
            stage = Path(temp).resolve()
            stage.chmod(0o755)
            for basename, data in (("source.ts", src), ("task.md", task)):
                (stage/basename).write_bytes(data)
                (stage/basename).chmod(0o444)
            edited = execute(workspace, stage, src.decode(), task.decode(), report, args.port)
        if read_regular(args.source, MAX_SOURCE) != src or read_regular(args.task, MAX_TASK) != task:
            raise Blocked("approved_inputs_changed")
        with (evidence/"candidate.ts").open("xb") as output:
            output.write(edited)
        (evidence/"candidate.ts").chmod(0o400)
        report["candidate"] = {"path":"candidate.ts","bytes":len(edited),"sha256":digest(edited)}
        report["status"] = "CANDIDATE"
    except Blocked as error:
        report["reason"] = str(error)
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, http.client.HTTPException, subprocess.SubprocessError):
        report["reason"] = "invalid_input_or_runtime_error"
    report["elapsed_ms"] = round((time.monotonic() - start) * 1000)
    encoded = json.dumps(report, indent=2, sort_keys=True) + "\n"
    (evidence/"run.json").write_text(encoded)
    print(encoded, end="")
    return 0 if report["status"] == "CANDIDATE" else 2


if __name__ == "__main__":
    sys.exit(main())
