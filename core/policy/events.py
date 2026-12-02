"""Return only bounded public event fields approved by the supervisor."""
import json

MAX_FRAME = 4096
PHASES = {"started", "working", "candidate_ready", "stopped", "blocked"}


def pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("duplicate field")
        result[key] = value
    return result


def public_event(frame):
    if not isinstance(frame, bytes) or not 0 < len(frame) <= MAX_FRAME:
        return None
    try:
        obj = json.loads(frame.decode("utf-8"), object_pairs_hook=pairs)
        if not isinstance(obj, dict) or set(obj) != {"schema_major", "seq", "phase"}:
            return None
        if type(obj["schema_major"]) is not int or obj["schema_major"] != 1:
            return None
        if type(obj["seq"]) is not int or not 1 <= obj["seq"] <= 2147483647:
            return None
        if not isinstance(obj["phase"], str) or obj["phase"] not in PHASES:
            return None
        return {"schema_major": 1, "seq": obj["seq"], "phase": obj["phase"]}
    except (ValueError, TypeError, UnicodeError, RecursionError):
        return None


def public_stream(stream):
    """Drop a whole oversized line with bounded reads, including its trailing fragment."""
    while True:
        frame = stream.readline(MAX_FRAME + 1)
        if not frame:
            return
        if len(frame) > MAX_FRAME:
            while frame and not frame.endswith(b"\n"):
                frame = stream.readline(MAX_FRAME + 1)
            continue
        event = public_event(frame)
        if event is not None:
            yield event
