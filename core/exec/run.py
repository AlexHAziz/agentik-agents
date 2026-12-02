"""Run one supervised v1 task. See contract/v1-draft/README.md."""
import argparse
import errno
import json
import os
from pathlib import Path
import re
import sys

from child import invoke
from events import read_candidate, unique_object


REGISTRY = {
    "fake": (sys.executable, "-I", "-B", str(Path(__file__).resolve().with_name("fake_worker.py"))),
}
FIELDS = {"schema_major", "adapter", "operation", "run_id", "attempt_id"}
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", re.ASCII)


def read_task(stream):
    raw = stream.read(4097)
    if len(raw) > 4096:
        raise ValueError("task_limit")
    try:
        task = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object)
    except (UnicodeError, ValueError, RecursionError):
        raise ValueError("invalid_task") from None
    if not isinstance(task, dict) or task.keys() != FIELDS:
        raise ValueError("invalid_task")
    if type(task["schema_major"]) is not int or task["schema_major"] != 1:
        raise ValueError("unsupported_version")
    if task["operation"] != "start":
        raise ValueError("unsupported_operation")
    if not isinstance(task["adapter"], str) or task["adapter"] not in REGISTRY:
        raise ValueError("unknown_adapter")
    for key in ("run_id", "attempt_id"):
        if not isinstance(task[key], str) or not IDENTIFIER.fullmatch(task[key]):
            raise ValueError("invalid_identifier")
    return task


def sync_dir(directory):
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    except OSError as exc:
        if exc.errno != errno.EINVAL:
            raise
    finally:
        os.close(fd)


def save_record(directory, record):
    scratch = directory / "attempt.tmp"
    with scratch.open("w", encoding="utf-8") as handle:
        json.dump(record, handle, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(scratch, directory / "attempt.json")
    sync_dir(directory)


def run(task, workspace, state):
    workspace = workspace.resolve(strict=True)
    state = state.resolve(strict=True)
    if not workspace.is_dir() or not state.is_dir():
        raise ValueError("invalid_root")
    if workspace == state or workspace in state.parents or state in workspace.parents:
        raise ValueError("overlapping_roots")
    inputs = workspace / "inputs"
    note = inputs / "note.txt"
    if (inputs.is_symlink() or not inputs.is_dir() or note.is_symlink()
            or not note.is_file() or note.stat().st_size > 1048576):
        raise ValueError("invalid_input")
    outputs = workspace / "outputs"
    if outputs.is_symlink():
        raise ValueError("invalid_output_root")
    outputs.mkdir(mode=0o700, exist_ok=True)
    control = state / task["run_id"]
    try:
        control.mkdir(mode=0o700)
    except FileExistsError:
        raise ValueError("run_already_claimed") from None
    sync_dir(state)
    record = dict(task, type="launch_intent")
    save_record(control, record)
    try:
        folder = outputs / task["run_id"]
        folder.mkdir(mode=0o700)  # Refuse all pre-existing output, including symlinks.
        output_dir = folder / task["attempt_id"]
        output_dir.mkdir(mode=0o700)
        envelope = dict(task, input_dir=str(inputs), output_dir=str(output_dir))
        payload = json.dumps(envelope).encode("utf-8") + b"\n"
        data = invoke(REGISTRY[task["adapter"]], payload, workspace)
        candidate = read_candidate(data, task["run_id"], task["attempt_id"], output_dir)
    except (OSError, ValueError) as exc:
        reason = str(exc) if isinstance(exc, ValueError) else "io_error"
        save_record(control, dict(record, type="error", reason=reason))
        raise ValueError(reason) from None
    result = dict(record, type="candidate_ready", candidate=candidate)
    save_record(control, result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", required=True, type=Path)
    parser.add_argument("--state", required=True, type=Path)
    args = parser.parse_args()
    try:
        result = run(read_task(sys.stdin.buffer), args.workspace, args.state)
    except (OSError, ValueError) as exc:
        reason = str(exc) if isinstance(exc, ValueError) else "io_error"
        print(json.dumps({"type": "error", "reason": reason}))
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
