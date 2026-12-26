# Play or preview a PR

## Offer and launch (step 4)
Before requesting approval check for a missing scaffold. If the configured build
cannot run until it lands, explain that the PR is untested. Offer to wait for it or
let the human explicitly merge this PR without the check on GitHub. Never infer consent.

Before asking for a replay, read the ticket and PR comments for a human play report,
including one recorded on their behalf in another session. Use the commit it names
or establish which version they played from the comments and commit history.

Compare the game at that commit with the current head. Reuse the report if the player
would experience the same game, including after conflict resolution or mechanical edits
that preserve behavior. Cite the report and say what changed since the playtest.
A clean base merge is still worth checking for changes the player can notice.
Ask to replay only when the game changes in a way the player can notice. If the
effect is unclear, inspect the diff and available test evidence before deciding.

Only the human can tell if a change is fun. Offer to play only when the PR changes something
the player can feel (rules, feel, controls, balance or content), from its gameplay label, the
final review's gameplay impact line or the diff; otherwise do not mention it. Say what to try and
that skipping is fine. With sensitive changes, playing needs them accepted first: run nothing
before.

For `feedback:play`, recall the feedback and offer the launch before presenting when
the fix still needs its first playtest or later changes have affected the game. Otherwise
reuse the existing report and go to the verdict.

Before a verdict on a change to the core gameplay loop, player movement or level
layout, recommend playing. Do this for `play:recommended` and when the diff or review
shows that impact without the label. Name the open tickets that build on the change
from the brief. Offer acceptance based on captures when the user prefers it.
If a previous play report covers the version and later revisions preserve what the
player experiences, cite that report and go to the verdict.

Launch it yourself, only with `preview_pr.py`, from the main checkout:
`python3 <kit>/scripts/preview_pr.py --pr <pr> --head <head from step 2> --project-dir "<project>"`.
First run it with `--print`, show every command it lists verbatim, say that the PR's code
will be installed, built and run on their PC, and start only after their explicit yes. Add
`--allow-sensitive` only after the user accepted the sensitive changes in this session.

If it finds no launch command, write the main checkout's README start command (never one the
PR wrote) to `.tgma/state/previews/start-command.txt` with your file tool and pass it as
`--command-file`, after running `sensitive_changes.py` with the same `--command-file` and
getting acceptance for any file it adds. Open a printed URL in a visible browser tab (a
hidden one pauses the game). `--expose` (phone, VM: the preview
server has no authentication and belongs on a trusted network only) only when the user asks. Run it with `--stop` once the verdict is recorded. If the head
moved, start again from step 2. If it refuses or fails otherwise, say why and give the *How
to try it* steps, except for a fork or an untrusted author.

If the user played, ask at most one open question (what they tried, what felt good or dull)
and keep the answer. When the project has files in `.tgma/state/balance/`, run the brief of step 2
again before `--stop` and give its `Balance changed by this PR` lines, if any: the preview may
have measured new numbers.

## Record the playtest (step 5)

Put their answer in the Iterate feedback, else in an issue comment starting
`Playtest by the human:` posted before the action. Record the commit actually played.
A dull or unclear part the verdict leaves
aside: offer to file it with the `ticket` skill as `status:discuss`.
