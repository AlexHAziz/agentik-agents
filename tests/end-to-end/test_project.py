import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]


class Project(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "private"
        self.rules = ROOT / "qualification/acp/rules.md"

    def call(self, op, *args, expected=0):
        proc = subprocess.run([sys.executable, "-I", "-B", str(ROOT/"release/rig.py"),
                               "--root", str(self.root), "--project", "test", op, *map(str,args)], capture_output=True)
        self.assertEqual(proc.returncode, expected, proc.stderr.decode() + proc.stdout.decode())
        return json.loads(proc.stdout)

    def test_project_fence(self):
        self.assertEqual(self.call("init")["mode"],"observe")
        self.call("register","--adapter","openhands")
        self.call("opt-in")
        ids=["--run-id","r1","--attempt-id","a1"]
        args=ids+["--adapter","openhands","--rules",self.rules,"--path","rig-check.txt",
                  "--expected-sha256",hashlib.sha256(b"fixed\n").hexdigest()]
        first=self.call("begin",*args)
        self.assertEqual(first["fence"],self.call("begin",*args)["fence"])
        (Path(first["workspace"])/"rig-check.txt").write_bytes(b"fixed\n")
        self.call("accept",*ids,expected=2)
        self.call("rollback")
        self.call("opt-in")
        self.call("begin",*args,expected=2)
        self.call("accept",*ids,expected=2)

    def test_changed_registration_blocks(self):
        path=Path(self.temp.name)
        exe=path/"worker"
        exe.write_text("#!/bin/sh\nexit 0\n")
        exe.chmod(0o755)
        spec={"schema_major":1,"schema_minor":0,"adapter":"demo","executable":"worker","capabilities":["start"]}
        manifest=path/"adapter.json"
        manifest.write_text(json.dumps(spec))
        self.call("init")
        self.call("register","--adapter","demo","--manifest",manifest)
        self.call("opt-in")
        ids=["--run-id","r1","--attempt-id","a1"]
        self.call("begin",*ids,"--adapter","demo","--rules",self.rules,"--path","result",
                  "--expected-sha256","0"*64)
        exe.write_text("#!/bin/sh\nexit 1\n")
        self.call("dispatch",*ids,"--inputs",path,expected=2)

    def test_relative_rules_and_linked_parent(self):
        path = Path(self.temp.name)
        alias = path/"parent-alias"
        alias.symlink_to(path.resolve(), target_is_directory=True)
        self.root = alias/"private"
        self.call("init")
        self.call("register","--adapter","openhands")
        self.call("opt-in")
        import os
        rules = os.path.relpath(self.rules, Path.cwd())
        started = self.call("begin","--adapter","openhands","--run-id","r1","--attempt-id","a1",
                            "--expected-sha256","0"*64,"--path","result","--rules",rules)
        self.assertEqual(started["status"],"intent")
