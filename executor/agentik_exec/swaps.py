"""Local model scheduling: swap a local model in under one host-wide lock."""
import fcntl
import os
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from agentik_routing.menu import MenuEntry
from agentik_routing.protocol import BeadWork, Swapped

from .config import ExecConfig
from .link import EventSink, RunnerLink
from .opencode_run import run_group
from .safety import scrub_secrets

POLL_SECONDS = 2.0  # between machine_state polls after a swap; tests shorten it
LOCK_POLL_SECONDS = 0.05


class SwapError(RuntimeError):
    pass


def _server(state: Mapping[str, Any], endpoint: Optional[str]) -> Optional[Mapping[str, Any]]:
    for s in state.get("servers") or ():
        if isinstance(s, dict) and s.get("endpoint") == endpoint:
            return s
    return None


def is_loaded(state: Mapping[str, Any], entry: MenuEntry) -> bool:
    s = _server(state, entry.endpoint)
    return bool(s and s.get("up") is True and entry.model in (s.get("loaded") or ()))


def _loaded_now(state: Mapping[str, Any], entry: MenuEntry) -> Optional[str]:
    s = _server(state, entry.endpoint)
    loaded = (s or {}).get("loaded") or ()
    return loaded[0] if loaded else None


class _HostLock:
    """flock(LOCK_EX) on one file for the whole host, taken within a deadline."""

    def __init__(self, lock_dir: Path):
        self._dir = Path(lock_dir)
        self._fd = None  # type: Optional[int]

    def acquire(self, deadline: float) -> None:
        try:
            self._dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd = os.open(str(self._dir / "swap.lock"), os.O_RDWR | os.O_CREAT, 0o600)
        except OSError as e:
            raise SwapError("cannot open the swap lock: %s" % e)
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self._fd = fd
                return
            except OSError:
                if time.monotonic() >= deadline:
                    os.close(fd)
                    raise SwapError("timed out waiting for the swap lock")
                time.sleep(LOCK_POLL_SECONDS)

    def release(self) -> None:
        if self._fd is not None:
            try:
                fcntl.flock(self._fd, fcntl.LOCK_UN)
            finally:
                os.close(self._fd)
                self._fd = None


def _run_swap(argv: List[str], timeout: float) -> None:
    try:
        with open(os.devnull, "wb") as out:
            ok = run_group(argv, Path("/"), scrub_secrets(os.environ), out, "swap", timeout)
    except OSError as e:
        raise SwapError("swap command failed to start: %s" % e)
    if not ok:
        raise SwapError("swap command failed or timed out")


def ensure_loaded(cfg: ExecConfig, link: RunnerLink, entry: MenuEntry, sink: EventSink,
                  wait: float = 600) -> None:
    if entry.provider != "local":
        return
    started = time.monotonic()
    deadline = started + wait
    if is_loaded(link.machine_state(), entry):
        return
    lock = _HostLock(cfg.lock_dir)
    lock.acquire(deadline)
    try:
        state = link.machine_state()  # re-check: another process may have swapped
        if is_loaded(state, entry):
            return
        template = cfg.swap.get(entry.endpoint)  # type: ignore[arg-type]
        if not template:
            raise SwapError("no swap command configured for %s" % entry.endpoint)
        previous = _loaded_now(state, entry)
        argv = [a.replace("{model}", entry.model) for a in template]
        _run_swap(argv, max(deadline - time.monotonic(), 0.0))
        while not is_loaded(link.machine_state(), entry):
            if time.monotonic() >= deadline:
                raise SwapError("%s not loaded on %s within %ss"
                                % (entry.model, entry.endpoint, wait))
            time.sleep(POLL_SECONDS)
        sink.emit(Swapped(entry.endpoint, previous, entry.model,  # type: ignore[arg-type]
                          round(time.monotonic() - started, 3)))
    finally:
        lock.release()


def order_for_swaps(beads_with_entries: Sequence[Tuple[BeadWork, MenuEntry]], *,
                    loaded: Mapping[str, str]) -> List[Tuple[BeadWork, MenuEntry]]:
    """Non-local first, then the already-loaded group, then other groups by first appearance;
    submission order is kept within each."""
    front = []  # type: List[Tuple[BeadWork, MenuEntry]]
    groups = {}  # type: Dict[Tuple[Optional[str], str], List[Tuple[BeadWork, MenuEntry]]]
    for pair in beads_with_entries:
        entry = pair[1]
        if entry.provider != "local":
            front.append(pair)
        else:
            groups.setdefault((entry.endpoint, entry.model), []).append(pair)
    keys = list(groups)
    keys.sort(key=lambda k: 0 if loaded.get(k[0]) == k[1] else 1)  # type: ignore[arg-type]
    out = front
    for k in keys:
        out = out + groups[k]
    return out
