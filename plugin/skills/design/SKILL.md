---
name: design
description: Use when the user makes or changes a design decision (idea, play feedback, pivot, theme, style, rule). Gives an opinion, records it in docs/design/decisions.md, updates the design docs by PR, proposes tickets or a prototype. For how-to questions, use the craft skills.
argument-hint: "[topic]"
---

# Design talk

The user talks about the design, and the kit turns it into a recorded decision, updated
design docs and tickets. The user should never have to restate a design rule. Talk to the
user in the language they write in, question, option labels and descriptions
included. Write the docs and issues in `documentLanguage` from `.tgma/config.json` (default:
English). For a `tool`, read "player" as "user".

## Steps

1. **Read first.** Read `.tgma/config.json` and every doc in `docs/design/`, especially
   `game.md` (or `product.md`) and `decisions.md` if it exists. Know the current rules
   before you answer.
2. **Restate, then check.** Write the user's input back in your own words, as a short list
   of what they want to change or add and what they said about it. Ask them to confirm or
   correct it. Change nothing before they confirm. When the input seems to contradict a
   current rule or decision, do not claim it: first check that you read the rule the way the
   user means it, and ask if unsure. A rule the user explains again is a misreading of
   yours.
3. **Give an honest opinion.** For each point: pros, cons, and a better option if one
   exists (scope, cost, fit with the final scope and the milestone, what it replaces). Be
   critical and say what the user forgot. Ask as many clarifying questions as needed with
   `AskUserQuestion` (or `ask_question` in Antigravity), only on what changes the result.
   The user decides.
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
5. **Update the docs through a PR.** Edit `docs/design/game.md` (or `product.md`) so that it
   never contradicts `decisions.md`: change the rule, keep the structure. Create the issue,
   then work in a worktree or branch `tgma/design-<slug>` and open a PR (the user wants the
   decision recorded now, so do these few doc files in this session). Never push to `main`.
   Merge only through `/tgma:present`.
6. **Propose the follow-up.** Say what the decision changes in the product, and propose:
   - tickets for the code, with `/tgma:ticket`, when the change is clear and small enough
     for one run each;
   - a prototype epic (`type:prototype` with a `proto/<slug>` branch; see the `ticket` and
     `triage` skills) when the idea is big or uncertain (a new loop, a new style, a pivot).
   Create them only after the user agrees. Put the issue URLs in your last message.
