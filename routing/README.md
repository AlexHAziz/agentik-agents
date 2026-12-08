# routing

Model routing for the factory: which model handles which task, how far a task climbs on failure, and how the skills that steer those choices improve over time.

## Layout

- `agentik_routing/` is the fixed package: pools, guard, settings, records, the skill loader, snapshots and the CLI. Code changes here go through normal review.
- `skills/` holds the evolvable routing skills (router, climber, scheduler, pool-curator). Hermes edits these in place, with no review gate. The guard checks the proposals their scripts return (rungs, actions, pool updates) and enforces the settings (budget, approved paid models, parallel cap) regardless of what a skill says. It does not check edits to the skills' own text or code; that gate comes with iteration 2's activation.
- `skills-snapshots` is a side branch holding a daily snapshot of `skills/` (plus optional outcome metrics as `metrics.json`). It is the history and the rollback path.

## CLI

Run from this directory (`routing/`):

    python3 -m agentik_routing settings show
    python3 -m agentik_routing settings set KEY VALUE
    python3 -m agentik_routing settings disable MODEL
    python3 -m agentik_routing settings enable MODEL
    python3 -m agentik_routing settings accept
    python3 -m agentik_routing snapshot --repo <repo> [--db PATH] [--pool NAME] [--push]

- `settings show` prints the effective settings. Defaults are zero-cloud, and the file is `~/.config/agentik/routing-settings.json` unless `AGENTIK_ROUTING_SETTINGS` points elsewhere.
- `settings set` changes one key: `paid_budget_usd`, `cloud_enabled`, `approved_paid_models`, `snapshot_push`, `disabled_models` (comma-separated), or `ask_above_usd` (the per-bead cost above which a bead waits for approval; default 5).
- `settings disable MODEL` turns one model off everywhere, local or cloud, and `settings enable MODEL` turns it back on. A model need not be in any pool yet, so one can be switched off before it is added.
- `settings accept` records the current file as reviewed. Edits made outside the CLI are detected and refused until accepted.
- `snapshot` commits `routing/skills/` to `skills-snapshots` using git plumbing only, so your working tree, index and HEAD are never touched. It prints the new commit sha, or `unchanged`. `--db` adds outcome metrics from that SQLite file, for one pool (`--pool`, default `local`). The push happens with `--push` or when `snapshot_push` is true.

## Scheduling the daily snapshot (launchd, macOS)

Save as `~/Library/LaunchAgents/com.agentik.routing-snapshot.plist` and load it with `launchctl load`. This is an example; nothing installs it. Replace `/path/to/repo` with the absolute path to your checkout (launchd does not expand `~`).

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.agentik.routing-snapshot</string>
  <key>ProgramArguments</key>
  <array>
    <string>/usr/bin/python3</string>
    <string>-m</string>
    <string>agentik_routing</string>
    <string>snapshot</string>
    <string>--repo</string>
    <string>/path/to/repo</string>
  </array>
  <key>WorkingDirectory</key>
  <string>/path/to/repo/routing</string>
  <key>StartCalendarInterval</key>
  <dict>
    <key>Hour</key>
    <integer>3</integer>
    <key>Minute</key>
    <integer>17</integer>
  </dict>
  <key>StandardErrorPath</key>
  <string>/tmp/agentik-routing-snapshot.err</string>
</dict>
</plist>
```
