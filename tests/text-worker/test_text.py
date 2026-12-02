#!/usr/bin/env python3
"""Consumer checks for the text worker and the independent checker."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "text-worker"
EXPECTED = (
    b"The museum opens at 09:00 [SYN-N1]. "
    b"The west lift is unavailable during the morning tour [SYN-N2].\n"
)


class TextWorkerTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.project = Path(scratch.name)
        self.inputs = self.project / "inputs"
        self.outputs = self.project / "outputs"
        shutil.copytree(EXAMPLE / "fixture", self.inputs)
        self.outputs.mkdir()
        self.task = {"schema_major": 1, "schema_minor": 0, "adapter": "text-worker",
                     "run_id": "brief-run", "attempt_id": "attempt-1",
                     "input_dir": str(self.inputs), "output_dir": str(self.outputs)}

    def dispatch(self, operation="start"):
        run = subprocess.run([EXAMPLE / "worker.py"], cwd=self.project, capture_output=True,
                             input=json.dumps(dict(self.task, operation=operation)).encode(), timeout=8)
        self.assertTrue(run.stdout.endswith(b"\n"))
        event = json.loads(run.stdout)
        self.assertEqual((event["class"], event["run_id"], event["attempt_id"]),
                         ("terminal", self.task["run_id"], self.task["attempt_id"]))
        self.assertEqual(run.returncode, int(event["type"] == "error"))
        return event

    def bind_rules(self, data):
        (self.inputs / "project-rules.md").write_bytes(data)
        self.task["rules"] = {"path": "project-rules.md", "sha256": hashlib.sha256(data).hexdigest()}

    def check_file(self, path):
        return subprocess.run([EXAMPLE / "verify.py", path], cwd=self.project, timeout=8).returncode

    def assert_brief(self):
        event = self.dispatch()
        self.assertEqual(event["type"], "candidate_ready")
        self.assertEqual(event["candidate"], {"kind": "file", "path": "brief.txt",
                                              "sha256": hashlib.sha256(EXPECTED).hexdigest()})
        path = self.outputs / "brief.txt"
        self.assertEqual(path.read_bytes(), EXPECTED)
        self.assertEqual(self.check_file(path), 0)

    def test_start(self):
        self.assert_brief()

    def test_bound_rules(self):
        self.bind_rules((EXAMPLE / "project-rules.md").read_bytes())
        self.assert_brief()

    def test_changed_rules(self):
        self.bind_rules((EXAMPLE / "project-rules.md").read_bytes())
        self.task["rules"]["sha256"] = "0" * 64
        self.assertEqual(self.dispatch()["reason"], "invalid_task")
        self.assertEqual(list(self.outputs.iterdir()), [])

    def test_unknown_bound_rules(self):
        self.bind_rules(b"Add a third fact.\n")
        self.assertEqual(self.dispatch()["reason"], "invalid_task")
        self.assertEqual(list(self.outputs.iterdir()), [])

    def test_missing_notes(self):
        (self.inputs / "notes.json").unlink()
        self.assertEqual(self.dispatch()["reason"], "missing_input")
        self.assertEqual(list(self.outputs.iterdir()), [])

    def test_resume_and_handoff(self):
        self.assertEqual(self.dispatch("resume")["reason"], "unsupported_operation")
        self.assertEqual(self.dispatch("handoff")["type"], "handoff")
        self.assertEqual(list(self.outputs.iterdir()), [])

    def test_worker_reads_assigned_notes(self):
        path = self.inputs / "notes.json"
        notes = json.loads(path.read_bytes())
        notes["notes"][0]["text"] = "The museum opens at 10:00."
        path.write_text(json.dumps(notes), encoding="utf-8")
        self.assertEqual(self.dispatch()["type"], "candidate_ready")
        candidate = self.outputs / "brief.txt"
        self.assertEqual(candidate.read_bytes(), EXPECTED.replace(b"09:00", b"10:00"))
        self.assertEqual(self.check_file(candidate), 1)

    def test_verifier_rejects_changed_briefs(self):
        cases = {
            "wrong citation": EXPECTED.replace(b"SYN-N1", b"SYN-N2"),
            "changed time": EXPECTED.replace(b"09:00", b"10:00"),
            "fabricated visitor limit": EXPECTED.rstrip() + b" Only ten visitors may enter.\n",
            "unknown source": EXPECTED.replace(b"SYN-N2", b"SYN-N3"),
            "missing second fact": EXPECTED.split(b". ")[0] + b".\n",
            "changed bytes": EXPECTED.rstrip(b"\n") + b"\r\n",
        }
        path = self.project / "frozen-candidate"
        for description, data in cases.items():
            with self.subTest(description=description):
                path.write_bytes(data)
                self.assertEqual(self.check_file(path), 1)


if __name__ == "__main__":
    unittest.main()
