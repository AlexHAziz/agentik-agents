"""Emit one candidate for a supervised synthetic task."""
import json
from pathlib import Path
import sys


def main():
    task = json.loads(sys.stdin.readline())
    input_file = Path(task["input_dir"]) / "note.txt"
    output_file = Path(task["output_dir"]) / "result.txt"
    with input_file.open("rb") as reader, output_file.open("xb") as writer:
        data = reader.read(1048577)
        if len(data) > 1048576:
            return 1
        writer.write(data)
    result = {
        "type": "candidate_ready",
        "run_id": task["run_id"],
        "attempt_id": task["attempt_id"],
        "path": "result.txt",
    }
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
