"""Trusted supervisor CLI. Accept one bounded JSON request on standard input."""
import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import signal
import stat
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "journal"))
from store import Journal, canonical, identifier, public


class Busy(Exception):
    pass


@contextmanager
def guard(journal, identity):
    # flock survives supervisor death while the registered child holds its inherited fd.
    for key in ("project", "run_id", "attempt_id"):
        identifier(identity[key])
    name = hashlib.sha256(canonical([identity[k] for k in
                                     ("project", "run_id", "attempt_id")])).hexdigest()
    fd = os.open(journal.root / (name + ".lock"),
                 os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Busy() from None
        yield fd
    finally:
        os.close(fd)


def output_digest(cwd, output, directory_id):
    # Open from the registered root, without following symlinks or opening a waiting FIFO.
    parts = output.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError("invalid_output_path")
    flags = os.O_RDONLY | os.O_NOFOLLOW
    fd = os.open(cwd, flags | os.O_DIRECTORY)
    try:
        info = os.fstat(fd)
        if (info.st_dev, info.st_ino) != directory_id:
            raise ValueError("workspace_changed")
        for part in parts[:-1]:
            child = os.open(part, flags | os.O_DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
        file_fd = os.open(parts[-1], flags | os.O_NONBLOCK, dir_fd=fd)
        with os.fdopen(file_fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > 1048576:
                raise ValueError("invalid_output")
            data = stream.read(1048577)
            if len(data) > 1048576 or len(data) != info.st_size:
                raise ValueError("invalid_output")
            return hashlib.sha256(data).hexdigest()
    finally:
        os.close(fd)


def detect(journal, identity, *, uncertain):
    """Resolve an exited registered attempt under the liveness lock."""
    with journal.transaction() as db:
        row = journal.current(db, **identity)
        if row["status"] not in {"running", "launching"}:
            return public(row)
        if uncertain and row["effects"] != "artifact_only":
            return journal.transition(db, row, "blocked", "unknown_effects")
        try:
            digest = output_digest(row["cwd"], row["output"], (row["cwd_dev"], row["cwd_ino"]))
        except (ValueError, OSError):
            return journal.transition(db, row, "blocked", "unconfirmed_output")
        return journal.transition(db, row, "candidate", candidate_kind="file",
                                  candidate_id=digest, candidate_sha256=digest)


def launch(journal, argv, cwd, output, effects, env=None, *, hook=lambda phase: None, **identity):
    """Execute a trusted registered adapter. Never supply these settings from worker data."""
    if (not isinstance(argv, list) or not argv or len(argv) > 64
            or not all(isinstance(arg, str) and len(arg) <= 4096 and "\0" not in arg for arg in argv)
            or not os.path.isabs(argv[0])):
        raise ValueError("invalid_registered_command")
    if effects not in ("artifact_only", "external") or not isinstance(output, str) or not output:
        raise ValueError("invalid_plan")
    if any(part in {"", ".", ".."} for part in output.split("/")):
        raise ValueError("invalid_output_path")
    cwd = Path(cwd).resolve(strict=True)
    if not cwd.is_dir() or cwd == journal.root or cwd in journal.root.parents or journal.root in cwd.parents:
        raise ValueError("overlapping_roots")
    if env is not None and (not isinstance(env, dict) or not all(
            isinstance(k,str) and isinstance(v,str) and k and "=" not in k and "\0" not in k+v
            for k,v in env.items())):
        raise ValueError("invalid_environment")
    plan = hashlib.sha256(canonical([argv, str(cwd), output, effects, env])).hexdigest()
    try:
        with guard(journal, identity) as lock:
            with journal.transaction() as db:
                row = journal.current(db, **identity)
                if row["plan"] and row["plan"] != plan:
                    raise ValueError("changed_plan")
                if row["status"] != "intent":
                    return public(row)
                if os.path.lexists(cwd / output):
                    raise ValueError("preexisting_output")
                info = cwd.stat()
                journal.transition(db, row, "launching", plan=plan, cwd=str(cwd),
                                   cwd_dev=info.st_dev, cwd_ino=info.st_ino,
                                   output=output, effects=effects)
            hook("before_spawn")
            # Serialize the spawn decision with cancellation. Intent already committed.
            with journal.transaction() as db:
                row = journal.current(db, **identity)
                if row["status"] != "launching":
                    return public(row)
                try:
                    child = subprocess.Popen(
                        argv, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL, env=env if env is not None else {"PATH": os.defpath},
                        pass_fds=(lock,), start_new_session=True)
                except OSError:
                    return journal.transition(db, row, "retired", "spawn_failed")
            hook("after_spawn")
            with journal.transaction() as db:
                row = journal.current(db, **identity)
                if row["status"] == "launching":
                    journal.transition(db, row, "running", pid=child.pid)
            while True:
                try:
                    code = child.wait(timeout=0.25)
                    break
                except subprocess.TimeoutExpired:
                    with journal.transaction() as db:
                        row = journal.current(db, **identity)
                    if row["status"] == "blocked":
                        # This Popen object still owns the unreaped process identity.
                        try:
                            os.killpg(child.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
            hook("after_output")
            if code:
                with journal.transaction() as db:
                    row = journal.current(db, **identity)
                    if row["status"] in {"running", "launching"}:
                        return journal.transition(db, row, "blocked", "worker_exit")
                    return public(row)
            return detect(journal, identity, uncertain=False)
    except Busy:
        with journal.transaction() as db:
            return public(journal.current(db, **identity))


def recover(journal, **identity):
    try:
        with guard(journal, identity):
            status = detect(journal, identity, uncertain=True)
            if status["status"] == "verified":
                return journal.publish(**identity)
            return status
    except Busy:
        with journal.transaction() as db:
            return public(journal.current(db, **identity))


def reconcile(journal, disposition, **identity):
    if disposition != "stopped_effects_accounted":
        raise ValueError("operator_disposition_required")
    try:
        with guard(journal, identity):
            with journal.transaction() as db:
                row = journal.current(db, **identity)
                if row["status"] == "retired":
                    return public(row)
                if row["status"] != "blocked":
                    raise ValueError("no_blocked_attempt")
                return journal.transition(db, row, "retired", "reconciled")
    except Busy:
        raise ValueError("child_or_launcher_active") from None


def request(stream):
    def unique(pairs):
        result = {}
        for k, v in pairs:
            if k in result:
                raise ValueError("duplicate_key")
            result[k] = v
        return result
    raw = stream.read(65537)
    if len(raw) > 65536:
        raise ValueError("request_limit")
    data = json.loads(raw, object_pairs_hook=unique)
    if not isinstance(data, dict):
        raise ValueError("invalid_request")
    return data


def main():
    ops = ("claim","status","launch","recover","reconcile","cancel","event","candidate","verified","publish")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("operation", choices=ops)
    args = parser.parse_args()
    try:
        journal = Journal(args.state)
        data = request(sys.stdin.buffer)
        if args.operation in {"launch", "recover", "reconcile"}:
            # The fault hook is an in-process test seam, never a wire field.
            if "hook" in data:
                raise ValueError("invalid_request")
            result = {"launch":launch,"recover":recover,"reconcile":reconcile}[args.operation](journal, **data)
        else:
            result = getattr(journal,args.operation)(**data)
    except (KeyError, TypeError, OSError, RuntimeError, sqlite3.Error):
        result = {"status":"error","reason":"invalid_request_or_state"}
    except ValueError as error:
        reason = str(error)
        result = {"status":"error","reason":reason if reason.isidentifier() else "invalid_request"}
    print(json.dumps(result, sort_keys=True))
    return 2 if result["status"] in {"error","blocked"} else 0


if __name__ == "__main__":
    sys.exit(main())
