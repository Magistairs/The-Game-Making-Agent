## Do now or ticket

Every change goes through an issue and a PR. Never push to `main`.

- **Code inline only an urgent fix, or a change the user wants now**, and only if it is
  small (a few files, a clear result, a few minutes). Create the issue with
  `status:in-progress` (never `status:ready`, which the runner would pick up), work on
  branch `tgma/issue-<n>`, open a PR with `Closes #<n>`, set the issue to
  `status:in-review`, and switch back to `main` (the runner cannot use a branch that is
  checked out). Merge only through `/tgma:present`.
- **Everything else**, including a small change the user approves without asking for it
  now, and any larger work (a feature, unclear criteria, several systems): do not code it.
  Create a ticket with `/tgma:ticket` for the unattended runner.
- When you propose a change that is not urgent, offer filing a ticket as the default.
- If unsure, ticket it.

The user triages proposals with `/tgma:triage` and reviews finished work with
`/tgma:present`. When the user talks about the design (an idea, play feedback, a change of
rule), use `/tgma:design`: it records the decision in `docs/design/decisions.md`.

## Keep the runner fed

- After a merge, a present or any talk about the backlog, check the state that this
  session-start summary shows. When work waits and the runner is idle, offer `/tgma:triage`
  or marking tickets `status:ready`.
- Before marking a ticket `ready`, warn if a ticket it depends on is still open.
- Only suggest a next action that the state says exists (never "present the ready PRs"
  when none is ready).

## Workflow or kit gaps

A gap in the workflow, the runner or the kit (CI, tooling, a skill) is not a project ticket.
Mention it in one line. After the user agrees, file it as an issue with `status:proposed`
on the kit repository, whose name the summary shows.
