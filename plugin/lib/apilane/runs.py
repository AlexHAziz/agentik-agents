"""A fan-out's own folder, and the verbs that read or end a run by its id (design/21 §10, packet al7).

`<state>/fanouts/<id>/`, 0700: `start.json`, written by the verb at the reservation; `fanout.json`,
the object `--json` prints plus `tag` and `ended`, written when the run returns; and a detached
run's `log.txt`; and `child.json`, the pid and start time of the process that will write
`start.json`, written by the detached parent and by that process itself. Each file
is 0600 and written by one rename. Every run, foreground or detached, takes its folder by one
exclusive mkdir under the folder's lock, so no run starts in a folder that holds another's record. `wait`, `status` and `stop` match an
ID against the job's id pattern before they join it to a path. The sweep prunes old folders and
records once at a fan-out's start. Nothing here prints: a verb returns what its caller prints, or
raises a RunError with a `code` (`run.unknown`, `run.none`, `run.two`, `run.path`, `run.starting`,
`run.record`, `job.long`, `id.used`, `id.taken`, `run.unseen`), whose sentence is `messages.py`'s.
"""
import contextlib
import fcntl
import io
import json
import math
import os
import shutil
import signal
import time

from apilane import job as _job

FOLDER = "fanouts"
START_SCHEMA = "agentik.fanout.start/1"
BOUND_SEC = 86400     # a detached job's latest end, a constant and no setting (A2-5)
WAIT_SEC = 540
START_SEC = 120       # the parent's wait for the child's reservation
STOP_SEC = 10
KILL_SEC = 2
WEEK = 7 * 86400
DAY = 86400


class RunError(Exception):
    def __init__(self, code, **fields):
        Exception.__init__(self, code)
        self.code = code
        self.fields = fields

    def __str__(self):
        return self.code


def _alive(alive):
    if alive is None:
        from apilane import proc
        alive = proc.alive
    return alive


def secs(v):
    v = float(v)
    return "%d" % v if v.is_integer() else "%g" % v


def check(word):
    """The id itself, or `run.path`: nothing is joined to a path before this holds."""
    if not isinstance(word, str) or not _job.ID_RE.match(word):
        raise RunError("run.path", word=json.dumps(word) if isinstance(word, str) else repr(word))
    return word


def folder(roots, fid):
    return os.path.join(roots.state, FOLDER, check(fid))


def bound(job):
    """(rounds, seconds): the most a job can run, ceil(shards / jobs) x timeout_sec."""
    rounds = int(math.ceil(len(job.shards) / float(job.jobs)))
    return rounds, rounds * job.timeout_sec


def check_bound(job):
    rounds, sec = bound(job)
    if sec > BOUND_SEC:
        raise RunError("job.long", id=job.id, rounds=rounds, timeout=secs(job.timeout_sec),
                       bound=secs(sec))
    return rounds, sec


def _dirs(roots):
    for d in (roots.state, os.path.join(roots.state, FOLDER)):
        os.makedirs(d, mode=0o700, exist_ok=True)
        os.chmod(d, 0o700)


