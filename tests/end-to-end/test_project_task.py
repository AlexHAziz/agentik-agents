import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "release"))
import project_task as tasks


class Task(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.repo = self.base / "git"
        self.repo.mkdir()
        self.git("init", "-q")
        self.source = self.repo / "sample.ts"
        self.source.write_text("export const amount = 1;\n")
        self.git("add", "sample.ts")
        self.git("-c", "user.name=Test", "-c", "user.email=test@invalid", "commit", "-qm", "Fixture")
        self.rev = self.git("rev-parse", "HEAD")
        self.state = self.base / "state"
        self.review_dir = self.base / "reviewer"
        self.review_dir.mkdir(mode=0o700)
        self.review = self.review_dir / "check.json"
        self.plan = self.base / "plan"
        self.plan.write_text("verify the amount")
        self.task = self.base / "instructions"
        self.task.write_text("implement the requested change")
        self.args = ["--root", str(self.state), "--project", "example", "--run-id", "one", "--attempt-id", "a"]
        self.options = ["--base", self.rev, "--repo", str(self.repo), "--path", "sample.ts",
                        "--task", str(self.task), "--plan", str(self.plan), "--reviewer", "checker",
                        "--review-file", str(self.review)]

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo).decode().strip()

    def run_cli(self, op, *opts, status=0):
        p = subprocess.run([sys.executable, "-I", "-B", str(ROOT / "release/rig.py"), "project-task",
                            *self.args, op, *opts], capture_output=True)
        self.assertEqual(p.returncode, status, p.stdout + p.stderr)
        return json.loads(p.stdout)

    def submit(self):
        reg = self.run_cli("register", *self.options)
        meta = Path(reg["metadata"])
        path = Path(reg["candidate_path"])
        chosen = b"export const amount = 2;\n"
        h = hashlib.sha256(chosen).hexdigest()
        path.write_bytes(chosen)
        runtime = meta / "runtime"
        runtime.mkdir()
        (runtime / "candidate.ts").write_bytes(chosen)
        (runtime / "run.json").write_text(json.dumps({
            "status": "CANDIDATE", "source_sha256": reg["source_sha256"], "task_sha256": reg["task_sha256"],
            "model": "llama3.2:3b", "openhands_sdk": "1.65.0", "network": "none",
            "model_route": "loopback-only", "tool_action": "replace_text", "model_calls": [{"status":200, "tool_calls":1}],
            "candidate": {"path":"candidate.ts", "sha256":h}
        }))
        journal = tasks.Journal(self.state / "journal")
        journal.candidate(project=reg["project"], run_id=reg["run_id"], attempt_id=reg["attempt_id"], fence=reg["fence"],
                          candidate_kind="file", candidate_id=h, candidate_sha256=h)
        review = {k:reg[k] for k in ("reviewer", "project", "run_id", "attempt_id", "path", "base",
                                     "source_sha256", "plan_sha256")}
        review.update(status="PASS", candidate_sha256=h)
        return reg, review

    def test_reads_git_blob_and_pins_plan(self):
        self.source.write_text("uncommitted data")
        first = self.run_cli("register", *self.options)
        source = Path(first["metadata"]) / "source.ts"
        self.assertEqual(source.read_text(), "export const amount = 1;\n")
        self.assertEqual(self.run_cli("register", *self.options)["fence"], first["fence"])
        self.plan.write_text("different plan")
        self.run_cli("register", *self.options, status=2)

    def test_requires_matching_independent_review_and_publishes_once(self):
        reg, review = self.submit()
        (Path(reg["candidate_path"]).parent / "check.json").write_text(json.dumps(review))
        self.run_cli("accept", status=2)
        self.review.write_text(json.dumps(dict(review, plan_sha256="0"*64)))
        self.run_cli("accept", status=2)
        self.review.write_text(json.dumps(review))
        result = self.run_cli("accept")
        self.assertEqual(result["status"], "accepted")
        self.assertEqual(Path(result["snapshot"]).read_bytes(), Path(reg["candidate_path"]).read_bytes())
        self.review.unlink()
        self.assertEqual(self.run_cli("accept")["receipt_sha256"], result["receipt_sha256"])
        Path(reg["candidate_path"]).write_bytes(b"edited afterwards")
        self.run_cli("accept", status=2)

    def test_rejects_unprotected_review_directory_and_worker_file(self):
        self.review_dir.chmod(0o755)
        self.run_cli("register", *self.options, status=2)
        self.review_dir.chmod(0o700)
        reg, _ = self.submit()
        path = Path(reg["candidate_path"])
        self.review.symlink_to(path)
        self.assertEqual(self.run_cli("accept", status=2)["reason"], "review_must_be_outside_worker_state")

    def test_rejects_stale_review_for_replacement_attempt(self):
        reg, review = self.submit()
        self.run_cli("retire")
        self.args[-1] = "b"
        new, _ = self.submit()
        self.assertGreater(new["fence"], reg["fence"])
        self.review.write_text(json.dumps(review))
        self.assertEqual(self.run_cli("accept", status=2)["reason"], "independent_review_does_not_match")

    def test_rollback_requires_explicit_opt_in_and_a_new_run(self):
        first = self.run_cli("register", *self.options)
        standard = [sys.executable, "-I", "-B", str(ROOT / "release/rig.py"),
                    "--root", str(self.state), "--project", "example"]
        generic_begin = subprocess.run([*standard, "begin", "--run-id", "x", "--attempt-id", "a",
                                        "--adapter", tasks.PROFILE, "--path", "sample.ts", "--expected-sha256",
                                        "0"*64, "--rules", str(self.task)], capture_output=True)
        self.assertEqual(generic_begin.returncode, 2)
        subprocess.run([*standard, "rollback"], capture_output=True, check=True)
        self.run_cli("register", *self.options, status=2)
        self.assertEqual(json.loads(subprocess.check_output([*standard, "opt-in"]))["mode"], "managed")
        self.run_cli("register", *self.options, status=2)
        self.args[self.args.index("--run-id") + 1] = "two"
        second = self.run_cli("register", *self.options)
        self.assertGreater(second["epoch"], first["epoch"])


if __name__ == "__main__":
    unittest.main()
