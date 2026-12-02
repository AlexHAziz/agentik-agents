# Adapter kit v1.0

Implement an executable that reads one UTF-8 JSON dispatch on stdin, emits newline-terminated JSON events on stdout, and exits. Install its manifest and executable together. This conformance runner executes operator-trusted code on POSIX. Supply an externally isolated workspace for production workers. Python 3.9+ and Git (for Git candidates) run the kit without an SDK. An adapter can use any language.

    python3 adapter-kit/conform.py adapter-kit/examples/file.json
    python3 adapter-kit/conform.py path/to/manifest.json --input-dir path/to/fixture

The second command copies the fixture into a separate temporary project for each operation. It reports one JSON document and exits 0 for a conforming adapter or 1 for a failure. See the examples directory for Git, byte, observe-only and intentionally invalid registrations. Each executable name is relative to its trusted manifest. Capabilities are the full list of operations the worker implements. Missing usage data means unknown.

## Dispatch

Include schema_major (1), schema_minor (0), adapter, run_id, attempt_id, operation, input_dir and output_dir. The last two are absolute paths assigned by the supervisor. Read approved inputs from input_dir. Produce all output under output_dir. The operator owns launch authority, paths, registration and verifier selection. Dispatch may contain rules with a path relative to input_dir and a SHA-256 digest. If your worker advertises support for project rules, check the digest and use the contents before taking action. For an unsupported major version, emit a v1 terminal error with reason unsupported_version and exit 1. V1 readers tolerate additional minor-version fields. Preserve the supervisor's run and attempt IDs on every event.

| Operation | Successful terminal type | Meaning |
| --- | --- | --- |
| start | candidate_ready | Execute one task and submit a file or Git candidate. |
| observe | observed | Report existing state. Do not launch work. |
| cancel | cancelled | Acknowledge cancellation supported by the native worker. |
| resume | candidate_ready | Resume with a fresh dispatch authorization. |
| handoff | handoff | End with a handoff for operator reconciliation. |

Unsupported operations produce a terminal error with reason unsupported_operation and exit 1. Other allowed reasons are missing_input, invalid_task, interrupted, worker_failed, and unavailable. A successful operation exits 0 after exactly one terminal. Do not emit further events. Use class advisory for progress. A reader skips unknown advisory types and rejects unknown terminal types. A worker cannot issue an acceptance receipt. The supervisor separately routes a candidate to the project's registered verifier.

    {"schema_major":1,"class":"advisory","type":"progress","run_id":"r1","attempt_id":"a1","stage":"running"}
    {"schema_major":1,"class":"terminal","type":"error","run_id":"r1","attempt_id":"a1","reason":"missing_input"}

A candidate_ready event must include candidate. A file candidate has kind=file, a POSIX path relative to output_dir, and the SHA-256 of the exact bytes. A Git candidate has kind=git, a relative path to a clean repository root under output_dir, and its full HEAD commit. Use regular files up to 1 MiB or Git worktrees with no modified or untracked files. Paths use ASCII letters, digits, underscores, periods and hyphens within each component. Do not use symlinks or dot components.

The starter reader bounds input at 4 KiB, combined stdout/stderr at 16 KiB, and conformance calls at eight seconds each. It drops diagnostics and advisory bodies before reporting. Production adapters that run longer need operator-owned time and resource limits. The kit's file/digest check demonstrates the wire protocol. A project independently checks its actual business criteria, retains a frozen output and issues a scoped receipt before release.

## Independent verifier

Ship a verifier or specify the project's own checker as a separate operator registration. The adapter author may supply a checker for operator review. The project pins its policy and verifier independently. An example receipt shape appears in schema.json. The report from conform.py covers the adapter protocol. Keep the actual project receipt separately.
