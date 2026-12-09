"""A fake runner: a Unix-socket server answering machine_state, credentials and budget.

    with FakeRunner({"budget": {...}}, refuse={"credentials": "no such bead"}) as fr:
        fr.path, fr.requests, fr.answers (live dict), fr.refuse (live dict), fr.stop()

An answer value may be a callable, called per request, to give a live answer; a callable
that takes one argument is given the parsed request (so `credentials` can answer by `need`).
`stall=True` reads the request and never answers.
"""
import inspect
import os
import shutil
import socket
import sys
import tempfile
import threading
from pathlib import Path

HERE = os.path.dirname(os.path.realpath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
for _d in ("routing", "executor"):
    if os.path.join(REPO, _d) not in sys.path:
        sys.path.insert(0, os.path.join(REPO, _d))
from agentik_routing.protocol import (Response, request_from_line,  # noqa: E402
                                      response_to_line)

_NAMES = {"MachineStateReq": "machine_state", "CredentialsReq": "credentials",
          "BudgetReq": "budget"}


class FakeRunner:
    def __init__(self, answers, refuse=None, stall=False):
        self.answers = answers
        self.refuse = {} if refuse is None else refuse
        self.stall = stall
        self.requests = []
        self._dir = None
        self._srv = None
        self._conns = []
        self.path = None

    def __enter__(self):
        self._dir = tempfile.mkdtemp(prefix="fakerunner")
        self.path = Path(self._dir) / "r.sock"
        self._srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._srv.bind(str(self.path))
        self._srv.listen(16)
        threading.Thread(target=self._serve, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self.stop()
        for c in self._conns:
            try:
                c.close()
            except OSError:
                pass
        shutil.rmtree(self._dir, ignore_errors=True)

    def stop(self):
        srv, self._srv = self._srv, None
        if srv is not None:
            try:
                srv.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            srv.close()
        if self.path is not None and self.path.exists():
            self.path.unlink()

    def _serve(self):
        srv = self._srv
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            self._conns.append(conn)
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn):
        try:
            buf = b""
            while b"\n" not in buf:
                chunk = conn.recv(65536)
                if not chunk:
                    return
                buf += chunk
            req = request_from_line(buf.split(b"\n", 1)[0].decode("utf-8"))
            self.requests.append(req)
            if self.stall:
                return
            name = _NAMES[type(req).__name__]
            if name in self.refuse:
                resp = Response(False, {}, self.refuse[name])
            elif name in self.answers:
                ans = self.answers[name]
                if callable(ans):
                    ans = ans(req) if inspect.signature(ans).parameters else ans()
                resp = Response(True, ans, None)
            else:
                resp = Response(False, {}, "fake runner has no answer for %s" % name)
            conn.sendall((response_to_line(resp) + "\n").encode("utf-8"))
            conn.close()
        except OSError:
            pass
