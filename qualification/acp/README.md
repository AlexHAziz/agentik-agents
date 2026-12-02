# OpenCode ACP qualification

The supported profile runs OpenCode 1.18.23 for Linux ARM64 under the OpenHands SDK 1.65.0 ACPAgent in the pinned agent-canvas image. Use the official archive named opencode-linux-arm64.tar.gz from the v1.18.23 release. Its published SHA-256 is 86d3afaf4e8784f9adab189be2a315c12b27ec40a04b70defbe70595c3cc7c65. The packaged release workflow additionally pins the extracted executable. Stage it before running offline.

Configure the gaming PC's Ollama model llama3.2:3b behind an authenticated SSH forward on operator loopback port 27342. Create a new empty disposable directory for the output. Run:

    python3 -B adapters/acp/qualify.py --workspace NEW_EMPTY_DIR --evidence NEW_PATH --binary PATH_TO_OPENCODE --rules qualification/acp/rules.md

The adapter runs the official executable and the installed SDK in a network-disabled container. The client performs initialize, opens a session, and issues a real prompt. OpenCode has read/edit permission in its workspace. Its local OpenAI-compatible provider sends model requests to a loopback HTTP bridge inside the isolated container. The host relays requests only to the configured loopback port and fixed chat endpoint. No account configuration or credentials are mounted. Private messages stay outside shared output. A successful run captures the artifact, its digest, and counts of model calls and completed tool events. Independent project verification determines acceptance.

Use tests/acp/fixture_client.py and tests/acp/fake_acp.py together in the pinned offline image to repeat the scripted two-turn client check. Mount the tests directory at /fixture and adapters/acp at /worker; supply a writable disposable /work, a temporary HOME and LITELLM_LOCAL_MODEL_COST_MAP=true. The first turn asks for clarification. Only the second produces a candidate. A cancelled turn cannot publish a candidate. Run the platform-independent checks with python3 -m unittest discover -s tests/acp.

The live qualification uses one synthetic Python assignment. Other tasks, models, runtime versions, and hosted providers require independent qualification.
