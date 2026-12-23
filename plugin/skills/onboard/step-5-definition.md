# 5. definition

Explore the design with the user, topic by topic, from
`${CLAUDE_SKILL_DIR}/../../config/design-checklist.md` (read it first; its *Applies to*
section says which topics are game only and gives the transposed ones for a `tool`). Group
related topics into rounds of 2 to 4 questions. Write the result to the design doc, in the
document language.

Start with the **originality check**, before the first definition question, for every
project type, unless `.tgma/onboarding.json` already has `originality` with a verdict
`continue` or `pivot`. With another recorded verdict (`abandon`, or `contribute` followed by a
stop), say so and ask whether to drop it or rerun the check on a new pitch:
1. From the name and a one-line pitch (ask for it if the user gave none), search the web
   (WebSearch, `gh search repos`) for existing projects, games or tools with the same core
   loop or purpose. Without web access, say so and mark every claim `estimate`.
2. Show a plain verdict in chat: each close match (link, stars and activity when relevant),
   what overlaps, what is really different, and whether that difference will last (a missing
   platform the other project can add in weeks does not). No close match: say so.
3. Ask with AskUserQuestion: **continue**, **pivot** (with 2 to 3 proposed twists; the pitch
   changes, then redo items 1 to 3 on it once), **contribute instead** or **abandon**.
   - **contribute instead**: explain the fork + upstream flow: fork the existing project,
     work on the fork and open pull requests upstream; the tgma files (`.tgma/`, `docs/`,
     `CLAUDE.md`) stay on the fork and are never sent upstream. The repository made in step 4 is
     not the fork: to continue, the user forks and clones the existing project, then runs
     `/tgma:onboard` in that clone (the existing-repository path); there, record `continue`
     as the verdict when the match is the project it was forked from. Ask whether to do that
     or stop; either way, record it (item 4) and end this onboarding here.
   - **abandon**: record it (item 4) and **end the onboarding here**: no design doc, no ticket, no
     runner registration, no push; go no further. Say what onboarding added: `.tgma/` files, and
     where step 4 ran, the labels and `.gitignore` lines. If this onboarding created the
     repository and folder (step 4), name them and say the user can archive or delete the
     repository in its GitHub settings and delete the folder. For an existing repository, say its
     code and repository stay as they were, and never suggest deleting them.
4. Record the result in `.tgma/onboarding.json`: `"originality": {"verdict": "continue" |
   "pivot" | "contribute" | "abandon", "matches": [{"name", "url", "overlap", "difference"}]}`.

Then a **core foundation pass**, so the project can kick off early (below):
- **game**: Pitch and hook, 3C, Core loop, Core tension, Pillars and anti-pillars, Platforms
  and inputs, Final scope, First milestone;
- **tool**: Pitch, User story, Core loop, Platforms, Final scope, First milestone.

