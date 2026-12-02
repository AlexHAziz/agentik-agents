import base64
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]/"adapters/openhands"))
import project_bundle as bundle
import project_edit as worker
from project_edit_common import anchor_from_task, apply_draft, decode_model_draft


class BundleWorker(unittest.TestCase):
    def setUp(self):
        self.files = [{"path":"tools/check.sh","mode":"100755","content":"old\n"},
                      {"path":"tools/check.test.ts","mode":"100644","content":None}]
        self.tasks = [{"path":self.files[0]["path"], "task":'Anchor-JSON: "old"\nUpdate the check.', "draft":True},
                      {"path":self.files[1]["path"], "task":"Test the check."}]
        self.source = bundle.encoded({"version":1,"files":self.files})
        self.task = bundle.encoded({"files":self.tasks})

    def test_registration_and_task_are_exact(self):
        for invalid in ([self.tasks[0],self.tasks[0]], self.tasks[:1], self.tasks+[{}],
                        [dict(self.tasks[0],draft="true"),self.tasks[1]],
                        [dict(self.tasks[0],replacement="operator bytes"),self.tasks[1]]):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                bundle.load_inputs(self.source,bundle.encoded({"files":invalid}))
        with self.assertRaisesRegex(ValueError,"noncanonical_source_bundle"):
            bundle.load_inputs(self.source.rstrip(), self.task)
        with self.assertRaisesRegex(ValueError,"duplicate_json_key"):
            bundle.load_inputs(self.source, b'{"files":[],"files":[]}')
        for badpath in ("../bad", ".git/HEAD", "x//y"):
            with self.subTest(badpath=badpath), self.assertRaises(ValueError):
                bundle.load_inputs(bundle.encoded({"version":1,"files":[dict(self.files[0],path=badpath),self.files[1]]}),self.task)

    def test_creation_and_draft_tool_replay(self):
        self.assertEqual(anchor_from_task("","write tests"),"")
        self.assertEqual(apply_draft("","","one\n"),"one\n")
        make = lambda name, args: [{"function":{"name":name,"arguments":json.dumps(args)}}]
        observed = worker.inspect_proposal("",make("replace_text",{"replacement":"one\n"}),"")
        self.assertEqual(observed[1][0],worker.digest(b"one\n"))
        result = worker.inspect_proposal("old\n",make("apply_draft",{}),"old","new")
        self.assertEqual(result[1][0],worker.digest(b"new\n"))
        ignored = make("apply_draft",{"replacement":"altered"})
        self.assertEqual(worker.inspect_proposal("old\n",ignored,"old","new")[1],result[1])
        self.assertIsNone(worker.inspect_proposal("old\n",make("replace_text",{}),"old","new")[1])

    def test_tool_cannot_attest_an_unseen_draft(self):
        req = {"model":worker.MODEL, "messages":[{"role":"user","content":"old\nTask"}],
               "tools":[{"type":"function","function":{"name":"apply_draft"}}]}
        with self.assertRaisesRegex(worker.Blocked,"approved_input_missing"):
            worker.infer(base64.b64encode(json.dumps(req).encode()),1,"old","Task",{"model_calls":[]},{},"missing")

    def test_explicit_model_requires_an_installed_local_tag_and_draft_mode(self):
        for value in ("host.org/org/tag:7b","org/tag","https://models/x:7b",
                      "model:cloud","model:120b-cloud","gpt-oss-cloud:latest",None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                bundle.load_inputs(self.source, bundle.encoded({"files":[dict(self.tasks[0],draft_model=value),self.tasks[1]]}))
        name = "qwen2.5-coder:7b"
        with self.assertRaisesRegex(ValueError,"invalid_bundle_task"):
            bundle.load_inputs(self.source,bundle.encoded({"files":[self.tasks[0],dict(self.tasks[1],draft_model=name)]}))
        _, specs = bundle.load_inputs(self.source,bundle.encoded({"files":[dict(self.tasks[0],draft_model=name),self.tasks[1]]}))
        self.assertEqual(specs[self.files[0]["path"]]["draft_model"],name)

    def test_fenced_drafts_preserve_source_and_reject_ambiguous_text(self):
        source = "  const line = 'a\\\\b\\n';\r\nconst words = `hello`;\r\n\r\n"
        for label in ("ts", "TypeScript", ""):
            value = "```"+label+"\r\n"+source+"```\r\n"
            self.assertEqual(decode_model_draft(value,"file.ts","fenced"),source)
        for invalid in ("prefix\n```ts\nx\n```","```ts\nx\n```\nsuffix","```ts\nx",
                        "```ts\nx\n```\n```ts\ny\n```", "```sh\nx\n```",
                        "```ts\nx\n ```ts\ny\n```","```ts\nx```"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                decode_model_draft(invalid,"file.ts","fenced")
        self.assertEqual(decode_model_draft('{"replacement":"x\\ny"}',"file.ts"),"x\ny")
        for invalid in ({"draft_format":"fenced"}, {"draft":True,"draft_format":"raw"}):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError,"invalid_bundle_task"):
                bundle.load_inputs(self.source,bundle.encoded({"files":[self.tasks[0],dict(self.tasks[1],**invalid)]}))

    def test_fenced_provider_omits_json_schema_and_archives_original_reply(self):
        name,pin = "coder:7b","b"*64
        source = "const backslash = '\\\\';\n"
        response = bundle.encoded({"model":name,"done":True,"message":{"content":"```ts\n"+source+"```"}})
        conn = Mock()
        conn.getresponse.return_value.read.return_value = response
        conn.getresponse.return_value.status = 200
        with tempfile.TemporaryDirectory() as temp, patch.object(bundle,"local_draft_digest",return_value=pin), \
             patch.object(bundle.http.client,"HTTPConnection",return_value=conn):
            loc = Path(temp)/"draft.json"
            draft,proof = bundle.request_draft(1,"file.ts","","write tests","",loc,name,pin,"fenced")
            payload = json.loads(conn.request.call_args.args[2])
            self.assertNotIn("format",payload)
            self.assertEqual(draft,source)
            self.assertEqual(loc.read_bytes(),response)
            self.assertEqual((proof["draft_format"],proof["draft_sha256"]),("fenced",worker.digest(source.encode())))

    def test_uninstalled_and_cloud_aliases_never_start_a_draft(self):
        name = "local-alias:7b"
        conn = Mock()
        conn.getresponse.return_value.status = 200
        pin = "a"*64
        def inventory(**extra):
            return bundle.encoded({"models":[dict(name=name,digest=pin,**extra)]})
        for responses,reason in [
                ([bundle.encoded({"models":[]})],"local_model_not_installed"),
                ([inventory(remote_model="cloud-version")],"remote_model_forbidden"),
                ([inventory(),bundle.encoded({"remote_host":"external","model_info":{"general.architecture":"test"}})],
                 "local_model_weights_unconfirmed"),
                ([inventory(),bundle.encoded({})],"local_model_weights_unconfirmed")]:
            with self.subTest(reason=reason), patch.object(bundle.http.client,"HTTPConnection",return_value=conn):
                conn.reset_mock()
                conn.getresponse.return_value.read.side_effect = responses
                with self.assertRaisesRegex(worker.Blocked,reason):
                    bundle.local_draft_digest(1,name)
                endpoints = [call.args[1] for call in conn.request.call_args_list]
                self.assertNotIn("/api/chat",endpoints)
                self.assertNotIn("/api/pull",endpoints)

    def test_draft_is_bound_to_exact_model_digest_and_provider_reply(self):
        name, pin = "qwen2.5-coder:7b", "b"*64
        response = bundle.encoded({"model":name, "done":True, "message":{"content":'{"replacement":"new"}'}})
        conn = Mock()
        conn.getresponse.return_value.read.return_value = response
        conn.getresponse.return_value.status = 200
        with tempfile.TemporaryDirectory() as temp, patch.object(bundle.http.client,"HTTPConnection",return_value=conn) as net:
            loc = Path(temp)/"draft.json"
            with patch.object(bundle,"local_draft_digest",return_value=pin) as inventory:
                result,proof = bundle.request_draft(31337,"a.sh","old","update old","old",loc,name,pin)
            self.assertEqual(inventory.call_count,2)
            self.assertEqual((result,proof["draft_sha256"],proof["response_sha256"],proof["model"],proof["model_digest"]),
                             ("new",worker.digest(b"new"),worker.digest(response),name,pin))
            self.assertEqual(loc.read_bytes(),response)
            net.assert_called_once_with("127.0.0.1",31337,timeout=160)
            self.assertEqual(conn.request.call_args.args[:2],("POST","/api/chat"))
            self.assertEqual(json.loads(conn.request.call_args.args[2])["model"],name)
            with patch.object(bundle,"local_draft_digest",side_effect=[pin,"c"*64]), self.assertRaisesRegex(worker.Blocked,"draft_model_changed"):
                bundle.request_draft(31337,"a.sh","old","update old","old",loc,name,pin)
            with patch.object(bundle,"local_draft_digest",return_value=pin), self.assertRaisesRegex(worker.Blocked,"incomplete_local_draft"):
                bundle.request_draft(31337,"a.sh","old","update old","old",loc,worker.MODEL,pin)

    def run_files(self, temp, fail_second):
        root = Path(temp)
        (root/"work").mkdir()
        (root/"src").write_bytes(self.source)
        (root/"task").write_bytes(self.task)
        args = ["worker", "--source",str(root/"src"),"--task",str(root/"task"),"--workspace",str(root/"work"),"--evidence",str(root/"ev")]
        def perform(member,spec,task,port,evidence,detail,pins):
            self.assertEqual(pins,{worker.MODEL:"b"*64})
            self.assertFalse((root/"work"/bundle.CANDIDATE).exists())
            if member["content"] is None:
                self.assertIn("new check", task)
                if fail_second:
                    raise worker.Blocked("second_member_failed")
            detail.update(openhands_sdk="1.65.0",tool_action="replace_text",model_calls=[{"status":200,"tool_calls":1}])
            return b"new check\n" if member["content"] else b"test check\n"
        with patch.object(sys,"argv",args), patch.object(bundle,"model_id",return_value="a"*64), \
             patch.object(bundle,"local_draft_digest",return_value="b"*64), \
             patch.object(bundle,"run_member",side_effect=perform), patch("builtins.print"):
            return bundle.main()

    def test_one_complete_visible_candidate(self):
        with tempfile.TemporaryDirectory() as temp:
            self.assertEqual(self.run_files(temp,False),0)
            root = Path(temp)
            expected = bundle.encoded({"version":1,"files":[dict(self.files[0],content="new check\n"),
                                                           dict(self.files[1],content="test check\n")]})
            self.assertEqual((root/"work"/bundle.CANDIDATE).read_bytes(),expected)
            self.assertEqual((root/"ev"/bundle.CANDIDATE).read_bytes(),expected)
            report = bundle.decode((root/"ev"/"run.json").read_bytes())
            self.assertEqual(report["candidate"]["sha256"],worker.digest(expected))
            self.assertIsNone(report["files"][1]["source_sha256"])

    def test_late_failure_exposes_no_partial_candidate(self):
        with tempfile.TemporaryDirectory() as temp:
            self.assertEqual(self.run_files(temp,True),2)
            root = Path(temp)
            self.assertEqual(list((root/"work").iterdir()),[])
            self.assertFalse((root/"ev"/bundle.CANDIDATE).exists())
            report = bundle.decode((root/"ev"/"run.json").read_bytes())
            self.assertEqual((report["status"],report["reason"]),("BLOCKED","second_member_failed"))
