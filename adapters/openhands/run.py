"""Run the fixed synthetic OpenHands pilot through one local Ollama endpoint."""
import argparse
import base64
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import select
import stat
import subprocess
import sys
import tempfile
import time

IMAGE = "ghcr.io/openhands/agent-canvas@sha256:4c7c30abf4a3584665cdd6e5ddd4ceb10ec4604bcb81afc9c33da3df3f2132bb"
WORKER = Path(__file__).resolve().with_name("worker.py")
NAME = "rig-check.txt"
MAX_FRAME = 1_400_000


class Blocked(Exception):
    pass


def frames(stream, deadline):
    """Read bounded newline-terminated frames before the monotonic deadline."""
    pending = bytearray()
    while True:
        while b"\n" in pending:
            line, _, pending = pending.partition(b"\n")
            if len(line) > MAX_FRAME:
                raise Blocked("oversize_stream")
            yield bytes(line)
        if len(pending) > MAX_FRAME:
            raise Blocked("oversize_stream")
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not select.select([stream], [], [], remaining)[0]:
            raise Blocked("worker_timeout")
        data = os.read(stream.fileno(), 65536)
        if not data:
            return
        pending.extend(data)


def infer(encoded, port, model, report, marker, rules):
    request = json.loads(base64.b64decode(encoded, validate=True))
    if (request.get("model") != model or not isinstance(request.get("messages"), list)
            or any(t.get("type") != "function" or t["function"]["name"] != "write_line"
                   for t in request.get("tools", []))):
        raise Blocked("unexpected_profile")
    fields = ("model", "messages", "tools", "tool_choice", "temperature", "max_tokens", "max_completion_tokens")
    payload = {key: request[key] for key in fields if key in request}
    payload["stream"] = False
    raw = json.dumps(payload).encode()
    report["private_marker_observed"] |= marker.encode() in raw
    if rules:
        def text_parts(value):
            if isinstance(value, str):
                yield value
            elif isinstance(value, list):
                for part in value:
                    if isinstance(part, dict) and isinstance(part.get("text"), str):
                        yield part["text"]
        if not any(rules in text for message in payload["messages"] for text in text_parts(message.get("content"))):
            raise Blocked("rules_missing_from_model_frame")
        report["rules_observed_in_model_frame"] = True
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=45)
    start = time.monotonic()
    try:
        connection.request("POST", "/v1/chat/completions", raw, {"Content-Type": "application/json"})
        response = connection.getresponse()
        body = response.read(1_000_001)
        if response.status != 200 or len(body) > 1_000_000:
            raise Blocked("local_inference_rejected")
        result = json.loads(body)
        if result.get("model") != model:
            raise Blocked("model_identity")
        usage = result.get("usage", {})
        metrics = {name: usage[name] for name in ("prompt_tokens", "completion_tokens")
                   if type(usage.get(name)) is int}
        message = result["choices"][0]["message"]
        count = len(message.get("tool_calls") or [])
        report["model_calls"].append({
            "status": 200, "tool_calls": count,
            "milliseconds": round((time.monotonic() - start) * 1000), **metrics,
        })
        return json.dumps({"status": 200, "body": base64.b64encode(body).decode()}).encode() + b"\n"
    except (OSError, http.client.HTTPException):
        raise Blocked("local_inference_unavailable")
    finally:
        connection.close()


