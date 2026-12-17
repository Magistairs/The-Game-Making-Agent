# game-design: level design

Levels, maps and encounters: the spaces the player crosses, what each one teaches or
tests, and the pacing inside it.

## Design questions

- **Purpose of each level**: what it introduces, tests or combines (teach, test, twist).
- **Level metrics**: the distances and heights the character can cross, from the
  character's parameters ([gameplay/character.md](../gameplay/character.md)), which every
  layout must respect.
- **Pacing**: calm and intense beats, checkpoints, and a target length per level. The first
  levels are the shortest, so that a new player moves on fast and stays; length then grows a
  little per level, up to a plateau.
- **Readability**: how the player sees the critical path, the hazards and the secrets.
- **Content plan**: how many levels or rooms, hand-made or generated (checklist topic 11;
  generated content: [procedural-generation.md](procedural-generation.md)).

## Choosing a solution

- Agents edit text, not editors: prefer a text format they can write and diff over binary
  or editor-only formats.
- A map editor is worth it only when the human builds levels by hand; then its export must
  load in the game without a conversion step.
- Use the engine's own tile or scene system when there is one.

## Rules for the implementer

- One file per level, with a stable id; the game finds levels from a list, never by
  hard-coded paths in the logic.
- Respect the level metrics: no jump longer or higher than the character can make.
- Keep layout (tiles, geometry) apart from content (enemies, pickups, triggers), so that
  either can change alone.

## How to verify

- A reachability check: from the start, every required goal is reachable with the
  character's metrics (a graph search over the level data).
- The headless bot finishes the level, or the test says why it cannot.
- A capture of the level for the PR. Whether the space is interesting is the human's call.
