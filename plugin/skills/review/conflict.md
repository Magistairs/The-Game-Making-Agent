# Accept a PR that conflicts with the base branch

Part of the [review skill](SKILL.md): the step numbers are its own.

- Conflict with the base branch (`conflict: true` with `ok: true`): the script sent the PR
  back for a merge-only iteration (a `Feedback from the human review:` comment, the issue
  back to `status:ready`). Without sensitive changes it also added `merge:auto`, the one
  place where that label is added for you: the runner merges once the conflict is resolved,
  the reviewer approved, `tgma/test` is green, there is no `review:claude-pending` and no
  sensitive or excluded path. With sensitive changes it recorded what the user accepted,
  and the runner merges only if their diff stays identical (*Accepted sensitive changes
  after a merge-only iteration* in `docs/ticket-lifecycle.md`). With `ok: false` (an
  issue with `merge:present`, or a diff it cannot fingerprint), or when the user wants any
  other change, it is a regular **Iterate**. Say in the wrap-up which PRs went back for a
  conflict-merge iteration.
