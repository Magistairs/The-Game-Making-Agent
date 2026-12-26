## Update the installed plugin

The runner never updates the tgma plugin by itself. For each project in scope, after its last
item (or right away when nothing waits in it), use its pack's `Plugin update:` line.
Only if absent from the complete pack, run:
`python3 <kit>/scripts/runner_plugin_update.py --project-dir "<project>" --check`

- `Nothing to update: ...`: say nothing and go on.
- `Newer release: <old> -> <new>`: ask one question, as
  [question-rules.md](../../config/question-rules.md) says: **Update now** (recommended) or
  **Later**. Say in it which project and versions it is about, that the update moves the plugin,
  the runner's schedule and the tray to the new release, which then runs unattended, and that a
  runner pass in progress is not disturbed.
- `Unfinished update: <old> -> <new>`: ask the same question, and say that an earlier update
  stopped midway and that this finishes it.
- An error: report it in one line and go on. Never retry in a loop.

Only on **Update now**, run the same command without `--check`, with a timeout of 10 minutes, and
report the line it prints. When it fails, say what failed and that the next call finishes the
update. This session keeps the skills it loaded: a new session uses the new release.
