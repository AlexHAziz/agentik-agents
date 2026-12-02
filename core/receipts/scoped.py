"""Authorize an attempt, verify its content, and release the checked identity."""
import argparse
import fcntl
import io
import json
import os
from pathlib import Path
import re
import select
import stat
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "policy"))
import checker
from events import public_stream

ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
CONTROL_LIMIT = 16384


def encoded(obj):
    return (json.dumps(obj, sort_keys=True, separators=(",", ":")) + "\n").encode()


def private_directory(path):
    path.mkdir(mode=0o700, exist_ok=True)
    st = path.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise ValueError("private directory required")
    return path


def immutable(path, data):
    # Publish once after a full write; concurrent identical retries yield identical bytes.
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            try:
                os.link(tmp, path)
            except FileExistsError:
                pass
        finally:
            tmp.unlink(missing_ok=True)
    if checker.read_file(path, max(checker.MAX_FILE, len(data))) != data:
        raise ValueError("conflicting immutable record")
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def init_policy(root, project):
    private_directory(root)
    private_directory(root / "policy")
    private_directory(root / "state")
    private_directory(root / "work")
    private_directory(root / "state" / project)
    private_directory(root / "work" / project)
    policy = {"schema_major": 1, "project": project, "verifier": checker.VERSION,
              "verifier_sha256": checker.sha(checker.read_file(Path(checker.__file__).resolve()))}
    immutable(root / "policy" / (project + ".json"), encoded(policy))
    return {"status": "READY", **policy}


def workspace(root, project, run, attempt):
    return root / "work" / project / run / attempt


def state(root, project, run, attempt):
    return root / "state" / project / run / attempt


def load_policy(root, project):
    private_directory(root)
    version = checker.sha(checker.read_file(Path(checker.__file__).resolve()))
    policy_bytes = checker.read_file(root / "policy" / (project + ".json"), CONTROL_LIMIT)
    policy = json.loads(policy_bytes)
    if policy != {"schema_major": 1, "project": project, "verifier": checker.VERSION,
                  "verifier_sha256": version}:
        raise ValueError("incorrect project policy")
    return policy, checker.sha(policy_bytes)


def authorize(args, root, policy_hash):
    if args.kind == "git":
        if not args.git_source or not checker.COMMIT.fullmatch(args.expected_id):
            raise ValueError("invalid Git authorization")
        source = Path(args.git_source).resolve(strict=True)
        if (root / "work") in (source, *source.parents):
            raise ValueError("worker-controlled Git source")
        checker.trusted_git(source, "cat-file", "-e", args.expected_id + "^{commit}")
    else:
        if args.git_source or not checker.SHA256.fullmatch(args.expected_id):
            raise ValueError("invalid file authorization")
        source = None
    if len(args.path) > 500 or any(not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", part) or
                                  part in ("", ".", "..", ".git") for part in args.path.split("/")):
        raise ValueError("unsafe candidate path")
    for top in ("work", "state"):
        base = root / top / args.project
        private_directory(base / args.run_id)
        private_directory(base / args.run_id / args.attempt_id)
    auth = {"schema_major": 1, "project": args.project, "run_id": args.run_id,
            "attempt_id": args.attempt_id, "candidate_path": args.path,
            "candidate_kind": args.kind, "expected_id": args.expected_id,
            "git_source": str(source) if source else None, "policy_sha256": policy_hash}
    location = state(root, args.project, args.run_id, args.attempt_id)
    immutable(location / "authorization.json", encoded(auth))
    return {"status": "AUTHORIZED", "authorization_sha256": checker.sha(encoded(auth)),
            "workspace": str(workspace(root, args.project, args.run_id, args.attempt_id))}


