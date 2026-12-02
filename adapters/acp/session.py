"""Candidate publication from an explicitly completed ACP turn in a fresh checkout."""
import hashlib
import os
from pathlib import Path
import stat


def candidate(workspace, name, *, tool_actions, cancelled):
    if cancelled or not tool_actions:
        return None
    if sorted(p.name for p in workspace.iterdir()) != [name]:
        return None
    fd = os.open(workspace / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        meta = os.fstat(f.fileno())
        if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1 or meta.st_size > 65536:
            return None
        data = f.read(65537)
    if not data or len(data) > 65536:
        return None
    return {"kind":"file","path":name,"bytes":len(data),"sha256":hashlib.sha256(data).hexdigest()}


def finish_turn(workspace, name, *, tool_actions, cancelled):
    value = candidate(workspace, name, tool_actions=tool_actions, cancelled=cancelled)
    if value:
        return {"type":"candidate_ready","candidate":value}
    return {"type":"cancelled" if cancelled else "awaiting_candidate"}
