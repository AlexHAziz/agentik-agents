import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
RUNNER = ROOT / "core/exec/run.py"
VERIFY = ROOT / "core/verify-basic/verify.py"


class FreshVerification(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.workspace = self.directory / "project"
        self.state = self.directory / "state"
        self.state.mkdir(mode=0o700)
        inputs = self.workspace / "inputs"
        inputs.mkdir(parents=True)
        self.original = b"private synthetic input\n"
        self.expected = hashlib.sha256(self.original).hexdigest()
        (inputs / "note.txt").write_bytes(self.original)
        task = (ROOT / "contract/v1-draft/task.json").read_bytes()
        subprocess.run([sys.executable, "-E", "-s", "-B", str(RUNNER), "--workspace", str(self.workspace),
                        "--state", str(self.state)], input=task, capture_output=True, check=True, timeout=15)
        self.output = self.workspace / "outputs/run-1/try-1/result.txt"
        self.evidence = self.directory / "evidence"

    def verify(self, *, expected=None, attempt="try-1", evidence=None):
        completed = subprocess.run([
            sys.executable, "-I", str(VERIFY), "--workspace", str(self.workspace), "--state", str(self.state),
            "--run-id", "run-1", "--attempt-id", attempt, "--expected-sha256", expected or self.expected,
            "--evidence", str(evidence or self.evidence),
        ], capture_output=True, timeout=10)
        return completed, json.loads(completed.stdout)

    def test_baseline_verify(self):
        completed, receipt = self.verify()
        self.assertEqual(completed.returncode, 0)
        self.assertEqual(receipt["status"], "PASS")
        self.assertEqual(receipt["type"], "fresh-verification")
        self.assertEqual(receipt["run_id"], "run-1")
        self.assertEqual(receipt["attempt_id"], "try-1")
        self.assertEqual(receipt["candidate_sha256"], hashlib.sha256(self.original).hexdigest())
        self.assertEqual(receipt, json.loads((self.evidence / "receipt.json").read_bytes()))
        self.output.write_bytes(b"later")
        self.assertEqual((self.evidence / "artifact.bin").read_bytes(), self.original)
        self.assertEqual(self.verify()[0].returncode, 2)
        self.assertEqual(receipt, json.loads((self.evidence / "receipt.json").read_bytes()))

    def test_mutate_and_verify(self):
        self.output.write_bytes(b"changed")
        # Even an operator reference for the new bytes cannot authorize a stale candidate record.
        changed = hashlib.sha256(b"changed").hexdigest()
        completed, receipt = self.verify(expected=changed)
        self.assertEqual(completed.returncode, 1)
        self.assertEqual(receipt["status"], "FAIL")
        self.assertEqual(receipt["candidate_sha256"], changed)
        self.assertEqual(receipt["declared_sha256"], self.expected)
        self.assertEqual((self.evidence / "artifact.bin").read_bytes(), b"changed")

    def test_worker_cannot_supply_checker(self):
        marker = self.directory / "injected"
        (self.workspace / "verify.py").write_text(f"open({str(marker)!r}, 'w').close()")
        completed, receipt = self.verify(expected="0" * 64)
        self.assertEqual(completed.returncode, 1)
        self.assertEqual(receipt["status"], "FAIL")
        self.assertFalse(marker.exists())

    def test_missing_or_redirected_artifact(self):
        self.output.unlink()
        self.assertEqual(self.verify()[0].returncode, 2)
        self.output.symlink_to(self.workspace / "inputs/note.txt")
        self.assertEqual(self.verify()[0].returncode, 2)
        self.assertFalse(self.evidence.exists())

    def test_wrong_attempt_and_overlapping_roots(self):
        self.assertEqual(self.verify(attempt="another")[0].returncode, 2)
        self.assertEqual(self.verify(evidence=self.workspace / "bad")[0].returncode, 2)
        self.assertFalse((self.workspace / "bad").exists())


if __name__ == "__main__":
    unittest.main()
