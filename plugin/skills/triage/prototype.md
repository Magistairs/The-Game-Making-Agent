### Start a prototype

Accepting a `type:prototype` epic creates its long-lived branch from `baseBranch` of
`.tgma/config.json` (default `main`), named by the epic's `Branch: proto/<slug>` line. If
the line is missing or the slug is not lowercase letters, digits and hyphens, fix the
body with the user first.

1. `git ls-remote --exit-code --heads origin proto/<slug>`: if the branch already exists,
   push nothing and ask the user whether to reuse it or pick another slug.
2. `git fetch origin <base>`, then
   `git push origin origin/<base>:refs/heads/proto/<slug>`, which pushes the fetched
   `<base>`, not a possibly stale local one.

This is the only direct push to a prototype branch outside a PR besides the `pr-review` skill
deleting a dropped one, and it only creates the branch: never push commits to it,
never use `--force`, never delete it here. Then set `status:accepted` and comment on the
epic with the branch name. Tell the user that the prototype's children merge automatically
(`autoMerge.prototypes`, except the always presented paths: package and lock files,
`.claude/**`, hooks, workflows, `.tgma/config.json`, and the toolchain files) and that the adopt PR is the human review.
