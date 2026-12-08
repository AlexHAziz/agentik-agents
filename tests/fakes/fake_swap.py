#!/usr/bin/python3
"""A fake model-swap command: fake_swap.py STATE_FILE LOG_FILE MODEL.

Sleeps FAKE_SWAP_SECONDS (default 0), appends MODEL to LOG_FILE and writes it to STATE_FILE,
which the fake runner's machine_state answer reads."""
import os
import sys
import time

state, log, model = sys.argv[1:4]
time.sleep(float(os.environ.get("FAKE_SWAP_SECONDS", "0")))
with open(log, "a") as f:
    f.write(model + "\n")
with open(state, "w") as f:
    f.write(model)
