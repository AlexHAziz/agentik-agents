# Run a project edit on the gaming PC

Run the commands from the local Agentik integration checkout with the gaming PC's Ollama SSH forward active on Mac loopback port 27342. OpenHands sends the selected source and task to the model and writes its proposed edit in an isolated workspace. The operator must control the checkout of Agentik, the private state root and the independent reviewer directory. The adapter supports one tracked TypeScript or TSX file at a full Git commit. It exposes the file and task instructions to the model. The plan and reviews stay with the operator.

Have the independent reviewer supply a plan with the acceptance checks before starting inference. Use one private directory for state and a separate owner-only directory for the reviewer. Choose a fresh path for each review. Keep approval files outside worker mounts. This local workflow authenticates a review through the operator's designated location and filesystem isolation. Protect that directory if other user processes share the same account.

    task() { python3 -I -B release/rig.py project-task --root "$state" --project "$project" --run-id "$run" --attempt-id "$attempt" "$@"; }
    task register --repo "$checkout" --base "$full_commit" --path "$relative_ts_file" --task "$instructions" --plan "$acceptance_plan" --reviewer "$reviewer" --review-file "$approval"
    task dispatch
    task status

Registration opts a new project into managed execution, records the protected Git blob and input hashes, then returns the candidate and metadata paths. To opt in an existing observe-only or rolled-back project, explicitly add --opt-in to register for a fresh run. The supervisor launches one worker per attempt. An identical dispatch returns the existing state. Run task recover after an interrupted supervisor. Examine the recorded output and runtime evidence. Retire a stopped, rejected candidate with task retire and select a new attempt ID for another model run. Preserve earlier reports. An accepted run has one published receipt. Project rollback through release/rig.py fences managed attempts for this project.

The independent reviewer checks the exact candidate in a separate checkout and writes a UTF-8 JSON report to the designated location. Copy the identity fields from registration. The status must be PASS for acceptance. Include the test results and other project evidence as additional fields. The following JSON illustrates the shape.

    {"status":"PASS","reviewer":"checker","project":"engagement-map","run_id":"task1","attempt_id":"try1","base":"<40 hex>","path":"<repo-relative file>","source_sha256":"<64 hex>","plan_sha256":"<64 hex>","candidate_sha256":"<64 hex>"}

Run task accept after the independent review. It checks the installed runtime's local model evidence, candidate bytes, review identity and expected scope. The project verifier checks the content and stores the frozen file before the journal publishes its receipt. Acceptance returns the frozen snapshot and acceptance record paths. An operator may then apply the exact frozen file on the intended project branch.

Use the same state root and project ID with the standard rig.py status, rollback and opt-in operations. After opting back in, select a fresh run ID to register the next code task.
