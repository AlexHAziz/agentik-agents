"""A fake chat server answering POST /v1/chat/completions (OpenAI shape) and /v1/messages
(Anthropic shape) on 127.0.0.1.

    with FakeChat() as fc:
        fc.reply("text")              # default reply, used when the queue is empty
        fc.queue(["bad", "good"])     # replies served in order first
        fc.status = 500               # answer every request with this HTTP status
        fc.url, fc.requests           # requests: Req(path, headers, json), headers lowercased
"""
import json
import threading
from collections import namedtuple
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

Req = namedtuple("Req", "path headers json")


class FakeChat:
    def __init__(self):
        self.requests = []
        self.status = 200
        self._default = ""
        self._queue = []
        self._lock = threading.Lock()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                try:
                    body = json.loads(self.rfile.read(n) or b"null")
                except ValueError:
                    body = None
                with fake._lock:
                    fake.requests.append(Req(self.path, {k.lower(): v for k, v in self.headers.items()}, body))
                    text = fake._queue.pop(0) if fake._queue else fake._default
                    status = fake.status
                if status != 200:
                    out = b'{"error":"boom"}'
                elif self.path == "/v1/messages":
                    out = json.dumps({"content": [{"type": "text", "text": text}]}).encode()
                elif self.path.endswith("/chat/completions"):
                    out = json.dumps({"choices": [{"message": {"content": text}}]}).encode()
                else:
                    status, out = 404, b"{}"
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

        self._srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%d" % self._srv.server_address[1]

    def reply(self, text):
        self._default = text

    def queue(self, texts):
        with self._lock:
            self._queue.extend(texts)

    def __enter__(self):
        threading.Thread(target=self._srv.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self._srv.shutdown()
        self._srv.server_close()
