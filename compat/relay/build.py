"""Build an opt-in Relay binary from a specific upstream revision in a temporary copy."""
import argparse
from pathlib import Path
import shutil
import subprocess
import tempfile


PIN = "c3c88ad3a43f20a6ad5213b05210a02d83951cc2"


def build(source, output, go="go", test_home=None, test_port=None):
    source = Path(source).resolve(strict=True)
    output = Path(output).resolve()
    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp) / "src"
        stage.mkdir()
        # Use only tracked bytes at PIN, independent of the caller's working tree.
        archive = Path(tmp) / "source.tar"
        subprocess.run(["git", "-C", source, "archive", "-o", archive, PIN], check=True)
        subprocess.run(["tar", "xf", archive, "-C", stage], check=True)
        package = stage / "cmd/agentik-relay"
        shutil.copyfile(Path(__file__).with_name("managed.go"), package / "managed.go")
        main = package / "main.go"
        before = '\tcase verb == "run":\n\t\treturn runVerb'
        after = ('\tcase verb == "managed-row":\n\t\treturn managedVerb(args[1:], stdout, stderr)\n'
                 '\tcase (verb == "run" || verb == "resume") && managedNativeRefused(stderr):\n'
                 '\t\treturn exitUsage\n' + before)
        code = main.read_text()
        if code.count(before) != 1:
            raise ValueError("unexpected pinned entry point")
        code = code.replace(before, after)
        before = "\treturn release, exitOK\n}\n\n// resumeVerb"
        after = ('\tif (verb == "run" || verb == "resume") && managedNativeRefused(stderr) {\n'
                 '\t\trelease()\n\t\treturn nil, exitUsage\n\t}\n' + before)
        if code.count(before) != 1:
            raise ValueError("unexpected pinned ownership guard")
        main.write_text(code.replace(before, after))
        cmd = [go, "build", "-mod=readonly", "-trimpath"]
        if test_home is not None and test_port is not None:
            # Relay's own test binary convention. Only tests supply both values.
            night = "github.com/agentik-dev/agentik-relay/internal/night"
            cmd += ["-ldflags", f"-X {night}.PidHomeLink={test_home} -X {night}.LockPortLink={test_port}"]
        subprocess.run(cmd + ["-o", output, "./cmd/agentik-relay"], cwd=stage, check=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source")
    p.add_argument("output")
    p.add_argument("--go", default="go")
    a = p.parse_args()
    build(a.source, a.output, a.go)
