"""Bounded POSIX subprocess collection for a trusted, operator-registered worker."""
import os
import selectors
import signal
import subprocess
import tempfile
import time


def invoke(argv, task, working_dir, timeout=8.0):
    deadline = time.monotonic() + timeout
    with tempfile.TemporaryFile() as input_file:
        input_file.write(task)
        input_file.seek(0)
        with subprocess.Popen(
            argv, cwd=working_dir, stdin=input_file, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, env={"PATH": os.defpath}, start_new_session=True,
        ) as proc:
            try:
                output = bytearray()
                with selectors.DefaultSelector() as selector:
                    selector.register(proc.stdout, selectors.EVENT_READ)
                    while True:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0 or not selector.select(remaining):
                            raise ValueError("worker_timeout")
                        chunk = os.read(proc.stdout.fileno(), 8193 - len(output))
                        if not chunk:
                            break
                        output.extend(chunk)
                        if len(output) > 8192:
                            raise ValueError("output_limit")
                try:
                    status = proc.wait(timeout=max(0.0, deadline - time.monotonic()))
                except subprocess.TimeoutExpired:
                    raise ValueError("worker_timeout") from None
                if status:
                    raise ValueError("worker_failed")
                return bytes(output)
            finally:
                # Until wait() has reaped our child, its PID cannot be reused.
                if proc.returncode is None:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    proc.wait()
