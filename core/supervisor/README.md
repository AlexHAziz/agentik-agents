# Local durable supervisor

Run `python3 -I -B core/supervisor/manage.py --state PRIVATE_DIRECTORY OPERATION`. Send one JSON object on standard input. A successful call returns a JSON record and exits 0. An invalid request or blocked attempt exits 2. The owner of the SQLite directory must control it exclusively (POSIX mode 0700). Keep the journal on a local filesystem with working SQLite locks and fsync and outside all workers' filesystem access.

1. Send `claim` with `{"project":"demo","run_id":"row1","attempt_id":"try1","owner":"relay"}`. The run becomes a durable launch intent. Save the returned integer fence. A replay by the same owner returns its current attempt. Every subsequent mutation requires the same project, run ID, attempt ID and fence.
2. Send `launch` with those four fields plus a trusted registration's absolute `argv`, `cwd`, relative `output`, and `effects` value (`artifact_only` or `external`). A registration can supply an explicit environment. The default environment contains only the system PATH. The supervisor discards child stdout and stderr. Use a registered adapter wrapper if the worker needs a private protocol. The wrapper must stay alive until its work ends and preserve the inherited advisory-lock descriptor. Use a private fresh workspace and output per attempt. The command and environment come from operator-controlled configuration.
3. A clean exit and a readable file up to 1 MiB produce a candidate digest. A trusted external adapter may use `candidate` with `candidate_kind`, `candidate_id`, and `candidate_sha256` for an existing registered file or Git revision. To add advisory activity, use `event` with integer `seq` and `event: {"type":"progress"}`. Other advisory types are `started`, `handoff`, and `finished`. A repeated sequence must contain the same event.
4. Run the project's independent AG-06 verifier and release check. Pass its exact successful trusted projection as `proof` to `verified` from the supervisor control plane. The journal checks the project, run, attempt, and candidate and stores the receipt's SHA-256. `publish` atomically publishes this reference in the journal. Recheck the project authorization against the current revision/bytes before any later external landing operation. The journal neither runs the project verifier nor accepts worker-issued proofs. Its CLI and state belong exclusively to the trusted supervisor.
5. `status` takes only project and run ID. It returns the latest attempt. Its process ID is diagnostic. `cancel` fences later eligibility immediately. A live launcher terminates its child process group upon observing the fence. A replacement must use a new attempt ID. After an interrupted attempt, use `recover` with the fenced identity.

## Recovery behavior

| Last durable state | Recovery behavior |
| --- | --- |
| Intent, no spawn authorization | The same launch can proceed. |
| Launch authorized or known running; original process still holds the lock | Report current state. A duplicate launch cannot start a second child. |
| Launcher stopped and lock is available | For an artifact-only registration, collect the declared regular file and return a candidate for verification. Missing or unsafe output blocks the attempt. An external-effects registration blocks for reconciliation even if output exists. |
| Candidate | Recheck the candidate using the project's verifier. Repeated recovery returns the same digest. |
| Verified | Publish the staged reference in one transaction. Concurrent polls may see verification still in progress; a repeat returns the single acceptance. |
| Blocked or cancelled | An operator accounts for effects and confirms that all external work stopped. Send `reconcile` with `"disposition":"stopped_effects_accounted"`. This retires the old identity only when its local process lock is free. |
| Accepted | Return the same reference. Reusing the run for different work is rejected. |

The SQLite journal uses full synchronous transactions, monotonic attempt fences, one non-retired attempt per project/run, and a transition log. The clock timestamps transitions; it does not grant ownership. A PID from an earlier boot or process is never a kill authority. Orphans with external effects, processes that detach from their registered wrapper, and uncertain side effects need operator reconciliation. The worker sandbox, network policy, and independently protected verifier are supplied by the project runtime.

Run the fault matrix with `python3 -I -B -m unittest discover -s tests/recovery -v`.
