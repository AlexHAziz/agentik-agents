"""User-owned routing settings with a CLI-written sha256 sidecar.

The settings file is read by the fixed guard. A hand edit (or an evolving skill writing the
file) leaves the sidecar stale, so `load_settings` refuses it until the user runs
`python3 -m agentik_routing settings accept`. A missing file means zero-cloud defaults.
"""
import hashlib
import json
import os
import tempfile
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any, Dict, FrozenSet

ENV_VAR = "AGENTIK_ROUTING_SETTINGS"
ACCEPT_CMD = "python3 -m agentik_routing settings accept"


class SettingsError(Exception):
    pass


class SettingsTampered(SettingsError):
    pass


@dataclass(frozen=True)
class Settings:
    paid_budget_usd: float = 0.0
    cloud_enabled: bool = False
    approved_paid_models: FrozenSet[str] = frozenset()
    snapshot_push: bool = False
    disabled_models: FrozenSet[str] = frozenset()
    ask_above_usd: float = 5.0


def settings_path() -> Path:
    env = os.environ.get(ENV_VAR)
    return Path(env if env else "~/.config/agentik/routing-settings.json").expanduser()


def _sidecar(path: Path) -> Path:
    return path.with_name(path.name + ".sha256")


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _parse(data: bytes) -> Settings:
    try:
        doc = json.loads(data.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as e:
        raise SettingsError("settings file is not valid JSON: %s" % e)
    if not isinstance(doc, dict):
        raise SettingsError("settings file must hold a JSON object")
    known = {f.name for f in fields(Settings)}
    unknown = sorted(set(doc) - known)
    if unknown:
        raise SettingsError("unknown settings key: %s" % ", ".join(unknown))
    kw = {}  # type: Dict[str, Any]
    if "paid_budget_usd" in doc:
        v = doc["paid_budget_usd"]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0 or v != v \
                or v == float("inf"):
            raise SettingsError("paid_budget_usd must be a finite number >= 0")
        kw["paid_budget_usd"] = float(v)
    for k in ("cloud_enabled", "snapshot_push"):
        if k in doc:
            if not isinstance(doc[k], bool):
                raise SettingsError("%s must be true or false" % k)
            kw[k] = doc[k]
    for k in ("approved_paid_models", "disabled_models"):
        if k in doc:
            v = doc[k]
            if not isinstance(v, list) or not all(isinstance(m, str) and m for m in v):
                raise SettingsError("%s must be a list of model names" % k)
            kw[k] = frozenset(v)
    if "ask_above_usd" in doc:
        v = doc["ask_above_usd"]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not v > 0 \
                or v == float("inf"):
            raise SettingsError("ask_above_usd must be a finite number > 0")
        kw["ask_above_usd"] = float(v)
    return Settings(**kw)


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, str(path))
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def _write_sidecar(path: Path) -> None:
    _atomic_write(_sidecar(path), (_digest(path.read_bytes()) + "\n").encode("ascii"))


def load_settings(path: Path) -> Settings:
    path = Path(path)
    if not path.exists():
        return Settings()
    data = path.read_bytes()
    try:
        want = _sidecar(path).read_text().strip()
    except OSError:
        want = ""
    if want != _digest(data):
        raise SettingsTampered(
            "%s does not match its sha256 sidecar (edited by hand or sidecar missing); "
            "review it, then run: %s" % (path, ACCEPT_CMD))
    return _parse(data)


def save_settings(path: Path, s: Settings) -> None:
    path = Path(path)
    doc = {
        "paid_budget_usd": s.paid_budget_usd,
        "cloud_enabled": s.cloud_enabled,
        "approved_paid_models": sorted(s.approved_paid_models),
        "snapshot_push": s.snapshot_push,
        "disabled_models": sorted(s.disabled_models),
        "ask_above_usd": s.ask_above_usd,
    }
    data = (json.dumps(doc, indent=2, sort_keys=True) + "\n").encode("utf-8")
    _parse(data)  # never write a file the loader would reject
    _atomic_write(path, data)
    _write_sidecar(path)


def accept_settings(path: Path) -> Settings:
    path = Path(path)
    if not path.exists():
        raise SettingsError("no settings file at %s" % path)
    s = _parse(path.read_bytes())
    _write_sidecar(path)
    return s
