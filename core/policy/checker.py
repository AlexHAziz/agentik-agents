"""A trusted digest checker for bytes and standalone Git checkouts."""
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess

VERSION = "exact-content-v1"
SHA256 = re.compile(r"[0-9a-f]{64}")
COMMIT = re.compile(r"[0-9a-f]{40}")
MAX_FILE = 8 * 1024 * 1024
MAX_TOTAL = 64 * 1024 * 1024
MAX_ENTRIES = 2000


def sha(data):
    return hashlib.sha256(data).hexdigest()


def read_file(path, limit=MAX_FILE):
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("unsafe file path")
    directory = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for component in path.parts[1:-1]:
            child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            os.close(directory)
            directory = child
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    finally:
        os.close(directory)
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > limit:
            raise ValueError("unsafe file")
        data = f.read(limit + 1)
        if len(data) > limit:
            raise ValueError("file exceeds limit")
        return data


def path_below(base, name):
    parts = name.split("/")
    if not parts or len(parts) > 24 or any(p in ("", ".", "..") for p in parts):
        raise ValueError("unsafe relative path")
    target = base.joinpath(*parts)
    if target.resolve(strict=True) != target:
        raise ValueError("linked path")
    return target


def trusted_git(repo, *args, index=None):
    # Only the operator's Git repository supplies configuration, objects and hooks.
    # External diff and object replacement are disabled. No worker environment is inherited.
    env = {"PATH": os.defpath, "LC_ALL": "C", "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_NO_REPLACE_OBJECTS": "1",
           "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"}
    if index is not None:
        env["GIT_INDEX_FILE"] = str(index)
    return subprocess.run(["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null",
                           "-C", str(repo), *args], env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True,
                          timeout=15).stdout


def git_head(directory):
    metadata = path_below(directory, ".git")
    head = read_file(path_below(metadata, "HEAD"), 512).decode("ascii").strip()
    if COMMIT.fullmatch(head):
        return head
    prefix = "ref: "
    if not head.startswith(prefix):
        raise ValueError("invalid HEAD")
    ref = head[len(prefix):]
    if not re.fullmatch(r"refs/heads/[A-Za-z0-9._/-]{1,200}", ref):
        raise ValueError("invalid HEAD reference")
    try:
        return read_file(path_below(metadata, ref), 128).decode("ascii").strip()
    except FileNotFoundError:
        records = read_file(path_below(metadata, "packed-refs"), MAX_FILE).decode("ascii").splitlines()
        matches = [row.split(" ")[0] for row in records if row.endswith(" " + ref)]
        if len(matches) == 1:
            return matches[0]
        raise ValueError("unresolved reference")


def capture_git(directory, source, expected):
    if not COMMIT.fullmatch(expected) or git_head(directory) != expected:
        raise ValueError("changed revision")
    # A separate index can differ even when all working tree bytes match the expected tree.
    index = path_below(directory, ".git/index")
    read_file(index)
    if trusted_git(source, "diff-index", "--cached", "--no-ext-diff", "--no-renames",
                   "--name-only", "-z", expected, "--", index=index):
        raise ValueError("dirty index")
    tree = trusted_git(source, "ls-tree", "-rz", "--full-tree", expected)
    if len(tree) > MAX_FILE:
        raise ValueError("oversized checkout")
    entries = [record for record in tree.split(b"\0") if record]
    if len(entries) > MAX_ENTRIES:
        raise ValueError("oversized checkout")
    files = {}
    total = 0
    for record in entries:
        header, name = record.split(b"\t", 1)
        mode, kind, oid = header.split(b" ")
        if kind != b"blob" or mode not in (b"100644", b"100755"):
            raise ValueError("unsupported tree entry")
        relative = name.decode("utf-8")
        path = path_below(directory, relative)
        data = read_file(path)
        total += len(data)
        if total > MAX_TOTAL:
            raise ValueError("oversized checkout")
        blob_bytes = b"blob " + str(len(data)).encode() + b"\0" + data
        if hashlib.sha1(blob_bytes).hexdigest().encode() != oid:
            raise ValueError("dirty file")
        if bool(path.stat().st_mode & 0o111) != (mode == b"100755"):
            raise ValueError("dirty mode")
        files[relative] = sha(data)
    observed = set()
    for base, dirs, names in os.walk(directory, followlinks=False, onerror=raise_walk_error):
        if Path(base) == directory:
            dirs.remove(".git")
        if any((Path(base)/d).is_symlink() for d in dirs):
            raise ValueError("linked directory")
        observed.update(str((Path(base)/name).relative_to(directory)) for name in names)
        if len(observed) > MAX_ENTRIES:
            raise ValueError("oversized checkout")
    if observed != set(files):
        raise ValueError("untracked files")
    return trusted_git(source, "cat-file", "commit", expected)


def raise_walk_error(error):
    raise error
