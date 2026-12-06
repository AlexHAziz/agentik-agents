#!/usr/bin/env python3
"""Opt-in project control for operator-registered local adapters and independent receipts."""
import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

REPO = Path(__file__).resolve().parents[1]
PROJECT_EDIT_PROFILE = "openhands-project-edit"
sys.path[:0] = [str(REPO/"adapter-kit"), str(REPO/"core/journal"), str(REPO/"core/receipts")]
from protocol import manifest
from store import Journal, identifier
import scoped


def digest(data):
    return hashlib.sha256(data).hexdigest()


def check_binary(path):
    h=hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda:stream.read(1048576),b""):
            h.update(chunk)
    if h.hexdigest()!="ef8514274321679d97f1c7f2ad251890d7f073f2fca743859f379bff55085ac8":
        raise ValueError("opencode_binary_digest_mismatch")


def control(cli, *args, payload=None):
    proc = subprocess.run([sys.executable,"-I","-B",str(cli),*map(str,args)],
                          input=json.dumps(payload).encode() if payload is not None else None,
                          capture_output=True,check=False)
    data = json.loads(proc.stdout)
    if proc.returncode:
        raise ValueError(data.get("reason","operation_blocked"))
    return data


def scope(args, operation, *other):
    keys = ["--root",args.root/"projects","--project",args.project]
    if operation != "init":
        keys += ["--run-id",args.run_id,"--attempt-id",args.attempt_id]
    return control(REPO/"core/receipts/scoped.py",operation,*keys,*other)


def identity(args, current):
    if current["attempt_id"] != args.attempt_id:
        raise ValueError("stale_attempt")
    return {k:current[k] for k in ("project","run_id","attempt_id","fence")}


