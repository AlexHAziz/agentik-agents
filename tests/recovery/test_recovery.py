"""Exercise actual process death, locks, control-plane receipts and recovery."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
import multiprocessing as mp
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "core/supervisor"))
import manage
from store import Journal


DATA = b"sample\n"
SHA = hashlib.sha256(DATA).hexdigest()
CTX = mp.get_context("spawn")


def victim(state, identity, plan, phase, ready):
    def stop_here(current):
        if current == phase:
            ready.set()
            time.sleep(60)
    manage.launch(Journal(state), **identity, **plan, hook=stop_here)


def proof(identity, digest=SHA):
    return dict(project=identity["project"], run_id=identity["run_id"],
                attempt_id=identity["attempt_id"], candidate_kind="file", candidate_id=digest,
                candidate_sha256=digest, receipt_sha256="1"*64, status="PASS",
                verifier="copy", policy_sha256="2"*64, verifier_sha256="3"*64,
                authorization_sha256="4"*64)


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.private = self.root / "state"
        self.cwd = self.root / "work"
        self.cwd.mkdir()
        self.j = Journal(self.private, clock=lambda: 7.0)
        self.identity = dict(project="alpha", run_id="job", attempt_id="first", fence=1)
        self.j.claim("alpha", "job", "first", "owner")
        self.plan = dict(argv=[sys.executable, "-I", "-c",
                               "from pathlib import Path; Path('out').write_bytes(b'sample\\n')"],
                         cwd=str(self.cwd), output="out", effects="artifact_only")

    def interrupt(self, phase):
        ready = CTX.Event()
        process = CTX.Process(target=victim, args=(str(self.private), self.identity,
                                                   self.plan, phase, ready))
        process.start()
        try:
            self.assertTrue(ready.wait(10), phase)
        finally:
            process.kill()
            process.join(5)
            process.close()
        self.j = Journal(self.private)

    def recover(self):
        return manage.recover(self.j, **self.identity)

    def test_before_spawn_is_ambiguous_and_can_be_explicitly_retired(self):
        self.interrupt("before_spawn")
        self.assertFalse((self.cwd/"out").exists())
        self.assertEqual(self.recover()["reason"], "unconfirmed_output")
        self.assertEqual(self.recover()["status"], "blocked")
        with self.assertRaisesRegex(ValueError, "run_owned"):
            self.j.claim("alpha", "job", "second", "new")
        manage.reconcile(self.j, "stopped_effects_accounted", **self.identity)
        self.assertEqual(self.j.claim("alpha","job","second","new")["fence"], 2)

    def test_after_spawn_child_keeps_guard_until_exit(self):
        script = ("from pathlib import Path; import time\n"
                  "while not Path('release').exists(): time.sleep(0.01)\n"
                  "Path('out').write_bytes(b'sample\\n')")
        self.plan["argv"][-1] = script
        try:
            self.interrupt("after_spawn")
            self.assertEqual(self.recover()["status"], "launching")
            # Replay launch while the original child's lock is live.
            self.assertEqual(manage.launch(self.j, **self.identity, **self.plan)["status"], "launching")
        finally:
            (self.cwd/"release").touch()
        for _ in range(200):
            result = self.recover()
            if result["status"] == "candidate":
                break
            time.sleep(0.02)
        self.assertEqual(result["candidate_sha256"], SHA)
        self.assertEqual(self.recover(), result)

    def test_cancel_fences_orphan_and_conflicting_replacement(self):
        self.plan["argv"][-1] = ("from pathlib import Path; import time\n"
                                 "while not Path('release').exists(): time.sleep(0.01)")
        try:
            self.interrupt("after_spawn")
            self.assertEqual(self.j.cancel(**self.identity)["status"],"blocked")
            with self.assertRaisesRegex(ValueError,"child_or_launcher_active"):
                manage.reconcile(self.j,"stopped_effects_accounted",**self.identity)
            with self.assertRaisesRegex(ValueError,"run_owned"):
                self.j.claim("alpha","job","next","new")
        finally:
            (self.cwd/"release").touch()
        for _ in range(200):
            try:
                manage.reconcile(self.j,"stopped_effects_accounted",**self.identity)
                break
            except ValueError:
                time.sleep(0.02)
        self.assertEqual(self.j.claim("alpha","job","next","new")["fence"],2)
        with self.assertRaisesRegex(ValueError,"stale_fence"):
            self.j.publish(**self.identity)
        with self.assertRaisesRegex(ValueError,"stale_fence"):
            self.j.candidate("file",SHA,SHA,**self.identity)

    def test_live_cancel_terminates_managed_child(self):
        self.plan["argv"][-1] = "from pathlib import Path; import time; Path('ready').touch(); time.sleep(40)"
        with ThreadPoolExecutor(1) as pool:
            job = pool.submit(manage.launch, self.j, **self.identity, **self.plan)
            for _ in range(200):
                if (self.cwd / "ready").exists():
                    break
                time.sleep(0.02)
            self.assertTrue((self.cwd / "ready").exists())
            self.assertEqual(self.j.cancel(**self.identity)["reason"], "cancelled")
            self.assertEqual(job.result(timeout=4)["status"], "blocked")
        self.assertEqual(manage.reconcile(self.j, "stopped_effects_accounted",
                                          **self.identity)["status"], "retired")

    def test_after_output_recovery_cannot_grant_acceptance(self):
        self.interrupt("after_output")
        self.assertEqual(self.recover()["candidate_sha256"], SHA)
        with self.assertRaisesRegex(ValueError,"no_current_verification"):
            self.j.publish(**self.identity)
        self.assertEqual(self.recover()["status"],"candidate")

    def test_external_effects_block_even_with_matching_output(self):
        self.plan["effects"] = "external"
        self.interrupt("after_output")
        self.assertEqual((self.cwd/"out").read_bytes(),DATA)
        self.assertEqual(self.recover()["reason"],"unknown_effects")
        self.assertEqual(self.recover()["status"],"blocked")

    def test_verified_before_publication_and_repeat_publish(self):
        self.assertEqual(manage.launch(self.j, **self.identity, **self.plan)["status"],"candidate")
        self.assertEqual(self.j.verified(proof(self.identity),**self.identity)["status"],"verified")
        self.j = Journal(self.private)
        results = list(ThreadPoolExecutor(4).map(lambda _: self.recover(), range(8)))
        self.assertTrue(all(s["status"] in {"verified", "accepted"} for s in results))
        self.assertTrue(any(s["status"] == "accepted" for s in results))
        self.assertEqual(self.j.publish(**self.identity)["receipt_sha256"],"1"*64)
        with self.j.transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM transitions WHERE status='accepted'").fetchone()[0],1)

    def test_dedup_and_conflict_with_private_payload_excluded(self):
        event = {"type":"progress"}
        first = self.j.event(9,event,**self.identity)
        self.assertEqual(self.j.event(9,event,**self.identity),first)
        self.assertEqual(self.j.event(9,{"type":"handoff"},**self.identity)["reason"],"conflicting_event")
        with self.assertRaisesRegex(ValueError,"attempt_fenced"):
            self.j.candidate("file",SHA,SHA,**self.identity)
        with self.assertRaisesRegex(ValueError,"invalid_event"):
            self.j.event(11,{"type":"progress","detail":"private_text"},**self.identity)
        self.assertNotIn(b"private_text",self.j.database.read_bytes())

    def test_concurrent_claim_yields_one_owner_and_one_eligible_attempt(self):
        def claim(n):
            try:
                return self.j.claim("beta","row","try"+str(n),"new")["fence"]
            except ValueError as e:
                return str(e)
        with ThreadPoolExecutor(8) as pool:
            result = list(pool.map(claim,range(12)))
        self.assertEqual(result.count(1),1)
        self.assertEqual(result.count("run_owned"),11)
        self.assertEqual(self.j.status("alpha","job")["owner"],"owner")

    def test_bound_receipt_refuses_other_context_and_replacements(self):
        self.j.candidate("file",SHA,SHA,**self.identity)
        good = proof(self.identity)
        for change in [{"project":"beta"},{"attempt_id":"other"},{"candidate_id":"0"*64},
                       {"receipt_sha256":""},{"status":"FAIL"}]:
            with self.assertRaises(ValueError):
                self.j.verified(dict(good,**change),**self.identity)
        self.j.verified(good,**self.identity)
        with self.assertRaisesRegex(ValueError,"different_receipt"):
            self.j.verified(dict(good,receipt_sha256="2"*64),**self.identity)
        self.assertEqual(self.j.cancel(**self.identity)["status"],"blocked")
        with self.assertRaisesRegex(ValueError,"no_current_verification"):
            self.j.publish(**self.identity)

    def test_workspace_substitution_and_unsafe_output_blocked(self):
        self.interrupt("after_output")
        self.cwd.rename(self.root/"original")
        self.cwd.mkdir()
        (self.cwd/"out").write_bytes(DATA)
        self.assertEqual(self.recover()["reason"],"unconfirmed_output")

    def test_cli_and_unchanged_legacy_runner(self):
        tool = [sys.executable,"-I","-B",str(ROOT/"core/supervisor/manage.py"),
                "--state",str(self.private)]
        result = subprocess.run(tool+["status"],input=b'{"project":"alpha","run_id":"job"}',
                                capture_output=True,check=True)
        self.assertEqual(json.loads(result.stdout)["status"],"intent")
        with self.assertRaisesRegex(ValueError,"duplicate_key"):
            manage.request(io.BytesIO(b'{"key":1,"key":2}'))
        legacy = self.root/"legacy"
        legacy.mkdir(mode=0o700)
        (self.cwd/"inputs").mkdir()
        (self.cwd/"inputs/note.txt").write_bytes(DATA)
        runner = [sys.executable,"-E","-s","-B",str(ROOT/"core/exec/run.py"),
                  "--state",str(legacy),"--workspace",str(self.cwd)]
        result = subprocess.run(runner,input=(ROOT/"contract/v1-draft/task.json").read_bytes(),
                                capture_output=True,check=True)
        self.assertEqual(json.loads(result.stdout)["candidate"]["sha256"],SHA)


if __name__ == "__main__":
    unittest.main()
