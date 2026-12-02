"""Host-side pilot checks; live GPU receipts are produced by a separate command."""
import base64
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "adapters" / "openhands"))
import run
import reconcile


class PilotTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.marker = "synthetic-private-diagnostic"
        self.rules = "Use only the assigned file.\n"
        self.request = {"model": "pilot", "messages": [{"role": "user", "content": self.marker + self.rules}],
                        "tools": [{"type": "function", "function": {"name": "write_line"}}]}
        self.report = {"private_marker_observed": False, "model_calls": []}

    def invoke(self, request=None):
        encoded = base64.b64encode(json.dumps(request or self.request).encode())
        return run.infer(encoded, 27342, "pilot", self.report, self.marker, self.rules)

    def test_only_metrics_enter_shared_record(self):
        answer = {"model": "pilot", "choices": [{"message": {"content": self.marker, "tool_calls": []}}],
                  "usage": {"prompt_tokens": 7, "unknown": self.marker}}
        connection = Mock()
        connection.getresponse.return_value.status = 200
        connection.getresponse.return_value.read.return_value = json.dumps(answer).encode()
        with patch.object(run.http.client, "HTTPConnection", return_value=connection) as factory:
            private_reply = self.invoke()
        factory.assert_called_once_with("127.0.0.1", 27342, timeout=45)
        self.assertIn(self.marker.encode(), base64.b64decode(json.loads(private_reply)["body"]))
        shared = json.dumps(self.report).encode()
        self.assertNotIn(self.marker.encode(), shared)
        self.assertNotIn(base64.b64encode(self.marker.encode()), shared)
        self.assertTrue(self.report["private_marker_observed"])
        self.assertTrue(self.report["rules_observed_in_model_frame"])
        self.assertEqual(self.report["model_calls"][0]["prompt_tokens"], 7)

    def test_refuses_other_tools_or_missing_rules_before_network(self):
        with patch.object(run.http.client, "HTTPConnection") as connect:
            for request in [dict(self.request, model="other"), dict(self.request, tools=[{"type": "search"}]),
                            dict(self.request, messages=[])]:
                with self.subTest(request=request), self.assertRaises(run.Blocked):
                    self.invoke(request)
            connect.assert_not_called()

    def test_closed_endpoint_has_one_local_attempt(self):
        with patch.object(run.http.client, "HTTPConnection") as connect:
            connect.return_value.request.side_effect = ConnectionRefusedError()
            with self.assertRaisesRegex(run.Blocked, "local_inference_unavailable"):
                self.invoke()
            connect.assert_called_once_with("127.0.0.1", 27342, timeout=45)
        self.assertEqual([], self.report["model_calls"])

    def test_bounded_frames_and_partial_frames(self):
        with tempfile.TemporaryFile() as f:
            f.write(b"EDIT observed\npartial")
            f.seek(0)
            self.assertEqual([b"EDIT observed"], list(run.frames(f, time.monotonic() + 1)))
        with tempfile.TemporaryFile() as f, patch.object(run, "MAX_FRAME", 8):
            f.write(b"012345678\n")
            f.seek(0)
            with self.assertRaisesRegex(run.Blocked, "oversize_stream"):
                list(run.frames(f, time.monotonic() + 1))

    def test_snapshot_rejects_other_files_links_and_oversize(self):
        path = self.workspace / run.NAME
        path.write_bytes(b"line\n")
        self.assertEqual(b"line\n", run.file_bytes(self.workspace))
        (self.workspace / "second").touch()
        with self.assertRaises(run.Blocked):
            run.file_bytes(self.workspace)
        (self.workspace / "second").unlink()
        os.link(path, self.root / "hardlink")
        with self.assertRaises(run.Blocked):
            run.file_bytes(self.workspace)
        path.unlink()
        path.symlink_to(self.root / "hardlink")
        with self.assertRaises(OSError):
            run.file_bytes(self.workspace)
        path.unlink()
        path.write_bytes(b"x" * 65537)
        with self.assertRaises(run.Blocked):
            run.file_bytes(self.workspace)

    def test_interruption_reconcile_requires_original_bytes_and_attempt(self):
        data = b"line\n"
        sha = hashlib.sha256(data).hexdigest()
        path = self.workspace / run.NAME
        path.write_bytes(data)
        record = self.root / "run.json"
        record.write_text(json.dumps({"status": "BLOCKED", "reason": "interrupted_after_observed_write",
                          "run_id": "r", "attempt_id": "a", "tool_action": "write_line",
                          "candidate": {"path": run.NAME, "bytes": len(data), "sha256": sha}}))
        for name, attempt, payload, expected in (("good", "a", data, 0), ("stale", "b", data, 2),
                                                ("changed", "a", b"evil\n", 2)):
            with self.subTest(name=name):
                path.write_bytes(payload)
                evidence = self.root / name
                args = ["reconcile.py", "--run-id", "r", "--attempt-id", attempt, "--expected-sha256", sha,
                        "--workspace", str(self.workspace), "--record", str(record), "--evidence", str(evidence)]
                with patch.object(sys, "argv", args), contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(expected, reconcile.main())
                self.assertEqual(expected == 0, (evidence / run.NAME).exists())


if __name__ == "__main__":
    unittest.main()