@contextmanager
def lock(root, project):
    fd=os.open(root/(project+".lck"),os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def state_tables(db):
    db.execute("CREATE TABLE IF NOT EXISTS projects(project TEXT PRIMARY KEY,mode TEXT,epoch INTEGER)")
    db.execute("CREATE TABLE IF NOT EXISTS registrations(project TEXT,adapter TEXT,form TEXT,descriptor TEXT,PRIMARY KEY(project,adapter))")
    db.execute("CREATE TABLE IF NOT EXISTS dispatches(project TEXT,run TEXT,attempt TEXT,epoch INTEGER,adapter TEXT,rules TEXT,PRIMARY KEY(project,run,attempt))")


def operate(args):
    identifier(args.project)
    for field in ("run_id","attempt_id","adapter"):
        if getattr(args,field,None):
            identifier(getattr(args,field))
    scoped.private_directory(args.root)
    journal=Journal(args.root/"journal")
    with lock(args.root,args.project):
        with journal.transaction() as db:
            state_tables(db)
            project=db.execute("SELECT mode,epoch FROM projects WHERE project=?",(args.project,)).fetchone()
        if args.op=="init":
            scope(args,"init")
            with journal.transaction() as db:
                db.execute("INSERT OR IGNORE INTO projects VALUES(?,'observe',0)",(args.project,))
            return {"mode":project["mode"] if project else "observe"}
        if not project:
            raise ValueError("unknown_project")
        if args.op=="register":
            if project["mode"]=="managed":
                raise ValueError("stop_before_registering")
            if args.adapter == PROJECT_EDIT_PROFILE:
                raise ValueError("use_project_task_registration")
            if args.manifest:
                path=args.manifest.resolve(strict=True)
                spec,exe=manifest(path)
                if spec["adapter"]!=args.adapter or "start" not in spec["capabilities"]:
                    raise ValueError("registration_mismatch")
                descriptor={"manifest":str(path),"manifest_sha256":digest(path.read_bytes()),
                            "executable_sha256":digest(exe.read_bytes())}
                form="executable"
            else:
                if args.adapter not in {"openhands","opencode"}:
                    raise ValueError("unsupported_live_profile")
                descriptor={"profile":args.adapter}
                if args.adapter=="opencode":
                    if not args.binary:
                        raise ValueError("missing_local_binary")
                    binary=args.binary.resolve(strict=True)
                    check_binary(binary)
                    descriptor["binary"]=str(binary)
                form="external"
            with journal.transaction() as db:
                db.execute("INSERT OR REPLACE INTO registrations VALUES(?,?,?,?)",
                           (args.project,args.adapter,form,json.dumps(descriptor)))
            return {"status":"registered","adapter":args.adapter,"kind":form}
        if args.op=="opt-in":
            with journal.transaction() as db:
                if not db.execute("SELECT 1 FROM registrations WHERE project=?",(args.project,)).fetchone():
                    raise ValueError("register_an_adapter")
                if project["mode"]!="managed":
                    db.execute("UPDATE projects SET mode='managed',epoch=epoch+1 WHERE project=?",(args.project,))
            return {"mode":"managed"}
        if args.op=="rollback":
            # Epoch invalidation is durable before fencing the individual attempts.
            with journal.transaction() as db:
                db.execute("UPDATE projects SET mode='legacy',epoch=epoch+1 WHERE project=? AND mode!='legacy'",(args.project,))
                rows=db.execute("SELECT project,run_id,attempt_id,fence FROM attempts WHERE project=? AND status NOT IN ('accepted','retired')",(args.project,)).fetchall()
            for row in rows:
                journal.cancel(**dict(row))
            return {"mode":"legacy","fenced":len(rows)}
        if args.op=="status":
            if args.run_id:
                return {"mode":project["mode"],"attempt":journal.status(args.project,args.run_id)}
            return dict(project)
        if project["mode"]!="managed":
            raise ValueError("project_not_managed")
        if args.op=="begin":
            with journal.transaction() as db:
                registration=db.execute("SELECT form FROM registrations WHERE project=? AND adapter=?",(args.project,args.adapter)).fetchone()
            if not registration:
                raise ValueError("unregistered_adapter")
            if args.adapter == PROJECT_EDIT_PROFILE or registration["form"] == "project-task":
                raise ValueError("use_project_task_registration")
            rule_path=args.rules.parent.resolve(strict=True)/args.rules.name
            rules=scoped.checker.read_file(rule_path,32768)
            if not rules:
                raise ValueError("empty_rules")
            keys=(args.project,args.run_id,args.attempt_id)
            with journal.transaction() as db:
                old=db.execute("SELECT epoch,adapter,rules FROM dispatches WHERE project=? AND run=? AND attempt=?",keys).fetchone()
                binding=(project["epoch"],args.adapter,digest(rules))
                if old and tuple(old)!=binding:
                    raise ValueError("stale_dispatch_binding")
            area=scope(args,"authorize","--kind","file","--path",args.path,"--expected-id",args.expected_sha256)
            meta=scoped.state(args.root/"projects",*keys)
            scoped.immutable(meta/"rules.md",rules)
            # Auxiliary records can be completed on identical retry after interruption.
            current=journal.claim(*keys,owner="rig")
            if current["status"] not in {"intent","launching","running","candidate","verified","accepted"}:
                raise ValueError("attempt_fenced")
            with journal.transaction() as db:
                db.execute("INSERT OR IGNORE INTO dispatches VALUES(?,?,?,?,?,?)",(*keys,*binding))
            return {**current,"workspace":area["workspace"],"rules_sha256":digest(rules)}
        keys=(args.project,args.run_id,args.attempt_id)
        with journal.transaction() as db:
            recorded=db.execute("SELECT * FROM dispatches WHERE project=? AND run=? AND attempt=?",keys).fetchone()
            if not recorded or recorded["epoch"]!=project["epoch"]:
                raise ValueError("attempt_fenced")
            reg=db.execute("SELECT * FROM registrations WHERE project=? AND adapter=?",(args.project,recorded["adapter"])).fetchone()
        current=journal.status(args.project,args.run_id)
        ident=identity(args,current)
        area=scoped.workspace(args.root/"projects",*keys)
        meta=scoped.state(args.root/"projects",*keys)
        auth=json.loads(scoped.checker.read_file(meta/"authorization.json",16384))
        if digest(scoped.checker.read_file(meta/"rules.md",32768))!=recorded["rules"]:
            raise ValueError("rules_changed")
        if args.op=="handoff":
            return journal.event(seq=args.seq,event={"type":"handoff"},**ident)
        if args.op=="recover":
            return control(REPO/"core/supervisor/manage.py","--state",journal.root,"recover",payload=ident)
        if args.op=="accept":
            if current["status"] not in {"candidate","verified","accepted"}:
                raise ValueError("attempt_not_eligible")
            proof=scope(args,"verify")
            proof=scope(args,"release")
            journal.candidate(candidate_kind=proof["candidate_kind"],candidate_id=proof["candidate_id"],
                              candidate_sha256=proof["candidate_sha256"],**ident)
            journal.verified(proof=proof,**ident)
            return {**journal.publish(**ident),"rules_sha256":recorded["rules"],"receipt":str(meta/"receipt.json")}
        if args.op!="dispatch":
            raise ValueError("unsupported_operation")
        if current["status"]!="intent":
            return current
        descriptor=json.loads(reg["descriptor"])
        pool_role=getattr(args,"model_pool",None)
        route_file=meta/"model-route.json"
        pool_route=None
        if pool_role or route_file.exists():
            if descriptor.get("profile")!="openhands":
                raise ValueError("pool_requires_openhands_adapter")
            if route_file.exists():
                pool_route=json.loads(scoped.checker.read_file(route_file,16384))
                if pool_role and pool_route["role"]!=pool_role:
                    raise ValueError("attempt_pool_already_bound")
            else:
                sys.path.insert(0,str(REPO/"release"))
                import agentik_model_pool as mp
                db=mp.database(mp.DEFAULT_DB)
                try:
                    selected=mp.resolve(mp.read_pools(db)[pool_role],mp.inventory())
                finally:
                    db.close()
                pool_route={"role":pool_role,"model":selected["model"],"port":mp.PORTS[selected["provider"]],
                            "pool_revision":selected["pool_revision"]}
                scoped.immutable(route_file,scoped.encoded(pool_route))
        if reg["form"]=="executable":
            path=Path(descriptor["manifest"])
            spec,exe=manifest(path)
            if digest(path.read_bytes())!=descriptor["manifest_sha256"] or digest(exe.read_bytes())!=descriptor["executable_sha256"]:
                raise ValueError("registration_changed")
            if not args.inputs or not args.inputs.is_dir():
                raise ValueError("invalid_inputs")
            plan={**descriptor,"input_dir":str(args.inputs.resolve(strict=True)),
                  "rules":str(meta/"rules.md"),"rules_sha256":recorded["rules"],"output":auth["candidate_path"],
                  "run_id":args.run_id,"attempt_id":args.attempt_id}
            scoped.immutable(meta/"launch.json",scoped.encoded(plan))
            argv=[sys.executable,"-I","-B",str(REPO/"release/run_registered.py"),str(meta/"launch.json")]
        else:
            if descriptor["profile"]=="openhands":
                runtime=REPO/"adapters/openhands/run.py"
                extra=["--run-id",args.run_id,"--attempt-id",args.attempt_id]
                if pool_route:
                    extra.extend(["--model",pool_route["model"],"--port",str(pool_route["port"])])
            else:
                check_binary(Path(descriptor["binary"]))
                runtime=REPO/"adapters/acp/qualify.py"
                extra=["--binary",descriptor["binary"]]
            argv=[sys.executable,"-B",str(runtime),"--workspace",str(area),"--evidence",str(meta/"runtime"),
                  "--rules",str(meta/"rules.md"),*extra]
        launch={**ident,"argv":argv,"cwd":str(area),"output":auth["candidate_path"],"effects":"artifact_only",
                "env":{"PATH":"/usr/local/bin:/opt/homebrew/bin:"+os.defpath}}
    # The durable supervisor rechecks the fenced identity immediately before launch.
    return control(REPO/"core/supervisor/manage.py","--state",journal.root,"launch",payload=launch)


def main():
    if sys.argv[1:2] == ["model-pool"]:
        sys.path.insert(0, str(REPO / "release"))
        from agentik_model_pool import main as pool_main
        return pool_main(sys.argv[2:])
    if sys.argv[1:2] == ["project-task"]:
        sys.path.insert(0, str(REPO / "release"))
        from project_task import main as project_main
        return project_main(sys.argv[2:])
    p=argparse.ArgumentParser(description=__doc__,
                            epilog="For independently reviewed project code edits, use rig.py project-task --help.")
    p.add_argument("--root",required=True,type=Path)
    p.add_argument("--project",required=True)
    subs=p.add_subparsers(dest="op",required=True)
    for op in ("init","register","opt-in","status","rollback","begin","dispatch","accept","recover","handoff"):
        cmd=subs.add_parser(op)
        if op in {"register","begin"}:
            cmd.add_argument("--adapter",required=True)
        if op=="register":
            cmd.add_argument("--manifest",type=Path)
            cmd.add_argument("--binary",type=Path)
        if op in {"begin","dispatch","accept","recover","handoff","status"}:
            cmd.add_argument("--run-id",required=op!="status")
        if op in {"begin","dispatch","accept","recover","handoff"}:
            cmd.add_argument("--attempt-id",required=True)
        if op=="begin":
            cmd.add_argument("--path",required=True)
            cmd.add_argument("--expected-sha256",required=True)
            cmd.add_argument("--rules",required=True,type=Path)
        if op=="dispatch":
            cmd.add_argument("--inputs",type=Path)
            cmd.add_argument("--model-pool",choices=("code","regression"),
                             help="bind an OpenHands attempt to the first available local pool member")
        if op=="handoff":
            cmd.add_argument("--seq",required=True,type=int)
    args=p.parse_args()
    try:
        args.root=args.root.parent.resolve(strict=True)/args.root.name
        result=operate(args)
    except (OSError,ValueError,TypeError,KeyError,sqlite3.Error,subprocess.SubprocessError):
        print(json.dumps({"status":"BLOCKED","reason":"invalid_or_fenced_request"}))
        return 2
    print(json.dumps(result,sort_keys=True))
    return 0


if __name__=="__main__":
    sys.exit(main())
