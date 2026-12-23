# Iterate on a PR that waits for another PR or issue

The user's feedback only makes sense once another PR or issue is merged ("after #N is merged,
rewrite these notes"). Before you record the **Iterate** (step 5, a batch included), make the PR's own
issue depend on it: the runner then holds the iteration until the dependency closes.

1. **Find the issue to wait for.** For a PR, take the issue it closes: `<n>` when its branch is
   `tgma/issue-<n>`, else `closingIssuesReferences`
   (`gh pr view <N> --json state,headRefName,closingIssuesReferences`). A PR that closes no
   issue is named by its own number. For another repository, write `owner/repo#<n>`.
2. **Add no line** when the dependency is already merged or closed, or when the PR under review
   closes that issue itself. When that issue already depends on this PR's issue, the two would
   wait for each other: tell the user, and ask which one goes first.
3. **Edit the body of the PR's issue** (not of the PR). Take the body from
   `python3 <kit>/scripts/read_conversation.py --project-dir "<project>" --number <issue>`,
   without the title, state and comments it prints around it. Add `Depends on #<n>.`, in English,
   one line per dependency, at the top (in a child, right after its `Part of` and `Base:`
   lines), unless it is there already. Change nothing else: write the whole new body to a
   temporary UTF-8 file, then `gh issue edit <issue> --body-file <file>`. If the edit fails, do not
   record the verdict: the iteration would start at once.
4. **Record the Iterate**, then name the PR and what it waits for in the wrap-up.
