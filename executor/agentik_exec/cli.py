"""`agentik dispatch --batch FILE --socket PATH [--config FILE]` (see executor/README.md).

stdout carries protocol event lines only; stderr a short human log without tokens.

Exit codes: 0 after `batch_end`; 2 for a bad batch file or bad config (nothing on stdout);
143 on SIGTERM (130 on SIGINT), without `batch_end`; 1 if the dispatcher itself crashed.
"""
import argparse
import json
import os
import signal
import sys
import threading
from pathlib import Path
from typing import Any, List, NoReturn, Optional

from agentik_routing.protocol import BatchEnd, batch_from_json

from . import opencode_run
from .config import ConfigError, load_config
from .dispatch import Stopped, dispatch
from .link import EventSink, RunnerLink

EXIT_OK, EXIT_CRASH, EXIT_BAD_INPUT = 0, 1, 2
DRAIN_SECONDS = 2.0


def _log(text: str) -> None:
    sys.stderr.write("agentik: %s\n" % text)
    sys.stderr.flush()


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="agentik",
                                description="Agentik executor: runs a runner's batch of beads.")
    sub = p.add_subparsers(dest="command", metavar="COMMAND")
    sub.required = True
    d = sub.add_parser("dispatch", help="run one batch and write events to stdout")
    d.add_argument("--batch", required=True, type=Path, help="the batch JSON file")
    d.add_argument("--socket", required=True, type=Path, help="the runner's Unix socket")
    d.add_argument("--config", type=Path, default=None,
                   help="executor config JSON (default: $AGENTIK_EXEC_CONFIG, else built-in)")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    args = _parser().parse_args(argv)  # a usage error exits 2 with nothing on stdout
    return _dispatch(args)


def _dispatch(args: argparse.Namespace) -> int:
    stop = threading.Event()
    sink = EventSink(sys.stdout)
    signalled = []  # type: List[int]

    def on_signal(signum: int, frame: Any) -> None:
        # Takes no lock the main thread could hold: the main thread only waits on workers.
        signalled.append(signum)
        stop.set()
        sink.close()
        opencode_run.stop_runs()  # kills the OpenCode, Codex, swap and push groups

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    def exit_signalled() -> NoReturn:
        sink.close()
        sink.drain(DRAIN_SECONDS)  # no half-written line on stdout
        _log("stopped by signal %d" % signalled[0])
        os._exit(128 + signalled[0])

    try:
        cfg = load_config(args.config)
    except ConfigError as e:
        _log("bad config: %s" % e)
        return EXIT_BAD_INPUT
    try:
        batch = batch_from_json(json.loads(args.batch.read_text(encoding="utf-8")))
    except (OSError, ValueError, RecursionError) as e:  # ProtocolError is a ValueError
        _log("bad batch file: %s: %s" % (type(e).__name__, e))
        return EXIT_BAD_INPUT
    if stop.is_set():
        exit_signalled()
    _log("batch %s: %d beads, parallel %d" % (batch.batch_id, len(batch.beads), batch.parallel))
    try:
        failed = dispatch(batch, cfg, RunnerLink(args.socket), sink, stop=stop, log=_log)
    except Stopped:
        exit_signalled()
    except Exception as e:  # a bug here; the runner fails the beads left without an event
        _log("dispatcher crashed: %s" % type(e).__name__)
        opencode_run.stop_runs()  # leave no agent running behind us
        return EXIT_CRASH
    if not sink.emit(BatchEnd("%d beads, %d failed" % (len(batch.beads), failed))):
        exit_signalled()
    return EXIT_OK
