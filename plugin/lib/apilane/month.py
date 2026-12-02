"""The month's spend against `api.max_month_usd` (al17 B3): its pace, and its 80% and 100% notices.

The month is the UTC calendar month, summed by the ledger's rule for a day. Nothing here refuses:
the key is the honour system's line, said so a runaway month is caught. Over pace is said each
time; 80% and 100% of the key once each a day, marked in `<state>/month.json` by a run's
`mark`, never by a dry run or a status.
"""
import calendar
import json
import os

from apilane import ledger

SAID = "month.json"
LEVELS = (80, 100)


def share(now=None):
    """The share of the UTC month gone, 0 to 1."""
    dt = ledger.utcnow(now)
    days = calendar.monthrange(dt.year, dt.month)[1]
    gone = (dt.day - 1) * 86400 + dt.hour * 3600 + dt.minute * 60 + dt.second
    return gone / float(days * 86400)


def standing(spent, key, now=None):
    """The month's figures: spent, the key, the pace (the key times the share gone), over pace,
    and the levels of the key passed."""
    pace = round(key * share(now), 6)
    return {"spent_usd": spent, "max_month_usd": key, "pace_usd": pace,
            "over_pace": spent > pace + 1e-9,
            "passed": [lv for lv in LEVELS if spent >= key * lv / 100.0 - 1e-9]}


def _said(roots, day):
    try:
        with open(os.path.join(roots.state, SAID)) as fh:
            obj = json.load(fh)
    except (OSError, ValueError):
        return []
    if not isinstance(obj, dict) or obj.get("day") != day or not isinstance(obj.get("said"), list):
        return []
    return [lv for lv in obj["said"] if lv in LEVELS]


def notices(roots, lane, now=None):
    """[(code, fields)] to say now: over pace, and each level passed and not said today."""
    key = getattr(lane, "max_month_usd", None)
    if key is None:
        return []
    st = standing(ledger.month(roots, now=now)["sum_usd"], key, now)
    out = []
    if st["over_pace"]:
        out.append(("month.pace", dict(st, share_pct=int(share(now) * 100))))
    said = _said(roots, ledger.utcnow(now).strftime("%Y-%m-%d"))
    for lv in st["passed"]:
        if lv not in said:
            out.append(("month.level", dict(st, level=lv)))
    return out


def mark(roots, levels, now=None):
    """Mark `levels` said today, beside the ones already said; a run calls it once it reserved."""
    if not levels:
        return
    day = ledger.utcnow(now).strftime("%Y-%m-%d")
    said = sorted(set(_said(roots, day)) | set(levels))
    path = os.path.join(roots.state, SAID)
    tmp = path + ".tmp"
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump({"day": day, "said": said}, fh)
        os.replace(tmp, path)
    except OSError:
        pass
