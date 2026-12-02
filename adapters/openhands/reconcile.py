"""Reconcile one terminated pilot after-write interruption against the operator's expected digest."""
import argparse
import hashlib
import json
import re
from pathlib import Path
import sys

from run import Blocked, NAME, file_bytes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--record", type=Path, required=True)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--expected-sha256", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--attempt-id", required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args()
    if not re.fullmatch(r"[0-9a-f]{64}", args.expected_sha256):
        parser.error("invalid expected digest")
    if args.workspace.is_symlink() or args.workspace.resolve() in [args.evidence.resolve(), *args.evidence.resolve().parents]:
        parser.error("workspace and evidence must be separate")
    raw_record = args.record.read_bytes()
    record = json.loads(raw_record)
    args.evidence.mkdir(mode=0o700)
    result = {"run_id":args.run_id, "attempt_id":args.attempt_id, "operation":"manual_reconciliation",
              "source_record_sha256":hashlib.sha256(raw_record).hexdigest(), "status":"BLOCKED"}
    try:
        if not (record["status"] == "BLOCKED" and record["reason"] == "interrupted_after_observed_write"
                and record["run_id"] == args.run_id and record["attempt_id"] == args.attempt_id
                and record["tool_action"] in ("write_line", "file_editor", "terminal")):
            raise Blocked("ineligible_record")
        if "rules_sha256" in record:
            result["rules_sha256"] = record["rules_sha256"]
        data = file_bytes(args.workspace)
        sha = hashlib.sha256(data).hexdigest()
        if record["candidate"] != {"path":NAME,"bytes":len(data),"sha256":sha} or sha != args.expected_sha256:
            raise Blocked("digest_mismatch")
        snapshot = args.evidence/NAME
        snapshot.write_bytes(data)
        snapshot.chmod(0o400)
        result.update(status="CANDIDATE", candidate=record["candidate"])
    except (Blocked, OSError, KeyError, TypeError) as exc:
        result["reason"] = str(exc) if isinstance(exc, Blocked) else "invalid_state"
    text = json.dumps(result, indent=2) + "\n"
    (args.evidence/"reconciliation.json").write_text(text)
    print(text, end="")
    return 0 if result["status"] == "CANDIDATE" else 2


if __name__ == "__main__":
    sys.exit(main())
