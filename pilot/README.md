# OpenHands gaming PC pilot

The Mac runs OpenHands SDK 1.65.0 in its pinned local Docker image. Ollama on the gaming PC serves the model over an operator-controlled loopback tunnel on the Mac. No credentials or Docker socket enter the container. Its network is disabled. The only writable host mount is the new, empty workspace. This pilot creates one short text artifact.

Start from the repository root with the image present and the tunnel open. Create an empty task directory alongside a protected evidence parent. Choose a new evidence destination on each attempt.

```sh
mkdir work
python3 adapters/openhands/run.py --workspace work --evidence run-1 \
  --run-id pilot --attempt-id a1 --model llama3.2:3b --port 27342
```

An optional `--rules FILE` accepts up to 8192 bytes of versioned UTF-8 project rules. The host freezes the bytes, mounts them read-only, checks their SHA-256 and requires them in the actual inference request. Each completion request goes to the configured port on IPv4 loopback. The relay uses a direct HTTP connection. It discards worker diagnostics and accepts one model turn. The supported short-context SDK setting allows this small task to run with a 4096-token profile.

OpenHands passes the model's text argument to its registered `write_line` tool. The tool writes those UTF-8 bytes plus one LF. The host checks the workspace contains exactly one ordinary file, saves a frozen copy, and records its SHA-256, observed tool, SDK version and token counts. Exit 0 produces a candidate. An independent checker owns the acceptance receipt. Exit 2 indicates a blocked attempt.

For the recovery drill, add `--interrupt-after-write`. The host stops the container after OpenHands observes the file write and before it acknowledges the tool. The workspace remains available for inspection. The operator can reconcile this terminated attempt against a digest calculated independently before launch.

```sh
python3 adapters/openhands/reconcile.py --record interrupted/run.json \
  --workspace work --run-id pilot --attempt-id a2 \
  --expected-sha256 EXPECTED --evidence reviewed
```

The operator controls all parent directories, source code, attempt records, port selection, and evidence storage. Use a fresh workspace after a blocked or rejected run. Interruption during host failure requires separate ownership recovery. The host and worker exchange private model frames over pipes. Only bounded, explicitly selected status fields enter the evidence report. Worker artifact contents also receive independent review.

Run the host regression suite with `python3 -B -m unittest discover -s tests/openhands`. The live positive, endpoint-failure and after-write scenarios require the configured OpenHands image and the local inference service.
