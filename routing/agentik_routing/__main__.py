"""CLI: python3 -m agentik_routing settings show|set KEY VALUE|accept"""
import dataclasses
import json
import sys
from typing import List

from .settings import (Settings, SettingsError, accept_settings, load_settings,
                       save_settings, settings_path)

USAGE = "usage: agentik_routing settings show | set KEY VALUE | accept"
KEYS = ("paid_budget_usd", "cloud_enabled", "approved_paid_models", "snapshot_push")


def _coerce(key: str, value: str):
    if key == "paid_budget_usd":
        try:
            return float(value)
        except ValueError:
            raise SettingsError("paid_budget_usd must be a number")
    if key in ("cloud_enabled", "snapshot_push"):
        if value not in ("true", "false"):
            raise SettingsError("%s must be true or false" % key)
        return value == "true"
    return frozenset(m.strip() for m in value.split(",") if m.strip())


def _as_json(s: Settings) -> str:
    d = dataclasses.asdict(s)
    d["approved_paid_models"] = sorted(s.approved_paid_models)
    return json.dumps(d, indent=2, sort_keys=True)


def _run(argv: List[str]) -> int:
    if len(argv) < 2 or argv[0] != "settings":
        raise SettingsError(USAGE)
    cmd, path = argv[1], settings_path()
    if cmd == "show" and len(argv) == 2:
        print(_as_json(load_settings(path)))
    elif cmd == "set" and len(argv) == 4:
        if argv[2] not in KEYS:
            raise SettingsError("unknown key %s (one of: %s)" % (argv[2], ", ".join(KEYS)))
        s = dataclasses.replace(load_settings(path), **{argv[2]: _coerce(argv[2], argv[3])})
        save_settings(path, s)
    elif cmd == "accept" and len(argv) == 2:
        accept_settings(path)
    else:
        raise SettingsError(USAGE)
    return 0


def main(argv: List[str]) -> int:
    try:
        return _run(argv)
    except SettingsError as e:
        print("agentik_routing: %s" % e, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
