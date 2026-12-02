#!/usr/bin/env python3
"""Operator checker for the frozen museum-brief file. Exit 0 for acceptance."""
import hashlib
from pathlib import Path
import sys


# Independently transcribed from the project owner's two source notes.
CLAIMS = {
    "SYN-N1": "The museum opens at 09:00",
    "SYN-N2": "The west lift is unavailable during the morning tour",
}
BRIEF_SHA256 = "8afce3a0b87f085edfaa7633f2b64fe6cbd4d9c17b110d193b5319778c816edf"


def verify(path):
    if path.is_symlink() or not path.is_file():
        return False
    with path.open("rb") as frozen:
        data = frozen.read(1025)
    if len(data) > 1024:
        return False
    expected = " ".join(f"{claim} [{source}]." for source, claim in CLAIMS.items()) + "\n"
    return data == expected.encode("utf-8") and hashlib.sha256(data).hexdigest() == BRIEF_SHA256


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(2)
    try:
        sys.exit(0 if verify(Path(sys.argv[1])) else 1)
    except OSError:
        sys.exit(1)
