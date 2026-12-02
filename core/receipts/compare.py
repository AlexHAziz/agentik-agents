"""Compare the stable evidence fields of two original WI-01 receipts."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

HEX = re.compile(r"[0-9a-f]{64}")
CASES = {"pass", "assertion", "crash", "skipped", "missing", "unknown", "traversal",
         "executable", "recursive", "symlink", "redaction"}


def stable(data):
    obj = json.loads(data)
    case_fields = ("case", "child_exit", "expected", "observed", "passed", "fixture_sha256")
    rows = [{key: item[key] for key in case_fields} for item in obj["cases"]]
    if (obj["id"] != "WI-01" or obj["status"] != "PASS" or type(obj["child_exit"]) is not int
            or obj["child_exit"] != 0 or not re.fullmatch(r"[a-f0-9]{40}", obj["commit"])
            or obj["argv"] != ["python3", "tooling/harness/selfcheck.py"]
            or len(rows) != len(CASES) or {r["case"] for r in rows} != CASES
            or not all(r["passed"] is True and HEX.fullmatch(r["fixture_sha256"])
                       and r["observed"] == r["expected"] for r in rows)
            or set(obj["input_sha256"]) != {"tooling/harness/selfcheck.py", "implementation/backlog.json"}
            or not all(HEX.fullmatch(x) for x in obj["input_sha256"].values())):
        raise ValueError("invalid WI-01 project receipt")
    return {"commit": obj["commit"], "argv": obj["argv"], "child_exit": obj["child_exit"],
            "cases": sorted(rows, key=lambda row: row["case"]), "input_sha256": obj["input_sha256"]}


def compare(first, second):
    data = []
    for name in (first, second):
        with Path(name).open("rb") as stream:
            blob = stream.read(65537)
        if len(blob) > 65536:
            raise ValueError("oversized receipt")
        data.append(blob)
    left, right = map(stable, data)
    return {"status": "PASS" if left == right else "FAIL", "case_count": len(left["cases"]),
            "original_sha256": [hashlib.sha256(b).hexdigest() for b in data], "stable_fields": left}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("first")
    parser.add_argument("second")
    args = parser.parse_args()
    try:
        result = compare(args.first, args.second)
    except (OSError, TypeError, ValueError, KeyError):
        result = {"status": "BLOCKED"}
    print(json.dumps(result, sort_keys=True))
    sys.exit({"PASS": 0, "FAIL": 1, "BLOCKED": 2}[result["status"]])
