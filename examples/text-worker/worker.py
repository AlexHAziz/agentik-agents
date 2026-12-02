#!/usr/bin/env python3
"""Produce a two-sentence brief from an assigned pair of source notes."""
import hashlib
import json
from pathlib import Path
import re
import sys


RULES = (
    b"# Pilot rules v1\n"
    b"Use only the assigned file. Keep the result concise and preserve the requested facts or code.\n"
)


def read_input(root, name):
    path = root / name
    if path.is_symlink():
        raise ValueError("symlink input")
    if not path.exists():
        raise FileNotFoundError(name)
    if not path.is_file():
        raise ValueError("expected a regular input file")
    with path.open("rb") as source:
        data = source.read(16_385)
    if len(data) > 16_384:
        raise ValueError("input too large")
    return data


def apply_rules(root, rules):
    if not isinstance(rules, dict) or rules.get("path") != "project-rules.md":
        raise ValueError("unsupported rules reference")
    data = read_input(root, rules["path"])
    if hashlib.sha256(data).hexdigest() != rules.get("sha256"):
        raise ValueError("rules digest mismatch")
    if data != RULES:
        raise ValueError("unknown project rules")
    # This profile implements these rules by reading notes.json alone for facts,
    # quoting one short source sentence per citation and adding no inference.


def write_brief(inputs, outputs):
    record = json.loads(read_input(inputs, "notes.json").decode("utf-8"))
    notes = record["notes"]
    if not isinstance(notes, list) or len(notes) != 2:
        raise ValueError("two source notes required")
    sentences = []
    identifiers = set()
    for note in notes:
        source = note["id"]
        sentence = note["text"]
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}", source) or source in identifiers:
            raise ValueError("invalid or duplicate source ID")
        if not re.fullmatch(r"[^.!?\[\]\r\n]{1,160}\.", sentence) or sentence.strip() != sentence:
            raise ValueError("one short sentence required")
        identifiers.add(source)
        sentences.append(f"{sentence[:-1]} [{source}].")
    data = (" ".join(sentences) + "\n").encode("utf-8")
    with (outputs / "brief.txt").open("xb") as candidate:
        candidate.write(data)
    return {"kind": "file", "path": "brief.txt", "sha256": hashlib.sha256(data).hexdigest()}


def main():
    raw = sys.stdin.buffer.read(4097)
    if len(raw) > 4096:
        return 1
    try:
        task = json.loads(raw.decode("utf-8"))
        identity = {"run_id": task["run_id"], "attempt_id": task["attempt_id"]}
    except (KeyError, ValueError, TypeError):
        return 1

    def terminal(event_type, **fields):
        event = {"schema_major": 1, "class": "terminal", "type": event_type, **identity, **fields}
        print(json.dumps(event))
        return int(event_type == "error")

    if type(task.get("schema_major")) is not int or task["schema_major"] != 1:
        return terminal("error", reason="unsupported_version")
    if task.get("adapter") != "text-worker":
        return terminal("error", reason="invalid_task")
    operation = task.get("operation")
    if operation not in ("start", "handoff"):
        return terminal("error", reason="unsupported_operation")
    try:
        inputs = Path(task["input_dir"])
        outputs = Path(task["output_dir"])
        if not inputs.is_absolute() or not outputs.is_absolute():
            raise ValueError("absolute workspace paths required")
        if "rules" in task:
            apply_rules(inputs, task["rules"])
        if operation == "handoff":
            return terminal("handoff")
        candidate = write_brief(inputs, outputs)
    except FileNotFoundError:
        return terminal("error", reason="missing_input")
    except (KeyError, ValueError, TypeError):
        return terminal("error", reason="invalid_task")
    except OSError:
        return terminal("error", reason="worker_failed")
    return terminal("candidate_ready", candidate=candidate)


if __name__ == "__main__":
    sys.exit(main())
