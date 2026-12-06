"""Agentik's local model inventory and ordered code/regression draft pools."""
import argparse
import concurrent.futures
import http.client
import json
import os
from pathlib import Path
import sqlite3
import sys

PORTS = {"lm": 1234, "ollama": 27342}
ROLES = ("code", "regression")
EFFORTS = ("Light", "Standard", "High")
DEFAULT_DB = Path.home() / "Library/Application Support/Local AI Rig/model-pools.sqlite3"


class PoolError(ValueError):
    pass


def request(provider, path, body=None, timeout=7):
    # Direct loopback sockets keep system proxies and HTTP redirects out of this lane.
    connection = http.client.HTTPConnection("127.0.0.1", PORTS[provider], timeout=timeout)
    try:
        connection.request("GET" if body is None else "POST", path,
                           body=None if body is None else json.dumps(body).encode(),
                           headers={"Content-Type": "application/json"})
        response = connection.getresponse()
        raw = response.read(4_000_001)
        if len(raw) > 4_000_000:
            raise PoolError("The runtime returned too much data.")
        if response.status != 200:
            raise PoolError("The runtime returned HTTP %d." % response.status)
        return json.loads(raw)
    finally:
        connection.close()


def inventory_for(provider):
    models = []
    try:
        if provider == "lm":
            for row in request(provider, "/api/v1/models")["models"]:
                model = row["key"]
                instances = [i["id"] for i in row.get("loaded_instances", []) if i.get("id")]
                for name in dict.fromkeys(instances or [model]):
                    models.append({"id": "lm:"+name, "model": name, "provider": provider,
                                   "chat": row.get("type") == "llm", "kind": row.get("type", "unknown"),
                                   "detail": "Loaded" if name in instances else "Installed"})
        else:
            for row in request(provider, "/api/tags")["models"]:
                name = row["name"]
                info = request(provider, "/api/show", {"model": name})
                remote = any(x.get(k) for x in (row, info) for k in ("remote_host", "remote_model"))
                local = not remote and bool(info.get("model_info"))
                chat = local and "completion" in info.get("capabilities", [])
                models.append({"id": "ollama:"+name, "model": name, "provider": provider,
                               "chat": chat, "kind": "llm" if chat else "remote" if remote else "other",
                               "detail": "Installed" if local else "Unavailable for local inference"})
        return {"online": True, "models": models}
    except (OSError, http.client.HTTPException, ValueError, TypeError, KeyError) as exc:
        return {"online": False, "models": [], "error": str(exc)[:240]}


def inventory():
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as jobs:
        return dict(zip(PORTS, jobs.map(inventory_for, PORTS)))


def eligible(catalog):
    return {m["id"]: m for host in catalog.values() for m in host["models"] if m["chat"]}


def database(path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=8)
    db.execute("CREATE TABLE IF NOT EXISTS pools (role TEXT PRIMARY KEY, revision INTEGER NOT NULL, effort TEXT NOT NULL, ids TEXT NOT NULL)")
    with db:
        db.executemany("INSERT OR IGNORE INTO pools VALUES(?,0,?,'[]')",
                       [("code", "Standard"), ("regression", "Light")])
    return db


def read_pools(db):
    return {role: {"revision": rev, "effort": effort, "ids": json.loads(ids)}
            for role, rev, effort, ids in db.execute("SELECT role,revision,effort,ids FROM pools")}


def replace_pool(db, role, change, catalog):
    ids, effort, rev = change["ids"], change["effort"], change["revision"]
    if (role not in ROLES or not isinstance(ids, list) or len(ids) > 256
            or any(not isinstance(i, str) or len(i) > 300 for i in ids)
            or len(set(ids)) != len(ids) or effort not in EFFORTS or type(rev) is not int):
        raise PoolError("Invalid candidate list or effort.")
    with db:
        db.execute("BEGIN IMMEDIATE")
        previous = read_pools(db)[role]
        if rev != previous["revision"]:
            raise PoolError("Pool changed. Refresh and retry.")
        allowed = set(previous["ids"]) | set(eligible(catalog))
        if not set(ids) <= allowed:
            raise PoolError("Only discovered local chat models can be added.")
        if ids != previous["ids"] or effort != previous["effort"]:
            db.execute("UPDATE pools SET revision=revision+1,effort=?,ids=? WHERE role=?",
                       (effort, json.dumps(ids), role))
        return read_pools(db)


def resolve(pool, catalog):
    ready = eligible(catalog)
    for key in pool["ids"]:
        if key in ready:
            return {**ready[key], "effort":pool["effort"], "pool_revision":pool["revision"]}
    raise PoolError("The pool has no available local chat model.")


def completion(model, messages, effort):
    if (not isinstance(messages, list) or not 1 <= len(messages) <= 60 or effort not in EFFORTS
            or any(not isinstance(m, dict) or m.get("role") not in ("system", "user", "assistant")
                   or not isinstance(m.get("content"), str) for m in messages)
            or sum(len(m["content"]) for m in messages) > 65000):
        raise PoolError("The conversation is invalid or exceeds the context limit.")
    provider, name = model["provider"], model["model"]
    budget = {"Light": 640, "Standard": 1400, "High": 2400}[effort]
    body = {"model": name, "messages": messages, "stream": False}
    if provider == "lm":
        body.update(max_tokens=budget)
        data = request(provider, "/v1/chat/completions", body, timeout=240)
        content = data["choices"][0]["message"].get("content")
        ended = data["choices"][0].get("finish_reason")
    else:
        body["options"] = {"num_predict": budget}
        data = request(provider, "/api/chat", body, timeout=240)
        content = data["message"].get("content")
        ended = data.get("done_reason")
    if data.get("model") != name:
        raise PoolError("The runtime reported a different model than requested.")
    if not isinstance(content, str) or not content.strip():
        raise PoolError("The model produced no visible reply. Try higher effort or a shorter prompt.")
    return {"content": content.strip(), "model": name, "id": model["id"], "provider": provider,
            "finish": ended, "effort": effort}


def main(argv=None):
    parser = argparse.ArgumentParser(prog="rig.py model-pool", description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("op", choices=["inventory", "list", "set", "resolve", "chat", "draft"])
    parser.add_argument("--role", choices=ROLES)
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        if args.op in ("set", "resolve", "draft") and not args.role:
            raise PoolError("Select --role code or regression.")
        payload = json.load(sys.stdin) if args.op in ("set", "chat", "draft") else {}
        db = database(args.db.expanduser())
        try:
            pools = read_pools(db)
            if args.op == "list":
                result = pools
            else:
                catalog = inventory()
                if args.op == "inventory":
                    result = {"hosts": catalog, "pools": pools}
                elif args.op == "set":
                    result = replace_pool(db, args.role, payload, catalog)
                elif args.op == "chat":
                    model = eligible(catalog).get(payload["id"])
                    if not model:
                        raise PoolError("Selected planner is offline or does not support local chat.")
                    result = completion(model, payload["messages"], payload["effort"])
                else:
                    model = resolve(pools[args.role], catalog)
                    result = model if args.op == "resolve" else {
                        **completion(model, payload["messages"], model["effort"]),
                        "role": args.role, "pool_revision": model["pool_revision"]}
        finally:
            db.close()
        print(json.dumps(result))
        return 0
    except (OSError, ValueError, TypeError, IndexError, KeyError, sqlite3.Error, http.client.HTTPException) as exc:
        print(json.dumps({"error": str(exc)[:320] or "Local runtime failed."}))
        return 2


if __name__ == "__main__":
    sys.exit(main())

