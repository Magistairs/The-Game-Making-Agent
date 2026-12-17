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
   Step 5b's *Too close check* starts from it and searches again only for comparables it misses.

Then a **core foundation pass**, so the project can kick off early (below):
- **game**: Pitch and hook, 3C, Core loop, Core tension, Pillars and anti-pillars, Platforms
  and inputs, Final scope, First milestone;
- **tool**: Pitch, Core loop, Platforms, Final scope, First milestone.

For each topic:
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
- *game only*: a `Fun pillars` section (topic 22); a `Telemetry events` section collecting
  the events listed per pillar (name, when it fires, fields); a short `Balance` section
  giving, for each set of options the player picks between, the metric, the scenario where
  the player really uses them and the tolerance ("none yet" is accepted);
- always: *Invariants* (rules that must always hold), *Non-goals* (what it will not be) and
  *Trade-offs* (choices made and what they cost), each asked, "none yet" accepted.

**Final scope** needs numbers, because it drives the tech choice in step 6: 2D or 3D;
content size (levels, items, enemies, play time); peak entities on screen; physics;
multiplayer; saves; platforms; what is explicitly **beyond the scope**. When the answers are
vague, do not assume the smallest scope: propose a likely one from the genre, references and
mechanics, with a number per item, and ask the user to confirm or change it.

**Why play it** (*game only*): three sections say why it is worth playing.
- **Hook** (its own section, under the topic *Pitch and hook*): why play this rather than
  its references, in one sentence a player would say to a friend.
- **Core tension**: the trade-off the player keeps making, and what they risk.
- **Pillars and anti-pillars**: up to 3 things the game does, and up to 3 it never does.

Each must be something a playtest can confirm or refute ("the player must choose between X
and Y at least every 30 seconds"). Reject "fun", "interesting friction" or "deep" and
rewrite them with the user into an observable statement. The **First milestone** states
which pillar or tension it proves (a tool: which pillar).

**Propose original mechanics** (*game only*): do not only collect answers; propose 2 to 3
concrete mechanics or twists that differ from the references, each with the tension it
creates. The user picks, mixes or rejects them.

**Look and feel** (*game only*, step id `look`), then **Audio direction** (step id `audio`),
each for its checklist topic, after the core foundation pass. Each is skippable: on "skip"
also mark the topic open; when it ends, add its id to `done`. The design pass can redo them.

**Tone**, before the first of the two that runs: ask, as an open question with no list to
pick from, the feeling the game aims at; when a pillar already says it, propose citing that
pillar. Write it once, as a `Tone` line of the Pillars and anti-pillars section, in the
user's words. Both sections cite it and never restate it; without an answer, the line says
the tone is open.

For `look`:
1. Ask for **visual references**: links, screenshots, short videos, or "none". Copy the
   given files to `docs/design/references/` (kebab-case names, videos of a few seconds and
   a few MB) and list every reference, links included, in
   `docs/design/references/README.md`, each with what to take from it (palette, animation
   feel, camera...). On "none", write nothing there and say the look rests on words alone.
2. Say plainly that references guide the style only: no reference game's characters, art
   or names are copied, and none of its assets are used.
3. Write the `Look and feel` section: **style**, **palette** (a few colours in hex),
   **animation needs** (what moves and how: none, tweens, sprite frames, skeletal),
   **perspective** (2D, 2.5D or 3D), and **feasibility**: your honest opinion of what agents
   can produce with the stack, and what needs a human, bought assets or a pipeline. The
   stack comes in step 6: judge against the kind of stack the final scope points to (no
   engine, a 2D engine, a 3D engine...) and say so.
4. Add a **coherence contract** that every future asset follows: camera perspective,
   outline style (weight, colour), shading and lighting model, shared palette and contrast
   rules.
5. Write a short `docs/design/art-pipeline.md`: **Where assets live** (one directory per
   kind, e.g. `assets/sprites/`, `assets/audio/`); **Generated once and committed**
   (recommended: stable, reviewable in a PR, free at play time) or **at runtime**, and why;
   **Naming** (`<kind>-<subject>-<variant>.<ext>`, kebab-case); **Size budget** (per file
   and for the whole directory); **Checking** (from `toolchain.capture`; without it, the
   look cannot be checked).

For `audio`, the same way:
1. Ask for **audio references** (links, short clips, or "none"), stored and listed with the
   visual ones as in `look` item 1, each with what to take from it (instruments, mood, how
   the music reacts...). Item 2 of `look` applies.
2. Write the `Audio direction` section: **music style**, **where music plays** and how it
   changes with the game's states (menus, play, danger, win, loss...), the **families of
   sound effects** and what each tells the player, and **feasibility**, as for the look.
3. Add an **audio coherence contract**: what every sound shares (the instruments or sound
   sources), the loudness roles of music, effects and interface (which leads, which sits
   under), and what is never used. Styles, instruments and numbers are the user's: propose
   none from the kit, and name no tool (a later step chooses how sounds are made).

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
   `essential`, window always, the three `autoMerge` booleans of step 7 written `false`
   (`fixes` included, unlike step 7's defaults: with no tests or CI yet, a green `tgma/test`
   proves little, so the user sees each PR until the deferred step 7 asks),
   `pauseWhenUserActiveMinutes` `0`, distribution from the design doc's platforms (`["none"]`
   when it says the project is not published: then 5b and 5c are not offered, see step 6), no `ci`
   yet, tests and plugins deferred, tray as usual.
4. **Run**, in order: step 6 (stack document, dependencies, `toolchain` and its scripts, as
   shown); step 7 (config from the defaults, with `isolation`); `"earlyKickoff": true` in
   `.tgma/onboarding.json`; step 8 (rules file, commit, first push to `main`); step 9
   items 1 to 4 (epic, scaffold and core-loop tickets, statuses of item 4, without waiting
   for approval); step 10 (register and `start_runner.py` on `this-machine` only; the
   registry add always); step 11 (start the tray, now and at logon).
5. **Deferred steps.** Right after the launch, list them to the user and resume them in this
   order, as a design pass whose changes go through an issue (`status:in-progress`) and a
   PR: the remaining topics of step 5 (look and audio included), 5b, 5c, the rest of 6
   (distribution, `ci`, `headless`, `capture`, `serve`, `play`, `tgma:tech`), 6b, 6c, 6d, 7
   (each question), 9's CI workflow ticket and items 5 and 6, then 12. Mark `tech`,
   `workflow` and `tickets` done only after their deferred part. A resumed session with
   `earlyKickoff` first finishes what item 4 left undone (check the files, `main` on GitHub,
   the issues and, on `this-machine`, the runner registration; redo nothing that exists),
   then does only the deferred parts.

If the user declines early kickoff, keep the linear order (`5` -> `5b` -> `5c` -> `6` -> `6b`..`12`).
**Do not mark `definition` done or move linearly past step 5 while any checklist topic has
not been visited once** (an open topic counts as visited).

**Tickets from topics** (created in step 9): each **decided** topic that needs building gets
a `status:accepted` ticket with `scope:core` (already confirmed, so it skips triage and is
split into ready children as usual); each **open** topic gets a `status:discuss` ticket with
the question, the 2 to 3 options and what it blocks, so the designer can propose an answer.
