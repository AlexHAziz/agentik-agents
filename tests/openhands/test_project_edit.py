import base64
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "adapters/openhands"))
import project_edit as run
from project_edit_common import anchor_from_task, replace_once


class ProjectEdit(unittest.TestCase):
    def test_replace_once_preserves_every_other_byte(self):
        source = "// Comment\r\nconst ready = false;\r\n"
        self.assertEqual(replace_once(source, "false", "true"), "// Comment\r\nconst ready = true;\r\n")
        for old, new in (("", "x"), ("missing", "x"), ("o", "x"), ("false", "false"), ("false", "\0")):
            with self.subTest(old=old, new=new), self.assertRaises(ValueError):
                replace_once(source, old, new)

    def test_model_bytes_bound_to_source_and_task(self):
        source = "const ready = false;"
        task = "Set the ready flag."
        payload = {"model":run.MODEL,"messages":[{"role":"user","content":task+"\n"+source}],
                   "tools":[{"type":"function","function":{"name":"replace_text"}}]}
        model_calls = [{"function":{"name":"replace_text","arguments":json.dumps({"old":"false","new":"true"})}}]
        response = {"model":run.MODEL,"choices":[{"message":{"tool_calls":model_calls}}],
                    "usage":{"completion_tokens":6,"prompt_tokens":30}}
        conn = Mock()
        conn.getresponse.return_value.status = 200
        conn.getresponse.return_value.read.return_value = json.dumps(response).encode()
        send = lambda p: base64.b64encode(json.dumps(p).encode())
        proposals = {}
        report = {"model_calls":[]}
        with patch.object(run.http.client,"HTTPConnection",return_value=conn) as network:
            result = run.infer(send(payload),12345,source,task,report,proposals)
            network.assert_called_once_with("127.0.0.1",12345,timeout=55)
            with self.assertRaisesRegex(run.Blocked,"approved_input"):
                run.infer(send(payload),12345,source,"Different task",report,proposals)
            with self.assertRaisesRegex(run.Blocked,"unexpected_tools"):
                run.infer(send(dict(payload,tools=[])),12345,source,task,report,proposals)
            network.assert_called_once()
        self.assertEqual(json.loads(result)["status"],200)
        self.assertIn(hashlib.sha256(b"const ready = true;").hexdigest(),proposals)
        self.assertNotIn("ready",json.dumps(report))
        self.assertEqual(report["model_calls"][0]["tool_calls"],1)

    def test_bad_arguments_cannot_attest_candidate(self):
        for call in ([], [{"function":{"name":"other","arguments":"{}"}}],
                     [{"function":{"name":"replace_text","arguments":"{}"}}],
                     [{"function":{"name":"replace_text","arguments":{"old":"absent","new":"x"}}}]):
            self.assertIsNone(run.inspect_proposal("test",call)[1])

    def test_selected_source_only_accepts_model_supplied_replacement(self):
        src = "const count = 1;\n"
        task = 'Anchor-JSON: "1"\nChange the count.'
        anchor = anchor_from_task(src, task)
        make = lambda args: [{"function":{"name":"replace_text","arguments":json.dumps(args)}}]
        status, proposal = run.inspect_proposal(src, make({"replacement":"2"}), anchor)
        self.assertEqual(status,"valid_edit")
        self.assertEqual(proposal[0],run.digest(b"const count = 2;\n"))
        self.assertEqual(run.inspect_proposal(src,make({"old":"count","new":"x"}),anchor)[0],"missing_replacement_string")
        self.assertEqual(run.inspect_proposal(src,make({"replacement":"1"}),anchor)[0],"edit_is_unchanged")
        self.assertEqual(run.inspect_proposal(src,make({"old":"missing","new":"x"}))[0],"old_text_must_match_exactly_once")
        with self.assertRaisesRegex(ValueError,"invalid_task_anchor"):
            anchor_from_task(src,'Anchor-JSON: "absent"\n')

    def test_input_refuses_symlinks_and_oversize(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            (root/"input").write_bytes(b"abc")
            (root/"link").symlink_to(root/"input")
            self.assertEqual(run.read_regular(root/"input",3),b"abc")
            with self.assertRaises(run.Blocked):
                run.read_regular(root/"input",2)
            with self.assertRaises(OSError):
                run.read_regular(root/"link",3)

    def test_workspace_must_be_empty_before_creating_evidence(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            workspace=root/"work"
            workspace.mkdir()
            (workspace/"other").touch()
            p=subprocess.run([sys.executable,"-B",str(ROOT/"adapters/openhands/project_edit.py"),
                              "--workspace",str(workspace),"--evidence",str(root/"evidence"),
                              "--source",str(root/"source"),"--task",str(root/"task")],capture_output=True)
            self.assertEqual(p.returncode,2)
            self.assertFalse((root/"evidence").exists())
