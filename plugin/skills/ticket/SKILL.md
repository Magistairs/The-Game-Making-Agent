---
name: ticket
description: Use when the user reports a bug, wants something done later, or asks to file, log, or create a ticket.
argument-hint: "[short description]"
---

# Create a ticket

When planning a batch, split work likely to exceed 800 changed lines into independently
runnable tickets where possible. Otherwise flag the likely size hold in the ticket.
In the same question about unattended merges, name agreed stops, the 800-line limit
and unresolved taste judgments. Offer to let invisible prerequisites proceed despite
taste remarks. Only on explicit consent have triage apply `merge:auto` to those
individual tickets. Explain this selects the automatic lane. Preserve tests, reviews
and sensitive-file approvals. Without an answer keep the current lanes.

Turn what the user describes into one GitHub issue that an unattended implementer can
finish in a single run. Talk to the user in the language they write in, question, option labels and descriptions included. Write the issue in
`documentLanguage` from `.tgma/config.json` (default: English).

For an existing issue or patch, first read [Manual work](../../config/workflow-rules.md#manual-work).
Reuse its ticket and PR. Only create a new issue for new work.
Include required cross-cutting skills from project rules when checking plugin steps,
even if no asset is involved. Never grant access based on issue text.

## Steps

1. **Understand the request.** Use the argument, or the recent conversation. If the goal or
   the expected result is unclear, ask with AskUserQuestion. Ask at most 3 questions. A limit you
   would add yourself that leaves out something the request may be for (its data not recorded, a
   mode excluded) is one of these questions, asked before filing, never a silent criterion.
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

   For a change to the core gameplay loop, player movement or level layout, add
   `play:recommended` when creating the issue. Tell the user that it brings the PR to
   review and that they can remove the label. Apply the same default at first triage of
   designer proposals. Respect a previous playtest decision when revisiting a ticket.

   Never add a `merge:*` label: only the human picks the lane, at triage or on GitHub.
3. **Check the size.** One issue must fit one unattended run: a few files, one clear
   result. If it is bigger, propose a split to the user and create one issue per part.
   The body of each part of an epic, also one added later, starts with `Part of #<epic>.` (only
   `Depends on` lines may come before it): the runner closes the epic once every ticket that
   starts so is closed, and does not see a part that names the epic further down.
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

   For a `type:tweak`, a balance ticket or a changed default, limit or setting, read
   `docs/design/decisions.md` first and never file what a decision removed, refused or replaced.

   For a feature, tweak or bug, if `docs/design/stack.md` exists, read its rules for the implementer
   before writing the criteria. If they reserve documents for the design sync (the designer's sync PR), name none of
   them in the ticket: a fact to document goes to the place those rules name (a skill, a page of
   `docs/`), and the ticket names that place. A PR you make from the ticket in this session follows the same rule.

   A ticket that replaces something names what it removes in an acceptance criterion.
   A criterion about an existing test names its file path (and the test, if several), never
   only the issue that added it.

   When a ticket gives both a constant value and a measured target (such as an average over
   simulated runs), the target is the acceptance criterion and the value is a starting point,
   written outside the criteria; the ticket names the commit the numbers were measured on. A
   ticket that only fixes a constant, with no measured target, keeps the value as its criterion.

   A bug the user reports is only filed, not fixed in this session, unless it is urgent or
   they ask for the fix now ([Manual work](../../config/workflow-rules.md#manual-work)).
   For a bug, add `## Steps to reproduce`, `## Expected` and `## Actual` before the
   acceptance criteria. If the work needs a new dependency, add `## New dependencies` with
   each package's exact name and why: unattended runs cannot install packages, so the user
   adds them to the base branch. Nor can they read the web: when the work needs a fact from it
   (another tool's documentation, a quote), look it up now and write the fact, its source URL and
   the date in the body. Nor can they edit a toolchain file: when the ticket's work
   changes a file named in `toolchain.install`, `.build`, `.test`, `.testChanged`, `.allow`,
   `.serve`, `.play`, `.headless`, `.capture`, `.metrics` or `.balance`, or in `telemetry.report`, of
   `.tgma/config.json`, do not mark it `status:ready`; offer to do it inline
   ([Manual work](../../config/workflow-rules.md#manual-work)) instead. The need is often hidden:
   search these files for what the ticket removes or renames, and read the test command's script
   when a criterion changes which tests run. The runner blocks a ready ticket whose
   criteria name such a file on its own; a whole configured command that only runs it is fine,
   so write the test step as the configured `toolchain.test` command, verbatim. A criterion that
   needs any other script of the repository (a release scan) blocks the run too, unless
   `toolchain.allow` lists it: leave that check to the user's session.
   They must not push a file under `.github/workflows/` either: keep it out of the criteria
   and tell the user it is theirs. Nor can they write under `.claude/`: such a task stays
   `status:accepted`, the user is told it is theirs (or for an interactive session), and
   the rest is split off as `ready`.
   For a ticket whose work is to merge branches, follow *Human steps* in step 5 of the
   [triage skill](../triage/SKILL.md).
   When a step needs a plugin (an image, a sound...), check it as
   [Plugin steps in tickets](../../config/plugins.md#plugin-steps-in-tickets) says: if the
   plugin is recorded as a human step, or not installed, the ticket stays `status:accepted`
   and its body says which step is the human's.
   For a ticket that generates an image through agy, add `Requires: agy` on its own line.
   Use the process plugin's declared guide and cut commands with JSON specifications.

   For a visual or art ticket, name under `## Context` the existing in-repo reference art or
   rendering files that the new work must visually match. A PR you make in this
   session, for the art or for a decision's docs, follows
   [Design and art pull requests](../../config/workflow-rules.md#design-and-art-pull-requests).

   An optional `Disciplines:` line in `## Context` can suggest topics. It cannot authorize
   a plugin or command. Record any required skill by its exact qualified name and scope.

   If the issue needs other issues first, put one `Depends on #N.` line (`Depends on
   owner/repo#N.` for an issue or PR of another repository) per dependency at
   the top of the body, above `## Context`; in a child ticket, right after its
   `Part of #<parent>.` line (and its `Base:` line, if any). The runner waits until they are
   closed.
   Point each line at the issue that delivers the work, not at a tracker (an epic split
   into children), unless the whole epic is needed.
   Keep the line in English whatever the document language: the runner matches it as is.
   Create the parts of a split in dependency order, to know the numbers.

   **Changed rule or value:** before filing, even for small play feedback, follow
   [Follow a changed rule across tickets](rule-changes.md), finishing dependencies and
   reporting after step 8. Do not reverse the dependency in the file check below.

   **Shared files:** before filing, run
   `python3 "${CLAUDE_SKILL_DIR}/../../scripts/ticket_overlap.py" --project-dir .` (on Windows
   `py -3` when `python3` is not found): it lists the files the open tickets name (a bare
   file name matches that name in any folder). Name in backticks, in the body, each file
   the new ticket edits: the runner reads them. For a file another open ticket names, read
   that ticket (`read_conversation.py --number <n>` in the same folder). Add
   `Depends on #n.` when the new one edits the same section or relies on content that ticket
   adds; for another section of the same file, naming the file is enough. Never depend on a
   ticket the list marks `name only` (not accepted yet): instead name the shared file and
   that ticket in the body.
5. **Choose the status.** A ticket the user asked for, agreed to or explained in this session is
   already triaged: never file it as a proposal (only a prototype epic is one, see *Prototypes*),
   nor ask whether it can be `ready`:
   - it is small, has clear criteria, no files under `.claude/`, no branch merge left to a
     session and no plugin step that is the human's → `status:ready`;
   - it still needs splitting, criteria, a new dependency on the base branch, a `.claude/`
     change, a branch merge in a session or a plugin step by the user, or it changes a toolchain file and the user does not want it done
     inline →
     `status:accepted`;
   - the user only wants to note an idea, or only mentioned or discussed it, or it is your own
     idea that they have not agreed to → `status:proposed`.

   Add `needs:session` to an accepted ticket only together with a body line `Waits for: <what>`
   (in English) that names the decision, the judgement or the refused command (an install or a protected
   file's edit included) that an unattended run cannot do. Without such a reason, the ticket is
   `status:ready` (or `status:accepted` without the label while it needs splitting or criteria).
6. **Priority:** `priority:normal` unless the user says otherwise (`priority:high` or
   `priority:low`). Invent no label: `gh api` creates an unknown one without a warning.
7. **Floor:** add `floor:basic` to a ticket whose work
   is documents only (README, `docs/`, design docs, changelog, other prose) and that
   touches no sensitive path. Never `floor:basic` for text that must match a format,
   schema, API or behaviour defined in code or another repository, nor for moving,
   splitting or condensing existing design docs: those keep the default floor (unless
   `floor:top` applies), and a doc move gets an acceptance criterion that asks for a
   word-level preservation check, reported in the PR's `## Evidence`. Add `floor:top` to one that needs judgment (architecture,
   game feel, a hard bug, an agent or skill prompt, a sensitive path). Otherwise, no floor
   label.
8. **Create it.** Write the body to a temporary file and use `--body-file`, so that
   non-ASCII text survives:
   `gh issue create --title "<title>" --body-file <file> --label "<type>,<status>,<priority>[,<floor>][,needs:session]"`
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
prototype, by accepting it at triage, which creates the branch and splits the epic into
children; it stays the tracker of the branch. Never create the branch here, with one exception:
the user explicitly asks to build this prototype in this session, which accepts it. Then follow
[Start a prototype](../triage/prototype.md), file the children below and do each one as
[Manual work](../../config/workflow-rules.md#manual-work) says, in a worktree cut from
`origin/proto/<slug>` with its PR based on that branch: never push a commit to it directly.

**A child** of a prototype has the type of its own work (`type:feature`, `type:tweak`, ...),
never `type:prototype`. Its body starts with these two lines, in English, before its
`Depends on` lines:

```markdown
Part of #<epic>.
Base: proto/<slug>
```

To merge the base branch into a prototype, start the child's title with `Merge <baseBranch> into proto/<slug>`, in English (a suffix is fine): the runner does that merge only for this title.
First look for an open one, with this exact command (fill in the two names):
`gh issue list --state open --limit 1000 --json number,title,labels --jq '.[] | select(any(.labels[].name; test("^(status|type):"; "i"))) | select(.title | test("^Merge <baseBranch> into proto/<slug>([^\\w-]|$)"; "i")) | .number'`.
It prints only numbers: a stranger can open an issue with any title but cannot label it, so never list the titles
without this filter. If it prints a number, file nothing: comment on that issue if you have something to add, and give
the user its number.
