#!/usr/bin/python3
"""A fake `codex`: does what FAKE_CODEX_PLAN (a JSON file) says, in the current directory.

Plan keys (all optional): edits {path: text}, message str (the last agent message; a list is
emitted in order, one reply per invocation counted in FAKE_CODEX_RECORD.count), error str (a
JSON error event, then exit 1), exit_code int, sleep seconds, print_env NAME (echoed inside an
agent message). argv and env are recorded as JSON to FAKE_CODEX_RECORD.

Event shape on stdout, one JSON object per line (pinned only against this fake; P4 checks it
against the real CLI):
    {"type": "thread.started", "thread_id": "fake-thread"}
    {"type": "item.completed", "item": {"id": "item_0", "type": "agent_message", "text": "..."}}
    {"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}}
error:
    {"type": "error", "message": "..."}
    {"type": "turn.failed", "error": {"message": "..."}}
"""
import json
import os
import sys
import time


def emit(obj):
    print(json.dumps(obj), flush=True)


def main():
    plan = json.load(open(os.environ["FAKE_CODEX_PLAN"]))
    rec = os.environ.get("FAKE_CODEX_RECORD")
    count = 0
    if rec:
        if os.path.exists(rec):
            count = json.load(open(rec)).get("count", 0)
        with open(rec, "w") as fh:
            json.dump({"argv": sys.argv, "env": dict(os.environ), "cwd": os.getcwd(),
                       "count": count + 1}, fh)
    emit({"type": "thread.started", "thread_id": "fake-thread"})
    if plan.get("sleep"):
        time.sleep(plan["sleep"])
    for path, text in sorted((plan.get("edits") or {}).items()):
        d = os.path.dirname(path)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(path, "w") as fh:
            fh.write(text)
    if plan.get("print_env"):
        emit({"type": "item.completed", "item": {
            "id": "item_env", "type": "agent_message",
            "text": os.environ.get(plan["print_env"], "")}})
    if plan.get("error"):
        emit({"type": "error", "message": plan["error"]})
        emit({"type": "turn.failed", "error": {"message": plan["error"]}})
        sys.exit(1)
    msgs = plan.get("message")
    if isinstance(msgs, str):
        msgs = [msgs]
    if msgs:
        emit({"type": "item.completed", "item": {
            "id": "item_0", "type": "agent_message", "text": msgs[min(count, len(msgs) - 1)]}})
    emit({"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}})
    sys.exit(int(plan.get("exit_code", 0)))


main()
