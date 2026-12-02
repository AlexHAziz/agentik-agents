"""Run the OpenHands edit tool against a single immutable source file."""
import http.server
import importlib.metadata
import json
import os
from pathlib import Path
import sys
import threading

from openhands.sdk import Agent, Conversation, LLM, Tool
from openhands.sdk.event import ObservationEvent
from openhands.sdk.tool import register_tool
from openhands.sdk.tool.tool import Action, Observation, ToolDefinition, ToolExecutor
from pydantic import Field

from project_edit_common import MAX_SPAN, anchor_from_task, replace_once
from worker import Bridge, send


class ReplaceTextAction(Action):
    old: str = Field(min_length=1, max_length=MAX_SPAN,
                     description="Exact unique substring of the original TypeScript source.")
    new: str = Field(max_length=MAX_SPAN, description="TypeScript text to substitute for old.")


class ReplaceTextObservation(Observation):
    pass


class ReplaceSelectionAction(Action):
    replacement: str = Field(max_length=MAX_SPAN, description="New TypeScript source for the selected span. Provide only replacement text.")


class ReplaceTextExecutor(ToolExecutor):
    def __call__(self, action, conversation=None):
        original = Path("/input/source.ts").read_bytes().decode("utf-8")
        try:
            if isinstance(action, ReplaceSelectionAction):
                task = Path("/input/task.md").read_bytes().decode("utf-8")
                edited = replace_once(original, anchor_from_task(original, task), action.replacement)
            else:
                edited = replace_once(original, action.old, action.new)
            with (Path(conversation.workspace.working_dir) / "candidate.ts").open("xb") as output:
                output.write(edited.encode("utf-8"))
        except (ValueError, FileExistsError) as error:
            return ReplaceTextObservation.from_text(text=str(error), is_error=True)
        return ReplaceTextObservation.from_text(text="Saved the model's edit.", is_error=False)


class ReplaceTextTool(ToolDefinition[Action, ReplaceTextObservation]):
    @classmethod
    def create(cls, conv_state, **params):
        original = Path("/input/source.ts").read_bytes().decode("utf-8")
        task = Path("/input/task.md").read_bytes().decode("utf-8")
        selected = anchor_from_task(original, task) is not None
        return [cls(action_type=ReplaceSelectionAction if selected else ReplaceTextAction,
                    observation_type=ReplaceTextObservation,
                    description=("Replace the selected code with the supplied replacement text." if selected
                                 else "Replace exactly one literal substring old with new."),
                    executor=ReplaceTextExecutor())]


def main():
    register_tool(ReplaceTextTool.name, ReplaceTextTool)
    send("SDK", importlib.metadata.version("openhands-sdk"))
    relay = http.server.HTTPServer(("127.0.0.1", 0), Bridge)
    threading.Thread(target=relay.serve_forever, daemon=True).start()
    llm = LLM(model="openai/llama3.2:3b", base_url=f"http://127.0.0.1:{relay.server_port}/v1",
              api_key="local-only", native_tool_calling=True, stream=False, drop_params=True,
              num_retries=0, timeout=55, max_input_tokens=4096, max_output_tokens=900,
              temperature=0, disable_vision=True, log_completions=False,
              input_cost_per_token=0, output_cost_per_token=0)
    agent = Agent(llm=llm, tools=[Tool(name=ReplaceTextTool.name)], include_default_tools=[],
                  system_prompt="You are a TypeScript maintainer. Solve the task by calling replace_text once. "
                                "Follow its function schema and preserve unrelated source bytes.")
    os.chdir("/work")
    source = Path("/input/source.ts").read_bytes().decode("utf-8")
    task = Path("/input/task.md").read_bytes().decode("utf-8")
    original_prompt = f"Task:\n{task}\n\nOriginal TypeScript source:\n<source>\n{source}\n</source>"
    anchor = anchor_from_task(source, task)
    if anchor is not None:
        original_prompt += ("\nThe tool already knows which substring to replace. Provide only your new code "
                            "in the replacement parameter. The existing selected text is:\n" + anchor)
    failure = ""
    for _ in range(3):
        observations = []
        def observe(event):
            if isinstance(event, ObservationEvent) and event.tool_name == ReplaceTextTool.name:
                observations.append(not event.observation.is_error)
        conversation = Conversation(agent=agent, workspace="/work", callbacks=[observe],
                                    max_iteration_per_run=1, visualizer=None)
        conversation.send_message(original_prompt + failure)
        conversation.run()
        if any(observations) and Path("/work/candidate.ts").is_file():
            send("EDIT", "observed")
            return
        if anchor is not None:
            failure = "\nPrevious turn did not save an edit. Call replace_text with one replacement string containing your new code."
        else:
            failure = ("\nPrevious turn did not produce a valid edit. Use replace_text, copy old exactly, "
                       "and supply a distinct new string. If quoting is difficult use a smaller unique substring.")
    send("ERROR", "no_valid_edit")
    sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        send("ERROR", type(error).__name__)
        sys.exit(1)
