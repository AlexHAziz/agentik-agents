#!/usr/bin/env python3
"""Public v1 example adapter. The conformance tool supplies disposable paths."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys


def main():
    task = json.load(sys.stdin)
    common = {k:task[k] for k in ("schema_major", "run_id", "attempt_id")}

    def emit(kind, name, **fields):
        print(json.dumps(dict(common, **{"class":kind, "type":name}, **fields)))

    if type(task.get("schema_major")) is not int or task["schema_major"] != 1:
        common["schema_major"] = 1
        emit("terminal", "error", reason="unsupported_version")
        return 1
    name, op = task["adapter"], task["operation"]
    if name == "broken":
        return 0
    if (name == "observer" and op != "observe") or (name != "observer" and op not in {"start", "handoff"}):
        emit("terminal", "error", reason="unsupported_operation")
        return 1
    if op in {"handoff", "observe"}:
        emit("terminal", "handoff" if op == "handoff" else "observed")
        return 0
    emit("advisory", "progress", stage="running")
    source = Path(task["input_dir"]) / "note.txt"
    if not source.is_file():
        emit("terminal", "error", reason="missing_input")
        return 1
    output = Path(task["output_dir"])
    data = source.read_bytes()
    if name == "git-example":
        dest = output / "checkout"
        dest.mkdir()
        env = {"PATH":os.defpath, "GIT_CONFIG_GLOBAL":os.devnull, "GIT_CONFIG_NOSYSTEM":"1"}
        def git(*args):
            return subprocess.check_output(["git", "-C", str(dest), *args], env=env, stderr=subprocess.DEVNULL)
        git("init", "--quiet")
        (dest / "note.txt").write_bytes(data)
        git("add", "note.txt")
        git("-c", "user.name=Example", "-c", "user.email=example@invalid", "commit", "-qm", "Copy the example note")
        value = {"kind":"git", "path":"checkout", "commit":git("rev-parse", "HEAD").decode().strip()}
    else:
        (output / "note.txt").write_bytes(data)
        value = {"kind":"file", "path":"note.txt", "sha256":hashlib.sha256(data).hexdigest()}
    emit("terminal", "candidate_ready", candidate=value)
    return 0


if __name__ == "__main__":
    sys.exit(main())
