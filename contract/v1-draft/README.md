# Supervised executable contract, draft 1

This pilot runs one fixed, trusted demonstration adapter on POSIX with Python 3.9 or newer. An operator assigns one workspace to a project and a **separate private state directory**. The demo worker can exercise the filesystem privileges of its account. Use a disposable worktree and the rig’s external isolation before running any other worker.

## Try the entry point

From the checkout, run this example with newly created directories.

```sh
demo=$(mktemp -d)
mkdir -p "$demo/project/inputs" "$demo/state"
printf 'museum fixture\n' > "$demo/project/inputs/note.txt"
python3 core/exec/run.py --workspace "$demo/project" --state "$demo/state" \
    < contract/v1-draft/task.json
```

The runner stores the launch intent at `$demo/state/run-1/attempt.json` before invoking the registered executable. The same record is atomically updated on completion. A claimed run ID cannot launch again, including after a crash. Reconcile interrupted work manually. A successful invocation returns exit 0 and a supervisor event with `type=candidate_ready`. Exit 1 returns a JSON error object with a static `reason`. Independent verification decides acceptance.

## Wire fields

- The operator passes a single UTF-8 task object, at most 4096 bytes. Its exact fields and one accepted example appear in [task.json](task.json). Run and attempt IDs match `[A-Za-z0-9][A-Za-z0-9_-]{0,63}`.
- Draft 1 supports the `start` operation and the fixed `fake` adapter. Other operations return `unsupported_operation`; other major versions return `unsupported_version`. The task cannot select a command, executable, environment, or filesystem path.
- The worker receives the task plus `input_dir` and `output_dir` on standard input. The demo reads the sole declared input, `inputs/note.txt` (up to 1 MiB). Its output root is `outputs/<run_id>/<attempt_id>/` in the project workspace. The runner claims a fresh run directory and refuses pre-existing output there.
- The worker emits exactly one UTF-8, newline-terminated JSON object on standard output. The stream limit is 8192 bytes and the runtime limit is eight seconds. Fields must match [valid-event.jsonl](valid-event.jsonl); the run and attempt must match the dispatch. [invalid-event.jsonl](invalid-event.jsonl) illustrates a worker trying to declare acceptance. Duplicate keys, extra frames, and unsupported event types produce an error.
- A candidate `path` names a regular file under the assigned output root. Use POSIX relative components with no symlinks or traversal. The supervisor hashes at most 1 MiB and returns `candidate` with `kind=file`, `path`, `sha256` and `bytes`. The digest describes the bytes observed after the worker finished. AG-03 adds independent verification.

Run the focused tests with `python3 -m unittest discover -s tests/exec -p 'test_*.py'`.
