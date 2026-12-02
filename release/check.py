"""Run the local adapter unit suites from any checkout path."""
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
SUITES = ("fixtures", "exec", "verify-basic", "openhands", "recovery", "receipts",
          "isolation", "conformance", "acp", "text-worker", "compat", "end-to-end")


def main():
    failed = []
    for suite in SUITES:
        print(f"Checking {suite}", flush=True)
        command = [sys.executable, "-I", "-B", "-m", "unittest", "discover", "-s", "tests/" + suite]
        if subprocess.run(command, cwd=ROOT).returncode:
            failed.append(suite)
    if failed:
        print("Failed suites:", ", ".join(failed), file=sys.stderr)
    return int(bool(failed))


if __name__ == "__main__":
    sys.exit(main())
