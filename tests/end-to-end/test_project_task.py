from copy import deepcopy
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

    def bundle_registration(self, draft_model=None, draft_format=None):
        check = self.repo / "doctor.sh"
        check.write_text("#!/bin/sh\nexit 1\n")
        check.chmod(0o755)
        self.git("add", "doctor.sh")
        self.git("-c", "user.name=Test", "-c", "user.email=test@invalid", "commit", "-qm", "Health fixture")
        self.options[1] = self.git("rev-parse", "HEAD")
        self.options[self.options.index("sample.ts")] = "doctor.sh"
        self.options.extend(["--new-path", "doctor.test.ts"])
        draft = {"path": "doctor.test.ts", "task": "exercise both outcomes", "draft": True}
        if draft_model is not None:
            draft["draft_model"] = draft_model
        if draft_format is not None:
            draft["draft_format"] = draft_format
        self.task.write_text(json.dumps({"files": [
            draft,
            {"path": "doctor.sh", "task": "probe the service"},
        ]}))
        return self.run_cli("register", *self.options)

    def test_bundle_registration_seals_absence_modes_and_exact_path_set(self):
        reg = self.bundle_registration()
        source = Path(reg["metadata"]) / "source-bundle.json"
        self.assertEqual(tasks.file_hash(source.read_bytes()), reg["source_sha256"])
        entries = json.loads(source.read_bytes())["files"]
        self.assertEqual([(m["path"], m["mode"]) for m in entries],
                         [("doctor.sh", "100755"), ("doctor.test.ts", "100644")])
        self.assertIsNone(entries[1]["content"])
        (self.repo / "doctor.sh").write_text("uncommitted")
        self.assertEqual(self.run_cli("register", *self.options)["source_sha256"], reg["source_sha256"])
        for option in (["--path", "doctor.sh"], ["--new-path", "sample.ts"],
                       ["--new-path", ".Git/probe.sh"], ["--path", "missing.sh"]):
            with self.subTest(option=option):
                self.run_cli("register", *self.options, *option, status=2)
        self.task.write_text(json.dumps({"files": [{"path": "doctor.sh", "task": "only one file"}]}))
        self.run_cli("register", *self.options, status=2)

    def test_explicit_local_draft_model_and_retained_response_are_bound(self):
        model = "qwen2.5-coder:7b"
        reg = self.bundle_registration(draft_model=model)
        meta = Path(reg["metadata"])
        spec = json.loads(self.task.read_text())["files"][0]
        target = "export const tested = true;\n"
        digest = tasks.file_hash(target.encode())
        model_hash = "2" * 64
        (meta / "runtime").mkdir()
        response_path = meta / "runtime/draft-00.json"

        def response(tag):
            data = {"model": tag, "done": True, "message": {"content": json.dumps({"replacement": target})}}
            raw = tasks.scoped.encoded(data)
            response_path.write_bytes(raw)
            return tasks.file_hash(raw)

        call = {"role": "draft", "model": model, "model_digest": model_hash, "draft_sha256": digest,
                "response_file": response_path.name, "response_sha256": response(model)}
        member = {"path": spec["path"], "model_digest": "1" * 64, "model_calls": [call], "candidate_sha256": digest}
        inventory = {model: model_hash}
        tasks.verify_draft(meta, member, 0, spec, None, inventory)
        for field, wrong in (("model", "different:7b"), ("model_digest", "3" * 64),
                             ("draft_sha256", "4" * 64), ("response_sha256", "5" * 64)):
            with self.subTest(field=field), self.assertRaises(ValueError):
                tasks.verify_draft(meta, dict(member, model_calls=[dict(call, **{field: wrong})]), 0, spec, None, inventory)
        with self.assertRaises(ValueError):
            tasks.verify_draft(meta, member, 0, spec, None, None)
        call["response_sha256"] = response("llama3.2:3b")
        with self.assertRaises(ValueError):
            tasks.verify_draft(meta, member, 0, spec, None, inventory)

        self.args[-1] = "other"
        self.args[self.args.index("--run-id") + 1] = "other"
        for invalid in (dict(spec, draft=False), dict(spec, draft_model="https://example.invalid/model"),
                        dict(spec, draft_model="unused:cloud"), dict(spec, draft_format="raw"),
                        {"path": "doctor.test.ts", "task": "test", "draft": False, "draft_format": "fenced"}):
            self.task.write_text(json.dumps({"files": [invalid, {"path": "doctor.sh", "task": "fix probe"}]}))
            self.assertEqual(self.run_cli("register", *self.options, status=2)["reason"], "invalid_bundle_task")

    def test_fenced_draft_replays_exact_bytes_and_requires_the_registered_format(self):
        reg = self.bundle_registration(draft_format="fenced")
        meta = Path(reg["metadata"])
        instructions = json.loads(self.task.read_text())["files"][0]
        target = "export const active = true;\n"
        digest = tasks.file_hash(target.encode())
        raw = tasks.scoped.encoded({"model": "llama3.2:3b", "done": True,
                                    "message": {"content": "```typescript\n" + target + "```"}})
        (meta / "runtime").mkdir()
        (meta / "runtime/draft-00.json").write_bytes(raw)
        model_digest = "3" * 64
        inventory = {"llama3.2:3b": model_digest}
        call = {"role": "draft", "model": "llama3.2:3b", "model_digest": model_digest, "response_file": "draft-00.json", "draft_format": "fenced",
                "response_sha256": tasks.file_hash(raw), "draft_sha256": digest}
        member = {"path": instructions["path"], "model_digest": model_digest, "model_calls": [call], "candidate_sha256": digest}
        tasks.verify_draft(meta, member, 0, instructions, None, inventory)
        for condition in (dict(instructions, draft_format="json"), dict(instructions, draft_format="wrong")):
            with self.assertRaises(ValueError):
                tasks.verify_draft(meta, member, 0, condition, None, inventory)
        call.pop("draft_format")
        with self.assertRaises(ValueError):
            tasks.verify_draft(meta, member, 0, instructions, None, inventory)

    def test_bundle_rejects_mutated_scope_and_partial_results(self):
        reg = self.bundle_registration()
        base = json.loads((Path(reg["metadata"]) / "source-bundle.json").read_bytes())
        edited = deepcopy(base)
        edited["files"][0]["content"] = "#!/bin/sh\nexit 0\n"
        edited["files"][1]["content"] = "export const tested = true;\n"
        self.assertEqual(len(tasks.bundle_hashes(tasks.scoped.encoded(edited), reg)), 2)
        for bad in [base["files"], edited["files"][:1], edited["files"] * 2,
                    list(reversed(edited["files"])), [edited["files"][0]] * 2,
                    [dict(edited["files"][0], mode="100644"), edited["files"][1]],
                    [dict(edited["files"][0], path="../escape.sh"), edited["files"][1]]]:
            with self.subTest(files=bad), self.assertRaises(ValueError):
                tasks.bundle_hashes(tasks.scoped.encoded({"version": 1, "files": bad}), reg)
        with self.assertRaises(ValueError):
            tasks.bundle_hashes(json.dumps(edited).encode(), reg)

    def test_bundle_needs_independent_review_and_runtime_for_every_member(self):
        reg = self.bundle_registration()
        meta = Path(reg["metadata"])
        candidate = json.loads((meta / "source-bundle.json").read_bytes())
        candidate["files"][0]["content"] = "#!/bin/sh\nexit 0\n"
        candidate["files"][1]["content"] = "export const tested = true;\n"
        raw = tasks.scoped.encoded(candidate)
        sha = tasks.file_hash(raw)
        hashes = tasks.bundle_hashes(raw, reg)
        Path(reg["candidate_path"]).write_bytes(raw)
        runtime = meta / "runtime"
        runtime.mkdir()
        (runtime / "candidate.json").write_bytes(raw)
        model_hash = "f" * 64
        tasks_by_path = {r["path"]:r for r in json.loads(self.task.read_text())["files"]}
        members = []
        for member in reg["files"]:
            path = member["path"]
            instruction = tasks_by_path[path]
            calls = [{"status": 200, "role": "tool", "tool_calls": 1, "edit_check": "valid_edit"}]
            if instruction.get("draft"):
                proposal = candidate["files"][1]["content"]
                draft = tasks.scoped.encoded({"model": "llama3.2:3b", "done": True,
                                              "message": {"content": json.dumps({"replacement": proposal})}})
                (runtime / "draft-00.json").write_bytes(draft)
                calls.insert(0, {"role": "draft", "status": 200, "draft_sha256": hashes[path],
                                 "response_sha256": tasks.file_hash(draft), "response_file": "draft-00.json"})
            members.append({**member, "candidate_sha256": hashes[path], "model_digest": model_hash,
                            "task_sha256": tasks.file_hash(instruction["task"].encode()),
                            "tool_action": "apply_draft" if instruction.get("draft") else "replace_text",
                            "openhands_sdk": "1.65.0", "model_calls": calls})
        report = {"model": "llama3.2:3b", "model_digest": model_hash, "openhands_sdk": "1.65.0",
                  "network": "none", "model_route": "loopback-only", "tool_action": "edit_bundle",
                  "candidate": {"path":"candidate.json", "sha256":sha}, "files": members,
                  "status": "CANDIDATE", "source_sha256": reg["source_sha256"], "task_sha256": reg["task_sha256"]}
        receipt = {k:reg[k] for k in ("reviewer", "project", "run_id", "attempt_id", "files", "base",
                                      "source_sha256", "plan_sha256")}
        receipt.update(status="PASS", candidate_sha256=sha, file_sha256=hashes)
        journal = tasks.Journal(self.state / "journal")
        journal.candidate(project=reg["project"], run_id=reg["run_id"], attempt_id=reg["attempt_id"],
                          fence=reg["fence"], candidate_kind="file", candidate_id=sha, candidate_sha256=sha)
        destination = self.base / "export"
        self.run_cli("export", "--directory", str(destination), status=2)
        self.assertFalse(destination.exists())
        self.review.write_text(json.dumps(receipt))
        (runtime / "run.json").write_text(json.dumps(dict(report, files=members[:1])))
        self.run_cli("accept", status=2)
        partial = deepcopy(report)
        partial["files"][0]["model_calls"] = []
        (runtime / "run.json").write_text(json.dumps(partial))
        self.run_cli("accept", status=2)
        (runtime / "run.json").write_text(json.dumps(report))
        self.review.write_text(json.dumps(dict(receipt, file_sha256={"doctor.sh": hashes["doctor.sh"]})))
        self.run_cli("accept", status=2)
        self.review.write_text(json.dumps(receipt))
        result = self.run_cli("accept")
        self.assertEqual(Path(result["snapshot"]).read_bytes(), raw)
        self.assertEqual(self.run_cli("accept")["receipt_sha256"], result["receipt_sha256"])
        Path(reg["candidate_path"]).write_text("edited after acceptance")
        exported = self.run_cli("export", "--directory", str(destination))
        self.assertEqual(exported["file_sha256"], hashes)
        for entry in candidate["files"]:
            output = destination / entry["path"]
            self.assertEqual(output.read_bytes(), entry["content"].encode())
            self.assertEqual(output.stat().st_mode & 0o777, int(entry["mode"], 8) & 0o777)
        self.run_cli("export", "--directory", str(destination), status=2)
        empty = self.base / "preexisting"
        empty.mkdir()
        self.run_cli("export", "--directory", str(empty), status=2)
        self.assertEqual(list(empty.iterdir()), [])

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
