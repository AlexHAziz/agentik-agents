"""Qualify pinned OpenCode over ACP through the operator's loopback Ollama forward."""
import argparse
import base64
import hashlib
import http.client
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT / "adapters/openhands"))
from run import Blocked, IMAGE, frames


def local_infer(value, port, report):
    request = json.loads(base64.b64decode(value, validate=True))
    if request.get("model") != "llama3.2:3b" or not isinstance(request.get("messages"), list):
        raise Blocked("provider_profile_mismatch")
    if any(t.get("type") != "function" for t in request.get("tools", [])):
        raise Blocked("unsupported_tool")
    # Only this fixed endpoint receives the private provider request.
    allowed = ("model","messages","tools","tool_choice","stream","stream_options","temperature","stop","max_tokens")
    data = {k:request[k] for k in allowed if k in request}
    data["temperature"] = 0
    data["max_tokens"] = 384
    conn = http.client.HTTPConnection("127.0.0.1",port,timeout=55)
    try:
        start = time.monotonic()
        conn.request("POST","/v1/chat/completions",json.dumps(data),{"Content-Type":"application/json"})
        response = conn.getresponse()
        body = response.read(1_200_001)
        if response.status != 200 or len(body) > 1_200_000:
            raise Blocked("local_provider_error")
        content_type = response.getheader("Content-Type","").split(";")[0]
        if content_type not in {"application/json","text/event-stream"}:
            raise Blocked("unexpected_provider_content")
        report["model_calls"].append({"status":response.status,"milliseconds":round((time.monotonic()-start)*1000),
                                     "stream":bool(data.get("stream")),"tools":len(data.get("tools",[]))})
        return (json.dumps({"status":response.status,"content_type":content_type,
                            "body":base64.b64encode(body).decode()})+"\n").encode()
    finally:
        conn.close()


def qualify(args, report):
    root = Path(__file__).resolve().parent
    name = "agentik-acp-" + secrets.token_hex(8)
    argv = ["docker","run","--rm","-i","--name",name,"--pull=never","--network=none",
            "--log-driver=none","--read-only","--cap-drop=ALL","--security-opt=no-new-privileges",
            "--memory=3g","--cpus=2","--pids-limit=160","--tmpfs","/tmp:rw,exec,mode=1777,size=512m",
            "-e","HOME=/tmp","-e","XDG_CACHE_HOME=/tmp/cache","-e","XDG_CONFIG_HOME=/tmp/config",
            "-e","XDG_DATA_HOME=/tmp/data","-e","XDG_STATE_HOME=/tmp/state","-e","OPENHANDS_SUPPRESS_BANNER=1",
            "-e","LITELLM_LOCAL_MODEL_COST_MAP=true","-e","ACP_PROMPT_MAX_RETRIES=0",
            "-e","PYTHONDONTWRITEBYTECODE=1"]
    for source,target,writable in [(root,"/worker",False),(args.binary,"/runtime/opencode",False),
                                   (args.workspace,"/work",True),(args.rules,"/qualification/rules.md",False)]:
        if "," in str(source):
            raise ValueError("invalid mount")
        argv.extend(["--mount",f"type=bind,source={source.resolve()},target={target}" + ("" if writable else ",readonly")])
    argv.extend(["--entrypoint","python",IMAGE,"-u","/worker/worker.py"])
    proc = subprocess.Popen(argv,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
    result = None
    try:
        for line in frames(proc.stdout,time.monotonic()+170):
            tag,_,value = line.partition(b" ")
            if tag == b"SDK" and value == b"1.65.0":
                report["sdk"] = "1.65.0"
            elif tag == b"RUNTIME" and value == b"1.18.23":
                report["runtime"] = "OpenCode 1.18.23"
            elif tag == b"MODEL":
                if len(report["model_calls"]) >= 5 or not report.get("runtime"):
                    raise Blocked("model_budget_or_version")
                proc.stdin.write(local_infer(value,args.port,report))
                proc.stdin.flush()
            elif tag == b"ACTION" and value == b"observed":
                report["tool_actions"] += 1
            elif tag == b"RESULT":
                result = json.loads(value)
            elif tag == b"ERROR":
                if os.getenv("AGENTIK_PRIVATE_DEBUG") == "1":
                    print(value[:600],file=sys.stderr)
                raise Blocked("acp_runtime_failure")
        if proc.wait(timeout=10) or not report.get("sdk") or not report["model_calls"] or not report["tool_actions"]:
            raise Blocked("unqualified_live_turn")
    finally:
        if proc.poll() is None:
            subprocess.run(["docker","rm","-f",name],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                           timeout=25,check=True)
        proc.wait(timeout=15)
        proc.stdin.close()
        proc.stdout.close()
    from session import candidate
    actual = candidate(args.workspace,"result.py",tool_actions=report["tool_actions"],cancelled=False)
    if not actual or result != {"type":"candidate_ready","candidate":actual}:
        raise Blocked("candidate_missing_or_changed")
    snapshot = (args.workspace/"result.py").read_bytes()
    if hashlib.sha256(snapshot).hexdigest() != actual["sha256"]:
        raise Blocked("candidate_changed")
    with (args.evidence/"result.py").open("xb") as output:
        output.write(snapshot)
    (args.evidence/"result.py").chmod(0o400)
    return actual


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for k in ("workspace","evidence","binary","rules"):
        parser.add_argument("--"+k,type=Path,required=True)
    parser.add_argument("--port",type=int,default=27342)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535 or any(args.workspace.iterdir()) or args.workspace.is_symlink():
        parser.error("supply an empty private workspace and valid local port")
    if args.workspace.resolve() == args.evidence.resolve() or args.workspace.resolve() in args.evidence.resolve().parents:
        parser.error("keep evidence outside the workspace")
    args.evidence.mkdir(mode=0o700)
    report = {"status":"BLOCKED","model_calls":[],"tool_actions":0,"model":"llama3.2:3b",
              "network":"none","route":"fixed loopback SSH forward","image":IMAGE,
              "rules_sha256":hashlib.sha256(args.rules.read_bytes()).hexdigest()}
    start = time.monotonic()
    try:
        report["candidate"] = qualify(args,report)
        report["status"] = "CANDIDATE"
    except Blocked as error:
        report["reason"] = str(error)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        report["reason"] = "invalid_runtime_or_transport"
    report["elapsed_ms"] = round((time.monotonic()-start)*1000)
    (args.evidence/"report.json").write_text(json.dumps(report,indent=2)+"\n")
    print(json.dumps(report))
    return 0 if report["status"] == "CANDIDATE" else 2


if __name__ == "__main__":
    sys.exit(main())
