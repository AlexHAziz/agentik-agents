# Historical replay and fresh verification

From a trusted checkout on POSIX, run `python3 examples/replay/demo.py --evidence NEW_DIRECTORY`. Supply a new path under an existing, operator-controlled parent. The demo reads the two pinned WI-01 audit observations, starts the registered AG-02 fake worker in a disposable workspace and checks its file against the digest of the operator's original synthetic input. Output has separate `historical` and `fresh` sections. Only the fresh section describes a new check.

To run each operation independently:

- `python3 fixtures/verify_replay.py [FIXTURE_DIRECTORY]` verifies the historical projections and reports their original outcomes.
- `python3 core/verify-basic/verify.py --workspace WORKSPACE --state STATE --run-id RUN --attempt-id ATTEMPT --expected-sha256 EXPECTED --evidence NEW_DIRECTORY` verifies a completed fake-worker attempt. Calculate EXPECTED from the independent project oracle before running the worker. The verifier selects its checker from its own code and uses the supervisor's private attempt record.

For a readable candidate, the verifier captures at most 1 MiB of bytes, compares its size and digest to the recorded candidate and compares its digest to EXPECTED. It stores the exact examined bytes in `artifact.bin` and the decision in `receipt.json`, both in a fresh evidence directory. Exit 0 means PASS. Exit 1 means FAIL and retains the examined bytes. Missing state, a missing file, an unsafe path, or an unavailable evidence destination produces a BLOCKED result with exit 2. An interruption before receipt publication can leave an incomplete evidence directory. Use a new destination after reconciling it. Reusing a destination cannot overwrite earlier evidence.

Use a protected supervisor state directory and evidence parent outside the worker workspace. Limit the worker's access through the external execution environment. These commands assume the operator controls those paths and the verifier checkout. The fake-worker contract fixes the output filename and the trusted check to an exact byte copy. More general verifier selection and multi-project release belong to the later integration work.

Run `python3 -m unittest discover -s tests/verify-basic` from the repository root.
