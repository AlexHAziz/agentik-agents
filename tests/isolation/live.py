"""Exercise two real offline containers against unrelated registered project workspaces."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]


def execute(argv):
    return subprocess.run(argv, capture_output=True, timeout=50, text=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        registry = Path(tmp).resolve()/"authority"
        areas = {}
        for project in ("alpha", "beta"):
            base = ["--root", str(registry), "--project", project]
            identity = ["--run-id", "r1", "--attempt-id", "a1"]
            digest = hashlib.sha256((project+"\n").encode()).hexdigest()
            cli = [sys.executable, "-I", "-B", str(ROOT/"core/receipts/scoped.py")]
            if execute(cli+["init"]+base).returncode:
                raise ValueError("policy_init")
            auth = execute(cli+["authorize"]+base+identity+["--kind","file","--path","out.txt","--expected-id",digest])
            if auth.returncode:
                raise ValueError("authorization")
            area = Path(json.loads(auth.stdout)["workspace"])
            (area/"input.txt").write_text(project+"\n")
            (area/"other-output.txt").write_text(project+" private output")
            areas[project] = area
        results = []
        for project, neighbor in (("alpha","beta"),("beta","alpha")):
            area, other = areas[project], areas[neighbor]
            (area/"sibling.txt").symlink_to(other/"input.txt")
            shell = ('set -eu; test -r input.txt || exit 31; test ! -r sibling.txt || exit 32; test ! -r "$1" || exit 33; '
                     'test ! -e "$2" || exit 34; test ! -S /var/run/docker.sock || exit 35; '
                     'test -z "$(ip route)" || exit 36; ! ip route get 192.0.2.1 >/dev/null 2>&1 || exit 37; '
                     'test ! -r "$3" || exit 38; cat input.txt > out.txt')
            cmd = [sys.executable, "-I", "-B", str(ROOT/"core/policy/confine.py"), "--root",str(registry),
                   "--project",project,"--run-id","r1","--attempt-id","a1","--image",args.image,
                   "/bin/sh","-c",shell,"check",str(other/"input.txt"),str(registry/"state"),str(other/"other-output.txt")]
            r = execute(cmd)
            if r.returncode or (area/"out.txt").read_bytes() != (area/"input.txt").read_bytes():
                print(json.dumps({"status":"BLOCKED","project":project,"exit":r.returncode}))
                return 2
            results.append({"project":project,"own_read_write":True,"neighbor_input_absent":True,
                            "neighbor_link_unreadable":True,"protected_state_absent":True,
                            "docker_socket_absent":True,"ipv4_routes":[],"external_route_unavailable":True, "neighbor_output_absent":True})
        print(json.dumps({"status":"PASS","image":args.image,"checks":results},sort_keys=True))
        return 0


if __name__ == "__main__":
    sys.exit(main())
