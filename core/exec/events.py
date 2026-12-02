"""Parse the worker's bounded candidate event and measure its artifact."""
import hashlib
import json


def unique_object(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("duplicate_key")
        result[name] = value
    return result


def parse_event(raw, run_id, attempt_id):
    if len(raw) > 8192 or not raw.endswith(b"\n") or raw.count(b"\n") != 1:
        raise ValueError("invalid_event")
    try:
        event = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object)
    except (ValueError, RecursionError):
        raise ValueError("invalid_event") from None
    if not isinstance(event, dict) or set(event) != {"type", "run_id", "attempt_id", "path"}:
        raise ValueError("invalid_event")
    if event["type"] != "candidate_ready":
        raise ValueError("invalid_event")
    if event["run_id"] != run_id or event["attempt_id"] != attempt_id:
        raise ValueError("invalid_event")
    if not isinstance(event["path"], str):
        raise ValueError("invalid_event")
    return event["path"]


def artifact_ref(directory, name):
    parts = name.split("/")
    if "\\" in name or "\0" in name or any(part in ("", ".", "..") for part in parts):
        raise ValueError("invalid_artifact")
    path = directory
    try:
        name.encode("utf-8")
        if directory.resolve(strict=True) != directory:
            raise ValueError("invalid_artifact")
        for part in parts:
            path = path / part
            if path.is_symlink():
                raise ValueError("invalid_artifact")
        if not path.is_file():
            raise ValueError("invalid_artifact")
        with path.open("rb") as handle:
            data = handle.read(1048577)
        if len(data) > 1048576:
            raise ValueError("invalid_artifact")
    except (OSError, UnicodeError, RuntimeError):
        raise ValueError("invalid_artifact") from None
    return {
        "kind": "file",
        "path": name,
        "sha256": hashlib.sha256(data).hexdigest(),
        "bytes": len(data),
    }


def read_candidate(raw, run_id, attempt_id, directory):
    return artifact_ref(directory, parse_event(raw, run_id, attempt_id))
