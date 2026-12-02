"""Disposable, real after-write crash drill for the registered OpenHands profile."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

REPO=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(REPO/"core/supervisor"))
from manage import Journal,launch

EXPECTED=hashlib.sha256(b"Gaming PC verification complete.\n").hexdigest()
KEYS=["--run-id","recover-live","--attempt-id","one"]


def call(root,op,*args,expected=0):
    proc=subprocess.run([sys.executable,"-I","-B",str(REPO/"release/rig.py"),"--root",str(root),
                         "--project","pilot",op,*args],capture_output=True)
    if proc.returncode!=expected:
        raise ValueError(op+" returned "+str(proc.returncode)+" "+proc.stdout.decode()[:100])
    return json.loads(proc.stdout)


def crash(root):
    area=root/"projects/work/pilot/recover-live/one"
    meta=root/"projects/state/pilot/recover-live/one"
    journal=Journal(root/"journal")
    attempt=journal.status("pilot","recover-live")
    identity={k:attempt[k] for k in ("project","run_id","attempt_id","fence")}
    running_record=meta/"runtime"
    def cut(phase):
        if phase=="after_output":
            run=json.loads((running_record/"run.json").read_text())
            if (run.get("status")=="BLOCKED" and run.get("reason")=="interrupted_after_observed_write"
                    and run.get("candidate",{}).get("sha256")==EXPECTED and run["model_calls"]):
                os._exit(72)
    launch(journal,[sys.executable,"-B",str(REPO/"adapters/openhands/run.py"),
                    "--workspace",str(area),"--evidence",str(running_record),"--rules",str(meta/"rules.md"),
                    *KEYS,"--interrupt-after-write"],str(area),"rig-check.txt","artifact_only",
           env={"PATH":"/usr/local/bin:/opt/homebrew/bin:"+os.defpath},hook=cut,**identity)
    return 1


def drill(root,rules):
    assert not root.exists()
    assert call(root,"init")["mode"]=="observe"
    call(root,"register","--adapter","openhands")
    assert call(root,"opt-in")["mode"]=="managed"
    params=["--adapter","openhands","--path","rig-check.txt","--expected-sha256",EXPECTED,"--rules",str(rules)]
    start=call(root,"begin",*KEYS,*params)
    call(root,"handoff",*KEYS,"--seq","0")
    code=subprocess.run([sys.executable,"-I","-B",__file__,str(root),str(rules),"--crash"]).returncode
    if code!=72:
        raise ValueError("live worker did not reach the checked after-write interruption")
    pending=call(root,"status","--run-id","recover-live")["attempt"]
    assert pending["status"]=="running"
    rec=call(root,"recover",*KEYS)
    assert rec["status"]=="candidate" and rec["candidate_sha256"]==EXPECTED
    accepted=call(root,"accept",*KEYS)
    repeat=call(root,"accept",*KEYS)
    assert accepted["receipt_sha256"]==repeat["receipt_sha256"]
    second=["--run-id","inflight","--attempt-id","one"]
    call(root,"begin",*second,*params)
    reverted=call(root,"rollback")
    assert reverted["mode"]=="legacy"
    denial=call(root,"accept",*second,expected=2)
    call(root,"opt-in")
    denial_after_optin=call(root,"accept",*second,expected=2)
    call(root,"rollback")
    with sqlite3.connect(str(root/"journal/supervisor.sqlite")) as db:
        count=db.execute("SELECT count(*) FROM transitions WHERE status='accepted' AND project='pilot' AND run_id='recover-live'").fetchone()[0]
    assert count==1
    return {"status":"PASS","mode_before":"observe","mode_after":"legacy","reason":"interrupted_after_real_tool_write",
            "crash_exit":code,"rules_sha256":start["rules_sha256"],"recovered_digest":rec["candidate_sha256"],
            "acceptance_count":count,"retained_receipt_sha256":accepted["receipt_sha256"],
            "late_publication":denial,"late_after_new_epoch":denial_after_optin}


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root",type=Path)
    parser.add_argument("rules",type=Path)
    parser.add_argument("--crash",action="store_true")
    args=parser.parse_args()
    if args.crash:
        sys.exit(crash(args.root))
    result=drill(args.root,args.rules)
    (args.root/"drill.json").write_text(json.dumps(result,indent=2)+"\n")
    print(json.dumps(result))
