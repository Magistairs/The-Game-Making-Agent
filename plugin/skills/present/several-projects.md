### Several projects

The pass works on one snapshot, taken by one call at its start, and handles one project at a
time:

1. **Snapshot.** Run once, in place of any call per project or per PR:
   `python3 <kit>/scripts/present_pack.py --projects "<project>" "<project>" ...` (every folder
   of the session scope). It fetches the projects in parallel and prints a short list, then per
   project its runner health, its whole agenda and, for each PR to review marked `decide now`, its brief (with the
   runner's stored presentation) and its sensitive changes report, which ends with the
   `Confirm list:` line. Never write a script to find more items. Show the short list in short:
   one line per project, with counts only, in its order (the project with the most blocked
   items first). Say that the user can change it at any time and start the first project
   without waiting. Name each failed project with its error and go on with the others. The
   output is bounded for all projects together: the parts cut by its `Cut:` line are whole in
   the files it names, so read a project's rest there when you reach it, and run
   `sensitive_changes.py --pr` in its project for each PR its `Not recorded as shown` line
   names before its question.
2. **One project.** Take its items from its part of the snapshot (no `present_brief.py` or
   `runner_health.py` call: the snapshot did both) and do steps 2 to 5 for it alone, including
   the phase offer. When the snapshot is more than 30 minutes old, first run
   `gh pr list --state open --limit 1000 --json number` once in the project's folder (this is
   no second snapshot): ask nothing about a PR it no longer lists, another session or the
   runner took it, and say so in one line. A project with nothing waiting keeps its one line of the list. When that
   line ends with `To show:`, show only what it names from its part (*Merged since*, then mark
   it seen; the criteria table; the `Repository name:` line; the `Milestone in gate:` line), as
   the rules above say. Otherwise go on. Even then, do the *Plugin update* of step 6 for it.
3. **Its wrap-up.** Do step 6 for this project, except its summary, then go to
   the next project.
4. **Summary.** Right after the last project, give the one summary of step 6 for all of them.

Never prefetch another project beyond the snapshot: run `present_brief.py --pr` or `--issue`
and `read_conversation.py` only for the project at hand, when you reach the item. Never mix two
projects in one question call.
