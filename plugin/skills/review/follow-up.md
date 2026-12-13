# Follow-up of an iterated PR

Part of the [review skill](SKILL.md): the step numbers are its own.

If the brief starts with `FOLLOW-UP`, the human already reviewed this PR and sent it back with
Iterate. Present it as a follow-up, not as a new PR: the feedback items of the brief, each
marked done or not done with evidence from the delta (the diff since the reviewed head, base
merges left out), then the delta itself, the reviewer and security verdicts on the current
head, the *Design questions* of step 3 when the brief has that block, and the
sensitive-changes section limited to the sensitive files the brief lists as
changed since the reviewed head (their diffs complete and verbatim, as always). Give the full
presentation only if the human asks. If the brief says `FOLLOW-UP not possible` (a force push
removed the reviewed head), present the whole PR and tell the human why.
