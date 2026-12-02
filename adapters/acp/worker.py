"""Run the pinned native ACP client and provider inside a network-disabled container."""
import base64
import http.server
import importlib.metadata
import json
import os
from pathlib import Path
import subprocess
import sys
import threading

from session import finish_turn


def send(tag, payload):
    print(tag + " " + payload, flush=True)


class PrivateProvider(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        size = int(self.headers.get("Content-Length", "0"))
        if self.path != "/v1/chat/completions" or not 0 < size <= 1024*1024:
            self.send_error(400)
            return
        send("MODEL", base64.b64encode(self.rfile.read(size)).decode())
        line = sys.stdin.buffer.readline(3_000_000)
        reply = json.loads(line)
        body = base64.b64decode(reply["body"], validate=True)
        self.send_response(reply["status"])
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Type", reply["content_type"])
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def main():
    from openhands.sdk import Conversation
    from openhands.sdk.agent.acp_agent import ACPAgent
    from openhands.sdk.event import ACPToolCallEvent

    send("SDK", importlib.metadata.version("openhands-sdk"))
    version = subprocess.check_output(["/runtime/opencode","--version"], stderr=subprocess.DEVNULL,
                                      timeout=20, text=True).strip()
    send("RUNTIME", version)
    server = http.server.HTTPServer(("127.0.0.1",0), PrivateProvider)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    options = {"baseURL":f"http://127.0.0.1:{server.server_port}/v1","apiKey":"local-only"}
    model = "llama3.2:3b"
    cfg = {"enabled_providers":["rig"],"model":"rig/"+model,"small_model":"rig/"+model,
           "share":"disabled","autoupdate":False,
           "permission":{"*":"deny","edit":"allow","read":"allow"},
           "agent":{"build":{"prompt":"Perform the requested file edit with the write tool. Use the provided content. Finish after writing the single file.", "steps":3}},
           "provider":{"rig":{"npm":"@ai-sdk/openai-compatible","name":"Rig","options":options,
                              "models":{model:{"name":model,"limit":{"context":4096,"output":384},
                                               "tool_call":True}}}}}
    Path("/tmp/config.json").write_text(json.dumps(cfg))
    os.environ.update(OPENCODE_CONFIG="/tmp/config.json", OPENCODE_DISABLE_AUTOUPDATE="1",
                      OPENCODE_DISABLE_MODELS_FETCH="1", OPENCODE_DISABLE_DEFAULT_PLUGINS="1",
                      OPENCODE_DISABLE_LSP_DOWNLOAD="1", OPENCODE_DISABLE_EXTERNAL_SKILLS="1")
    agent = ACPAgent(acp_command=["/runtime/opencode","acp"],acp_server="opencode",
                     acp_file_secrets=[],acp_model="rig/"+model,acp_prompt_timeout=60,
                     acp_startup_timeout=45)
    seen = set()
    def callback(event):
        if (isinstance(event, ACPToolCallEvent) and event.status == "completed"
                and not event.is_error and event.tool_call_id not in seen):
            seen.add(event.tool_call_id)
            send("ACTION","observed")
    workspace = Path("/work")
    os.chdir(workspace)
    try:
        conv = Conversation(agent=agent,workspace=str(workspace),callbacks=[callback],visualizer=None,
                            max_iteration_per_run=2)
        rules = Path("/qualification/rules.md")
        note = rules.read_text() if rules.is_file() else "Use one file."
        conv.send_message("Use your write tool to create /work/result.py. File content: ANSWER = 42. "
                          "The period ends this instruction; do not include it in the code. "
                          "Then finish. Project rules: " + note)
        conv.run()
        result = finish_turn(workspace,"result.py",tool_actions=len(seen),cancelled=False)
        send("RESULT",json.dumps(result))
    finally:
        agent.close()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        import traceback
        frames = [(Path(row.filename).name,row.name,row.lineno) for row in traceback.extract_tb(exc.__traceback__)[-5:]]
        send("ERROR",json.dumps([type(exc).__name__,frames]))
        sys.exit(1)
