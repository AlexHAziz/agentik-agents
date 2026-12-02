"""Run registered profiles through the packaged CLI, its journal and its scoped verifier."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys

REPO=Path(__file__).resolve().parents[2]
ROWS={
    "text-worker":("brief.txt","8afce3a0b87f085edfaa7633f2b64fe6cbd4d9c17b110d193b5319778c816edf"),
    "openhands":("rig-check.txt","f31afba42f07fb445c5f083e504ad6b38a564bf94b059f99a0ea40687473597c"),
    "opencode":("result.py","8dd3a29810a1c6c9ade7a00feb494541d0e66c0b3a26b58d542356909fcd0ff5")
}


def exercise(root, names, binary):
    prefix=[sys.executable,"-I","-B",str(REPO/"release/rig.py"),"--root",str(root),"--project","museum"]
    def command(*args):
        proc=subprocess.run([*prefix,*map(str,args)],capture_output=True)
        if proc.returncode:
            raise ValueError(str(args[0])+" failed: "+proc.stdout.decode()[:160])
        return json.loads(proc.stdout)
    assert command("init")["mode"]=="observe"
    text_worker=REPO/"examples/text-worker"
    for name in names:
        extra=[]
        if name=="text-worker":
            extra=["--manifest",text_worker/"manifest.json"]
        if name=="opencode":
            extra=["--binary",binary]
        command("register","--adapter",name,*extra)
    assert command("opt-in")["mode"]=="managed"
    evidence=[]
    rules=REPO/"qualification/acp/rules.md"
    rule_hash=hashlib.sha256(rules.read_bytes()).hexdigest()
    for name in names:
        filename,expected=ROWS[name]
        ids=["--run-id",name,"--attempt-id","one"]
        started=command("begin","--adapter",name,*ids,"--path",filename,"--expected-sha256",expected,"--rules",rules)
        assert started["rules_sha256"]==rule_hash
        command("handoff",*ids,"--seq","1")
        extras=["--inputs",text_worker/"fixture"] if name=="text-worker" else []
        result=command("dispatch",*ids,*extras)
        assert result["status"]=="candidate",result
        assert command("recover",*ids)["candidate_sha256"]==expected
        accepted=command("accept",*ids)
        receipt=Path(accepted["receipt"])
        immutable_file=receipt.with_name(expected+".bin")
        assert hashlib.sha256(immutable_file.read_bytes()).hexdigest()==expected
        if name=="text-worker":
            subprocess.run([sys.executable,"-I","-B",str(text_worker/"verify.py"),str(immutable_file)],check=True)
        current=command("status","--run-id",name)
        assert current["attempt"]["receipt_sha256"]==accepted["receipt_sha256"]
        evidence.append({"adapter":name,"status":accepted["status"],"rules_sha256":rule_hash,
                         "artifact_sha256":expected,"project_receipt_sha256":accepted["receipt_sha256"]})
    assert command("rollback")["mode"]=="legacy"
    return {"status":"PASS","profiles":evidence,"final_mode":"legacy"}


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root",type=Path)
    parser.add_argument("--binary",type=Path)
    parser.add_argument("--profiles",nargs="+",choices=list(ROWS),default=["text-worker"])
    args=parser.parse_args()
    if args.root.exists() or ("opencode" in args.profiles and not args.binary):
        parser.error("supply fresh state and the installed binary for OpenCode")
    report=exercise(args.root,args.profiles,args.binary)
    (args.root/"qualification.json").write_text(json.dumps(report,indent=2)+"\n")
    print(json.dumps(report))
