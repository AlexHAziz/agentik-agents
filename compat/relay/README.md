# Opt in a local Relay project

The managed bridge needs a private supervisor directory, a project-scoped AG-06 receipt registry, a main Git checkout on `main`, and a clean Relay queue. Build the opt-in binary from Relay commit `c3c88ad3a43f20a6ad5213b05210a02d83951cc2` using Go 1.26.0 and the committed module sums.

```sh
python3 compat/relay/build.py /path/to/relay-checkout /absolute/path/to/managed-relay
```

Route the project's Relay invocations through this binary before opting in. Stop any other launchers for that project. The unmodified upstream binary has no knowledge of the local ownership record. The build stages a temporary checkout and adds a managed command and two guards. It preserves native commands for other projects.

Call `python3 -I -B compat/relay/control.py --state PRIVATE --project PROJECT OPERATION` and pass one JSON request on stdin.

| Operation | Request and effect |
| --- | --- |
| `enable` | Supply absolute `root`, `binary` and `receipts` paths. The native account lock serializes ownership transfer. The owner marker lives in the root Git directory. The supervisor pins the binary digest. |
| `submit` | Supply the queue `row`. Relay loads the real queue at the main checkout and validates its packet. The supervisor records one durable claim for this project, generation and row. Retrying an unchanged submission returns the same run, attempt and fence. |
| `status` | An empty object returns the owner and generation. Native session observation remains available through `compat/claude/observe.py`. Its status/handoff view contains hashed session IDs, lane, and turn counts. |
| `land` | Supply the returned `row`, `run_id`, `attempt_id` and `fence`. The project release checker must independently revalidate the Git candidate before Relay can run the packet gate. Relay checks the same base, branch tip, queue and merge policy, then executes its own merge-on-green operation. A retry returns the existing merge. |
| `rollback` | An empty object fences all unpublished rows and transfers authority back to native Relay. Project receipts and the supervisor journal remain available. Re-enabling increments the generation and requires fresh attempts. |
| `reconcile` | For uncertain landing, supply the row. Under Relay's native lock, the controller checks whether the root is still at its exact old base or at a merge of the exact two expected parents. Other history requires operator review. |

After submit, the managed supervisor starts the registered worker. Relay only submits an intent. The worker's row branch must have a dedicated, clean worktree for the real gate and merge. Register the resulting Git identity through the AG-05 `candidate` operation. The project independently authorizes the expected revision and verifies a clean instance through the AG-06 registry. The control plane then calls `land`. Branch-only policy, changed refs, cancellation, mismatched proofs, dirty roots and uncertain merges all prevent landing.

Use a private control plane outside worker access. The native command is an internal bridge endpoint of that control plane. A user with write access to the checkout and supervisor state can also change its Git history directly. Native account and repository locks remain active during the gate. No hosted Claude account is required for native fixture replay.
