"""Run one registered attempt with only its workspace mounted into an offline container."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "receipts"))
import scoped


def run(args):
    root = args.root.resolve(strict=True)
    if not all(scoped.ID.fullmatch(x) for x in (args.project, args.run_id, args.attempt_id)):
        raise ValueError("invalid scope")
    _, digest = scoped.load_policy(root, args.project)
    auth = json.loads(scoped.checker.read_file(
        scoped.state(root, args.project, args.run_id, args.attempt_id) / "authorization.json", 16384))
    scope = {"project": args.project, "run_id": args.run_id, "attempt_id": args.attempt_id,
             "policy_sha256": digest}
    if any(auth.get(k) != v for k, v in scope.items()):
        raise ValueError("invalid authorization")
    area = scoped.workspace(root, args.project, args.run_id, args.attempt_id)
    if (not args.command or not re.fullmatch("sha256:[0-9a-f]{64}", args.image)
            or area.resolve(strict=True) != area or "," in str(area)):
        raise ValueError("invalid runtime profile")
    name = "scoped-worker-" + uuid.uuid4().hex
    argv = ["docker", "run", "--name", name, "--rm", "--pull=never", "--network=none",
            "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
            "--pids-limit=32", "--memory=128m", "--cpus=1", "--user", f"{os.getuid()}:{os.getgid()}",
            "--workdir=/work", "--mount", f"type=bind,source={area},target=/work",
            "--entrypoint", args.command[0], args.image, *args.command[1:]]
    try:
        return subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=30).returncode
    finally:
        subprocess.run(["docker", "rm", "-f", name], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=15)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("project", "run-id", "attempt-id", "image"):
        parser.add_argument("--" + key, required=True)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    try:
        sys.exit(run(parser.parse_args()))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        sys.exit(2)