For each topic (a tool's User story has its own method, below):
- propose 2 to 3 concrete options with their trade-off, the recommended one first, built
  from what the user already said (no open questions);
- challenge weak or generic answers and propose twists. Take inspiration from mechanics,
  never copy a specific game's name, characters, art or levels;
- end it **decided**, **open** (decided later, maybe after a prototype; say what it blocks,
  last column of the checklist) or **not relevant** (one line why). Never force a decision.

The design doc has one section per topic and a **Design status** table at the top,
`| Topic | State | Note |`, one row per topic: the note is the blocked work of an open
topic, the reason of a not relevant one, or `pending` for an unvisited topic while the core
foundation is written early. Record each visited topic in `.tgma/onboarding.json`
(`"topics": {"<topic>": "decided"}`, or `open`, `not-relevant`). It also gets:
- *game only*: a `Fun pillars` section (topic 22). Add a `Balance` section or
  `Telemetry events` only when the project chooses those measures. Use its guidance. With
  release telemetry, a set of `Balance` may state `Minimum real runs: <n>`.
- *game only*: an **Observation** line, from one question (AskUserQuestion, several answers
  allowed): what does the human want to know about the game? Recommend the matching
  sources: **why it breaks**: the game's debug logs and the headless run, read by the
  playtester; **is it balanced**: simulated runs against a `Balance` section; **is it
  pleasant**: the human's play sessions, recorded through `Telemetry events`; **what real
  players do**: real player telemetry, which needs `Telemetry events` too and is offered by
  `/tgma:phase` or `/tgma:release` before the first build given to the public, never here.
  Write `Observation: <answers>; sources: <sources>` in `game.md` and add the sections
  the chosen sources need. The local sources (logs, headless runs, the human's sessions)
  stay on by default whatever the answer: nothing leaves the machine.
- always: *Invariants* (rules that must always hold), *Non-goals* (what it will not be) and
  *Trade-offs* (choices made and what they cost), each asked, "none yet" accepted.

**User story** (*tool only*), right after the pitch: the need behind the product.
1. Ask for it in the user's own words, as an open question in the chat with no options to pick
   from: who they are, what they did by hand, why it failed, what they want instead. Ask again
   only for a part that is missing or vague, and never invent one.
2. Rewrite the answer as one short user story that keeps those four parts and the user's
   vocabulary, show it, and adjust it until the user confirms it.
3. Write the confirmed story in `product.md`, which starts like this (the other topics follow,
   in the table and as sections):

```markdown
## Design status

| Topic | State | Note |
|---|---|---|
| Pitch | decided | <note> |
| User story | decided | <note> |

## Pitch

<the pitch>

## User story

<the confirmed user story>
```

**Final scope** needs numbers, because it drives the tech choice in step 6: 2D or 3D;
content size (levels, items, enemies, play time); peak entities on screen; physics;
multiplayer; saves; platforms; what is explicitly **beyond the scope**. When the answers are
vague, do not assume the smallest scope: propose a likely one from the genre, references and
mechanics, with a number per item, and ask the user to confirm or change it.

Use the project's game design guidance when present. Record the intended experience,
trade-offs and the pillar the first milestone tests.

**Look and feel** (*game only*, step id `look`), then **Audio direction** (step id `audio`),
each for its checklist topic, after the core foundation pass. Each is skippable: on "skip"
also mark the topic open; when it ends, add its id to `done`. The design pass can redo them.

**Tone**, before the first of the two that runs: ask, as an open question with no list to
pick from, the feeling the game aims at; when a pillar already says it, propose citing that
pillar. Write it once, as a `Tone` line of the Pillars and anti-pillars section, in the
user's words. Both sections cite it and never restate it; without an answer, the line says
the tone is open.

Use the project's chosen visual and audio guidance when present. Otherwise ask for
references, constraints and what the human will provide or verify. Record the agreed
direction for each. Record any approved asset processes in `docs/design/art-pipeline.md`
using the [plugin contract](../../config/plugins.md). References never grant asset rights.
When `.tgma/config.json` already exists as `audio` ends, apply *Audio paths* of
[step 7](step-7-workflow.md) now.

**Early runner kickoff (optional, recommended).** Once the core foundation pass is
committed, and for a new project only (`definition` not `done`, `main` not pushed, no source
code and no `CLAUDE.md` yet), offer to start the runner on the scaffold and core loop now and
finish the onboarding while it works. Warn of two trade-offs: the first run uses
`--ignore-user-activity`, which bypasses `pauseWhenUserActiveMinutes` and shares the 5-hour
quota on Claude Pro without a secondary backend; and once `main` is pushed, every later
change goes through an issue and a PR.

On yes, ask **at most one question round** (one AskUserQuestion call) before
`start_runner.py` is called. Ask nothing else, even where a step below says to ask.

1. **Prepare, without asking.** Read the `claudePlan`, `parallelism`, `maintenanceLanes` and
   `backends` in the `.tgma/config.json` of each of the user's other projects (listed by
   `python3 "${CLAUDE_SKILL_DIR}/../../scripts/list_projects.py" --json`, most recently run
   first). Choose the stack as [step 6](step-6-tech.md) says and draft `docs/design/stack.md`
   with a **minimal toolchain**: `install`, `build`, `test`, `allow`, `play` when one command
   does it, `null` for `headless`, `capture` and `serve`. Draft now any script a command
   names (unattended runs cannot write toolchain files). Run the check of
   [step 10](step-10-runner.md).
2. **The round.** First show in the chat the stack document, each toolchain command, script
   and `allow` entry, the packages to install, and what step 10 says (self-update, what the
   sessions can reach); for each stack option when the final scope does not make the stack
   obvious. Then ask together: isolation (step 10); runner consent, which also approves
   what was shown; the stack, only if not obvious. Consent declined: install and push
   nothing and go on in the linear order. `separate-user` or `vm`: go on, but never register
   or start the runner on this account; give the step 10 commands to run there.
3. **Defaults**, said in one line: the plan preset and lanes of the other projects (else
   `pro`), their backends (step 7's `onboard_backends.py`, else Claude only), ambition
   `essential`, window always, the security agent as step 7 recommends (`securityAgent`
   `false` on a private repository, `true` on a public one; name the value), the three `autoMerge` booleans of step 7 written `false`
   (`fixes` included, unlike step 7's defaults: with no tests or CI yet, a green `tgma/test`
   proves little, so the user sees each PR until the deferred step 7 asks),
   `pauseWhenUserActiveMinutes` `0`, distribution from the design doc's platforms (`["none"]`
   when it says the project is not published, see step 6), no `ci`
   yet, tests and plugins deferred, tray as usual.
4. **Run**, in order: step 6 (stack document, dependencies, `toolchain` and its scripts, as
   shown); step 7 (config from the defaults, with `isolation`); `"earlyKickoff": true` in
   `.tgma/onboarding.json`; step 8 (rules file, commit, first push to `main`); step 9
   items 1 to 4 (epic, scaffold and core-loop tickets, statuses of item 4, without waiting
   for approval); step 10 (register and `start_runner.py` on `this-machine` only; the
   registry add always); step 11 (start the tray, now and at logon).
5. **Deferred steps.** Right after the launch, list them to the user and resume them in this
   order, as a design pass whose changes go through an issue (`status:in-progress`) and a
   PR, applying the same opt-in rules as the main checklist: the remaining topics of step 5 (look and audio included), the rest of 6
   (distribution, `ci`, `headless`, `capture`, `serve`, `play`, `tgma:decide`), 6b, 6c, 6d, 7
   (each question), 9's CI workflow ticket and items 5 and 6, then 12. Mark `tech`,
   `workflow` and `tickets` done only after their deferred part. A resumed session with
   `earlyKickoff` first finishes what item 4 left undone (check the files, `main` on GitHub,
   the issues and, on `this-machine`, the runner registration; redo nothing that exists),
   then does only the deferred parts.

If the user declines early kickoff, keep the linear order (`5` -> `6` -> `6b`..`12`).
**Do not mark `definition` done or move linearly past step 5 while any checklist topic has
not been visited once** (an open topic counts as visited).

**Tickets from topics** (created in step 9): each **decided** topic that needs building gets
a `status:accepted` ticket with `scope:core` (already confirmed, so it skips triage and is
split into ready children as usual); each **open** topic gets a `status:discuss` ticket with
the question, the 2 to 3 options and what it blocks, so the designer can propose an answer.
