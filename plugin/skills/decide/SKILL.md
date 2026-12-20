---
name: decide
description: Use when the user makes or changes a design decision (idea, play feedback, pivot, theme, style, rule). Gives an opinion, records it in docs/design/decisions.md, updates the design docs by PR, proposes tickets or a prototype. Use available specialist skills for how-to questions.
argument-hint: "[topic]"
---

# Design talk

Turn what the user says about the design into a recorded decision, updated design docs and
tickets, so that they never have to restate a design rule. Talk to the
user in the language they write in, question, option labels and descriptions
included. Write the docs and issues in `documentLanguage` from `.tgma/config.json` (default:
English). For a `tool`, read "player" as "user".

## Steps

1. **Read first.** Run `git fetch`: when the local base branch is behind, read the docs and
   the code from `origin/<base>`, and say that the user may have played an older build. Read
   `.tgma/config.json` and every doc in `docs/design/`, especially `game.md` (or
   `product.md`) and `decisions.md` if it exists.
2. **Restate, then check.** Write the user's input back in your own words, as a short list,
   and change nothing before they confirm or correct it. One exception: a `status:ready`
   ticket that the talk may make wrong goes to `status:accepted` at once, so that the runner
   does not start it meanwhile. Say so, and set it back to `ready` at the end if it still
   holds. Leave a ticket in progress alone. When the input seems to contradict a current
   rule, first check that you read the rule the way the user means it, and ask if unsure: a
   rule the user explains again is a misreading of yours.
3. **Give an honest opinion.** For each point: pros, cons, and a better option if one
   exists (scope, cost, fit with the final scope and the milestone, what it replaces). Be
   critical and say what the user forgot. Challenge the metric, threshold or rule that will
   judge the decision too, before recording it: what it really measures, what it misses,
   what following it to the letter would produce, and whether the player controls it. Ask
   with `AskUserQuestion` (or `ask_question` in Antigravity) only what changes the result.
   The user decides. When the point is a size, a layout or a feel, offer a quick sketch before
   recording: simple shapes in a throwaway page outside the code, with the values to compare as
   live settings. Sizes are judged in it at full size, never on a shrunken comparison picture.
4. **Record the decision**, once the user agrees. Append one entry per decision to
   `docs/design/decisions.md` (create it with a `# Design decisions` title if missing; never
   rewrite or delete an old entry):

   ```markdown
   ## <YYYY-MM-DD> <short decision>
   - **Decision:** <what is now true>
   - **Why:** <the user's reason>
   - **Replaces:** <the rule or decision it replaces, or "nothing">
   - **Refused:** <options the user rejected, so they are never proposed again, or "nothing">
   ```

   A decision that replaces an older one is a new entry, and says which one it replaces.

   **Check older entries first.** Before writing, grep `decisions.md` for the mechanic's
   terms and constants. Name in **Replaces:** every older entry the new one changes. When it
   brings back something an older entry removed or refused, ask the user first, quoting that
   entry, and record it only if they confirm.
5. **Update the docs through a PR.** Edit `docs/design/game.md` (or `product.md`) so that it
   never contradicts `decisions.md`: change the rule, keep the structure. Create the issue,
   then work in a separate worktree on branch `tgma/design-<slug>` and open a PR (the user wants the
   decision recorded now, so do these few doc files in this session). Never push to `main`.
   Merge only through `/tgma:present`.

   When the decision renames the game, set `repoName` in `.tgma/onboarding.json`, when that
   file exists, to the new name in kebab-case (`sky-hopper`) in the same PR: `/tgma:present`
   then shows the gap until it is closed. If the repository name in `git remote get-url origin`
   differs, give the owner, in your last message and in the PR description,
   `gh repo rename <new> -R <owner>/<old>` then `git remote set-url origin <new url>` (without
   any credentials). Never run them: renaming the repository is the owner's.
6. **Follow the backlog.** Search the open issues for the decision's keywords
   (`gh issue list --state open --search "<keywords>"`). Close each one the decision settles
   with a comment that links the entry in `decisions.md`. List the ones it makes obsolete
   (assumed plan, labels) in the PR description, and leave them to the user.
7. **Propose the follow-up.** Say what the decision changes in the product, and propose:
   - tickets for the code, with `/tgma:ticket`, when the change is clear and small enough
     for one run each;
   - a prototype epic (`type:prototype` with a `proto/<slug>` branch; see the `ticket` and
     `triage` skills) when the idea is big or uncertain (a new loop, a new style, a pivot).
   When the decision's **Why** is the owner's play feedback, add the label `feedback:play` to
   every ticket or epic you file here (if `gh` says it does not exist, create it with its entry
   of `<kit>/config/labels.json`, where `<kit>` is `${CLAUDE_PLUGIN_ROOT}`): its PR is presented
   and waits until they replayed it. The issue of step 5 only records the decision: no label.

   Create them only after the user agrees. Put the issue URLs in your last message.
