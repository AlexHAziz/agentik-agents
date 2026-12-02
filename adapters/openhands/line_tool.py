"""OpenHands tool for a worker authorized to create one plain-text result."""
from pathlib import Path

from pydantic import Field
from openhands.sdk.tool import register_tool
from openhands.sdk.tool.tool import Action, Observation, ToolDefinition, ToolExecutor


class WriteLineAction(Action):
    text: str = Field(min_length=1, max_length=256, description="Line of UTF-8 text, including punctuation, without a line ending.")


class WriteLineObservation(Observation):
    pass


class WriteLineExecutor(ToolExecutor):
    def __call__(self, action, conversation=None):
        if any(ord(char) < 32 for char in action.text):
            return WriteLineObservation.from_text(text="Expected one line.", is_error=True)
        path = Path(conversation.workspace.working_dir) / "rig-check.txt"
        with path.open("xb") as output:
            output.write(action.text.encode("utf-8") + b"\n")
        return WriteLineObservation.from_text(text="Wrote the supplied line.")


class WriteLineTool(ToolDefinition[WriteLineAction, WriteLineObservation]):
    @classmethod
    def create(cls, conv_state, **params):
        return [cls(action_type=WriteLineAction, observation_type=WriteLineObservation,
                    description="Create rig-check.txt containing the supplied text with a final LF.",
                    executor=WriteLineExecutor())]


register_tool(WriteLineTool.name, WriteLineTool)
