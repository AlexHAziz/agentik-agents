import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

CLI = Path(__file__).resolve().parents[2] / "core/receipts/scoped.py"
DATA = b"checked artifact\n"
DIGEST = hashlib.sha256(DATA).hexdigest()


class ScopedReceipts(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "registry"
        self.cli("init")
        self.authorize()
        self.work = self.root / "work/alpha/r1/a1"
        self.state = self.root / "state/alpha/r1/a1"
        (self.work / "out.txt").write_bytes(DATA)

    def cli(self, operation, *extra, project="alpha", run="r1", attempt="a1", exit_code=0, payload=None):
        argv = [sys.executable, "-I", "-B", str(CLI), operation, "--root", str(self.root),
                "--project", project]
        if operation != "init":
            argv.extend(["--run-id", run, "--attempt-id", attempt])
        result = subprocess.run(argv + list(extra), capture_output=True, text=True, input=payload)
        self.assertEqual(result.returncode, exit_code, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def authorize(self, **kwargs):
        return self.cli("authorize", "--kind", "file", "--expected-id", DIGEST, "--path", "out.txt",
                        **kwargs)

    def test_idempotent_verification_rechecks_artifact_policy_and_receipt(self):
        self.authorize()
        receipt = self.cli("verify")
        self.assertEqual(receipt, self.cli("verify"))
        self.assertEqual(receipt, self.cli("release"))
        self.assertEqual(receipt["receipt_sha256"], hashlib.sha256((self.state/"receipt.json").read_bytes()).hexdigest())
        self.assertEqual(receipt["candidate_id"], DIGEST)
        self.assertEqual(receipt["status"], "PASS")
        (self.work / "out.txt").write_bytes(b"changed")
        self.assertEqual(self.cli("release", exit_code=2)["type"], "supervisor_blocked")
        self.assertEqual(json.loads((self.state/"receipt.json").read_text())["status"], "PASS")

    def test_fail_preserves_first_decision(self):
        (self.work / "out.txt").write_bytes(b"wrong")
        self.assertEqual(self.cli("verify", exit_code=1)["status"], "FAIL")
        original = (self.state/"receipt.json").read_bytes()
        (self.work / "out.txt").write_bytes(DATA)
        self.cli("verify", exit_code=2)
        self.assertEqual((self.state/"receipt.json").read_bytes(), original)
        self.cli("release", exit_code=2)

    def test_substituted_checker_and_snapshot(self):
        self.cli("verify")
        (self.state / (DIGEST + ".bin")).write_bytes(b"stale")
        self.cli("release", exit_code=2)
        policy_path = self.root/"policy/alpha.json"
        policy = json.loads(policy_path.read_bytes())
        policy["verifier_sha256"] = "f"*64
        policy_path.write_text(json.dumps(policy))
        self.cli("verify", exit_code=2)
        self.cli("release", exit_code=2)

    def test_project_and_attempt_cannot_inherit_a_receipt(self):
        self.cli("verify")
        saved = (self.state/"receipt.json").read_bytes()
        for project,attempt in [("beta","a1"),("alpha","a2")]:
            self.cli("init",project=project)
            self.authorize(project=project,attempt=attempt)
            other_state = self.root/"state"/project/"r1"/attempt
            other_work = self.root/"work"/project/"r1"/attempt
            (other_work/"out.txt").write_bytes(DATA)
            (other_state/"receipt.json").write_bytes(saved)
            (other_state/(DIGEST+".bin")).write_bytes(DATA)
            self.cli("release",project=project,attempt=attempt,exit_code=2)

    def test_unsafe_paths_have_no_project_receipt(self):
        self.cli("verify", run="../alpha",exit_code=2)
        (self.work/"out.txt").unlink()
        (self.work/"out.txt").symlink_to(self.root/"policy/alpha.json")
        self.cli("verify", exit_code=2)
        (self.work/"out.txt").unlink()
        os.link(self.root/"policy/alpha.json", self.work/"out.txt")
        self.cli("verify", exit_code=2)
        self.assertFalse((self.state/"receipt.json").exists())

    def test_scoped_shared_events_drop_sensitive_frames(self):
        public = json.dumps({"seq":1,"phase":"started","schema_major":1})
        secret = json.dumps({"seq":2,"phase":"working","schema_major":1,"diagnostics":"PRIVATE_123"})
        payload = "\n".join([secret, "{", "x"*4097, public])
        result = self.cli("events", payload=payload)
        self.assertEqual(result["events"],[{"seq":1,"phase":"started","schema_major":1}])
        self.assertNotIn("PRIVATE", json.dumps(result))
        self.cli("events", attempt="other",payload=secret,exit_code=2)
        self.cli("events", payload="x"*(256*1024+1),exit_code=2)

    def test_git_release_checks_content_and_index_using_trusted_objects(self):
        source = Path(self.temp.name) / "source"
        target = self.root/"work/alpha/r1/a2"
        def git(repo,*args):
            return subprocess.check_output(["git","-C",str(repo),*args],stderr=subprocess.DEVNULL).decode().strip()
        source.mkdir()
        git(source,"init","-q")
        (source/"fact.txt").write_bytes(DATA)
        git(source,"add","fact.txt")
        git(source,"-c","user.name=Test","-c","user.email=test@invalid","commit","-qm","Fixture")
        revision = git(source,"rev-parse","HEAD")
        self.cli("authorize","--kind","git","--expected-id",revision,"--path","code","--git-source",str(source),attempt="a2")
        git(target,"clone","-q","--no-local",str(source),"code")
        repo=target/"code"
        receipt=self.cli("verify",attempt="a2")
        self.assertEqual(receipt,self.cli("release",attempt="a2"))
        self.assertEqual(receipt["candidate_id"],revision)
        (repo/"other").write_text("untracked")
        self.cli("release",attempt="a2",exit_code=2)
        (repo/"other").unlink()
        (repo/"fact.txt").write_text("dirty")
        self.cli("release",attempt="a2",exit_code=2)
        git(repo,"add","fact.txt")
        (repo/"fact.txt").write_bytes(DATA)
        self.cli("release",attempt="a2",exit_code=2)


if __name__ == "__main__":
    unittest.main()
