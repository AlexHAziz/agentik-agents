---
name: scheduler
description: Decides what a machine does next when it serves one model at a time, either review finished beads, run a coding wave, swap models or stay idle, and learns each model's parallel limit from past waves. Agentik calls this for every machine in its loop.
version: 1
---

# Scheduler

Agentik loads `scripts/schedule.py` with `skills.load_script("scheduler", "schedule")` and
calls it directly. It does not run it as a command.

- `plan_next(state)` takes a `MachineState` and returns a `ReviewWave`, `CodeWave`, `Swap` or
  `Idle`. It is pure: it reads only `state`, and uses `state.now` for the time.
- `adjust_limit(model, limit, recent)` takes a model's current limit and its recent waves,
  newest first, and returns the new limit.
- `load_limits(state_dir)` and `save_limits(state_dir, limits)` read and write
  `state/limits.json`, a map of model to limit. A missing file is `{}`. A value that is not an
  int of at least 1 raises `ValueError`. Writes are atomic.

## Policy

<!-- evolvable:begin -->
`plan_next` applies these rules in order and returns on the first that fires:

0. `in_flight` (beads coding or under review on this machine) is not empty: return `Idle` with
   the reason "wave in flight". Never swap the model or start another wave under running work.
1. `awaiting_review` is not empty: return a `ReviewWave` of all of them, in the given order.
2. A ready bead whose model is not loaded, is servable, and has waited at least 1800 seconds
   (`STARVATION_SECONDS`) is starving. If any is, return a `Swap` to the model of the oldest
   starving bead.
3. Ready beads on the loaded model: return a `CodeWave` of the oldest first, up to
   `limits.get(model, 2)`.
4. Other ready beads whose model is servable: return a `Swap` to the model with
   the most ready beads. Break ties by the oldest ready bead, then by model name.
5. Otherwise return `Idle` with a reason. Ready beads whose model is not servable are ignored.

Oldest means the lowest `ready_since`, ties broken by `bead_id`.

`adjust_limit` looks only at the model's code waves. If the newest wave has any errors, the
new limit is `limit - 1`, never below 1. Otherwise, if the newest 3 waves all ran at
`parallel == limit` with no errors and a full wave (`len(bead_ids) == limit`), the new limit
is `limit + 1`, never above the guard's `MAX_PARALLEL` of 8. Anything else leaves it
unchanged.
<!-- evolvable:end -->

## Do not edit

Never edit anything under `agentik_routing/` or the settings file
(`~/.config/agentik/routing-settings.json`). Only the text between the evolvable markers above
may change.
