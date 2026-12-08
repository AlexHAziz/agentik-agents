"""Safety for the coder's run: git flags and the tamper guard, secret scrubbing, agent env.

Ported from the AI2O factory's gitsafe and secrets modules. The coder runs as the same OS user
as the executor, in a worktree of the runner's clone, so anything it writes into that clone's
git config (core.fsmonitor, filter drivers, include.path, a redirected `.git` file) would run
inside the executor's own later git calls. GIT_SAFE turns off the options known to execute code
on ordinary commands; ConfigGuard detects every other config change (nothing is restored: the
evidence is left for the runner).
"""
import glob
import hashlib
import json
import os
from pathlib import Path
from typing import Dict, Iterable, List, Mapping, Optional

# Hooks off (a coder could plant one), no signing, and no fsmonitor: a planted core.fsmonitor
# command runs during `git add`/`git status`.
GIT_SAFE = ["-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false",
            "-c", "core.fsmonitor=false"]
# The commit identity of every commit the executor makes.
GIT_IDENT = ["-c", "user.name=ai2o-factory", "-c", "user.email=factory@ai2o.local"]
TAMPERED = "git_config_tampered"
SCRUB_VARS = ("GH_TOKEN", "GITHUB_TOKEN")
SCRUB_SUFFIXES = ("_API_KEY", "_TOKEN", "_SECRET")
# Inherited variables that could give the coder SSH or a credential helper.
SSH_VARS = ("SSH_AUTH_SOCK", "SSH_ASKPASS", "GIT_SSH", "GIT_ASKPASS")


def scrub_secrets(env: Mapping[str, str], extra: Iterable[str] = ()) -> Dict[str, str]:
    """Copy of env without GitHub tokens, any *_API_KEY, *_TOKEN or *_SECRET variable, and the
    names in `extra`."""
    drop = set(SCRUB_VARS) | set(extra)
    return {k: v for k, v in env.items()
            if k not in drop and not k.endswith(SCRUB_SUFFIXES)}


def git_child_env(extra: Iterable[str] = ()) -> Dict[str, str]:
    """Environment for a local (no network) git call: the scrubbed environment, no token."""
    return scrub_secrets(os.environ, extra)


def agent_env(home: Path, attempt_dir: Path, config: Optional[Dict[str, object]] = None,
              extra: Iterable[str] = ()) -> Dict[str, str]:
    """Scrubbed environment for a coding agent: owned XDG dirs (config shared under `home`,
    data/cache/state the attempt's own under `attempt_dir`), no inherited OPENCODE_*/CODEX_*
    settings, no SSH. With a `config` it is OpenCode's: the isolation flags and the inline
    config are added. Without one (Codex) neither is set; the caller adds CODEX_HOME."""
    env = {k: v for k, v in scrub_secrets(os.environ, extra).items()
           if not k.startswith(("OPENCODE_", "CODEX_")) and k not in SSH_VARS}
    env["GIT_SSH_COMMAND"] = "false"
    if config is not None:
        env.update(OPENCODE_ENV)
        env["OPENCODE_CONFIG_CONTENT"] = json.dumps(config)
    for name in XDG_DIRS:
        d = (Path(home) if name == "config" else Path(attempt_dir)) / name
        d.mkdir(parents=True, exist_ok=True)
        env["XDG_%s_HOME" % name.upper()] = str(d)
    return env


OPENCODE_ENV = {
    "OPENCODE_PURE": "1",
    "OPENCODE_DISABLE_DEFAULT_PLUGINS": "1",
    "OPENCODE_DISABLE_MODELS_FETCH": "1",
    "OPENCODE_DISABLE_LSP_DOWNLOAD": "1",
    "OPENCODE_DISABLE_CLAUDE_CODE": "1",
    "OPENCODE_DISABLE_EXTERNAL_SKILLS": "1",
    "OPENCODE_DISABLE_AUTOUPDATE": "1",
    "OPENCODE_DISABLE_SHARE": "1",
    "OPENCODE_DISABLE_PROJECT_CONFIG": "1",
}
XDG_DIRS = ("config", "data", "cache", "state")


def _digest(path: Path) -> Optional[str]:
    """Content identity of path: None if missing; symlinks by target; dirs by type."""
    try:
        if path.is_symlink():
            return "link:" + os.readlink(str(path))
        if path.is_dir():
            return "dir"
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except FileNotFoundError:
        return None
    except OSError as exc:
        return "unreadable:%s" % exc.errno


def _global_configs() -> List[Path]:
    xdg = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return [Path(os.path.expanduser("~/.gitconfig")), Path(xdg) / "git" / "config"]


class ConfigGuard:
    """Snapshot of the git config that applies to `checkout`; `changed()` lists what differs.

    Covered: the common dir's config and info/attributes, every worktrees/*/config*, the
    checkout's `.git` file and its worktree admin `commondir`/`config.worktree` (a rewritten
    pointer would send later git calls to another config), and the user's global git config.
    The paths are resolved when the guard is made, before untrusted code runs.
    """

    def __init__(self, checkout: Path) -> None:
        checkout = Path(checkout)
        dotgit = checkout / ".git"
        fixed = [dotgit]
        if dotgit.is_dir():
            common = dotgit
        else:
            text = dotgit.read_text(encoding="utf-8").strip()
            if not text.startswith("gitdir:"):
                raise ValueError("%s is not a git worktree pointer" % dotgit)
            admin = Path(text[len("gitdir:"):].strip())
            if not admin.is_absolute():
                admin = checkout / admin
            rel = (admin / "commondir").read_text(encoding="utf-8").strip()
            common = Path(rel) if os.path.isabs(rel) else admin / rel
            fixed += [admin / "commondir", admin / "config.worktree"]
        self.common = common.resolve()
        self.fixed = fixed + [self.common / "config", self.common / "info" / "attributes"] \
            + _global_configs()
        self.before = self._snapshot()

    def _snapshot(self) -> Dict[str, Optional[str]]:
        paths = list(self.fixed) + [Path(p) for p in sorted(glob.glob(
            str(self.common / "worktrees" / "*" / "config*")))]
        return {str(p): _digest(p) for p in paths}

    def changed(self) -> List[str]:
        after = self._snapshot()
        return sorted(k for k in set(self.before) | set(after)
                      if self.before.get(k) != after.get(k))
