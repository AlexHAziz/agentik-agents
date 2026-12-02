"""One isolated OpenHands file-edit turn. Stdout and stdin belong to the private relay."""
import base64
import hashlib
import http.server
import importlib.metadata
import json
import os
from pathlib import Path
import sys
import threading


def send(tag, data=""):
    print(tag + " " + data, flush=True)


class Bridge(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        if self.path != "/v1/chat/completions" or not 0 < length <= 1_000_000:
            self.send_error(400)
            return
        send("MODEL", base64.b64encode(self.rfile.read(length)).decode("ascii"))
        reply = json.loads(sys.stdin.buffer.readline(2_000_000))
        data = base64.b64decode(reply["body"], validate=True)
        self.send_response(reply["status"])
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


def main():
    from openhands.sdk import Agent, Conversation, LLM, Tool
    from openhands.sdk.event import ObservationEvent
    from line_tool import WriteLineTool

    version = importlib.metadata.version("openhands-sdk")
    send("SDK", version)
    relay = http.server.HTTPServer(("127.0.0.1", 0), Bridge)
    threading.Thread(target=relay.serve_forever, daemon=True).start()
    options = json.loads(sys.stdin.buffer.readline(8192))
    marker = options["marker"]
    # Both untrusted streams carry the sentinel during the privacy drill.
    print(marker, file=sys.stderr, flush=True)
    print(base64.b64encode(marker.encode()).decode(), flush=True)
    llm = LLM(model="openai/" + options["model"], base_url=f"http://127.0.0.1:{relay.server_port}/v1",
              api_key="local-only", native_tool_calling=True, stream=False,
              drop_params=True, num_retries=0, timeout=45, max_input_tokens=4096,
              max_output_tokens=384, temperature=0, disable_vision=True,
              log_completions=False, input_cost_per_token=0, output_cost_per_token=0)
    agent = Agent(llm=llm, tools=[Tool(name=WriteLineTool.name)], include_default_tools=[],
                  system_prompt="Use the supplied tool to perform the requested edit in /work.")
    def observe(event):
        if (isinstance(event, ObservationEvent) and event.tool_name == WriteLineTool.name
                and not event.observation.is_error and Path("/work/rig-check.txt").is_file()):
            send("EDIT", "observed")
            if sys.stdin.buffer.readline(32) != b"continue\n":
                raise RuntimeError("missing supervisor acknowledgement")

    os.chdir("/work")
    conversation = Conversation(agent=agent, workspace="/work", callbacks=[observe],
                                max_iteration_per_run=1, visualizer=None)
    edit_prompt = (
        "Use write_line once. The text value is exactly: Gaming PC verification complete.\n"
        "Keep that final period. The tool adds the line ending. Routing marker (omit): " + marker
    )
    if options["rules_sha256"]:
        rules = Path("/pilot-rules").read_bytes()
        if hashlib.sha256(rules).hexdigest() != options["rules_sha256"]:
            raise ValueError("rules digest mismatch")
        edit_prompt += "\nProject rules:\n" + rules.decode()
    conversation.send_message(edit_prompt)
    conversation.run()
    send("TURN", "ended")


if __name__ == "__main__":
    try:
        main()
    except BaseException as exc:
        send("ERROR", type(exc).__name__)
        sys.exit(1)
