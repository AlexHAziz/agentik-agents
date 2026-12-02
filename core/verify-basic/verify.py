"""Verify the supervised fake worker's artifact against a trusted expected digest."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys


ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", re.ASCII)
DIGEST = re.compile(r"[0-9a-f]{64}", re.ASCII)
LIMIT = 1048576


def candidate_record(data, run_id, attempt_id):
    expected = {
        "schema_major": 1, "adapter": "fake", "operation": "start", "type": "candidate_ready",
        "run_id": run_id, "attempt_id": attempt_id,
    }
    if not isinstance(data, dict) or data.keys() != expected.keys() | {"candidate"}:
        raise ValueError("invalid_attempt")
    if type(data["schema_major"]) is not int or any(data[k] != v for k, v in expected.items()):
        raise ValueError("invalid_attempt")
    candidate = data["candidate"]
    if not isinstance(candidate, dict) or candidate.keys() != {"kind", "path", "sha256", "bytes"}:
        raise ValueError("invalid_candidate")
    if candidate["kind"] != "file" or candidate["path"] != "result.txt":
        raise ValueError("invalid_candidate")
    if not isinstance(candidate["sha256"], str) or not DIGEST.fullmatch(candidate["sha256"]):
        raise ValueError("invalid_candidate")
    if type(candidate["bytes"]) is not int or not 0 <= candidate["bytes"] <= LIMIT:
        raise ValueError("invalid_candidate")
    return data


def make_receipt(record, snapshot, expected_sha256):
    actual_sha256 = hashlib.sha256(snapshot).hexdigest()
    actual_bytes = len(snapshot)
    candidate = record["candidate"]
    matches = (actual_sha256 == expected_sha256 == candidate["sha256"]
               and actual_bytes == candidate["bytes"])
    return {
        "type": "fresh-verification",
        "verifier": "fake-copy-sha256-v1",
        "run_id": record["run_id"],
        "attempt_id": record["attempt_id"],
        "candidate_path": candidate["path"],
        "declared_sha256": candidate["sha256"],
        "candidate_sha256": actual_sha256,
        "expected_sha256": expected_sha256,
        "bytes": actual_bytes,
        "status": "PASS" if matches else "FAIL",
    }


def read_scoped(root, parts, limit):
    """Walk fixed components without following links; capture one bounded regular file."""
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(root, dir_flags)
    try:
        for name in parts[:-1]:
            child = os.open(name, dir_flags, dir_fd=fd)
            os.close(fd)
            fd = child
        file_fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        with os.fdopen(file_fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
                raise ValueError("invalid_scoped_file")
            data = stream.read(limit + 1)
            if len(data) > limit:
                raise ValueError("oversized_file")
            return data
    finally:
        os.close(fd)


def disjoint(left, right):
    return left != right and left not in right.parents and right not in left.parents


def persist(directory, name, data):
    with (directory / name).open("xb") as file:
        file.write(data)
        file.flush()
        os.fsync(file.fileno())


def verify(workspace, state, run_id, attempt_id, expected_sha256, evidence):
    if not ID.fullmatch(run_id) or not ID.fullmatch(attempt_id) or not DIGEST.fullmatch(expected_sha256):
        raise ValueError("invalid_identity")
    workspace = workspace.resolve(strict=True)
    state = state.resolve(strict=True)
    if evidence.name in ("", ".", ".."):
        raise ValueError("invalid_evidence_location")
    evidence = evidence.parent.resolve(strict=True) / evidence.name
    if not (disjoint(workspace, state) and disjoint(evidence, workspace) and disjoint(evidence, state)):
        raise ValueError("overlapping_roots")
    record = candidate_record(
        json.loads(read_scoped(state, [run_id, "attempt.json"], 8192)), run_id, attempt_id
    )
    snapshot = read_scoped(workspace, ["outputs", run_id, attempt_id, "result.txt"], LIMIT)
    receipt = make_receipt(record, snapshot, expected_sha256)
    evidence.mkdir(mode=0o700)
    persist(evidence, "artifact.bin", snapshot)
    persist(evidence, "receipt.tmp", (json.dumps(receipt, sort_keys=True) + "\n").encode("utf-8"))
    os.replace(evidence / "receipt.tmp", evidence / "receipt.json")
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("workspace", "state", "evidence"):
        parser.add_argument("--" + field, required=True, type=Path)
    for field in ("run-id", "attempt-id", "expected-sha256"):
        parser.add_argument("--" + field, required=True)
    args = parser.parse_args()
    try:
        receipt = verify(**vars(args))
    except (ValueError, OSError, TypeError, RecursionError) as exc:
        reason = "invalid_input_or_state" if not isinstance(exc, OSError) else "unavailable_or_unsafe_path"
        print(json.dumps({"type": "verification_blocked", "status": "BLOCKED", "reason": reason}))
        return 2
    print(json.dumps(receipt))
    return 0 if receipt["status"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
