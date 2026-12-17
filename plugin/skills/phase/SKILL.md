---
name: phase
description: Use when the user says a milestone is done, or wants to change the project phase. Summarises the phase, has the human play the milestone, asks stay, next phase or skip an optional one, and records the choice in a PR.
argument-hint: "[phase]"
---

# Phase change

Moving to the next phase is the human's decision. The agents never do it. Talk to the user
in the language they write in, question, option labels and descriptions
included. Write the PR and issues in `documentLanguage` from `.tgma/config.json`
(default: English). The phases, in order (the improver, designer and security agents run in
every phase):

| Phase | Goal | Other agents and documents |
|---|---|---|
| `define` | idea, core loop, audience, market, platform, tech | none: onboarding and the designer |
| `prototype` | the core mechanics only, to prove the fun | playtester; no docs beyond the design doc |
| `production` | the game as defined | playtester, gardener, marketing (pitch and captures only) |
| `expansion` | optional: polish and extra features before release | playtester, gardener |
| `release` | versioned builds, distribution, marketing | playtester, gardener, marketing (user guide, press kit, store text) |
| `live` | optional: versions, patches, changelogs, devlogs, player feedback (one-shot games skip it) | playtester, gardener, marketing |

When `distribution` in `.tgma/config.json` is `["none"]` (never published), the marketing
agent never runs: never name it, in the summary or in step 6.

## When

- The `present` skill offers it when a milestone is reached or waits for the owner to play it
  (its *Milestone to play* and *Phase change* items).
- The user can also run `/tgma:phase` at any time.

## Steps

1. **Read** `phase` in `.tgma/config.json` (missing means `production`), the design docs'
   current milestone, and the closed epics and merged PRs since the last phase change
   (`gh issue list --state closed`, `gh pr list --state merged`).
2. **Summarise the phase** in a few lines: its goal (the table above), what was built, what
   is open, and what the next phase changes (which agents run, which documents are worth
   writing).
3. **Have the human play the milestone**: the agents' gate is not the last word. Skip this
   when the design docs name no milestone epic, or say `to be proposed`, unless `present`
   named an epic to play. From a checkout of
   the up-to-date base branch, after `toolchain.install` and `.build` when set, run
   `toolchain.serve` when set (in the background: give its URL and stop it once they
   answered), else `toolchain.headless` when set: report its result, and for them to play,
   give the `toolchain.play` command. When `toolchain.play` and `toolchain.serve` are both
   null, give the launch command of the README (if it has none, find it in the project's
   scripts), and do not move the phase until the human says they have run it once.
   When the design doc has `Telemetry events`, start it with `TGMA_TELEMETRY_DIR` set to the absolute path of
   `.tgma/state/telemetry` in the main checkout, so that their session is recorded. Once they
   have played, compare the new file in its `sessions/` with the criteria, or say that nothing
   was recorded (a release build records nothing). Show the epic's
   `## Exit criteria`, ask them to play, then ask, with the tool of step 4, whether it is
   met: **Met** or **Not met** (what is missing or wrong).
   A criterion only the owner can check (how it feels, a real device) is a human one:
   `- [ ] (human) <criterion>`. The gate closes the epic only once they are all checked, so
   add a missing `(human)` tag to such a criterion, and change nothing else in the epic's body
   than these tags and the boxes below (write the whole body to a temporary file, then
   `gh issue edit <epic> --body-file <file>`).
   On **Met**, check the box of every human criterion. When the epic is open with
   `needs:human` (its gate passed), then remove that label and close it
   (`gh issue close <epic> --reason completed`). An open epic without the label is not through
   its gate: leave it open, the gate closes it.
   On **Not met**, uncheck the human criteria that are not met, and file each of their points
   with the [ticket](../ticket/SKILL.md) skill,
   its body starting with the line `Part of #<epic>.`. Then, after the children exist,
   reopen the epic when it is closed (`gh issue reopen <epic>`), remove `needs:human` and make
   `status:accepted` its only status label, so that the gate runs again once they are closed.
   Stop there: no phase choice.
4. **Ask** with your interactive multiple-choice tool (`AskUserQuestion` in Claude Code,
   `ask_question` in Antigravity; otherwise plain text), recommendation first:
   - **Stay** in the current phase (a new milestone of the same phase);
   - **Next phase**, named;
   - **Skip** an optional phase (`expansion`, `live`) and go to the one after it. Offer
     it only when the next phase is optional. `release` is never skipped.
   Moving back is not offered here: the human edits `phase` by hand.
   **Release telemetry.** When the chosen move leaves `production` (to `expansion` or
   `release`, skipping included) and the design doc game section has no `Release telemetry:`
   line, ask once, in the same question round, recommendation first: **Yes** or **No**.
   Explain: it reuses the `Telemetry events`, is opt-out and strictly anonymous (no
   persistent identifier on the device, no IP kept, no account link, aggregate gameplay
   events only), works offline, and the human creates and pays any account. Never offer it
   for a *stay*, nor when the line exists. On yes, tell the user to run `/tgma:tech
   telemetry` after the PR. Never create an account or file the tickets here.
5. **Record** the choice through a PR, never a direct push. Create a branch
   `phase/<new-phase>` from the base branch, in a worktree if the current one has other
   changes, then:
   - set `phase` in `.tgma/config.json` to the chosen value (leave it as is on *stay*);
   - in the design doc that holds the milestones (add the line under `docs/design/` if
     none has one), replace the current milestone line by
     `Current milestone: to be proposed for phase <phase>`, so that the designer proposes
     the next milestone. When the user accepts its epic, `/tgma:triage` files the ticket that
     replaces this marker with the real milestone. Whenever the milestone is written in the design docs, keep its
     `## Exit criteria` section (copied from the epic) and never drop or reword it;
   - when release telemetry was asked, add `Release telemetry: yes` or
     `Release telemetry: no` to `docs/design/game.md`;
   - commit, push the branch and open the PR with `gh pr create`, titled
     `Phase: <old> to <new>` (or `Phase: stay in <phase>, next milestone`), with the
     summary and the human's choice in the body. Change nothing else outside `docs/`, nor
     another key of the config: the `pr-review` skill, through which the human merges it,
     refuses such a phase PR.
6. **Tell the user** the PR number, and that the designer will propose the next milestone
   once it is merged. When the new phase is one where the marketing agent is active
   (`production`, `release`, `live`) and `distribution` is not `["none"]`, the runner also
   starts it once, after the merge: you start nothing.
