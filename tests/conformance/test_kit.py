import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

KIT = Path(__file__).resolve().parents[2] / "adapter-kit"
sys.path.insert(0, str(KIT))
from protocol import MAX_STREAM, ProtocolError, collect, interpret, manifest


class Kit(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        self.task = dict(run_id="r", attempt_id="a", operation="observe")

    def line(self, name="observed", cls="terminal", **extra):
        event = {"schema_major":1, "class":cls, "type":name, "run_id":"r", "attempt_id":"a"}
        return json.dumps(dict(event, **extra)).encode() + b"\n"

    def test_registration_examples(self):
        for name in ("file", "git", "observe", "invalid"):
            with self.subTest(name=name):
                cp = subprocess.run([sys.executable, "-B", str(KIT / "conform.py"),
                                     str(KIT / "examples" / (name + ".json"))], capture_output=True)
                self.assertEqual(cp.returncode, int(name == "invalid"))
                self.assertEqual(json.loads(cp.stdout)["pass"], name != "invalid")

    def test_events(self):
        self.assertEqual(interpret(self.task, 0, self.line("v2_hint","advisory")+self.line(extra=2), self.path),
                         {"type":"observed"})
        for code, raw in [(0,b""), (0,self.line("future_terminal")), (1,self.line()), (0,self.line()+self.line()),
                          (0,self.line(schema_major=2)), (0,self.line(attempt_id="wrong")),
                          (0,self.line("error",reason="missing_input")), (1,self.line("error",reason="unknown")),
                          (0,self.line(name=[])), (1,self.line("error",reason=[])),
                          (0,b"x"*MAX_STREAM+b"\n")]:
            with self.subTest(code=code, size=len(raw)), self.assertRaises(ProtocolError):
                interpret(self.task, code, raw, self.path)

    def test_oversize_and_timeout(self):
        script = self.path / "sample"
        for line, text in [("import sys; sys.stderr.write('x'*20000)","stream"),("import time; time.sleep(2)","timed out")]:
            script.write_text("#!" + sys.executable + "\n" + line + "\n")
            script.chmod(0o755)
            with self.subTest(text=text), self.assertRaisesRegex(ProtocolError, text):
                collect(script, self.task, self.path, timeout=0.4)

    def test_candidate_integrity(self):
        from protocol import candidate
        path = self.path / "out"
        path.write_bytes(b"hello")
        info = {"path":"out","kind":"file","sha256":"0"*64}
        with self.assertRaises(ProtocolError):
            candidate(info,self.path)
        (self.path / "link").symlink_to(path)
        for name in ("../out", "/out", "link"):
            with self.assertRaises(ProtocolError):
                candidate(dict(info, path=name),self.path)

    def test_manifest_version(self):
        p = self.path / "adapter.json"
        p.write_text('{"schema_major":2}')
        with self.assertRaises(ProtocolError):
            manifest(p)

    def test_file_only_dispatch_rejects_git_before_inspection(self):
        from unittest.mock import patch
        event = self.line("candidate_ready", candidate={"kind":"git", "path":"test", "commit":"0"*40})
        with patch("protocol.candidate") as inspect_candidate, self.assertRaises(ProtocolError):
            interpret(dict(self.task, operation="start"), 0, event, self.path, allowed_kinds=("file",))
        inspect_candidate.assert_not_called()

if __name__ == "__main__":
    unittest.main()
