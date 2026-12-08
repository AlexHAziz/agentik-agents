"""The runner link (Unix socket requests) and the stdout event sink."""
import socket
import threading
from pathlib import Path
from typing import Any, Dict, TextIO

from agentik_routing.protocol import (BudgetReq, CredentialsReq, MachineStateReq, ProtocolError,
                                      event_to_line, request_to_line, response_from_line)

MAX_LINE = 1 << 20


class LinkError(RuntimeError):
    pass


class RunnerLink:
    def __init__(self, socket_path: Path, timeout: float = 30.0):
        self.socket_path = Path(socket_path)
        self.timeout = timeout

    def _ask(self, req: Any) -> Dict[str, Any]:
        try:
            line = request_to_line(req) + "\n"
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(self.timeout)
                s.connect(str(self.socket_path))
                s.sendall(line.encode("utf-8"))
                buf = b""
                while b"\n" not in buf:
                    chunk = s.recv(65536)
                    if not chunk:
                        break
                    buf += chunk
                    if len(buf) > MAX_LINE:
                        raise LinkError("runner response too long")
            if not buf.strip():
                raise LinkError("runner closed the connection without a response")
            resp = response_from_line(buf.split(b"\n", 1)[0].decode("utf-8"))
        except socket.timeout:
            raise LinkError("runner did not answer within %ss" % self.timeout)
        except (OSError, UnicodeDecodeError, ProtocolError) as e:
            raise LinkError("runner link failed: %s" % e)
        if not resp.ok:
            raise LinkError("runner refused: %s" % resp.error)
        return resp.data

    def machine_state(self) -> Dict[str, Any]:
        return self._ask(MachineStateReq())

    def credentials(self, bead: str, attempt: int, need: str) -> Dict[str, Any]:
        return self._ask(CredentialsReq(bead, attempt, need))

    def budget(self, bead: str) -> Dict[str, Any]:
        return self._ask(BudgetReq(bead))


class EventSink:
    def __init__(self, stream: TextIO):
        self._stream = stream
        self._lock = threading.Lock()
        self._closed = False

    def emit(self, event: Any) -> bool:
        """Write one event line; False (and nothing written) once the sink is closed."""
        line = event_to_line(event) + "\n"
        with self._lock:
            if self._closed:
                return False
            self._stream.write(line)
            self._stream.flush()
            return True

    def close(self) -> None:
        """Drop every later event. Takes no lock, so a signal handler may call it."""
        self._closed = True

    def drain(self, timeout: float) -> None:
        """Wait up to `timeout` seconds for a line being written by another thread to finish."""
        if self._lock.acquire(timeout=timeout):
            self._lock.release()
