"""Shared pure operation used by the edit tool and independent host-side replay."""
import json
import re

MAX_SOURCE = 24576
MAX_TASK = 8192
MAX_SPAN = 8192
MAX_OUTPUT = MAX_SOURCE + MAX_SPAN


def unique_keys(items):
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError("duplicate_json_key")
    return obj


def decode_model_draft(content, path, draft_format="json"):
    """Decode transport framing while preserving every character of the proposed source."""
    if not isinstance(content, str):
        raise ValueError("invalid_model_draft")
    if draft_format == "json":
        obj = json.loads(content, object_pairs_hook=unique_keys)
        if not isinstance(obj, dict) or not isinstance(obj.get("replacement"), str):
            raise ValueError("invalid_model_draft")
        return obj["replacement"]
    if draft_format != "fenced":
        raise ValueError("invalid_draft_format")
    # Opening and closing fences occupy their own lines. Only the final delimiter's newline is optional.
    block = re.fullmatch(r"```([A-Za-z]*)[ \t]*\r?\n(.*?)^```[ \t]*(?:\r?\n)?", content, re.DOTALL | re.MULTILINE)
    if not block or re.search(r"(?m)^[ \t]*(?:`{3,}|~{3,})", block[2]):
        raise ValueError("invalid_source_block")
    labels = {"ts":("ts","typescript"), "tsx":("tsx","typescript","typescriptreact"), "sh":("sh","shell","bash")}
    language = block[1].lower()
    if language and language not in labels.get(path.rsplit(".", 1)[-1], ()):
        raise ValueError("wrong_source_language")
    return block[2]


def valid_model_tag(name):
    """Accept an explicit local Ollama name and tag, optionally under a namespace."""
    return (isinstance(name, str) and 2 < len(name) <= 160
            and re.fullmatch(r"(?:[\w-]+/)?[A-Za-z0-9][A-Za-z0-9_.-]*:[A-Za-z0-9][A-Za-z0-9_.-]*", name, re.ASCII) is not None
            and not name.lower().startswith("localhost/")
            and "cloud" not in re.split(r"[/:._-]", name.lower()))


def anchor_from_task(source, task):
    """An optional first-line JSON string fixes the only source span a worker may change."""
    first = task.partition("\n")[0]
    prefix = "Anchor-JSON: "
    if not first.startswith(prefix):
        return None if source else ""
    try:
        anchor = json.loads(first[len(prefix):])
    except ValueError:
        raise ValueError("invalid_task_anchor") from None
    if (not isinstance(anchor, str) or not anchor or "\0" in anchor
            or len(anchor.encode()) > MAX_SPAN or source.count(anchor) != 1):
        raise ValueError("invalid_task_anchor")
    return anchor


def replace_once(source, old, new):
    if not isinstance(old, str) or (not old and source != "") or not isinstance(new, str):
        raise ValueError("supply_nonempty_old_and_string_new")
    if any(len(s.encode("utf-8")) > MAX_SPAN or "\0" in s for s in (old, new)):
        raise ValueError("replacement_out_of_bounds")
    if source.count(old) != 1:
        raise ValueError("old_text_must_match_exactly_once")
    if old == new:
        raise ValueError("edit_is_unchanged")
    return source.replace(old, new, 1)

def apply_draft(source, anchor, draft):
    """Apply literal model-proposed bytes to the registered span or whole file."""
    if anchor is not None:
        return replace_once(source, anchor, draft)
    if not draft or draft == source or "\0" in draft or len(draft.encode()) > MAX_OUTPUT:
        raise ValueError("invalid_file_draft")
    return draft
