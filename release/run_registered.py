"""Launch a pinned single-file executable with read-only inputs and no network."""
import hashlib
import json
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/"adapter-kit"),str(ROOT/"core/exec"),str(ROOT/"core/policy")]
from protocol import manifest, interpret
from child import invoke
from checker import read_file

IMAGE = "ghcr.io/openhands/agent-canvas@sha256:4c7c30abf4a3584665cdd6e5ddd4ceb10ec4604bcb81afc9c33da3df3f2132bb"


def main():
    plan=json.loads(read_file(Path(sys.argv[1]),16384))
    path=Path(plan["manifest"])
    spec,exe=manifest(path)
    program=read_file(exe)
    rules=read_file(Path(plan["rules"]),32768)
    for source,key in [(program,"executable_sha256"),(rules,"rules_sha256"),(read_file(path),"manifest_sha256")]:
        if hashlib.sha256(source).hexdigest()!=plan[key]:
            return 2
    out=Path.cwd()
    docker=shutil.which("docker",path="/usr/local/bin:/opt/homebrew/bin:/usr/bin")
    if not docker:
        return 2
    with tempfile.TemporaryDirectory(prefix="registered-adapter-") as temp:
        stage=Path(temp)
        inputs=stage/"in"
        inputs.mkdir()
        approved=sorted(Path(plan["input_dir"]).iterdir())
        if len(approved)>16:
            return 2
        for f in approved:
            if f.name=="project-rules.md" or f.is_symlink() or not f.is_file():
                return 2
            (inputs/f.name).write_bytes(read_file(f))
        (inputs/"project-rules.md").write_bytes(rules)
        staged=stage/"worker"
        staged.write_bytes(program)
        staged.chmod(0o755)
        container_name="registered-"+secrets.token_hex(10)
        argv=[docker,"run","--pull=never","--name",container_name,"--rm","-i","--network=none",
              "--cap-drop=ALL","--security-opt=no-new-privileges","--log-driver=none","--read-only",
              "--pids-limit=48","--memory=256m","--cpus=1","--tmpfs","/tmp:rw,mode=1777,size=32m",
              "-e","HOME=/tmp","-e","PYTHONDONTWRITEBYTECODE=1","--workdir","/outputs"]
        for mounted,target,rw in [(staged,"/adapter/worker",False),(inputs,"/inputs",False),(out,"/outputs",True)]:
            if "," in str(mounted):
                return 2
            argv.extend(["--mount",f"type=bind,source={mounted},target={target}"+("" if rw else ",readonly")])
        argv.extend(["--entrypoint","/adapter/worker",IMAGE])
        task={"schema_major":1,"schema_minor":0,"adapter":spec["adapter"],"operation":"start",
              "run_id":plan["run_id"],"attempt_id":plan["attempt_id"],"input_dir":"/inputs","output_dir":"/outputs",
              "rules":{"path":"project-rules.md","sha256":plan["rules_sha256"]}}
        try:
            stream=invoke(argv,json.dumps(task).encode()+b"\n",out,timeout=45)
        finally:
            subprocess.run([docker,"rm","-f",container_name],capture_output=True,timeout=15)
        event=interpret(task,0,stream,out,allowed_kinds=("file",))
        return 0 if event.get("candidate",{}).get("path")==plan["output"] else 2


if __name__=="__main__":
    try:
        sys.exit(main())
    except (ValueError,OSError,TypeError,KeyError,subprocess.SubprocessError):
        sys.exit(2)
