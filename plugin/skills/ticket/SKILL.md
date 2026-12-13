---
name: ticket
description: Use when the user reports a bug, wants something done later, or asks to file, log, or create a ticket.
argument-hint: "[short description]"
---

# Create a ticket

Turn what the user describes into one GitHub issue that an unattended implementer can
finish in a single run. Talk to the user in the language they write in, question, option labels and descriptions included. Write the issue in
`documentLanguage` from `.tgma/config.json` (default: English).

## Steps

1. **Understand the request.** Use the argument, or the recent conversation. If the goal or
   the expected result is unclear, ask with AskUserQuestion. Ask at most 3 questions.
2. **Pick the type** carefully, exactly one: it decides the ticket's merge lane, so
   whether the human sees the result before it is merged.
   - `type:feature`: something new (in a game: a new gameplay element, such as an enemy, a
     weapon or a mode);
   - `type:tweak`: a change to an existing feature (in a game: to existing gameplay, such as
     jump height, balance or how an enemy behaves);
   - `type:bug`: something does not work as intended. Working as intended but wanted
     different is a tweak, not a bug;
   - `type:workflow`: rules, skills, agents, scripts or config;
   - `type:chore`: maintenance that changes nothing for the player or user;
   - `type:prototype`: an epic that explores an idea on its own long-lived branch before it
     goes into the game or project (see *Prototypes* below).

   A ticket that both adds and changes is a feature. A change the player or user notices is
   never a chore. If you cannot tell a tweak from a feature, ask the user.

   Never add a `merge:*` label: only the human picks the lane, at triage or on GitHub.
3. **Check the size.** One issue must fit one unattended run: a few files, one clear
   result. If it is bigger, propose a split to the user and create one issue per part.
4. **Write the body** with this template:

   ```markdown
   ## Context
   Why this is needed. Link related issues.

   ## Goal
   What must be true when this is done.

   ## Acceptance criteria
   - [ ] Observable result that a test or a run can check
   - [ ] ...

   ## Out of scope
   What must not be done in this ticket.
   ```

   A ticket that replaces something says what it removes, with an acceptance criterion for
   that removal.

   When a ticket gives both a constant value and a measured target (such as an average over
   simulated runs), the target is the acceptance criterion and the value is a starting point,
   written outside the criteria; the ticket names the commit the numbers were measured on. A
   ticket that only fixes a constant, with no measured target, keeps the value as its criterion.

   A bug the user reports is only filed, not fixed in this session, unless it is urgent or
   they ask for the fix now (*Do now or ticket*).
   For a bug, add `## Steps to reproduce`, `## Expected` and `## Actual` before the
   acceptance criteria. If the work needs a new dependency, add `## New dependencies` with
   each package's exact name and why: unattended runs cannot install packages, so the user
   adds them to the base branch. Nor can they edit a toolchain file (named under `toolchain`
   in `.tgma/config.json`), and must not push a file under `.github/workflows/`: keep such a
   change out of the criteria and tell the user it is theirs.

   For a visual or art ticket, name under `## Context` the existing in-repo reference art or
   rendering files that the new work must visually match.

   A ticket that touches game craft ends `## Context` with its `Disciplines:` line, for
   example `Disciplines: gameplay/camera, engineering/physics` (see *The Disciplines line*
   in [disciplines.md](../../config/disciplines.md)): the implementer reads those files.

   If the issue needs other issues first, put one `Depends on #N.` line per dependency at
   the very top of the body, above `## Context`. The runner waits until they are closed.
   Point each line at the issue that delivers the work, not at a tracker (an epic split
   into children), unless the whole epic is needed.
   Keep the line in English whatever the document language: the runner matches it as is.
   When you split a request, create the parts in dependency order, to know the numbers.
5. **Choose the status.** A ticket the user asked for is already triaged:
   - it is small and has clear criteria → `status:ready`;
   - it still needs splitting, criteria, a new dependency on the base branch or a toolchain
     file change by the user →
     `status:accepted`;
   - the user only wants to note an idea → `status:proposed`.
6. **Priority:** `priority:normal` unless the user says otherwise.
7. **Floor** (see `docs/backends.md` in the kit): add `floor:basic` to a ticket whose work
   is documents only (README, `docs/`, design docs, changelog, other prose) and that
   touches no sensitive path: a free model backend writes it, and Claude cross-reviews it.
   Add `floor:top` to one that needs judgment (architecture, game feel, a hard bug, a
   sensitive path). Otherwise, no floor label.
8. **Create it.** Write the body to a temporary file and use `--body-file`, so that
   non-ASCII text survives:
   `gh issue create --title "<title>" --body-file <file> --label "<type>,<status>,<priority>[,<floor>]"`
9. Give the user the issue URL in one line.

## Prototypes

A prototype explores an idea (for example enemies you defeat by jumping on their heads)
on the long-lived branch `proto/<slug>`, through several tickets, before the human decides
to adopt it or not. Pick a short `<slug>` from the idea: lowercase letters, digits and
hyphens (`stomp-enemies`).

**The epic** has the label `type:prototype` and this body, with the `Branch:` line first
and in English whatever the document language (scripts match it as is):

```markdown
Branch: proto/<slug>

## Idea
What to try, in a few lines.

## What to learn
The questions the prototype must answer, and how the human will judge it.

## Out of scope
What the prototype must not do.
```

Create it `status:proposed`, even when the user asked for it: only the human starts a
prototype, by accepting it at triage, which creates the branch. Never create the branch
here. Triage splits it into children; it stays the tracker of the branch.

**A child** of a prototype has the type of its own work (`type:feature`, `type:tweak`, ...),
never `type:prototype`. Its body starts with these two lines, in English, before any
`Depends on` line:

```markdown
Part of #<epic>.
Base: proto/<slug>
```