def file_bytes(workspace):
    if sorted(p.name for p in workspace.iterdir()) != [NAME]:
        raise Blocked("unexpected_file_set")
    fd = os.open(workspace / NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise Blocked("unsafe_artifact")
        data = source.read(65537)
        if not 0 < len(data) <= 65536:
            raise Blocked("artifact_size")
        return data


def execute(args, report, marker, rules, frozen_rules):
    worker = "agentik-pilot-" + secrets.token_hex(10)
    argv = [
        "docker", "run", "--rm", "-i", "--name", worker, "--pull=never", "--network=none",
        "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges", "--log-driver=none",
        "--pids-limit=128", "--memory=2g", "--cpus=2", "--tmpfs", "/tmp:rw,mode=1777,size=192m",
        "--mount", f"type=bind,source={WORKER.parent},target=/pilot,readonly",
        "--mount", f"type=bind,source={args.workspace},target=/work",
        "-e", "HOME=/tmp", "-e", "XDG_CACHE_HOME=/tmp/cache", "-e", "OPENHANDS_SUPPRESS_BANNER=1",
        "-e", "ALLOW_SHORT_CONTEXT_WINDOWS=1", "-e", "LITELLM_LOCAL_MODEL_COST_MAP=true",
        "-e", "PYTHONDONTWRITEBYTECODE=1",
    ]
    if rules:
        argv.extend(["--mount", f"type=bind,source={frozen_rules},target=/pilot-rules,readonly"])
    argv.extend(["--entrypoint", "python", IMAGE, "-u", "/pilot/worker.py"])
    process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    edit = False
    ended = False
    try:
        options = {"model": args.model, "marker": marker, "rules_sha256": report.get("rules_sha256")}
        process.stdin.write(json.dumps(options).encode() + b"\n")
        process.stdin.flush()
        for line in frames(process.stdout, time.monotonic() + 110):
            tag, _, value = line.partition(b" ")
            if tag == b"SDK" and value == b"1.65.0":
                report["openhands_sdk"] = "1.65.0"
            elif tag == b"MODEL":
                if report["model_calls"]:
                    raise Blocked("turn_budget")
                answer = infer(value, args.port, args.model, report, marker, rules)
                process.stdin.write(answer)
                process.stdin.flush()
            elif tag == b"EDIT" and value == b"observed":
                edit = True
                if args.interrupt_after_write:
                    break
                process.stdin.write(b"continue\n")
                process.stdin.flush()
            elif tag == b"TURN" and value == b"ended":
                ended = True
            elif tag == b"ERROR":
                raise Blocked("sdk_failure")
            # Other stdout can contain arbitrary private text. Discard all of it.
        if not args.interrupt_after_write and (process.wait(timeout=12) or not ended):
            raise Blocked("incomplete_turn")
        if not edit or not report["model_calls"] or not report.get("openhands_sdk"):
            raise Blocked("no_observed_edit")
    finally:
        # Destroy the task-owned container, including any paused tool, before reading output.
        if process.poll() is None:
            stop = subprocess.run(["docker", "rm", "-f", worker], capture_output=True, timeout=30)
            if stop.returncode and process.poll() is None:
                raise Blocked("stop_unconfirmed")
        process.wait(timeout=15)
        process.stdin.close()
        process.stdout.close()
    data = file_bytes(args.workspace)
    if marker.encode() in data or base64.b64encode(marker.encode()) in data:
        raise Blocked("private_data_in_artifact")
    report["tool_action"] = "write_line"
    report["candidate"] = {"path": NAME, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    if args.interrupt_after_write:
        report["reason"] = "interrupted_after_observed_write"
        return
    with (args.evidence / NAME).open("xb") as f:
        f.write(data)
    (args.evidence / NAME).chmod(0o400)
    report["status"] = "CANDIDATE"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--attempt-id", required=True)
    parser.add_argument("--port", type=int, default=27342)
    parser.add_argument("--model", default="llama3.2:3b")
    parser.add_argument("--rules", type=Path, help="Versioned UTF-8 rules file, limited to 8192 bytes.")
    parser.add_argument("--interrupt-after-write", action="store_true")
    args = parser.parse_args()
    if any(not re.fullmatch(r"[A-Za-z0-9_.:-]{1,96}", s) for s in (args.run_id, args.attempt_id)):
        parser.error("invalid identifier")
    if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,96}(?:/[A-Za-z0-9_.:-]{1,96})?", args.model):
        parser.error("invalid model identifier")
    if not 1 <= args.port <= 65535 or args.workspace.is_symlink() or not args.workspace.is_dir():
        parser.error("invalid port or workspace")
    args.workspace = args.workspace.resolve()
    args.evidence = args.evidence.absolute()
    if (args.workspace in args.evidence.resolve().parents or args.evidence.resolve() == args.workspace
            or "," in str(args.workspace) or any(args.workspace.iterdir())):
        parser.error("use an empty disposable workspace and a separate new evidence path")
    try:
        args.evidence.mkdir(mode=0o700)
    except OSError:
        parser.error("cannot create a new evidence directory")
    marker = "pilot-private-" + secrets.token_hex(12)
    report = {
        "status": "BLOCKED", "run_id": args.run_id, "attempt_id": args.attempt_id, "image": IMAGE,
        "model": args.model, "network": "none", "model_route": "loopback-only", "model_calls": [],
        "private_marker_observed": False, "marker_sha256": hashlib.sha256(marker.encode()).hexdigest(),
    }
    start = time.monotonic()
    try:
        rules = ""
        with tempfile.TemporaryDirectory(prefix="agentik-pilot-rules-") as temporary:
            # /private is the canonical macOS path used for Docker bind mounts.
            frozen_rules = Path(temporary).resolve() / "rules.txt"
            if args.rules:
                with args.rules.open("rb") as source:
                    rule_bytes = source.read(8193)
                if not 0 < len(rule_bytes) <= 8192:
                    raise Blocked("rules_size")
                rules = rule_bytes.decode("utf-8")
                frozen_rules.write_bytes(rule_bytes)
                frozen_rules.chmod(0o444)
                report["rules_sha256"] = hashlib.sha256(rule_bytes).hexdigest()
            execute(args, report, marker, rules, frozen_rules)
    except Blocked as error:
        report["reason"] = str(error)
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError, subprocess.SubprocessError):
        report["reason"] = "invalid_frame_or_runtime_error"
    report["elapsed_ms"] = round((time.monotonic()-start)*1000)
    raw = json.dumps(report, sort_keys=True, indent=2).encode() + b"\n"
    if marker.encode() in raw or base64.b64encode(marker.encode()) in raw:
        raise SystemExit("Refused to retain private data")
    (args.evidence / "run.json").write_bytes(raw)
    print(raw.decode(), end="")
    return 0 if report["status"] == "CANDIDATE" else 2


if __name__ == "__main__":
    sys.exit(main())
