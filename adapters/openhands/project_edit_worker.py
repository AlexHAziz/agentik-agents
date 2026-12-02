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

from project_edit_common import MAX_SPAN, anchor_from_task, apply_draft, replace_once
from worker import Bridge, send


class ReplaceTextAction(Action):
    old: str = Field(min_length=1, max_length=MAX_SPAN,
                     description="Exact unique substring of the original source file.")
    new: str = Field(max_length=MAX_SPAN, description="Text to substitute for old.")


class ReplaceTextObservation(Observation):
    pass


class ReplaceSelectionAction(Action):
    replacement: str = Field(max_length=MAX_SPAN, description="New source text for the selected span. Provide only replacement text.")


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


class ApplyDraftAction(Action):
    pass


class ApplyDraftExecutor(ToolExecutor):
    def __call__(self, action, conversation=None):
        original = Path("/input/source.ts").read_bytes().decode()
        task = Path("/input/task.md").read_bytes().decode()
        draft = Path("/input/gpu-draft").read_bytes().decode()
        edited = apply_draft(original, anchor_from_task(original, task), draft)
        with (Path(conversation.workspace.working_dir) / "candidate.ts").open("xb") as output:
            output.write(edited.encode())
        return ReplaceTextObservation.from_text(text="Applied the selected local model draft.", is_error=False)


class ApplyDraftTool(ToolDefinition[ApplyDraftAction, ReplaceTextObservation]):
    @classmethod
    def create(cls, conv_state, **params):
        return [cls(action_type=ApplyDraftAction, observation_type=ReplaceTextObservation,
                    description="Apply the presented local model draft to the registered file. This tool takes no arguments.",
                    executor=ApplyDraftExecutor())]


def main():
    draft_path = Path("/input/gpu-draft")
    tool = ApplyDraftTool if draft_path.exists() else ReplaceTextTool
    register_tool(tool.name, tool)
    send("SDK", importlib.metadata.version("openhands-sdk"))
    relay = http.server.HTTPServer(("127.0.0.1", 0), Bridge)
    threading.Thread(target=relay.serve_forever, daemon=True).start()
    llm = LLM(model="openai/llama3.2:3b", base_url=f"http://127.0.0.1:{relay.server_port}/v1",
              api_key="local-only", native_tool_calling=True, stream=False, drop_params=True,
              num_retries=0, timeout=55, max_input_tokens=8192, max_output_tokens=900,
              temperature=0, disable_vision=True, log_completions=False,
              input_cost_per_token=0, output_cost_per_token=0)
    agent = Agent(llm=llm, tools=[Tool(name=tool.name)], include_default_tools=[],
                  system_prompt=f"You are a code maintainer. Solve the task by calling {tool.name} once. "
                                "Follow its function schema and preserve unrelated source bytes.")
    os.chdir("/work")
    source = Path("/input/source.ts").read_bytes().decode("utf-8")
    task = Path("/input/task.md").read_bytes().decode("utf-8")
    original_prompt = f"Task:\n{task}\n\nOriginal source file:\n<source>\n{source}\n</source>"
    anchor = anchor_from_task(source, task)
    if draft_path.exists():
        draft = draft_path.read_bytes().decode()
        original_prompt += ("\nYour local coding model produced the following draft for this file:\n"
                            + draft + "\nCall apply_draft with no arguments to stage that draft for review.")
    elif anchor is not None:
        original_prompt += ("\nThe tool already knows which substring to replace. Provide only your new code "
                            "in the replacement parameter. The existing selected text is:\n" + anchor)
    failure = ""
    for _ in range(3):
        observations = []
        def observe(event):
            if isinstance(event, ObservationEvent) and event.tool_name == tool.name:
                observations.append(not event.observation.is_error)
        conversation = Conversation(agent=agent, workspace="/work", callbacks=[observe],
                                    max_iteration_per_run=1, visualizer=None)
        conversation.send_message(original_prompt + failure)
        conversation.run()
        if any(observations) and Path("/work/candidate.ts").is_file():
            send("EDIT", "observed")
            return
        if draft_path.exists():
            failure = "\nCall apply_draft with {} to stage the draft."
        elif anchor is not None:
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
