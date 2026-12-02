import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "fixtures" / "verify_replay.py"
FIXTURES = ROOT / "fixtures" / "wi-01"


class TestReplay(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name) / "fixtures"
        shutil.copytree(FIXTURES, self.directory)

    def read(self, name):
        return json.loads((self.directory / name).read_bytes())

    def write(self, name, value):
        (self.directory / name).write_text(json.dumps(value), encoding="utf-8")

    def run_cli(self):
        return subprocess.run(
            [sys.executable, "-I", str(SCRIPT), str(self.directory)],
            cwd=self.directory, capture_output=True, text=True, timeout=5,
        )

    def test_portable_historical_observations(self):
        completed = self.run_cli()
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = json.loads(completed.stdout)
        self.assertEqual(result["kind"], "historical-replay")
        outcomes = [
            (r["id"], r["outcome"], r["assertions_failed"], r["assertions_total"])
            for r in result["observations"]
        ]
        self.assertEqual(outcomes, [("rejected", "FAIL", 23, 63), ("accepted", "PASS", 0, 79)])
        receipt = self.read("accepted.json")
        for key in ("worker_receipt", "independent_receipt"):
            self.assertEqual(receipt[key]["case_groups"], 11)
            self.assertEqual(receipt[key]["status"], "PASS")
        self.assertNotEqual(receipt["worker_receipt"]["sha256"], receipt["independent_receipt"]["sha256"])

    def test_swapped_revision(self):
        rejected = self.read("rejected.json")
        rejected["candidate_git_commit"] = self.read("accepted.json")["candidate_git_commit"]
        self.write("rejected.json", rejected)
        self.assertEqual(self.run_cli().returncode, 1)

    def test_altered_audit_digest(self):
        accepted = self.read("accepted.json")
        accepted["audit_sha256"] = "0" * 64
        self.write("accepted.json", accepted)
        self.assertEqual(self.run_cli().returncode, 1)

    def test_altered_fixture_with_recomputed_manifest(self):
        accepted = self.read("accepted.json")
        accepted["assertions_failed"] = 1
        self.write("accepted.json", accepted)
        digest = hashlib.sha256((self.directory / "accepted.json").read_bytes()).hexdigest()
        manifest = self.read("manifest.json")
        manifest["cases"]["accepted"]["fixture_sha256"] = digest
        self.write("manifest.json", manifest)
        result = self.run_cli()
        self.assertEqual(result.returncode, 1)
        self.assertIn("manifest.json", result.stderr)

    def test_missing_receipt(self):
        accepted = self.read("accepted.json")
        del accepted["independent_receipt"]
        self.write("accepted.json", accepted)
        self.assertEqual(self.run_cli().returncode, 1)


if __name__ == "__main__":
    unittest.main()
