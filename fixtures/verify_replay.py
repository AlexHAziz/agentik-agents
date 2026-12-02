"""Verify and summarize the frozen WI-01 audit projections."""

import argparse
import hashlib
import json
import sys
from pathlib import Path


MANIFEST_DIGEST = "48979241d6c44835615377c03532b559f5849cd036923683f41643dec89c91ad"
FIXTURE_ROOT = Path(__file__).resolve().parent / "wi-01"


def checked_json(path, expected_digest):
    # Read and parse the same bytes, after verifying their identity.
    with path.open("rb") as stream:
        data = stream.read(65537)
    if len(data) > 65536 or hashlib.sha256(data).hexdigest() != expected_digest:
        raise ValueError(f"{path.name}: unexpected size or digest")
    return json.loads(data)


def assertion_counts(rows):
    failure_count = 0
    for ordinal, row in enumerate(rows, start=1):
        if not isinstance(row, dict) or row.keys() != {"ordinal", "passed"}:
            raise ValueError("invalid historical assertion fields")
        if type(row["ordinal"]) is not int or row["ordinal"] != ordinal:
            raise ValueError("invalid historical assertion ordinal")
        if not isinstance(row["passed"], bool):
            raise ValueError("invalid historical assertion outcome")
        if not row["passed"]:
            failure_count += 1
    return len(rows), failure_count


def verify_replay(root):
    manifest = checked_json(root / "manifest.json", MANIFEST_DIGEST)
    observations = []
    for name in ("rejected", "accepted"):
        entry = manifest["cases"][name]
        fixture = checked_json(root / (name + ".json"), entry["fixture_sha256"])
        revision = fixture["candidate_git_commit"]
        if (fixture["id"] != name or revision != entry["candidate_git_commit"]
                or fixture["audit_sha256"] != entry["audit_sha256"]):
            raise ValueError(f"{name}: source identity mismatch")

        total, failed = assertion_counts(fixture["recorded_assertions"])
        for record in (fixture, entry):
            if (total, failed) != (record["assertions_total"], record["assertions_failed"]):
                raise ValueError(f"{name}: assertion count mismatch")
        if name == "accepted":
            for key in ("worker_receipt", "independent_receipt"):
                receipt = fixture[key]
                if (receipt["status"], receipt["case_groups"], receipt["commit"]) != ("PASS", 11, revision):
                    raise ValueError(f"{name}: invalid {key}")
        observations.append({
            "id": name,
            "outcome": "FAIL" if failed else "PASS",
            "candidate_git_commit": revision,
            "assertions_total": total,
            "assertions_failed": failed,
        })
    return {"kind": "historical-replay", "observations": observations}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", nargs="?", type=Path, default=FIXTURE_ROOT)
    args = parser.parse_args()
    try:
        result = verify_replay(args.root)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"Replay unavailable: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
