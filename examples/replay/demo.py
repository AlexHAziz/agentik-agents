"""Show recorded WI-01 decisions alongside one newly verified synthetic file."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[2]


def command(script, *args, payload=None):
    process = subprocess.run(
        [sys.executable, "-E", "-s", "-B", str(ROOT / script), *map(str, args)],
        input=payload, capture_output=True, timeout=20, check=True,
    )
    return json.loads(process.stdout)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", required=True, type=Path)
    args = parser.parse_args()
    historical = command("fixtures/verify_replay.py")
    original = b"Local historical replay comparison.\n"
    expected_sha256 = hashlib.sha256(original).hexdigest()
    task = {
        "schema_major": 1, "adapter": "fake", "operation": "start",
        "run_id": "demo-run", "attempt_id": "attempt-1",
    }
    with tempfile.TemporaryDirectory(prefix="agentik-replay-") as directory:
        workspace = Path(directory) / "workspace"
        state = Path(directory) / "state"
        inputs = workspace / "inputs"
        inputs.mkdir(parents=True)
        state.mkdir(mode=0o700)
        (inputs / "note.txt").write_bytes(original)
        command("core/exec/run.py", "--workspace", workspace, "--state", state,
                payload=json.dumps(task).encode("utf-8"))
        fresh = command(
            "core/verify-basic/verify.py", "--workspace", workspace, "--state", state,
            "--run-id", task["run_id"], "--attempt-id", task["attempt_id"],
            "--expected-sha256", expected_sha256, "--evidence", args.evidence,
        )
    print(json.dumps({"historical": historical, "fresh": fresh}, indent=2))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f"Demo could not complete: {error}")