def verify(args, root, policy, policy_hash):
    attempted = state(root, args.project, args.run_id, args.attempt_id)
    auth_bytes = checker.read_file(attempted / "authorization.json", CONTROL_LIMIT)
    auth = json.loads(auth_bytes)
    scope = {"project": args.project, "run_id": args.run_id, "attempt_id": args.attempt_id,
             "policy_sha256": policy_hash}
    if any(auth.get(k) != v for k, v in scope.items()):
        raise ValueError("misbound authorization")
    area = workspace(root, args.project, args.run_id, args.attempt_id)
    candidate = checker.path_below(area, auth["candidate_path"])
    if auth["candidate_kind"] == "file":
        snapshot = checker.read_file(candidate)
        candidate_id = checker.sha(snapshot)
    elif auth["candidate_kind"] == "git":
        snapshot = checker.capture_git(candidate, auth["git_source"], auth["expected_id"])
        candidate_id = auth["expected_id"]
    else:
        raise ValueError("invalid candidate kind")
    digest = checker.sha(snapshot)
    result = {
        **scope, "schema_major": 1, "type": "project_receipt",
        "status": "PASS" if candidate_id == auth["expected_id"] else "FAIL",
        "candidate_kind": auth["candidate_kind"], "candidate_path": auth["candidate_path"],
        "candidate_id": candidate_id, "candidate_sha256": digest, "bytes": len(snapshot),
        "verifier": policy["verifier"], "verifier_sha256": policy["verifier_sha256"],
        "authorization_sha256": checker.sha(auth_bytes),
    }
    receipt_bytes = encoded(result)
    original = attempted / "receipt.json"
    content = attempted / (digest + ".bin")
    if args.operation == "verify":
        immutable(content, snapshot)
        immutable(original, receipt_bytes)
    elif result["status"] != "PASS" or checker.read_file(original, CONTROL_LIMIT) != receipt_bytes:
        raise ValueError("stale or missing receipt")
    elif checker.read_file(content) != snapshot:
        raise ValueError("changed protected snapshot")
    return {**result, "receipt_sha256": checker.sha(receipt_bytes)}


def sanitize_input():
    limit = 256 * 1024
    data = bytearray()
    deadline = time.monotonic() + 5
    while len(data) <= limit:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not select.select([sys.stdin], [], [], remaining)[0]:
            break
        fragment = os.read(sys.stdin.fileno(), min(8192, limit + 1 - len(data)))
        if not fragment:
            items = list(public_stream(io.BytesIO(data)))
            if len(items) > 256:
                break
            return items
        data.extend(fragment)
    raise ValueError("event budget exceeded")

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="operation", required=True)
    for action in ("init", "authorize", "verify", "release", "events"):
        sub = commands.add_parser(action)
        sub.add_argument("--root", required=True, type=Path)
        sub.add_argument("--project", required=True)
        if action != "init":
            sub.add_argument("--run-id", required=True)
            sub.add_argument("--attempt-id", required=True)
        if action == "authorize":
            sub.add_argument("--kind", choices=("file", "git"), required=True)
            sub.add_argument("--path", required=True)
            sub.add_argument("--expected-id", required=True)
            sub.add_argument("--git-source")
    args = parser.parse_args()
    try:
        if not all(ID.fullmatch(getattr(args, name, "unused")) for name in ("project", "run_id", "attempt_id")):
            raise ValueError("invalid scope")
        root = args.root.parent.resolve(strict=True) / args.root.name
        if root.name in ("", ".", ".."):
            raise ValueError("invalid root")
        if args.operation == "init":
            private_directory(root)
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            # Stable directory lock also serializes publication of content and receipt.
            fcntl.flock(fd, fcntl.LOCK_EX)
            if args.operation == "init":
                result = init_policy(root, args.project)
            else:
                policy, policy_hash = load_policy(root, args.project)
                if args.operation == "authorize":
                    result = authorize(args, root, policy_hash)
                elif args.operation == "events":
                    auth = json.loads(checker.read_file(
                        state(root, args.project, args.run_id, args.attempt_id) / "authorization.json",
                        CONTROL_LIMIT))
                    scope = {"project": args.project, "run_id": args.run_id,
                             "attempt_id": args.attempt_id, "policy_sha256": policy_hash}
                    if any(auth.get(k) != v for k, v in scope.items()):
                        raise ValueError("misbound event stream")
                    result = {**scope, "status": "SANITIZED"}
                else:
                    result = verify(args, root, policy, policy_hash)
        finally:
            os.close(fd)
        if args.operation == "events":
            result["events"] = sanitize_input()
        print(json.dumps(result, sort_keys=True))
        return int(result["status"] == "FAIL")
    except (OSError, ValueError, TypeError, KeyError, RecursionError, subprocess.SubprocessError):
        print(json.dumps({"type": "supervisor_blocked", "status": "BLOCKED",
                          "reason": "scope_or_evidence_invalid"}))
        return 2


if __name__ == "__main__":
    sys.exit(main())
