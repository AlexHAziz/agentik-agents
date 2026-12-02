"""Compatibility checks for native status and the opt-in Relay build."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
CONTROL = ROOT/"compat/relay/control.py"
VERIFY = ROOT/"core/receipts/scoped.py"
SUPERVISOR = ROOT/"core/supervisor/manage.py"
OBSERVE = ROOT/"compat/claude/observe.py"
FIX = Path(__file__).with_name("fixtures")
PY = [sys.executable,"-I","-B"]
BINARY = os.environ.get("AGENTIK_TEST_RELAY_BIN")


class Native(unittest.TestCase):
    def test_fixture_passes_through_read_only_view(self):
        fixture = {"ok":True, "schema":"agentik.agents.sessions/1",
                   "agents":[{"id":"test-seat","turns":3,"lane":"seat","model":"private-debug-text"}]}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"observed.json"
            path.write_text(json.dumps(fixture))
            p = subprocess.run(PY+[OBSERVE,"--snapshot",path],capture_output=True,check=True)
            out = json.loads(p.stdout)
            self.assertEqual(out["capabilities"],["observe"])
            self.assertEqual(out["sessions"],[{"lane":"seat","turns":3,
                             "session":hashlib.sha256(b"test-seat").hexdigest()}])
            self.assertNotIn(b"private-debug",p.stdout)
            self.assertEqual(json.loads(path.read_text()),fixture)

    def test_fixed_native_cli_and_observer_agree_on_empty_fixture(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Use a fully synthetic session tree and an isolated native state directory.
            env = dict(os.environ, XDG_STATE_HOME=tmp, CLAUDE_AGENTS_SESSIONS_DIR=tmp+"/sessions",
                       CLAUDE_CONFIG_DIR=tmp+"/claude", HOME=tmp)
            p = subprocess.run(PY+[ROOT/"plugin/lib/claude-agents","status","--all","--json"],
                               env=env,capture_output=True,check=True)
            self.assertEqual(json.loads(p.stdout)["agents"],[])
            p = subprocess.run(PY+[OBSERVE],env=env,capture_output=True,check=True)
            self.assertEqual(json.loads(p.stdout)["sessions"],[])


@unittest.skipUnless(BINARY,"requires locally built pinned Relay binary")
class LocalQueue(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name).resolve()
        self.repo = self.directory/"project"
        self.repo.mkdir()
        self.state = self.directory/"state"
        self.receipts = self.directory/"receipt-store"
        self.env = dict(os.environ, XDG_STATE_HOME=str(self.directory/"xdg"),
                        XDG_CONFIG_HOME=str(self.directory/"config"), GIT_CONFIG_GLOBAL="/dev/null",
                        GIT_CONFIG_NOSYSTEM="1", GIT_AUTHOR_NAME="QueueTest",GIT_COMMITTER_NAME="QueueTest",
                        GIT_AUTHOR_EMAIL="test@invalid",GIT_COMMITTER_EMAIL="test@invalid")
        self.git("init","-q","-b","main")
        (self.repo/"relay").mkdir()
        (self.repo/"design/packets").mkdir(parents=True)
        shutil.copyfile(FIX/"queue.yaml",self.repo/"relay/queue.yaml")
        shutil.copyfile(FIX/"row.md",self.repo/"design/packets/row.md")
        (self.repo/"README.md").write_text("# Fixture\n")
        self.git("add",".")
        self.git("commit","-qm","base")
        self.base = self.git("rev-parse","HEAD")
        self.project = "fixture"
        self.verify("init")
        self.control("enable",dict(root=str(self.repo),binary=BINARY,receipts=str(self.receipts)))

    def git(self,*args,repo=None):
        return subprocess.check_output(["git","-C",str(repo or self.repo),*map(str,args)],
                                       env=self.env,stderr=subprocess.DEVNULL,text=True).strip()

    def run_cli(self,args,payload=None,exit_code=0):
        p = subprocess.run(args,input=json.dumps(payload or {}),text=True,env=self.env,
                           cwd=self.repo,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
        self.assertEqual(p.returncode,exit_code,p.stdout+p.stderr)
        return json.loads(p.stdout)

    def verify(self,op,*extra):
        a = PY+[VERIFY,op,"--root",self.receipts,"--project",self.project]
        if op != "init":
            a += ["--run-id",self.claim["run_id"],"--attempt-id",self.claim["attempt_id"]]
        return self.run_cli(a+list(extra))

    def control(self,op,data=None,exit_code=0):
        return self.run_cli(PY+[CONTROL,"--state",self.state,"--project",self.project,op],data,exit_code)

    def landing(self):
        return {key:self.claim[key] for key in ("row", "run_id", "attempt_id", "fence")}

    def prepare(self):
        self.claim = self.control("submit",{"row":"row"})
        self.assertEqual(self.control("submit",{"row":"row"}),self.claim)
        self.ident = {k:self.claim[k] for k in ("project","run_id","attempt_id","fence")}
        self.tree = self.directory/"row-worktree"
        self.git("worktree","add","-q","-b","row",self.tree,"main")
        (self.tree/"fact.txt").write_text("local sample\n")
        self.git("add","fact.txt",repo=self.tree)
        self.git("commit","-qm","worker candidate",repo=self.tree)
        self.head = self.git("rev-parse","HEAD",repo=self.tree)
        self.verify("authorize","--kind","git","--expected-id",self.head,"--path","code",
                    "--git-source",str(self.repo))
        work = self.receipts/"work"/self.project/self.claim["run_id"]/self.claim["attempt_id"]
        self.git("clone","--no-local","-q","-b","row",str(self.repo),"code",repo=work)
        proof = self.verify("verify")
        self.run_cli(PY+[SUPERVISOR,"--state",self.state,"candidate"],
                     dict(self.ident,candidate_kind="git",candidate_id=self.head,
                          candidate_sha256=proof["candidate_sha256"]))

    def test_real_queue_lands_exact_parents_and_deduplicates(self):
        self.prepare()
        p = subprocess.run([BINARY,"run"],cwd=self.repo,env=self.env,capture_output=True)
        self.assertEqual(p.returncode,2)
        self.assertIn(b"managed project",p.stderr)
        result = self.control("land",self.landing())
        parents = self.git("rev-list","--parents","-n","1","HEAD").split()
        self.assertEqual(parents,[result["merged"],self.base,self.head])
        self.assertEqual((self.repo/"fact.txt").read_text(),"local sample\n")
        again = self.control("land",self.landing())
        self.assertEqual(again["merged"],result["merged"])
        self.assertEqual(self.control("rollback")["mode"],"legacy")
        self.assertFalse((self.repo/".git/agentik-managed-owner-v1").exists())

    def test_branch_move_refused(self):
        self.prepare()
        self.git("commit","--allow-empty","-qm","later",repo=self.tree)
        result = self.control("land",self.landing(),2)
        self.assertEqual(result["reason"],"queue_or_revision_changed")
        self.assertEqual(self.git("rev-parse","HEAD"),self.base)

    def test_base_move_refused(self):
        self.prepare()
        self.git("commit","--allow-empty","-qm","base moved")
        moved = self.git("rev-parse","HEAD")
        result = self.control("land",self.landing(),2)
        self.assertEqual(result["reason"],"queue_or_revision_changed")
        self.assertEqual(self.git("rev-parse","HEAD"),moved)

    def test_cancel_and_rollback_fence_old_candidate(self):
        self.prepare()
        self.run_cli(PY+[SUPERVISOR,"--state",self.state,"cancel"],self.ident,2)
        self.assertEqual(self.control("land",self.landing(),2)["status"],"BLOCKED")
        self.assertEqual(self.control("rollback")["mode"],"legacy")
        self.assertEqual(self.control("land",self.landing(),2)["reason"],"legacy_owner")
        self.assertEqual(self.git("rev-parse","HEAD"),self.base)
    def test_reenabled_row_refuses_previous_generation(self):
        self.prepare()
        old = self.landing()
        self.control("rollback")
        self.control("enable",dict(root=str(self.repo),binary=BINARY,receipts=str(self.receipts)))
        later = self.control("submit", {"row":"row"})
        self.assertNotEqual(later["run_id"], old["run_id"])
        self.assertEqual(self.control("land", old, 2)["reason"], "stale_submission")
        self.assertEqual(self.git("rev-parse","HEAD"),self.base)



if __name__ == "__main__":
    unittest.main()
