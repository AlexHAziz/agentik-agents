# Museum brief text worker

This offline Python 3.9+ consumer turns two supplied notes into a cited brief. The executable reads the v1 dispatch on stdin and returns a single terminal JSON event on stdout. Install `manifest.json` alongside executable `worker.py` and register the manifest as `text-worker`. Register `verify.py` independently for the museum brief project after reviewing its two claims and digest.

## Run the public checks

From a clean directory containing this example and its tests, set `KIT` to the absolute directory containing the published v1.0 `conform.py`. Each operation gets fresh input and output directories.

```sh
python3 -B "$KIT/conform.py" examples/text-worker/manifest.json \
  --input-dir examples/text-worker/fixture \
  --rules examples/text-worker/project-rules.md
python3 tests/text-worker/test_text.py
```

The consumer run used the published kit, the supplied synthetic notes and the agreed project rules. It ran on Python 3.9.6 in a new temporary project. All six kit checks passed. The machine report is in `tests/text-worker/conformance.json`. All eight consumer tests passed. They include six separate rejected changes to the candidate, plus changed and unrecognized rules.

## Dispatch and evidence

- `start` reads `notes.json` from the operator's input directory. It expects two short declarative sentences with distinct note IDs and retains their supplied order. The fixture's prose task and negative examples are metadata. Only the two source notes contribute facts. Missing notes produce `missing_input`.
- An optional rules binding names `project-rules.md`. The worker reads the file, checks its bytes against the operator's SHA-256, and recognizes the included v1 rules text. A mismatch or unknown rules document produces `invalid_task`. Under these rules it quotes just the two assigned facts and attaches their individual citations.
- `start` requires a fresh output directory. It submits the relative file candidate `brief.txt` with SHA-256 `8afce3a0b87f085edfaa7633f2b64fe6cbd4d9c17b110d193b5319778c816edf`. The 99 UTF-8 bytes include one final LF.
- `handoff` acknowledges operator reconciliation. The worker has no saved execution state. `resume`, `observe` and `cancel` each emit `unsupported_operation` and exit 1.
- Run `examples/text-worker/verify.py /absolute/path/to/frozen-candidate` against the supervisor's frozen copy. Exit 0 means both source-to-claim associations and the full byte digest match the operator-reviewed museum brief. Exit 1 rejects the file. The checker reads its own pins and the supplied file. The operator chooses and pins the checker and issues the project receipt.

The expected brief reads as follows.

```text
The museum opens at 09:00 [SYN-N1]. The west lift is unavailable during the morning tour [SYN-N2].
```
