# WI-01 historical replay

From the repository root, run `python3 fixtures/verify_replay.py`. Exit 0 means the pinned historical fixtures passed their integrity checks. Read the two observations in the output for the original candidate outcomes.

| Observation | Original source | Result |
| --- | --- | --- |
| rejected | WI-01 independent audit of the Qwen-only candidate | 23 of 63 assertions failed |
| accepted | Expanded independent audit of the coordinator-repaired candidate | 79 of 79 assertions passed |

The accepted fixture also records the hashes and case-group counts of two project receipts, one from the Linux worker and one from an independent macOS checkout. Both covered 11 groups at the accepted commit. Each platform produced its own receipt bytes and hash.

The fixtures retain assertion ordinals and boolean outcomes. The manifest binds each fixture to its byte digest, source-audit digest and candidate revision. A digest in the verifier pins the manifest. Use a trusted revision of this repository when replaying the observations.

Run `python3 tests/fixtures/test_replay.py` for the portable replay and tamper-detection tests. These commands need only the checked-in files and Python 3.9 or later.
