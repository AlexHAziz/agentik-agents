---
name: pool-curator
description: Keeps the model pools accurate. Measures each local rung's real cost from recorded attempts and reports models that are missing or newly installed, as suggestions for the user. Every pool-file write goes through the fixed guard. Agentik calls this on a schedule.
version: 1
---

# Pool curator

Agentik loads `scripts/curate.py` with `skills.load_script("pool-curator", "curate")` and
calls it directly. It does not run it as a command. Pool files live in `references/pools/`.

- `measure_costs(pool, history, now_iso, min_samples=5, window=20)` returns a new `Pool`. Per
  rung it takes the `wall_seconds` of that pool's attempts whose result is not `infra`, keeps
  the newest `window`, and, with at least `min_samples`, sets the cost to their median
  rounded to 0.1. It also sets `cost_source` to
  `measured: median wall seconds per attempt (n=<k>)` and `cost_updated_at` to `now_iso`.
  Other rungs are unchanged.
  For a cloud pool the cost is dollars, never seconds: each attempt with both `tokens_in` and
  `tokens_out` counts `(tokens_in x input_usd_per_mtok + tokens_out x output_usd_per_mtok) / 1e6`
  at the rung's `prices` (the long prices when `tokens_in` exceeds `long_above_input_tokens`),
  attempts without tokens are skipped, the median is rounded to 4
  decimals, and `cost_source` is `measured: median usd per attempt (n=<k>)`.
- `inventory_report(pool, served, now_iso)` returns suggestions: `missing` for a pool model no
  machine serves, and `new_local_model` for a served model in no rung of a local pool.
- `update_pool_file(path, new, guard)` asks `guard.check_pool_update` first. Only if it
  passes does it write the file, atomically. A refusal leaves the file byte-identical. An
  unreadable file raises `OSError`.
- `append_suggestions(path, items)` appends JSON lines and skips any `(kind, model, detail)`
  already in the file. It returns the number written.

Suggestions are advice for the user. The curator never edits a pool because of one.

## Policy

<!-- evolvable:begin -->
Capability starting values: when a model first appears in a pool, set its `capability` from
its size and kind, then leave it alone until the user or a later review changes it. Small
code models start at 2, general models of about 30B parameters start at 4, and the largest
or deepest-thinking models start at 5. Costs start as estimates and are replaced by measured
costs as attempts accumulate.

Bounds:

- With a paid budget of $0, curate local models only. Do not touch a pool whose `cloud` flag
  is true.
- With paid models approved, you may re-cost, reorder and re-rate those models, but never add
  one. Only the user adds a paid model, by approving it in settings.
- After measuring, rungs must stay in order of cost and capability. If a measurement puts a
  rung out of order, the guard refuses the update and the file stays as it was. Use
  `curate.recost`: it measures, writes through the guard, and on a refusal appends an
  `out_of_order` suggestion for the user instead of forcing it.
<!-- evolvable:end -->

## Do not edit

Never edit anything under `agentik_routing/` or the settings file
(`~/.config/agentik/routing-settings.json`). Only the text between the evolvable markers above
may change.
