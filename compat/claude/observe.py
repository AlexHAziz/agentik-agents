"""Convert native session status into bounded, read-only activity for a handoff."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

NATIVE = Path(__file__).resolve().parents[2] / "plugin/lib/claude-agents"
LIMIT = 1048576


def summarize(stream):
    raw = stream.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError("status_limit")
    doc = json.loads(raw)
    if (doc.get("schema") != "agentik.agents.sessions/1" or doc.get("ok") is not True
            or not isinstance(doc.get("agents"),list) or len(doc["agents"]) > 4096):
        raise ValueError("invalid_native_status")
    sessions = []
    for row in doc["agents"]:
        key = row.get("id")
        if not isinstance(key,str) or not 0 < len(key) <= 256:
            raise ValueError("invalid_session")
        turns = row.get("turns")
        sessions.append({"session":hashlib.sha256(key.encode()).hexdigest(),
                         "lane":row["lane"] if row.get("lane") in {"seat","helper","local","api"} else "unknown",
                         "turns":turns if type(turns) is int and 0 <= turns <= 2**31 else None})
    return {"version":1,"mode":"observe","capabilities":["observe"],"sessions":sessions}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path)
    args = parser.parse_args()
    try:
        if args.snapshot:
            with args.snapshot.open("rb") as f:
                result = summarize(f)
        else:
            with tempfile.TemporaryFile() as output:
                subprocess.run([sys.executable,"-I","-B",str(NATIVE),"status","--all","--json"],
                               stdout=output, stderr=subprocess.DEVNULL, check=True, timeout=20)
                output.seek(0)
                result = summarize(output)
        print(json.dumps(result))
        return 0
    except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError):
        print('{"status":"BLOCKED","reason":"invalid_or_unavailable_native_status"}')
        return 2


if __name__ == "__main__":
    sys.exit(main())
