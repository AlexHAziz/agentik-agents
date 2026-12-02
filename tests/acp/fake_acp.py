"""Two-turn ACP fixture, launched by the unmodified OpenHands ACP client."""
import json
from pathlib import Path
import sys


def send(value):
    value["jsonrpc"] = "2.0"
    print(json.dumps(value),flush=True)


turn = 0
for raw in sys.stdin:
    req = json.loads(raw)
    method = req.get("method")
    if req.get("id") is None:
        continue
    result = {}
    if method == "initialize":
        result = {"protocolVersion":1,"agentCapabilities":{"loadSession":False},
                  "agentInfo":{"name":"rig-fixture","version":"1"},"authMethods":[]}
    elif method == "session/new":
        result = {"sessionId":"synthetic"}
    elif method == "session/prompt":
        turn += 1
        def update(value):
            send({"method":"session/update","params":{"sessionId":"synthetic","update":value}})
        if turn == 1:
            msg = "Which integer should I use?"
        else:
            update({"sessionUpdate":"tool_call","toolCallId":"w1","title":"Write file",
                    "kind":"edit","status":"in_progress"})
            Path("/work/result.py").write_text("ANSWER = 42\n")
            update({"sessionUpdate":"tool_call_update","toolCallId":"w1","status":"completed"})
            msg = "The candidate is ready."
        update({"sessionUpdate":"agent_message_chunk","content":{"type":"text","text":msg}})
        result = {"stopReason":"end_turn"}
    send({"id":req["id"],"result":result})
