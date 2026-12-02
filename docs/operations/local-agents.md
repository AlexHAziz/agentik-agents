# Operate the local agent pilot

Use this checkout on the Mac. Its project supervisor runs the registered text adapter and the two qualified coding profiles in disposable Linux containers. For OpenHands and OpenCode, the gaming PC runs Ollama and the model. The supervisor keeps its journal, expected digests, frozen candidates, and project receipts on the Mac. The three qualified tasks are deliberately small. An operator who changes the task, adapter executable, verifier or model must qualify that combination.

## Prepare the rig

Use Python 3.9 or later and Docker Desktop. The original upstream full check also requires Python 3.11+ to drive its process wrapper. The tested release uses Python 3.12.14 for that wrapper. The prerequisite container image, SDK, binary hashes and model digest are in release/profiles.json. Use the locally staged OpenCode Linux ARM64 binary or verify the official archive and extract it. Never mount a personal home directory into the worker. The executable adapter launcher supports standalone binaries or scripts with an interpreter available in the pinned image. It mounts the registered executable read-only. The text example uses the image's Python.

Keep the gaming PC's Ollama service bound to its local interface. From the Mac, use the configured SSH host alias for the gaming PC to forward Mac loopback port 27342 to PC loopback port 11434. Supply the alias configured with the known host key. Leave this connection open during a live run. The text profile runs offline without a forward.

    ssh -NT -o BatchMode=yes -o StrictHostKeyChecking=yes -o ExitOnForwardFailure=yes -L 127.0.0.1:27342:127.0.0.1:11434 YOUR_PC_SSH_ALIAS

The commands below use a new private project. Run them from the integration checkout. Only the operator has access to the state root. A new project starts in observe mode. The operator registers approved workers and explicitly enables managed dispatch.

    state=$(mktemp -d)
    rig() { python3 -I -B release/rig.py --root "$state" --project museum "$@"; }
    rig init
    rig register --adapter text-worker --manifest examples/text-worker/manifest.json
    rig register --adapter openhands
    rig register --adapter opencode --binary /absolute/path/to/opencode
    rig opt-in

For a text-only project, register just text-worker. Read the worker's two source notes and its independent checker. The following digest pins the expected two sentences and their citations. The versioned rules file is copied into protected attempt state.

    rig begin --run-id brief --attempt-id one --adapter text-worker --rules qualification/acp/rules.md --path brief.txt --expected-sha256 8afce3a0b87f085edfaa7633f2b64fe6cbd4d9c17b110d193b5319778c816edf
    rig handoff --run-id brief --attempt-id one --seq 0
    rig dispatch --run-id brief --attempt-id one --inputs examples/text-worker/fixture
    rig accept --run-id brief --attempt-id one
    rig status --run-id brief

For the OpenHands pilot use adapter openhands, candidate rig-check.txt, and expected SHA-256 f31afba42f07fb445c5f083e504ad6b38a564bf94b059f99a0ea40687473597c. The fixed tool writes the model-supplied text plus one LF. For the OpenCode pilot use adapter opencode, candidate result.py, and expected SHA-256 8dd3a29810a1c6c9ade7a00feb494541d0e66c0b3a26b58d542356909fcd0ff5. The independent task oracle expects one Python assignment of the integer 42 to ANSWER. This particular digest pins the verified eleven-byte form. Use a new run ID and attempt workspace for each task. These profiles supply their own fixed task and require no --inputs switch. Do not change a failed expected digest to the observed value.

A successful dispatch returns a candidate. Accept rechecks the independently specified expected digest, verifies the protected snapshot and scope, then atomically publishes its receipt reference. Inspect the original file stored under its digest beside the receipt. Project scope includes the project, run, attempt, candidate, verifier version and policy hash. The registration and rules binding live in the protected journal and attempt state. Protect the entire state root from project workers.

## Recover or roll back

Read rig status before retrying an interrupted attempt. Use rig recover with the same run and attempt. The supervisor waits for the registered process lock to become free before collecting an artifact. Inspect the preserved bytes and independent verifier result, then use rig accept. A repeated acceptance returns the existing receipt. A blocked attempt with unknown side effects requires manual reconciliation through the supervisor. The pilot's supported tasks write only their own disposable artifacts.

    rig rollback
    rig status

Rollback invalidates the project generation and fences its outstanding managed attempts. Existing receipts stay available. Re-enabling starts a new generation. Stop other project launchers during an ownership transfer. Refer to compat/relay/README.md for the separate native Relay owner, its local opt-in binary and its Git landing procedure. Native Claude observation and the legacy upstream plugin remain available from the original main checkout.

## Qualification

Run make rig-test for deterministic local suites. Run tests/end-to-end/registered.py with a new state path, the staged binary and --profiles text-worker openhands opencode for live qualification. Run tests/end-to-end/live_recovery.py with a separate new state path and qualification/acp/rules.md to interrupt a real worker after its write and rehearse rollback. Model inference occurs on the gaming PC only. Hosted Claude account execution, Windows worker scheduling and production project migration have no qualification in this release.
