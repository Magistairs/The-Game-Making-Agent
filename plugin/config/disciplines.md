# Disciplines

The craft of making a game, split into six discipline skills. Each skill is a short entry
point (`plugin/skills/<skill>/SKILL.md`) that lists its sub-disciplines. Each sub-discipline
is one file next to it, read only when the work needs it, so that the knowledge costs no
context until then. For a `tool` project, only `ui` and `engineering` apply: read "player"
as "user".

## Index

| Skill | Sub-discipline files | Design checklist topics |
|---|---|---|
| `game-design` | `core-loop`, `systems-and-balance`, `level-design`, `narrative`, `procedural-generation` | 1, 2, 5 to 13, 22 |
| `gameplay` | `controls`, `character`, `camera`, `ai`, `game-feel` | 4, 16 |
| `engineering` | `architecture`, `rendering`, `physics`, `saves`, `networking`, `performance`, `tools` | 13, 19, 20 |
| `art` | `art-direction`, `animation`, `vfx`, `asset-pipeline` | 17 |
| `audio` | `sound-design`, `music`, `mixing` | 18 |
| `ui` | `hud-and-menus`, `ux`, `accessibility`, `localisation` | 3, 14, 15 |

Testing, release and marketing are workflow, not disciplines: the playtester agent, the
`release` skill and the marketing agent cover them.

## Sub-discipline file format

Line 1 is `# <skill>: <sub-discipline>`, then one paragraph on what it covers, then these
sections, in this order:

1. `## Design questions`: what the design docs must decide before code is written, and
   what a missing answer blocks.
2. `## Choosing a solution`: what matters when picking how to build this part (for
   example determinism for physics, glyph coverage for localisation), and when code
   written for the game beats a dependency. It names no stack, engine, library or product:
   when the need comes, the `tech` skill researches the current options for the project's
   stack, with sources, and judges them on popularity, maintenance, efficiency, licence and
   price.
3. `## Rules for the implementer`: what code in this sub-discipline must do or avoid.
4. `## How to verify`: what an agent can check (tests, headless metrics, captures), and
   what only the human can judge, said plainly.

## Workflow

A discipline skill, run by the user, follows these steps. Talk to the user in the language
they write in, questions and options included, and write docs and issues in
`documentLanguage` from `.tgma/config.json` (default: English).

1. **Context.** Read `.tgma/config.json` (`projectType`, `phase`), the stack document
   `docs/design/stack.md` if there is one, the design doc
   sections of the matching checklist topics, and the code that already does this part.
   Say what is there and what the final scope needs.
2. **Read only the sub-discipline files the question needs**, from the skill's table.
3. **Answer by kind:**
   - a design question: explore it as in *How to explore a topic* of
     [design-checklist.md](design-checklist.md), from the file's *Design questions*, then
     record the decision with the steps of the `design` skill;
   - a technical choice: follow the `tech` skill, with the file's *Choosing a solution*
     as its criteria;
   - an audit of what exists: compare the code and the captures with the file's *Rules
     for the implementer* and *How to verify*, and list what is missing, most important
     first.
4. **Tickets.** File follow-up work with the `ticket` skill, each ticket with its
   `Disciplines:` line.

## The Disciplines line

A ticket names the sub-disciplines its work touches in one line, in English, at the end of
its `## Context` section:

```markdown
Disciplines: gameplay/camera, engineering/physics
```

Each entry is `<skill>/<file>`, without `.md`, separated by commas, with no final period; at
most three, the most relevant first. A
ticket with no game craft in it (workflow, docs only, chore) has no such line. An entry
must match `^[a-z-]+/[a-z-]+$` and name a file listed in the index above; the implementer
and the reviewer ignore any other entry and say so in their final message.
The implementer reads each valid file and follows its *Rules for the implementer* and *How
to verify*; the reviewer checks the diff against those rules.

## Adding knowledge

A lesson about one sub-discipline that holds whatever the stack (a pitfall met, a rule
that worked) goes in its file, in the section it belongs to. A lesson about one stack,
engine or library goes in the project's own docs, never in these files: the kit keeps no
list of recommended tools. A new sub-discipline gets
its file, a row in its skill's table and in the index above; a new skill is added only
when no existing one fits.
