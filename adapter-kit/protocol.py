"""Portable, bounded subprocess protocol for trusted, operator-installed adapters."""
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import signal
import stat
import subprocess
import time


OPERATIONS = {"start", "observe", "cancel", "resume", "handoff"}
TERMINALS = {"start": "candidate_ready", "resume": "candidate_ready",
             "observe": "observed", "cancel": "cancelled", "handoff": "handoff"}
ERRORS = {"unsupported_version", "unsupported_operation", "missing_input", "invalid_task", "interrupted",
          "worker_failed", "unavailable"}
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
HEX64 = re.compile(r"[0-9a-f]{64}\Z")
MAX_STREAM = 16384
MAX_FILE = 1048576


class ProtocolError(ValueError):
    pass


def unique(pairs):
    obj = {}
    for name, value in pairs:
        if name in obj:
            raise ProtocolError("duplicate key")
        obj[name] = value
    return obj


def decode(raw):
    def invalid(_):
        raise ProtocolError("invalid number")
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=invalid)
    except (UnicodeError, ValueError, RecursionError):
        raise ProtocolError("invalid JSON") from None


def contained(root, name):
    if not isinstance(name, str) or not name or len(name) > 256 or "\\" in name:
        raise ProtocolError("invalid relative path")
    path = root
    for part in name.split("/"):
        if part in {"", ".", ".."} or not re.fullmatch(r"[a-zA-Z0-9_.-]+", part):
            raise ProtocolError("invalid path component")
        path = path / part
        if path.is_symlink():
            raise ProtocolError("symlink in path")
    return path


def valid_id(value):
    return isinstance(value, str) and IDENTIFIER.fullmatch(value) is not None


def manifest(path):
    if path.stat().st_size > 4096:
        raise ProtocolError("manifest too large")
    spec = decode(path.read_bytes())
    if not isinstance(spec, dict) or type(spec.get("schema_major")) is not int or spec["schema_major"] != 1:
        raise ProtocolError("unsupported manifest")
    if type(spec.get("schema_minor")) is not int or spec["schema_minor"] < 0 or not valid_id(spec.get("adapter")):
        raise ProtocolError("invalid registration")
    caps = spec.get("capabilities")
    if not isinstance(caps, list) or not caps or any(not isinstance(c, str) or c not in OPERATIONS for c in caps) or len(set(caps)) != len(caps):
        raise ProtocolError("invalid capabilities")
    program = contained(path.parent, spec.get("executable"))
    if not program.is_file() or not os.access(program, os.X_OK):
        raise ProtocolError("missing executable")
    return spec, program


def collect(program, task, directory, timeout=8):
    raw = json.dumps(task).encode() + b"\n"
    if len(raw) > 4096:
        raise ProtocolError("task too large")
    env = {"PATH": os.defpath + ":/usr/local/bin:/opt/homebrew/bin", "LANG": "C"}
    process = subprocess.Popen([str(program)], cwd=directory, env=env, stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    output = bytearray()
    size = 0
    end = time.monotonic() + timeout
    try:
        with process.stdin:
            try:
                process.stdin.write(raw)
            except BrokenPipeError:
                pass
        with selectors.DefaultSelector() as events:
            for pipe in (process.stdout, process.stderr):
                events.register(pipe, selectors.EVENT_READ)
            while events.get_map():
                remaining = end - time.monotonic()
                if remaining <= 0:
                    raise ProtocolError("adapter timed out")
                for key, _ in events.select(remaining):
                    chunk = os.read(key.fd, 4096)
                    if chunk:
                        size += len(chunk)
                        if size > MAX_STREAM:
                            raise ProtocolError("adapter stream too large")
                        if key.fileobj is process.stdout:
                            output.extend(chunk)
                    else:
                        events.unregister(key.fileobj)
        try:
            code = process.wait(timeout=max(0.01, end - time.monotonic()))
        except subprocess.TimeoutExpired:
            raise ProtocolError("adapter timed out") from None
        return code, bytes(output)
    finally:
        if process.returncode is None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            except PermissionError:
                # A restricted host may allow signalling only our direct child.
                process.kill()
            process.wait()
        process.stdout.close()
        process.stderr.close()


def candidate(value, output_dir):
    if not isinstance(value, dict):
        raise ProtocolError("missing candidate")
    kind = value.get("kind")
    path = contained(output_dir, value.get("path"))
    if kind == "file":
        declared = value.get("sha256")
        if not isinstance(declared, str) or not HEX64.fullmatch(declared):
            raise ProtocolError("invalid artifact digest")
        if not stat.S_ISREG(path.stat().st_mode) or path.stat().st_size > MAX_FILE:
            raise ProtocolError("invalid artifact")
        with path.open("rb") as stream:
            data = stream.read(MAX_FILE + 1)
        if len(data) > MAX_FILE or hashlib.sha256(data).hexdigest() != declared:
            raise ProtocolError("artifact digest mismatch")
        return {"kind": kind, "path": value["path"], "sha256": declared, "bytes": len(data)}
    if kind == "git":
        oid = value.get("commit")
        if not isinstance(oid, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", oid):
            raise ProtocolError("invalid git identity")
        def git(*args):
            return subprocess.check_output(["git", "-C", str(path), *args], stderr=subprocess.DEVNULL,
                                           timeout=4, env={"PATH":os.defpath, "GIT_CONFIG_NOSYSTEM":"1",
                                                           "GIT_CONFIG_GLOBAL":os.devnull}).strip()
        if path.resolve() != Path(os.fsdecode(git("rev-parse", "--show-toplevel"))).resolve():
            raise ProtocolError("candidate must be the git checkout root")
        if git("rev-parse", "--verify", "HEAD^{commit}").decode() != oid or git("status", "--porcelain", "--untracked-files=all"):
            raise ProtocolError("git candidate differs from clean HEAD")
        return {"kind": kind, "path": value["path"], "commit": oid}
    raise ProtocolError("unknown candidate kind")


def interpret(task, code, output, output_dir, *, allowed_kinds=("file", "git")):
    if len(output) > MAX_STREAM or not output.endswith(b"\n"):
        raise ProtocolError("empty, oversized or incomplete stream")
    terminal = None
    for row in output.splitlines():
        event = decode(row)
        if not isinstance(event, dict) or type(event.get("schema_major")) is not int or event["schema_major"] != 1:
            raise ProtocolError("unsupported event")
        if any(event.get(k) != task[k] for k in ("run_id", "attempt_id")):
            raise ProtocolError("event identity mismatch")
        if terminal is not None:
            raise ProtocolError("event after terminal")
        if event.get("class") == "advisory":
            if not isinstance(event.get("type"), str):
                raise ProtocolError("missing advisory type")
            continue
        typ = event.get("type")
        if (event.get("class") != "terminal" or not isinstance(typ, str)
                or typ not in {TERMINALS[task["operation"]], "error"}):
            raise ProtocolError("unrecognized terminal event")
        if typ == "error":
            if code != 1 or not isinstance(event.get("reason"), str) or event["reason"] not in ERRORS:
                raise ProtocolError("invalid adapter error")
            terminal = {"type": "error", "reason": event["reason"]}
        elif code:
            raise ProtocolError("unexpected nonzero exit")
        elif typ == "candidate_ready":
            proposed = event.get("candidate")
            if not isinstance(proposed, dict) or proposed.get("kind") not in allowed_kinds:
                raise ProtocolError("unsupported candidate kind")
            terminal = {"type":typ, "candidate":candidate(proposed, output_dir)}
        else:
            terminal = {"type":typ}
    if terminal is None:
        raise ProtocolError("missing terminal")
    return terminal
