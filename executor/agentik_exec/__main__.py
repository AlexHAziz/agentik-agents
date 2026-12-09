"""Entry point for `executor/agentik`, which runs this file as `python3 -I -B <path> ...`.

-I leaves neither PYTHONPATH nor this script's directory on sys.path, so the resolved
executor/ and routing/ directories of this checkout go on it here, before anything else is
imported. `python3 -m agentik_exec` works too, with both directories already importable.
"""
import os
import sys

_HERE = os.path.dirname(os.path.realpath(__file__))
_EXECUTOR = os.path.dirname(_HERE)
_ROUTING = os.path.join(os.path.dirname(_EXECUTOR), "routing")
# Without -I the script's own directory is sys.path[0]: drop it, so the package's modules are
# only ever imported as agentik_exec.<name>.
sys.path[:] = [p for p in sys.path if os.path.realpath(p or ".") != _HERE]
for _d in (_ROUTING, _EXECUTOR):
    if _d not in sys.path:
        sys.path.insert(0, _d)

from agentik_exec.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
