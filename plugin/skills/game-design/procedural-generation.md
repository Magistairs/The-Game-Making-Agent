# game-design: procedural generation

Content made by an algorithm at build time or at runtime: levels, worlds, loot, enemies,
names.

## Design questions

- **Why generate**: replay value, content volume, or surprise. Generation is not a
  shortcut to content: a good generator costs more than a few hand-made levels.
- **What is fixed and what varies**: hand-made pieces assembled by rules usually read
  better than pure noise.
- **Guarantees**: what every result must satisfy (solvable, fair start, no softlock).
- **Seeds**: can the player share or replay a seed?

## Choosing a solution

- A seedable random generator that gives the same sequence on every platform; the global
  random function of a language rarely guarantees it.
- Classic algorithms are small to write: room-and-corridor or BSP for dungeons, cellular
  automata for caves, wave function collapse for tile rules, weighted tables for loot. A
  library pays off for noise, or for wave function collapse at scale.

## Rules for the implementer

- One seeded generator passed to the generation code; never the global random function.
- The same seed gives the same result on every run and machine.
- Validate each result against the guarantees and regenerate (bounded tries) when one
  fails; never ship an unchecked result.

## How to verify

- A test generates many seeds and checks the guarantees on each.
- A capture of a few seeds for the PR. Whether the results feel varied and fair is
  judged by the human, on several seeds.
