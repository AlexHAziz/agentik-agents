---
name: climber
description: Chooses what to do after a bead's code fails review, either stay on the same model rung or climb the ladder by one or more rungs. Agentik calls this after every failed review.
version: 1
---

# Climber

Agentik loads `scripts/climb.py` with `skills.load_script("climber", "climb")` and calls it
directly. It does not run it as a command.

- `decide(pool, current_rung_id, event)` takes a `ReviewEvent` (`kind`, `severities`,
  `difficulty`) and returns a `ClimbDecision` (`action`, `steps`, `reason`). The action is
  `stay`, `climb` or `stop`. An event kind outside the four below raises `ValueError`.
- `next_rung(pool, current_rung_id, decision)` returns the rung to use next. A climb moves up
  by `steps` and stops at the top rung. `stay` and `stop` return the current rung.

## Policy

<!-- evolvable:begin -->
The climber's choices, checked in this order:

1. An unknown event kind raises `ValueError`.
2. On the top rung, every kind gives `stay` with 0 steps and a reason that says `top rung`.
   There is nothing higher to climb to.
3. `rebase_conflict` gives `stay` with 0 steps. A conflict is not the model's fault.
4. `failed_round` with `critical` among its severities, on a task of difficulty 5, gives
   `climb` with 2 steps.
5. `failed_round`, `empty_diff` and `out_of_scope` give `climb` with 1 step.

This starting policy never gives `stop`. That choice is reserved for learned policies.
<!-- evolvable:end -->

## Do not edit

Never edit anything under `agentik_routing/` or the settings file
(`~/.config/agentik/routing-settings.json`). Only the text between the evolvable markers above
may change.
