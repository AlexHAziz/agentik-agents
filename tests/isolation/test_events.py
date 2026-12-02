import io
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]/"core/policy"))
from events import public_event, public_stream


class EventRetention(unittest.TestCase):
    def test_only_enumerated_fields_can_be_retained(self):
        ok = b'{"schema_major":1,"seq":2,"phase":"working"}'
        extra = ok.replace(b'}', b',"diagnostics":"private marker"}')
        duplicates = ok.replace(b'"seq":2', b'"seq":1,"seq":2')
        for bad in (extra, duplicates, b'x'*5000, b'{}', b'[', ok.replace(b'working', b'secret'),
                    ok.replace(b':2', b':true'), ok.replace(b'working', b'\\udc00')):
            self.assertIsNone(public_event(bad))
        self.assertEqual(list(public_stream(io.BytesIO(b'x'*9000 + ok + b'\n' + ok))),
                         [{"schema_major":1,"seq":2,"phase":"working"}])


if __name__ == "__main__":
    unittest.main()
