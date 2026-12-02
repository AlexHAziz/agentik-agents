"""The shard types: the old wrapper's three read-only profiles (design/21 item 3), and one
writing type, `implement` (design/32 A1, G23).

Each type's model is a row of the status tool's PRICES, the newest Sonnet for explore and the
newest Opus for review, analyze and implement (al16 T1); a test fails a type the table does not
price.
The three read types' role prompts and efforts are the old wrapper's, as they were. A type
with `writes` edits one new git worktree of a repo the user file's `api.write_repos` lists,
with Read and Edit and no shell, the two file tools the CLI offers under `--bare`, an Edit of
an empty `old_string` making a new file; the lane, never the agent, commits what it wrote on a
branch of the job's id, and never pushes (apilane/write.py).
"""
from collections import namedtuple

OPUS = "claude-opus-5-5"        # the newest Opus in PRICES
SONNET = "claude-sonnet-5-5"    # the newest Sonnet in PRICES

Type = namedtuple("Type", "name model tools schema writes", defaults=(False,))

TOOLS = ("Read", "Grep", "Glob")

# The review's findings schema, as the old wrapper had it (the text it passed to
# --json-schema).
FINDINGS_SCHEMA = '''{
  "type": "object",
  "properties": {
    "summary": {"type": "string"},
    "findings": {
      "type": "array",
      "items": {
        "type": "object",
        "properties": {
          "file": {"type": "string"},
          "line": {"type": "integer"},
          "severity": {"type": "string", "enum": ["high", "medium", "low"]},
          "issue": {"type": "string"},
          "suggestion": {"type": "string"}
        },
        "required": ["file", "severity", "issue"],
        "additionalProperties": false
      }
    }
  },
  "required": ["summary", "findings"],
  "additionalProperties": false
}'''

# Appended to every role prompt. Measured: delegates that tried a denied tool went on to
# return schema-valid placeholder output after full cost, because nothing told them what
# they could do; and under --bare Grep and Glob are absent, so the text states the real
# toolset. The last sentence makes "this cannot be settled from source alone" an answer.
TOOL_LIMITS = '''
Your one working tool is Read, by exact file path. The profile allow-lists Read,
Grep and Glob, but this session runs under claude --bare, where Grep and Glob do
not exist -- the harness drops the names silently, and a Read on a directory
fails. There is no shell, no test run, no way to invoke a binary or observe
runtime behaviour; Bash and Edit are refused, so attempting any of these spends
budget and returns nothing.
Navigate by Reading the exact paths the prompt names, and the paths those files
name in turn (imports, links, includes). When you need a file you cannot locate,
or a listing only a shell could produce, say so in your report and name the
paths or globs you needed: reporting the limit is a useful answer, and it beats
guessing or abandoning the task.'''

ROLES = {
    "review": '''You are reviewing code read-only. Report only actionable defects:
correctness bugs, security issues, resource leaks, incorrect error handling,
race conditions. Do not report style preferences, naming opinions, or
speculative refactors. Cite a file and line for every finding. If nothing is
actionable, return an empty findings array rather than padding the list.''' + TOOL_LIMITS,
    "explore": '''You are investigating a codebase read-only. Answer the question
asked, directly, and cite file:line for every claim you make. Do not propose
changes or write code. If the answer is not in the files you can read, say so
rather than inferring.''' + TOOL_LIMITS,
    "analyze": '''You are analyzing a system read-only. Reason carefully before
answering. Cite file:line evidence for load-bearing claims, and state
uncertainty explicitly rather than guessing. Do not propose changes unless
asked.''' + TOOL_LIMITS,
}

# The writing type's role: what the lane's refusals hold, so none surprises a model that read
# it (design/32 A1, G23).
ROLES["implement"] = '''You are making one small, well-specified change to a repository. Your
working folder is a new git worktree of it: write only there, never outside it. Your tools are
Read and Edit, by exact file path. To make a new file, Edit its path with an empty old_string
and the file's whole text as new_string. There is no shell, no test run and no way to invoke a
binary, so do not try. Never write a .git, a CLAUDE.md, a DECISIONS.md, a settings.json or a
file under hooks/: the lane refuses the whole change if you do. Keep it to one change under
fifty lines. Do not commit; the lane commits what you wrote. End with a short summary of what
changed and which test proves it.'''

# al16 T2: the design type, read-only like the three profiles.
ROLES["design"] = '''You are producing a design read-only. Produce a design for the question asked,
from the files you read: the problem as found, citing file:line; two or three options, each with
its costs and risks; one recommendation, with its reason; what a test or a refuter should try
against it; and what is not known. Do not edit anything and do not write code beyond a short
sketch inside the design.''' + TOOL_LIMITS

EFFORT = {"review": "medium", "explore": "low", "analyze": "high", "implement": "high",
          "design": "high"}

# al17 B1: each type's floor, the least a shard of it is granted, in dollars; a shard with
# `"fable": true` has twice its type's. A job under its floors is raised to them, never refused.
FLOORS = {"explore": 5.0, "review": 10.0, "analyze": 10.0, "implement": 10.0, "design": 10.0}

# The two file tools the CLI offers under --bare; --tools only narrows what it offers (al9c W1).
WRITE_TOOLS = ("Read", "Edit")

# al16 T3: a shard's request for Fable. `"fable": true` runs the shard on the newest Fable in
# PRICES, at its type's effort or xhigh where that is high; explore stays on Sonnet. The model is
# still decided by a closed key, never a free name, so each shard's price is known before the
# budget is reserved, and the CLI holds its dollar ceiling at Fable's rates.
FABLE = "claude-fable-5-2"      # the newest Fable in PRICES
NO_FABLE = ("explore",)
FABLE_EFFORT = {"high": "xhigh"}


def model(name, fable=False):
    """The model a shard of type `name` runs on, Fable when it asked for it."""
    return FABLE if fable is True else TYPES[name].model


def effort(name, fable=False):
    """The effort a shard of type `name` runs at."""
    base = EFFORT[name]
    return FABLE_EFFORT.get(base, base) if fable is True else base


def floor(name, fable=False):
    """The floor of a shard of type `name`, in dollars."""
    return FLOORS[name] * (2 if fable is True else 1)


TYPES = {
    "review": Type("review", OPUS, TOOLS, FINDINGS_SCHEMA),
    "explore": Type("explore", SONNET, TOOLS, None),
    "analyze": Type("analyze", OPUS, TOOLS, None),
    "implement": Type("implement", OPUS, WRITE_TOOLS, None, writes=True),
    "design": Type("design", OPUS, TOOLS, None),
}
