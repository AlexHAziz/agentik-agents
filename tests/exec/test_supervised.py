import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


REPO = Path(__file__).resolve().parents[2]
SOURCE = REPO / "core" / "exec"
sys.path.insert(0, str(SOURCE))
from child import invoke
from events import artifact_ref, parse_event


class SupervisedRunnerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.project = self.root / "project"
        self.state = self.root / "private-state"
        (self.project / "inputs").mkdir(parents=True)
        self.note = self.project / "inputs" / "note.txt"
        self.note.write_bytes(b"museum fixture\n")
        self.state.mkdir()
        self.driver = self.root / "driver"
        shutil.copytree(SOURCE, self.driver, ignore=shutil.ignore_patterns("__pycache__"))
        self.task = json.loads((REPO / "contract/v1-draft/task.json").read_bytes())

    def cli(self, task=None):
        result = subprocess.run(
            [sys.executable, "-B", str(self.driver / "run.py"),
             "--workspace", str(self.project), "--state", str(self.state)],
            input=json.dumps(self.task if task is None else task).encode(),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15, check=False,
        )
        return result.returncode, json.loads(result.stdout)

    def test_normal_entry_and_single_attempt(self):
        code, event = self.cli()
        self.assertEqual(code, 0, event)
        self.assertEqual(event["type"], "candidate_ready")
        self.assertEqual(event["candidate"], {
            "kind": "file", "path": "result.txt",
            "sha256": hashlib.sha256(self.note.read_bytes()).hexdigest(),
            "bytes": self.note.stat().st_size,
        })
        saved = self.state / self.task["run_id"] / "attempt.json"
        self.assertEqual(json.loads(saved.read_bytes()), event)
        code, second = self.cli(dict(self.task, attempt_id="different"))
        self.assertEqual((code, second["reason"]), (1, "run_already_claimed"))

    def test_invalid_task_is_not_launched(self):
        for change, reason in [
            ({"operation": "resume"}, "unsupported_operation"),
            ({"schema_major": 2}, "unsupported_version"),
            ({"schema_major": True}, "unsupported_version"),
            ({"adapter": "arbitrary"}, "unknown_adapter"),
            ({"run_id": "../bad"}, "invalid_identifier"),
            ({"cmd": "other"}, "invalid_task"),
        ]:
            with self.subTest(change=change):
                self.assertEqual(self.cli(dict(self.task, **change)),
                                 (1, {"type": "error", "reason": reason}))
        self.assertFalse(any(self.state.iterdir()))

    def test_terminal_failure_and_raw_data_are_not_candidates(self):
        workers = [
            ("pass", "invalid_event"),
            ("print('private-diagnostic')", "invalid_event"),
            ("print('x' * 9000)", "output_limit"),
            ("raise SystemExit(7)", "worker_failed"),
            ("print('{}\\n{}')", "invalid_event"),
            ("print('{\"type\":\"PASS\"}')", "invalid_event"),
        ]
        for n, (source, reason) in enumerate(workers):
            with self.subTest(reason=reason, n=n):
                (self.driver / "fake_worker.py").write_text(source)
                task = dict(self.task, run_id="failed-" + str(n))
                self.assertEqual(self.cli(task), (1, {"type": "error", "reason": reason}))
                saved = (self.state / task["run_id"] / "attempt.json").read_text()
                self.assertNotIn("private-diagnostic", saved)
                self.assertNotIn("candidate", json.loads(saved))

    def test_intent_exists_before_worker_and_worker_has_no_host_environment(self):
        intent = self.state / self.task["run_id"] / "attempt.json"
        original = (self.driver / "fake_worker.py").read_text()
        prefix = ("import json, os\nfrom pathlib import Path\n"
                  f"assert json.loads(Path({str(intent)!r}).read_text())['type'] == 'launch_intent'\n"
                  "assert 'AG02_PRIVATE_SENTINEL' not in os.environ\n")
        (self.driver / "fake_worker.py").write_text(prefix + original)
        from unittest.mock import patch
        with patch.dict("os.environ", {"AG02_PRIVATE_SENTINEL": "secret"}):
            self.assertEqual(self.cli()[0], 0)

    def test_invalid_event_shapes(self):
        examples = REPO / "contract" / "v1-draft"
        valid = (examples / "valid-event.jsonl").read_bytes()
        self.assertEqual(parse_event(valid, "run-1", "try-1"), "result.txt")
        for bad in [valid.rstrip(), valid + valid, valid.replace(b"run-1", b"run-2"),
                    valid.replace(b'"path":', b'"path":"extra","path":'),
                    b"\xff\n", (examples / "invalid-event.jsonl").read_bytes()]:
            with self.assertRaisesRegex(ValueError, "invalid_event"):
                parse_event(bad, "run-1", "try-1")

    def test_oversized_symlink_and_outside_artifacts(self):
        out = self.root / "out"
        out.mkdir()
        (out / "large").write_bytes(b"x" * 1048577)
        (out / "sym").symlink_to(self.note)
        (out / "parent").symlink_to(self.note.parent, target_is_directory=True)
        for name in [str(self.note), "../project/inputs/note.txt", "./note", "a//b",
                     "sym", "parent/note.txt", "large", "x\\y", "missing", ""]:
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "invalid_artifact"):
                artifact_ref(out, name)

    def test_worker_cannot_substitute_an_output_ancestor(self):
        replacement = self.root / "replacement"
        (replacement / "try-1").mkdir(parents=True)
        (replacement / "try-1/result.txt").write_text("outside")
        worker = ("import sys, json\nfrom pathlib import Path\n"
                  "task = json.load(sys.stdin)\nfolder = Path(task['output_dir']).parent\n"
                  "folder.rename(folder.with_name('retired'))\n"
                  f"folder.symlink_to({str(replacement)!r}, target_is_directory=True)\n"
                  "print(json.dumps(dict(type='candidate_ready', run_id=task['run_id'],"
                  " attempt_id=task['attempt_id'], path='result.txt')))\n")
        (self.driver / "fake_worker.py").write_text(worker)
        self.assertEqual(self.cli(), (1, {"type": "error", "reason": "invalid_artifact"}))

    def test_timeout_after_stdout_closed(self):
        with self.assertRaisesRegex(ValueError, "worker_timeout"):
            invoke([sys.executable, "-c", "import os,time; os.close(1); time.sleep(3)"],
                   b"{}", self.project, timeout=0.15)


if __name__ == "__main__":
    unittest.main()
