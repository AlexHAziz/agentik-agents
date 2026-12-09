"""Daily snapshots of the routing skills onto a side branch, with git plumbing only.

The user's working tree, index and HEAD are never touched: everything is staged into a
temporary index file, written as a tree, and committed straight onto the snapshot branch.
"""
import json
import os
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

IDENT = "agentik-routing"
EMAIL = "agentik-routing@localhost"
TIMEOUT = 60
SAFE = ("-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false")


def _git(repo: Path, env: Dict[str, str], *args: str, stdin: Optional[str] = None,
         check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *SAFE, *args], cwd=str(repo), env=env, input=stdin,
                          check=check, capture_output=True, text=True, timeout=TIMEOUT)


def snapshot(repo: Path, subdir: str = "routing/skills", branch: str = "skills-snapshots",
             metrics: Optional[Mapping[str, Any]] = None, push: bool = False,
             remote: str = "origin", now_iso: Optional[str] = None) -> Optional[str]:
    """Commit `subdir` (plus metrics.json) to `branch`; return the new sha, or None if unchanged."""
    repo = Path(repo)
    now_iso = now_iso or datetime.now(timezone.utc).isoformat(timespec="seconds")
    ref = "refs/heads/%s" % branch
    with tempfile.TemporaryDirectory(prefix="agentik-snap-") as tmp:
        env = dict(os.environ)
        env.update({
            "GIT_INDEX_FILE": os.path.join(tmp, "index"),
            "GIT_AUTHOR_NAME": IDENT, "GIT_AUTHOR_EMAIL": EMAIL,
            "GIT_COMMITTER_NAME": IDENT, "GIT_COMMITTER_EMAIL": EMAIL,
        })
        _git(repo, env, "add", "-A", "--", subdir)
        message = "skills snapshot %s\n" % now_iso
        if metrics is not None:
            body = json.dumps(metrics, indent=2, sort_keys=True) + "\n"
            blob = _git(repo, env, "hash-object", "-w", "--stdin", stdin=body).stdout.strip()
            _git(repo, env, "update-index", "--add", "--cacheinfo",
                 "100644,%s,metrics.json" % blob)
            message += "\n" + body
        tree = _git(repo, env, "write-tree").stdout.strip()
        tip = _git(repo, env, "rev-parse", "--verify", "-q", ref, check=False)
        parent = tip.stdout.strip() if tip.returncode == 0 else None
        if parent:
            old = _git(repo, env, "rev-parse", "%s^{tree}" % parent).stdout.strip()
            if old == tree:
                return None
        if parent:
            stat = _git(repo, env, "diff-tree", "--stat", old, tree).stdout.strip()
        else:
            stat = "initial snapshot"
        message += "\n" + stat + "\n"
        cmd: List[str] = ["commit-tree", tree]
        if parent:
            cmd += ["-p", parent]
        sha = _git(repo, env, *cmd, stdin=message).stdout.strip()
        _git(repo, env, "update-ref", ref, sha)
        if push:
            _git(repo, env, "push", remote, "%s:%s" % (ref, ref))
    return sha
