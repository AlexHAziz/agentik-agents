"""Executor configuration: tool paths, model-swap commands and state directories."""
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Optional, Tuple

ENV_VAR = "AGENTIK_EXEC_CONFIG"
_STATE = Path("~/.local/state/agentik")


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class ExecConfig:
    opencode: str = "opencode"
    codex: str = "codex"
    codex_home: Optional[Path] = None
    swap: Mapping[str, Tuple[str, ...]] = field(default_factory=dict)
    lock_dir: Path = _STATE.expanduser() / "locks"
    log_dir: Path = _STATE.expanduser() / "logs"


def _str(v: Any, key: str) -> str:
    if not isinstance(v, str) or not v:
        raise ConfigError("%s must be a non-empty string" % key)
    return v


def _path(v: Any, key: str) -> Path:
    return Path(_str(v, key)).expanduser()


def _swap(v: Any) -> Mapping[str, Tuple[str, ...]]:
    if not isinstance(v, dict):
        raise ConfigError("swap must be an object of endpoint -> argv")
    out = {}
    for endpoint, argv in v.items():
        if (not isinstance(argv, list) or not argv
                or not all(isinstance(a, str) for a in argv)):
            raise ConfigError("swap[%r] must be a non-empty list of strings" % endpoint)
        out[endpoint] = tuple(argv)
    return out


def load_config(path: Optional[Path]) -> ExecConfig:
    if path is None and os.environ.get(ENV_VAR):
        path = Path(os.environ[ENV_VAR])
    if path is None:
        return ExecConfig()
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ConfigError("cannot read %s: %s" % (path, e))
    if not isinstance(doc, dict):
        raise ConfigError("config must be a JSON object")
    known = {"opencode", "codex", "codex_home", "swap", "lock_dir", "log_dir"}
    extra = sorted(set(doc) - known)
    if extra:
        raise ConfigError("unknown config keys: %s" % ", ".join(extra))
    kw = {}
    for k in ("opencode", "codex"):
        if k in doc:
            kw[k] = _str(doc[k], k)
    for k in ("codex_home", "lock_dir", "log_dir"):
        if k in doc:
            kw[k] = _path(doc[k], k)
    if "swap" in doc:
        kw["swap"] = _swap(doc["swap"])
    return ExecConfig(**kw)
