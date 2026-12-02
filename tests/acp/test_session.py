from pathlib import Path
import sys
import tempfile
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"adapters"/"acp"))
from session import finish_turn


class Terminal(unittest.TestCase):
    def test_turn_and_cancel(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            status = lambda n, c=False: finish_turn(root,"result.py",tool_actions=n,cancelled=c)["type"]
            self.assertEqual(status(0),"awaiting_candidate")
            (root/"result.py").write_text("ANSWER = 42\n")
            self.assertEqual(status(0),"awaiting_candidate")
            self.assertEqual(status(1),"candidate_ready")
            self.assertEqual(status(1,True),"cancelled")
            (root/"extra").write_text("extra")
            self.assertEqual(status(1),"awaiting_candidate")
