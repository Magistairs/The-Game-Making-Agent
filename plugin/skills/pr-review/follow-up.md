# Follow-up of an iterated PR

A brief starting with `FOLLOW-UP` is a PR the human sent back with Iterate. Present each
feedback item as done or not done with evidence from the delta, the verdicts
on the current head, the files the runner committed after the review (step 3), any design questions and tuned constant (step 3), and only the sensitive
files changed since the reviewed head (described in plain words, no diff). The verdict question
still names every sensitive file of the PR, the unchanged ones in one group: the script refuses
an **Accept** that leaves one out, and the user would be asked twice. Removed conflict markers
(`-<<<<<<<`) in the delta show how a conflict with the base branch was resolved. Give the full
presentation only on request. On `FOLLOW-UP not possible`, present the
whole PR and say why.
