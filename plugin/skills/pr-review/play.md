# Play or preview a PR

## Offer and launch (step 4)

Only the human can tell if a change is fun. Offer to play only when the PR changes something
the player can feel (rules, feel, controls, balance or content), from its gameplay label, the
final review's gameplay impact line or the diff; otherwise do not mention it. Say what to try and
that skipping is fine. With sensitive changes, playing needs them accepted first: run nothing
before.

A `feedback:play` PR fixes what the user said after playing: always offer it, before the rest of
the presentation, whatever it changes. Recall their feedback, give the launch command below and
say what to check. Skipping is not fine here: the PR then waits (step 4). A moved head needs a
new replay.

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
`Playtest by the human:` posted before the action. A dull or unclear part the verdict leaves
aside: offer to file it with the `ticket` skill as `status:discuss`.
