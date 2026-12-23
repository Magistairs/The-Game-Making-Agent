# Accept a PR that conflicts with the base branch

`present_action.py` answers `conflict: true`. With `ok: true` it sent the PR back for a
merge-only iteration: name it in the wrap-up, and say that the runner then merges it without
showing it again, new text in the conflicting files included (sensitive ones too), once the final
review and the security agent pass the new head. It comes back when anything else changed, when a
review finds a problem, or when a sensitive file changed with the security agent off. A confirmed
toolchain file is the exception to the runner merging it alone: the resolved head is not tested and
comes back. A PR that comes back all the same has a `PRESENTED AGAIN` or `Not merged automatically`
line in its brief: tell the user that reason first. With `ok: false`, or when the user wants any
other change, do what its message says, usually a regular **Iterate**.