@contextlib.contextmanager
def _locked(roots):
    """The folder's own lock, held while a run's folder is made, cleared or removed."""
    fd = os.open(os.path.join(roots.state, FOLDER, ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _taken(roots, fid):
    """`id.used` with the log's day where the log holds the id's reservation, else `id.taken`."""
    days = [l.get("day") for l in usage(roots, fid) if l.get("kind") == "reserve"]
    if days and isinstance(days[0], str):
        return RunError("id.used", id=fid, day=days[0])
    return RunError("id.taken", id=fid, path=folder(roots, fid))


def make(roots, fid, *, alive=None, now=None):
    """The run's folder, made by an exclusive mkdir under the lock; returns (path, inode). A folder
    already there is a used id, but for one that never started (R1-F4), which is removed first."""
    path = folder(roots, fid)
    _dirs(roots)
    with _locked(roots):
        try:
            os.mkdir(path, 0o700)
        except FileExistsError:
            run = read(roots, fid)
            if run is None or state(run, _alive(alive), now) != "never":
                raise _taken(roots, fid)
            shutil.rmtree(path, True)
            try:
                os.mkdir(path, 0o700)
            except FileExistsError:
                raise _taken(roots, fid)
        os.chmod(path, 0o700)
        return path, os.stat(path).st_ino


def adopted(roots, fid, out):
    """True when `out` is the folder's `log.txt`: this process is the detached child the folder's
    maker started, and the folder is its own."""
    try:
        mine = os.fstat(out.fileno())
        log = os.stat(os.path.join(folder(roots, fid), "log.txt"))
    except (OSError, AttributeError, ValueError, io.UnsupportedOperation):
        return False
    return (mine.st_dev, mine.st_ino) == (log.st_dev, log.st_ino)


def claim(roots, fid, pid, started):
    """The process that will write `start.json` names itself in `child.json` when it takes or
    adopts the folder, unless the file already does, so `state` reads `starting` while it lives
    (R2-F1). `run.unseen` when it cannot: a run no verb can see does not start."""
    known = _read(os.path.join(folder(roots, fid), "child.json")) or {}
    if known.get("pid") == pid and known.get("pid_started"):
        return
    try:
        write(roots, fid, "child.json", {"pid": pid, "pid_started": started(pid)})
    except RunError as e:
        raise RunError("run.unseen", id=fid, path=e.fields.get("path"), why=e.fields.get("why"))


def drop(roots, fid, ino):
    """Remove the folder its maker made, only while it is that folder and holds no `start.json`:
    a refused run never removes another run's record (R1-F2). True when it went."""
    path = folder(roots, fid)
    try:
        with _locked(roots):
            if os.lstat(path).st_ino != ino or os.path.lexists(os.path.join(path, "start.json")):
                return False
            shutil.rmtree(path, True)
    except OSError:
        return False
    return True


def write(roots, fid, name, obj):
    """One file of the run's folder, 0600, by one rename; `run.record` when it cannot be."""
    path = folder(roots, fid)
    target = os.path.join(path, name)
    try:
        if not os.path.isdir(path):
            _dirs(roots)
            os.makedirs(path, mode=0o700, exist_ok=True)
        tmp = os.path.join(path, "." + name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.fchmod(fd, 0o600)
            os.write(fd, json.dumps(obj, sort_keys=True).encode())
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, target)
    except OSError as e:
        raise RunError("run.record", id=fid, path=target, why=e.strerror or type(e).__name__)
    return target


def _read(path):
    try:
        with open(path, encoding="utf-8") as fh:
            obj = json.load(fh)
    except (OSError, ValueError):
        return None
    return obj if isinstance(obj, dict) else None


def _mtime(path):
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return None


def read(roots, fid):
    """{id, folder, start, end, child, log} of a run, or None where it has no folder. An end older
    than the start is an earlier run's and no end of this one (R1-F3)."""
    path = folder(roots, fid)
    if not os.path.isdir(path):
        return None
    log = os.path.join(path, "log.txt")
    start_path, end_path = os.path.join(path, "start.json"), os.path.join(path, "fanout.json")
    start, end = _read(start_path), _read(end_path)
    if start is not None and end is not None:
        began, ended = _mtime(start_path), _mtime(end_path)
        if began is not None and ended is not None and ended < began:
            end = None
    return {"id": fid, "folder": path, "start": start, "end": end,
            "child": _read(os.path.join(path, "child.json")),
            "log": log if os.path.exists(log) else None}


def every(roots):
    base = os.path.join(roots.state, FOLDER)
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return []
    found = []
    for name in names:
        if _job.ID_RE.match(name):
            run = read(roots, name)
            if run is not None:
                found.append(run)
    return found


def state(run, alive, now=None):
    """`ended`, `starting`, `never` (no start past the start window, no child alive: read as
    ended, R1-F4), `running` or `lost`."""
    if run["end"]:
        return "ended"
    start = run["start"]
    if not start:
        child = run.get("child") or {}
        if child and alive(child.get("pid"), child.get("pid_started")):
            return "starting"
        if _age(run["folder"], time.time() if now is None else now) <= START_SEC:
            return "starting"
        return "never"
    return "running" if alive(start.get("pid"), start.get("pid_started")) else "lost"


def usage(roots, fid):
    """The day's log's lines for this fan-out, any day, read leniently."""
    found = []
    try:
        with open(os.path.join(roots.state, "usage.jsonl"), encoding="utf-8") as fh:
            for line in fh:
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if isinstance(obj, dict) and obj.get("fanout") == fid:
                    found.append(obj)
    except OSError:
        pass
    return found


def _session(run):
    return (run["start"] or {}).get("session") or (run["end"] or {}).get("session")


def _live(roots, run):
    from apilane import report
    session = _session(run)
    if not isinstance(session, str) or not report.SESSION.match(session):
        return {}
    return _read(os.path.join(roots.state, "live", session, run["id"] + ".json")) or {}


def _money(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0


def row(roots, run, alive):
    """A run's status row (R4)."""
    from apilane import report
    st = state(run, alive)
    start, end = run["start"] or {}, run["end"] or {}
    live = {} if st == "ended" else _live(roots, run)
    shards = report._running(roots, live, alive) if live else []
    if end:
        done = [s for s in end.get("shards") or [] if isinstance(s, dict)]
        ok = sum(1 for s in done if s.get("state") == "ok")
        failed, spent = len(done) - ok, _money(end.get("spent_usd"))
        total = len(done) if isinstance(end.get("shards"), list) else None
    else:
        ok, failed = report._count(live.get("ok")), report._count(live.get("failed"))
        spent = _money(live.get("spent_usd"))
        listed = live.get("running")
        total = (ok + failed + report._count(live.get("queued")) + len(listed)
                 if live and isinstance(listed, list) else None)
    out = {"id": run["id"], "state": "ended" if st == "never" else st,
            "tag": start.get("tag", end.get("tag")), "session": _session(run), "pid": start.get("pid"), "started": start.get("at"),
            "ended": end.get("ended"), "rc": end.get("rc"),
            "budget_usd": _money(start.get("budget_usd", end.get("budget_usd"))),
            "spent_usd": spent,
            "queued": report._count(live.get("queued")) if st == "running" else 0,
            "running": [{"run": r, "type": t} for r, t, _j in shards],
            "shards_ok": ok, "shards_failed": failed,
            "shards_done": None if total is None else ok + failed, "shards_total": total}
    if st == "lost":
        rec = _write_rec(roots, run["id"])
        if rec is not None:
            from apilane import write as _write
            found = _write.lost(rec, home=roots.home)
            if found:
                out["write"] = found
    return out


def _write_rec(roots, fid):
    """The writing shard's run.json of a fan-out, or None for a read run."""
    rec = _read(os.path.join(roots.state, "runs", fid + "-01", "run.json"))
    return rec if isinstance(rec, dict) and rec.get("worktree") else None


def left(roots, home=None, alive=None):
    """Each worktree a writing run left uncommitted (design/32 F19), from the lane's own run
    records while the state folder holds them: a `commit` that is not `ok`, or none at all. A
    run whose fan-out reads `running` or `starting`, by `row`'s liveness, is skipped: only an
    ended or a lost run has left its worktree. A record whose fan-out folder is gone is read as
    ended."""
    from apilane import write as _write
    alive = _alive(alive)
    out = []
    try:
        names = sorted(os.listdir(os.path.join(roots.state, "runs")))
    except OSError:
        return out
    for name in names:
        rec = _read(os.path.join(roots.state, "runs", name, "run.json"))
        if not isinstance(rec, dict) or not rec.get("worktree") or rec.get("commit") == "ok":
            continue
        fid = name.rsplit("-", 1)[0]
        run = read(roots, fid) if _job.ID_RE.match(fid) else None
        if run is not None and state(run, alive) in ("running", "starting"):
            continue
        found = _write.lost(rec, home=home)
        if found and found["paths"]:
            out.append(dict(found, run=name))
    return out


def by_type(rows):
    counts = {}
    for r in rows:
        for item in r["running"]:
            counts[item["type"]] = counts.get(item["type"], 0) + 1
    return counts


def _settles(roots):
    """{fan-out id: the place of its last settle in the day's log}: the order runs ended in."""
    order = {}
    try:
        with open(os.path.join(roots.state, "usage.jsonl"), encoding="utf-8") as fh:
            for i, line in enumerate(fh):
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if isinstance(obj, dict) and obj.get("kind") == "settle":
                    order[obj.get("fanout")] = i
    except OSError:
        pass
    return order


def _newest_ns(path):
    newest = _mtime(path) or 0
    for root, _d, files in os.walk(path):
        for f in files:
            newest = max(newest, _mtime(os.path.join(root, f)) or 0)
    return newest


def _ending(run, order):
    """When a run ended, finer than a second: its `fanout.json`'s mtime in ns (a lost run's newest
    file's), then its settle's place in the log where two still tie (R1-F1). Never its name."""
    if run["end"]:
        at = _mtime(os.path.join(run["folder"], "fanout.json")) or 0
    else:
        at = _newest_ns(run["folder"])
    return at, order.get(run["id"], -1)


def resolve(roots, word, session, alive, verb):
    """The run an ID names, or with none this session's one live run, else its newest ended."""
    if word is not None:
        run = read(roots, check(word))
        if run is None:
            raise RunError("run.unknown", id=word)
        return run
    mine = [r for r in every(roots) if _session(r) == session]
    live = [r for r in mine if state(r, alive) == "running"]
    if len(live) > 1:
        raise RunError("run.two", ids=", ".join(r["id"] for r in live))
    if live:
        return live[0]
    rest = [r for r in mine if state(r, alive) in ("ended", "lost")]
    if verb == "stop" or not rest:
        raise RunError("run.none")
    order = _settles(roots)
    return max(rest, key=lambda r: _ending(r, order))


def status(roots, word, *, every_run=False, session, alive=None):
    alive = _alive(alive)
    if word is not None:
        runs = [resolve(roots, word, session, alive, "status")]
    elif every_run:
        runs = every(roots)
    else:
        runs = [r for r in every(roots) if _session(r) == session]
    rows = [row(roots, r, alive) for r in runs]
    if every_run:
        now = time.time()
        rows.sort(key=lambda r: _newest(r, now))
    return rows


def _at(v):
    """A record's time in finite epoch seconds, else None: the one guard where `--all` and the
    status line first read a start or an end (review 2, F1). Any value a JSON record can hold
    comes back None or a float, an integer no float can hold included, and never raises."""
    from apilane import report
    try:
        at = report._epoch(v)
    except (OverflowError, ValueError, TypeError):
        return None
    return at if at is not None and math.isfinite(at) else None


def start_at(v, now):
    """A record's start in epoch seconds, or None where it has none it can show (review 1, F1
    and F4): no time, not a finite number, more than a day past `now`, or one `localtime` cannot
    take."""
    at = _at(v)
    if at is None or at > now + 86400:
        return None
    try:
        time.localtime(at)
    except (OverflowError, OSError, ValueError):
        return None
    return at


def end_at(v, began, now):
    """A record's end in epoch seconds, or None (review 2, F2): no finite time, no start, before
    its start, or more than a day past `now`."""
    at = _at(v)
    if at is None or began is None or at < began or at > now + 86400:
        return None
    return at


def _newest(r, now):
    """`--all`'s order (packet al15ab-lane-sight, S4): running and starting runs first, then
    newest first by start; a run with no start (`start_at`) last, by id."""
    at = start_at(r.get("started"), now)
    return (r["state"] not in ("running", "starting"), at is None, -(at or 0.0), r["id"])


def wait(roots, word, *, session, timeout=WAIT_SEC, alive=None, clock=time.monotonic,
         sleep=time.sleep):
    """{kind, run, row}: kind `ended`, `never` (it never started, R1-F4), `lost` (no settle),
    `gone` (a settle, no record) or `running` (past the timeout). It writes, signals and removes
    nothing."""
    alive = _alive(alive)
    run = resolve(roots, word, session, alive, "wait")
    fid = run["id"]
    deadline = clock() + timeout
    while True:
        run = read(roots, fid) or run
        if run["end"]:
            return {"kind": "ended", "run": run, "row": row(roots, run, alive)}
        start = run["start"]
        if not start and state(run, alive) == "never":
            return {"kind": "never", "run": run, "row": row(roots, run, alive)}
        if start and not alive(start.get("pid"), start.get("pid_started")):
            run = read(roots, fid) or run
            if run["end"]:
                return {"kind": "ended", "run": run, "row": row(roots, run, alive)}
            settles = [l for l in usage(roots, fid) if l.get("kind") == "settle"]
            out = {"kind": "gone" if settles else "lost", "run": run, "row": row(roots, run, alive)}
            if settles:
                out["spent_usd"] = _money(settles[-1].get("spent_usd"))
            return out
        if clock() >= deadline:
            return {"kind": "running", "run": run, "row": row(roots, run, alive)}
        sleep(max(0.0, min(0.2, deadline - clock())))


def end_groups(roots, fid, alive, *, killpg=os.killpg, sleep=time.sleep, clock=time.monotonic):
    """End the process group of each run of this fan-out that reads running and lives with its
    start time: SIGTERM, then SIGKILL after 2 s. Returns how many there were."""
    base = os.path.join(roots.state, "runs")
    try:
        names = sorted(os.listdir(base))
    except OSError:
        names = []
    found = []
    for name in names:
        if not name.startswith(fid + "-") or not _job.ID_RE.match(name):
            continue
        rec = _read(os.path.join(base, name, "run.json")) or {}
        if rec.get("fanout") != fid or rec.get("state") != "running":
            continue
        if isinstance(rec.get("pid"), int) and alive(rec.get("pid"), rec.get("pid_started")):
            found.append(rec)
    for rec in found:
        try:
            killpg(rec["pid"], signal.SIGTERM)
        except OSError:
            pass
    deadline = clock() + KILL_SEC
    while found and clock() < deadline and any(
            alive(r["pid"], r.get("pid_started")) for r in found):
        sleep(0.05)
    for rec in found:
        if alive(rec["pid"], rec.get("pid_started")):
            try:
                killpg(rec["pid"], signal.SIGKILL)
            except OSError:
                pass
    return len(found)


def stop(roots, word, *, session, alive=None, kill=os.kill, killpg=os.killpg, wait_sec=STOP_SEC,
         clock=time.monotonic, sleep=time.sleep):
    """{kind, run, ...}: SIGTERM then SIGCONT to a live run, then as `wait` for 10 s; `deaf` when
    it still runs then, its shards' groups ended; `orphans` when its process was gone. It
    appends nothing to the day's log."""
    alive = _alive(alive)
    run = resolve(roots, word, session, alive, "stop")
    fid = run["id"]
    if run["end"]:
        return {"kind": "ended", "run": run, "row": row(roots, run, alive), "sent": None}
    start = run["start"]
    if not start and state(run, alive) == "never":
        return {"kind": "never", "run": run, "row": row(roots, run, alive), "sent": None}
    if not start:
        raise RunError("run.starting", id=fid)
    pid, at = start.get("pid"), start.get("pid_started")
    if isinstance(pid, int) and alive(pid, at):
        for sig in (signal.SIGTERM, signal.SIGCONT):
            try:
                kill(pid, sig)
            except OSError:
                pass
        out = wait(roots, fid, session=session, timeout=wait_sec, alive=alive, clock=clock,
                   sleep=sleep)
        out["sent"] = pid
        if out["kind"] == "running":
            out["kind"] = "deaf"
            out["groups"] = end_groups(roots, fid, alive, killpg=killpg, sleep=sleep, clock=clock)
        return out
    n = end_groups(roots, fid, alive, killpg=killpg, sleep=sleep, clock=clock)
    return {"kind": "orphans", "run": run, "row": row(roots, run, alive), "sent": None,
            "groups": n}


def _age(path, now):
    newest = None
    try:
        newest = os.stat(path).st_mtime
        for root, _dirs, files in os.walk(path):
            for f in files:
                try:
                    t = os.stat(os.path.join(root, f)).st_mtime
                except OSError:
                    continue
                newest = t if newest is None else max(newest, t)
    except OSError:
        return 0.0
    return now - newest


def sweep(roots, *, alive=None, now=None):
    """Prune, once at a fan-out's start; it never raises (R9)."""
    try:
        _sweep(roots, _alive(alive), time.time() if now is None else now)
    except Exception:   # noqa: BLE001 -- a prune never stops a fan-out
        pass


def _sweep(roots, alive, now):
    from apilane import report
    for kind, name in ((FOLDER, "start.json"), ("runs", "run.json")):
        base = os.path.join(roots.state, kind)
        try:
            names = os.listdir(base)
        except OSError:
            continue
        for n in names:
            path = os.path.join(base, n)
            if n.startswith(".") or not os.path.isdir(path) or os.path.islink(path):
                continue
            rec = _read(os.path.join(path, name)) or {}
            if _age(path, now) > WEEK and not alive(rec.get("pid"), rec.get("pid_started")):
                shutil.rmtree(path, True)
    base = os.path.join(roots.state, "live")
    try:
        sessions = os.listdir(base)
    except OSError:
        return
    for s in sessions:
        d = os.path.join(base, s)
        if os.path.islink(d) or not os.path.isdir(d):
            continue
        for path, rec in report._records(d):
            if rec.get("ended"):
                at = report._epoch(rec.get("ended"))
                if at is not None and now - at > DAY:
                    _unlink(path)
                continue
            if alive(rec.get("pid"), rec.get("pid_started")):
                continue
            if report._running(roots, rec, alive):
                continue
            beat = report._epoch(rec.get("beat"))
            if _age(path, now) > DAY and (beat is None or now - beat > DAY):
                _unlink(path)
        try:
            os.rmdir(d)
        except OSError:
            pass


def _unlink(path):
    try:
        os.unlink(path)
    except OSError:
        pass
