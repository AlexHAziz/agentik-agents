"""Exercise actual ACP initialize, session/new and two prompts without inference."""
import json
from pathlib import Path
import sys

sys.path.insert(0,"/worker")
from session import finish_turn
from openhands.sdk import Conversation
from openhands.sdk.agent.acp_agent import ACPAgent

agent = ACPAgent(acp_command=[sys.executable,"-u","/fixture/fake_acp.py"],
                 acp_file_secrets=[],acp_startup_timeout=12,acp_prompt_timeout=12)
try:
    conv = Conversation(agent=agent, workspace="/work",visualizer=None)
    root = Path("/work")
    conv.send_message("Request a number before writing.")
    conv.run()
    first = finish_turn(root,"result.py",tool_actions=0,cancelled=False)
    assert first == {"type":"awaiting_candidate"}
    conv.send_message("Use 42.")
    conv.run()
    assert (root/"result.py").read_text() == "ANSWER = 42\n"
    second = finish_turn(root,"result.py",tool_actions=1,cancelled=False)
    assert second["type"] == "candidate_ready"
    cancelled = finish_turn(root,"result.py",tool_actions=1,cancelled=True)
    assert cancelled == {"type":"cancelled"}
    print(json.dumps({"kind":"scripted_acp","turn_1":first,"turn_2":second,"cancelled":cancelled}))
finally:
    agent.close()
