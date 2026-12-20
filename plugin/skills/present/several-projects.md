### Several projects

The user must get the first question within seconds, so handle one project at a time:

1. **Counts.** For each project in parallel, run only
   `python3 <kit>/scripts/present_brief.py --project-dir "<project>" --counts`.
   Use these counts only for ordering. Never skip a project on zero counts.
   Show one line per project, with counts only: blocked, PRs to review, to triage, and phase.
   Put the project with the most blocked items first (ties in scope order). Say that the user can change it
   at any time and start the first project without waiting. When a script fails for a
   project, say so on its line and go on with the others.
2. **One project.** Collect it with `--agenda` as in step 1 of [present](SKILL.md), even for
   the first project. Then do steps 2 to 5 for it alone, including the phase offer.
   Counts leave *Merged since* unread. Show it from the agenda. When nothing waits in a project,
   its one line replaces steps 2 to 5, and you go on instead of stopping.
3. **Its wrap-up.** Do step 6 for this project, up to its final summary, then go to the next
   project.
4. **Summary.** After the last project, give the one summary of step 6 for all of them.

Never prefetch another project: run `present_brief.py --pr` or `--issue` and
`read_conversation.py` only for the project at hand, when you reach the item. Never mix two
projects in one question call.
