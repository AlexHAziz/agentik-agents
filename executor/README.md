# Agentik executor

`agentik dispatch` is the executor half of the orchestrator/executor split. A runner (AI2O's,
P3) hands it a batch of beads; it chooses a model for each bead from that bead's own menu, runs
the coder or reviewers, pushes the result, and reports every step as checked protocol events on
stdout. The wire format is in [`routing/PROTOCOL.md`](../routing/PROTOCOL.md).

Agentik never holds an API key. Keyed models (`anthropic`, `openai`) are reached only through
the runner's broker, with a token the runner issues per bead and attempt; Codex runs under the
operator's own sign-in; the git push token is issued per push and lives only in that one
`git push` process.

## Invocation

    executor/agentik dispatch --batch FILE --socket PATH [--config FILE]

- **`--batch`:** the batch file, one `batch` message (PROTOCOL.md).
- **`--socket`:** the runner's Unix socket, for `machine_state`, `credentials` and `budget`.
- **`--config`:** the executor config (below). Without it, `$AGENTIK_EXEC_CONFIG` names the
  file; without either, the built-in defaults apply.

`executor/agentik` is a shell launcher: it runs `python3 -I -B agentik_exec/__main__.py` from
its own (symlink-resolved) directory, and `__main__.py` puts this checkout's `executor/` and
`routing/` directories on `sys.path`. Python 3.9 or later, standard library only.

- **stdout:** protocol event lines only (`started`, `swapped`, `done`, `verdict`, `failed`,
  then `batch_end`).
- **stderr:** a short human log. It never holds a token, and the runner never parses it.
- **Logs:** each coding attempt writes `<log_dir>/<bead>-<attempt>.log` (the agent's output,
  with the broker token redacted, plus push detail on a push failure).

## Exit codes

| code | meaning |
|---|---|
| 0 | `batch_end` was sent; every bead has its terminal event |
| 1 | the dispatcher itself crashed (a bug); no `batch_end` |
| 2 | bad batch file (unreadable, not JSON, or refused by the protocol parser), bad config, or a usage error; nothing on stdout |
| 143 | SIGTERM: running OpenCode, Codex and swap process groups were killed; no `batch_end` (SIGINT does the same and exits 130) |

On any exit but 0 the runner treats every bead without a terminal event as `failed` (`infra`).

## Config keys

A JSON object; unknown keys are refused (exit 2).

| key | default | meaning |
|---|---|---|
| `opencode` | `opencode` | the OpenCode binary |
| `codex` | `codex` | the Codex CLI binary |
| `codex_home` | none | `CODEX_HOME` with the operator's Codex sign-in; without it Codex beads fail |
| `swap` | `{}` | endpoint → argv that loads a model on that local server; `{model}` in an argument is replaced by the model id |
| `lock_dir` | `~/.local/state/agentik/locks` | the host-wide swap lock |
| `log_dir` | `~/.local/state/agentik/logs` | per-attempt logs; agent homes live next to it |

Example:

    {"opencode": "/usr/local/bin/opencode", "codex_home": "~/.codex",
     "swap": {"http://127.0.0.1:8010/v1": ["/usr/local/bin/model-swap", "{model}"]}}

## What a dispatch does

1. Reads `machine_state` once to learn which local model each server has loaded. If the runner
   cannot answer, beads are still grouped by local model so each needs one swap; only the
   preference for the model already loaded is lost.
2. Prepares every bead, at most `parallel` at a time: the worktree must exist and be on the
   bead's branch, and a code or fix bead's `base_sha` must be in the clone, else `failed`
   (`infra`). Code and fix beads are assessed for difficulty by chat on the cheapest menu
   entry, but only if that entry is a local model already loaded or a keyed model (via the
   broker); otherwise, or on any error, the router's fallback rule gives the difficulty. Then the coder or reviewer is chosen; `budget`, `no_model` and
   `give_up` failures are sent here.
3. Runs the prepared beads, at most `parallel` at a time, cloud models first, then the loaded
   local model, then each other local model in turn, so each needs one swap. Within one
   dispatch, two beads never use different models of one local server at the same time.
   - **code and fix:** `started`, load the model (`swapped` if it swapped), the coder
     (OpenCode, or Codex for a `codex` runtime), then the push and `done`. A coder outcome
     other than `ok` is `failed` (`attempt`), or `infra` for `git_config_tampered`; nothing is
     pushed. A coder that creates, moves or deletes any ref outside `refs/heads/factory/` and
     `refs/remotes/` (a scratch branch, a moved `main`, a tag) ends `left_branch`.
   - **review:** load the model, one fresh reviewer per role, one `verdict` per role.
4. Sends `batch_end` (`"<n> beads, <f> failed"`) and exits 0.

A runner link, swap or push failure is `failed` (`infra`); a Codex usage or rate limit is
`failed` (`infra`) with a reason starting `limit:`, which asks the runner to pause that model.
No exception ends the batch early.

## How a runner calls it

1. Create each bead's worktree on `factory/<bead>-<attempt>`, and serve the socket.
2. Write the batch file and start `agentik dispatch --batch … --socket …`.
3. Read stdout line by line with `event_from_line`; answer socket requests: `machine_state`,
   and `credentials` for `model` (broker root and token) or `git_push` (https URL, username,
   short-lived password), per PROTOCOL.md "credentials data".
4. On `done`, check the commit is on the remote branch. To stop early, send SIGTERM.

## Tests

    python3 tests/test_exec_dispatch.py

The `test_exec_*` files drive the executor against fakes only (`tests/fakes/`: a runner
socket, OpenCode, Codex, chat servers, a swap command) and a local bare git remote; they spend
nothing and reach no network.

`AGENTIK_EXEC_ALLOW_LOCAL_PUSH=1` lets the push go to a local path or `file://` URL, because
the tests' remote is a local bare repository. It is for tests only: the launcher and the
executor never set it, and a runner must not.
