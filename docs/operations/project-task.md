# Run a project edit on the gaming PC

Run the commands from the local Agentik integration checkout with the gaming PC's Ollama SSH forward active on Mac loopback port 27342. OpenHands sends the selected source and task to the model and writes its proposed edit in an isolated workspace. The operator must control the checkout of Agentik, the private state root and the independent reviewer directory. At a full Git commit, you can register one tracked TypeScript or TSX file, or a bundle of two to eight TypeScript, TSX, or shell files. The worker receives the declared sources and task instructions. The plan and reviews stay with the operator.

Have the independent reviewer supply a plan with the acceptance checks before starting inference. Use one private directory for state and a separate owner-only directory for the reviewer. Choose a fresh path for each review. Keep approval files outside worker mounts. This local workflow authenticates a review through the operator's designated location and filesystem isolation. Protect that directory if other user processes share the same account.

    task() { python3 -I -B release/rig.py project-task --root "$state" --project "$project" --run-id "$run" --attempt-id "$attempt" "$@"; }
    task register --repo "$checkout" --base "$full_commit" --path "$relative_ts_file" --task "$instructions" --plan "$acceptance_plan" --reviewer "$reviewer" --review-file "$approval"
    task dispatch
    task status

Registration opts a new project into managed execution, records the protected Git inputs and their hashes, then returns the candidate and metadata paths. To opt in an existing observe-only or rolled-back project, explicitly add --opt-in to register for a fresh run. The supervisor launches one worker per attempt. An identical dispatch returns the existing state. Run task recover after an interrupted supervisor. Examine the recorded output and runtime evidence. Retire a stopped, rejected candidate with task retire and select a new attempt ID for another model run. Preserve earlier reports. An accepted run has one published receipt. Project rollback through release/rig.py fences managed attempts for this project.

For a single-file task, the independent reviewer checks the exact candidate in a separate checkout and writes a UTF-8 JSON report to the designated location. Copy the identity fields from registration. The status must be PASS for acceptance. Include the test results and other project evidence as additional fields. The following JSON illustrates the shape.

    {"status":"PASS","reviewer":"checker","project":"engagement-map","run_id":"task1","attempt_id":"try1","base":"<40 hex>","path":"<repo-relative file>","source_sha256":"<64 hex>","plan_sha256":"<64 hex>","candidate_sha256":"<64 hex>"}

Run task accept after the independent review. It checks the installed runtime's local model evidence, candidate bytes, review identity and expected scope. The project verifier checks the content and stores the frozen file before the journal publishes its receipt. Acceptance returns the frozen snapshot and acceptance record paths. An operator may then apply the exact frozen file on the intended project branch.

Use the same state root and project ID with the standard rig.py status, rollback and opt-in operations. After opting back in, select a fresh run ID to register the next code task.


## Run and review a multi-file task

Repeat `--path` for each tracked file. Use `--new-path` for each new file. A new file must be absent at the base commit and its parent must already be a tracked directory. The bundle preserves executable bits for tracked files and assigns new files mode 100644.

    task register --repo "$checkout" --base "$full_commit" --path scripts/check.sh --new-path scripts/check.test.ts --task "$task_json" --plan "$acceptance_plan" --reviewer "$reviewer" --review-file "$approval"
    task dispatch
    task status

Use a UTF-8 JSON task file with one instruction per path. The worker processes the instructions in their listed order. Each step sees the names of its peers and the text of peer files that fit the context budget. The optional `draft` field requests a local model draft which OpenHands selects through a tool call. Drafts use `llama3.2:3b` by default. To use a different installed local coding model for a file, set `draft_model` alongside `"draft":true`. For example, `"draft_model":"qwen2.5-coder:7b"` selects that local Ollama tag for the draft. OpenHands continues to use its registered tool model. The verifier checks the draft response, its model tag and its recorded local model digest. Drafts normally use a JSON replacement string. For a model that writes code directly, use `"draft_format":"fenced"` with `"draft":true`. The worker and verifier read the exact code bytes inside one Markdown code fence in the saved response.

    {"files":[{"path":"scripts/check.sh","task":"Fix the health probe.","draft":true},{"path":"scripts/check.test.ts","task":"Test both healthy and unavailable services.","draft":true}]}

The registration records the complete source hash and a sorted `files` list. Each entry contains `path`, Git `mode` and `source_sha256`. A new file has a null source hash. A successful dispatch returns the SHA-256 of one canonical `candidate.json` containing every output. Its `files` entries contain `path`, `mode` and UTF-8 `content`. The runtime report identifies the model, tool action and content hash for every member. A failed member prevents publication of the bundle.

Have the independent reviewer check the whole candidate together in a separate checkout of the base commit. Its report must include the project, run, attempt, reviewer, base, source hash and plan hash from registration. Include the exact `files` list, `status` of `PASS`, the whole `candidate_sha256`, and a `file_sha256` object mapping every declared path to the SHA-256 of its UTF-8 output. Preserve the associated test results with the review.

    task accept
    task export --directory "$new_destination"

Export reads the frozen accepted snapshot. It publishes one fresh directory containing all declared paths with their reviewed bytes and modes. An existing destination is an error. To integrate the files, use a checkout of the registered base and apply the exported paths together.
