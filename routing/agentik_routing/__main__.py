"""CLI: python3 -m agentik_routing settings show|set KEY VALUE|disable MODEL|enable MODEL|accept"""
import dataclasses
import json
import sys
from pathlib import Path
from typing import List

from .settings import (Settings, SettingsError, accept_settings, load_settings,
                       save_settings, settings_path)

USAGE = ("usage: agentik_routing settings show | set KEY VALUE | disable MODEL"
         " | enable MODEL | accept"
         " | snapshot --repo PATH [--db PATH] [--pool NAME] [--push]")
KEYS = ("paid_budget_usd", "cloud_enabled", "approved_paid_models", "snapshot_push",
        "disabled_models", "ask_above_usd")


def _coerce(key: str, value: str):
    if key in ("paid_budget_usd", "ask_above_usd"):
        try:
            return float(value)
        except ValueError:
            raise SettingsError("%s must be a number" % key)
    if key in ("cloud_enabled", "snapshot_push"):
        if value not in ("true", "false"):
            raise SettingsError("%s must be true or false" % key)
        return value == "true"
    return frozenset(m.strip() for m in value.split(",") if m.strip())


def _as_json(s: Settings) -> str:
    d = dataclasses.asdict(s)
    d["approved_paid_models"] = sorted(s.approved_paid_models)
    d["disabled_models"] = sorted(s.disabled_models)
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
    elif cmd in ("disable", "enable") and len(argv) == 3 and argv[2].strip():
        s = load_settings(path)
        model = argv[2].strip()
        off = s.disabled_models | {model} if cmd == "disable" else s.disabled_models - {model}
        save_settings(path, dataclasses.replace(s, disabled_models=frozenset(off)))
    elif cmd == "accept" and len(argv) == 2:
        accept_settings(path)
    else:
        raise SettingsError(USAGE)
    return 0


def _snapshot(argv: List[str]) -> int:
    import argparse
    from .records import summary
    from .snapshot import snapshot
    ap = argparse.ArgumentParser(prog="agentik_routing snapshot")
    ap.add_argument("--repo", required=True)
    ap.add_argument("--db")
    ap.add_argument("--pool", default="local")
    ap.add_argument("--push", action="store_true")
    try:
        args = ap.parse_args(argv)
    except SystemExit as e:
        return 2 if e.code else 0
    push = args.push or load_settings(settings_path()).snapshot_push
    metrics = summary(Path(args.db), pool=args.pool) if args.db else None
    sha = snapshot(Path(args.repo), metrics=metrics, push=push)
    print(sha or "unchanged")
    return 0


def main(argv: List[str]) -> int:
    try:
        if argv and argv[0] == "snapshot":
            return _snapshot(argv[1:])
        return _run(argv)
    except SettingsError as e:
        print("agentik_routing: %s" % e, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
