"""Run public v1 conformance checks against a trusted, installed adapter."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

from protocol import OPERATIONS, TERMINALS, ProtocolError, collect, interpret, manifest


def exercise(manifest_file, input_dir=None, rules=None):
    spec, program = manifest(manifest_file.resolve())
    results = []
    for op in sorted(OPERATIONS):
        with tempfile.TemporaryDirectory(prefix="adapter-v1-") as directory:
            scratch = Path(directory)
            inputs, outputs = scratch / "inputs", scratch / "outputs"
            if input_dir:
                shutil.copytree(input_dir, inputs)
            else:
                inputs.mkdir()
                (inputs / "note.txt").write_bytes(b"museum fixture\n")
            outputs.mkdir()
            task = {"schema_major":1, "schema_minor":0, "adapter":spec["adapter"],
                    "operation":op, "run_id":"test-run", "attempt_id":"test-attempt",
                    "input_dir":str(inputs), "output_dir":str(outputs)}
            if rules:
                data = rules.read_bytes()
                (inputs / "project-rules.md").write_bytes(data)
                task["rules"] = {"path":"project-rules.md", "sha256":hashlib.sha256(data).hexdigest()}
            try:
                terminal = interpret(task, *collect(program, task, scratch), outputs)
                if op in spec["capabilities"]:
                    passed = terminal["type"] == TERMINALS[op]
                else:
                    passed = terminal == {"type":"error", "reason":"unsupported_operation"}
                result = {"operation":op, "pass":passed, "result":terminal}
            except (ProtocolError, OSError, subprocess.SubprocessError, ValueError, TypeError):
                result = {"operation":op, "pass":False, "reason":"invalid_response"}
            results.append(result)
            if op == "observe":
                try:
                    unknown = dict(task, schema_major=999)
                    terminal = interpret(unknown, *collect(program, unknown, scratch), outputs)
                    rejected = terminal == {"type":"error", "reason":"unsupported_version"}
                except (ProtocolError, OSError, ValueError, subprocess.SubprocessError):
                    rejected = False
                results.append({"operation":"reject_unknown_major", "pass":rejected})
    return {"schema_major":1, "adapter":spec["adapter"], "checks":results,
            "pass":all(item["pass"] for item in results)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--input-dir", type=Path)
    parser.add_argument("--rules", type=Path)
    args = parser.parse_args()
    try:
        result = exercise(args.manifest, args.input_dir, args.rules)
    except (ProtocolError, OSError, ValueError):
        result = {"pass":False, "reason":"invalid_registration_or_inputs"}
    print(json.dumps(result, sort_keys=True))
    return 0 if result["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
