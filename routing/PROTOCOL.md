# Handoff protocol, version 1

This is how the orchestrator (AI2O's runner) and the executor (Agentik) talk. The runner decides
which beads run and when, and it holds the keys, the budget and bead state. Agentik picks models
from the menu each bead carries, runs coders and reviewers, pushes, and reports back.

`agentik_routing/protocol.py` is the reference implementation. Its parsers are strict:
- an unknown key, a wrong type, an out-of-range value or a missing `protocol` raises
  `ProtocolError`, and so does anything else a hostile line trips (huge numbers, deep nesting,
  odd types): nothing else ever escapes a parser;
- nothing is half-parsed;
- each side refuses to emit a message the other side would refuse.

## Invocation

    agentik dispatch --batch <file> --socket <path> [--config <file>]

- **`--batch`:** a JSON file holding one `batch` message, written by the runner.
- **`--socket`:** a Unix socket served by the runner, readable only by the operator's user.
  Agentik sends one request line and reads one response line.
- **`--config`:** optional executor settings (tool paths, swap commands, state directories);
  see `executor/README.md`.
- **stdout:** events, one JSON line each, in the order they happen.
- **stderr:** free text for logs. The runner never parses it.
- **Exit code:**
  - 0 means `batch_end` was sent.
  - 2 means the batch file or the config was refused; nothing was written to stdout.
  - 143 means Agentik was stopped by SIGTERM: it killed its coders and sent no `batch_end`.
  - Any other exit makes the runner treat every bead without a terminal event (`done`, `failed`,
    or a verdict for each review role) as `failed` with kind `infra`.

Every message is one JSON object on one line, with `"protocol": 1` and a `"type"`. Lines are
written with sorted keys and no spaces.

## batch (runner → Agentik)

| field | value |
|---|---|
| `batch_id`, `project` | non-empty strings |
| `repo` | `{"path": <absolute>, "remote": <name>, "base": <branch>}`; the remote and base start with a letter, digit or `_` and contain no `..` |
| `beads` | non-empty list of beads (below) |
| `remaining_usd` | the month's remaining paid budget; `null` only when no menu holds an `anthropic` or `openai` model |
| `parallel` | how many beads Agentik may run at once, 1 to 8 |

Each bead:

| field | value |
|---|---|
| `id` | letters, digits, `.`, `_`, `-`; starts with a letter, digit or `_`; no `..` (the same rule applies wherever a bead id appears) |
| `attempt` | integer ≥ 1 |
| `kind` | `code`, `review` or `fix` |
| `task` | the task text |
| `context` | a JSON object: plan excerpt, files, findings to fix, and so on |
| `worktree` | `{"path": <absolute>, "branch": "factory/<id>-<attempt>"}`, created by the runner |
| `menu` | the models this bead may use (below), cheapest first; no rung or model twice |
| `bead_cap_usd` | the most this bead may spend; `null` only when its menu holds no `anthropic` or `openai` model |
| `prior` | `[{"model", "outcome"}]`: earlier attempts, oldest first; `outcome` is one of `done`, `failed_round`, `interrupted` (below) |
| `review` | review beads only: `{"commit": <40 hex>, "roles": ["correctness", "design"]}` |

### Prior outcomes

- **`done`:** the attempt's work was accepted (merged).
- **`failed_round`:** the attempt used a review round. Either it failed itself, or the work it pushed failed review.
- **`interrupted`:** it ended without using a round after its model started (runner restart, infra, budget).
- **Learning results:** `done` maps to `accepted`; `failed_round` maps to `failed_round` or `synthetic`; `interrupted` maps to `infra`.

Any other value is refused at `beads.<i>.prior.<j>.outcome`. Only `failed_round` entries count toward Agentik giving up on the strongest model.

Each menu entry:

| field | value |
|---|---|
| `rung_id`, `model` | strings |
| `provider` | `local`, `anthropic`, `openai` or `codex` |
| `runtime` | `opencode`, `claude-code` or `codex` |
| `effort` | `{"max_output_tokens", "thinking"}` for opencode, `{"reasoning"}` for codex, `{"level"}` for claude-code |
| `capability` | 1 to 5 |
| `cost` | per attempt, in the pool's unit |
| `prices` | `{"input_usd_per_mtok", "output_usd_per_mtok"}`, or `null` |
| `endpoint` | the model server's URL for local models, or `null` |

A menu entry obeys the same rules as the pool rung it came from (effort keys per runtime, provider and runtime pairing, prices only and always for `anthropic` and `openai`).

Agentik must use only models in the bead's menu. If the model it picks costs more than
`bead_cap_usd`, it sends `failed` with kind `budget` instead of picking a cheaper one. The runner
then asks the operator.

Example:

    {"batch_id":"batch-1","beads":[{"attempt":1,"bead_cap_usd":5.0,"context":{},"id":"bd-1","kind":"code","menu":[...],"prior":[],"task":"Add a greeting","worktree":{"branch":"factory/bd-1-1","path":"/srv/state/scratch/worktrees/bd-1-1"}}],"parallel":1,"project":"scratch","protocol":1,"remaining_usd":112.4,"repo":{"base":"main","path":"/srv/repos/scratch","remote":"origin"},"type":"batch"}

## Events (Agentik → runner, stdout)

| type | fields | meaning |
|---|---|---|
| `started` | `bead`, `attempt`, `model`, `difficulty` (1–5), `rung` | work on a bead began with this model |
| `swapped` | `endpoint`, `from` (or `null`), `to`, `seconds` | Agentik loaded another model on a local server |
| `done` | `bead`, `attempt`, `model`, `branch`, `commit` (40 hex), `remote` | pushed; the runner verifies the commit is on the remote branch |
| `verdict` | `bead`, `role`, `model`, `verdict` (`pass`/`fail`), `findings` | one reviewer's result |
| `failed` | `bead`, `attempt`, `kind`, `reason` | `attempt`, `infra`, `budget`, `no_model` or `give_up` |
| `batch_end` | `summary` | the last line |

- **Finding:** `{"severity": "critical"|"important"|"minor", "file": <path or "">, "line": <int ≥ 1 or null>, "message"}`.
- **Branch names:** `done.branch` must be `factory/<bead>-<attempt>` for the same bead and attempt.
- **Remote:** `done.remote` follows the same rule as `repo.remote`. The runner also requires it to equal the batch's `repo.remote`, and passes every git argument after `--`.

Examples:

    {"attempt":1,"bead":"bd-1","difficulty":2,"model":"claude-haiku-5-5","protocol":1,"rung":"haiku","type":"started"}
    {"attempt":1,"bead":"bd-1","branch":"factory/bd-1-1","commit":"<40 hex>","model":"claude-haiku-5-5","protocol":1,"remote":"origin","type":"done"}
    {"attempt":1,"bead":"bd-1","kind":"give_up","protocol":1,"reason":"climber stopped","type":"failed"}

## Socket (Agentik → runner)

| request | fields | response `data` |
|---|---|---|
| `machine_state` | none | `servers`: endpoint, loaded models, up; `hosts`: host name, CPUs, 1-minute load, total and free memory, GPU |
| `credentials` | `bead`, `attempt`, `need` (`model` or `git_push`) | for `model`, the broker URL and a token scoped to this bead, attempt and menu; for `git_push`, short-lived push access |
| `budget` | `bead` | the month's remaining budget and the bead's remaining cap |

### machine_state data

    {"servers": [{"endpoint": "http://127.0.0.1:8010/v1", "loaded": ["qwen3-coder"], "up": true}],
     "hosts": [{"host": "studio", "cpus": 24, "load1": 0.4, "mem_total_bytes": 137438953472,
                "mem_free_bytes": 12582912000, "gpu": null}]}

A model counts as loaded when it is in `loaded` of the server whose `endpoint` equals the menu
entry's `endpoint` and that server's `up` is true. A `hosts` value the OS doesn't report is
`null`. Agentik reads only `servers`; `hosts` is advisory.

### credentials data

For `"need": "model"`, the broker root (no `/v1`; Agentik appends `/v1` itself) and a token
scoped to this bead, attempt and menu:

    {"base_url": "http://127.0.0.1:47001", "token": "<per-attempt broker token>"}

For `"need": "git_push"`, short-lived push access for the bead's branch. `url` is a plain
`https://` URL without userinfo; the username and password reach only the one `git push`
process, through a throwaway askpass helper:

    {"url": "https://git.example.invalid/owner/repo.git", "username": "x-access-token",
     "password": "<short-lived push token>"}

Agentik asks for model credentials only for `anthropic` and `openai` entries (never for Codex,
which runs under the operator's own sign-in) and never holds an API key itself. A token never
appears in an event, a log line, a file in the worktree, or a coder's environment other than
the broker token in OpenCode's inline config.

Every response is `{"type": "response", "ok": true|false, "data": {...}, "error": null|<text>}`.
`error` is `null` exactly when `ok` is true. The runner refuses requests for a bead or attempt
that isn't in a live batch.

## Context keys

The runner fills each bead's `context` object. Agentik reads these keys:

- code and fix beads: `files` (list of allowed paths), `run` (list of check commands), `plan_excerpt` (str), `base_sha` (40 hex);
- fix beads also: `findings` (list of Finding objects);
- review beads: `base_sha`, `files`, `run`.
