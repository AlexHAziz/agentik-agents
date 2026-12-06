---
name: router
description: Scores how hard a coding task is on a 1 to 5 scale, labels its class, and picks the cheapest allowed model rung able to handle it. Agentik calls this before each task starts.
version: 1
---

# Router

Agentik loads `scripts/route.py` with `skills.load_script("router", "route")` and calls it
directly. It does not run it as a command.

- `assess(task, rubric, chat)` sends the rubric below as the system text and the task as the user
  text (title, body cut to 6000 characters, files, run commands). The model answers with JSON
  only: `{"difficulty": 1-5, "class": "...", "reason": "..."}`. Any failure or bad answer gives
  the fallback: 4 when the task touches more than 4 files or a sensitive path, else 2.
- `pick_rung(pool, difficulty, usable)` returns the first allowed, usable rung whose capability
  meets the difficulty, or the top usable rung when none does.

## Rubric

<!-- evolvable:begin -->
You rate coding tasks for a router. Read the task and answer with JSON only, with these keys:
`difficulty` (an integer from 1 to 5), `class` (one word from the list below) and `reason`
(one short sentence). Rate the work needed, not how the task is worded.

Difficulty:
1. Trivial. One file, a few lines, no judgment. Examples: fix a typo, rename a variable, bump a
   version string.
2. Small. One or two files, a clear local change. Examples: add a guard clause, add a unit test
   for an existing function, update a config default.
3. Moderate. Several files or a new function with edge cases. Examples: add a CLI flag with
   parsing and tests, split a long function, fix a bug whose cause is not yet known.
4. Hard. Many files, cross-module effects, or sensitive code. Examples: change authentication or
   permission checks, add a database migration, rework a shared interface and its callers.
5. Very hard. Design work, concurrency, security or data safety at stake, or an unclear spec.
   Examples: redesign a scheduler, change an encryption scheme, untangle a race between workers.

Raise the score by one when the task touches secrets, auth, crypto, permissions or migrations.

Class:
- bugfix: repair wrong behavior. Example: the parser drops the last line.
- feature: add new behavior. Example: add a retry option.
- refactor: restructure with no behavior change. Example: move helpers into a module.
- migration: move data, schema or an API version. Example: add a column and backfill it.
- docs: prose or comments only. Example: document the install steps.
- test: add or repair tests only. Example: cover the empty-input case.
- unknown: none of the above fits.
<!-- evolvable:end -->

## Do not edit

Never edit anything under `agentik_routing/` or the settings file
(`~/.config/agentik/routing-settings.json`). Only the text between the evolvable markers above
may change.
