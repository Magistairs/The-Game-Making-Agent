# game-design: narrative

Story, characters, world and writing: dialogue, text in the world, and how the story
reaches the player through play.

## Design questions

- **Role of the story**: absent, background flavour, or a driver of play. Most small
  games need less than they think.
- **Delivery**: dialogue, item text, environment, cutscenes; each one costs differently.
- **Branching**: linear, choices with local effect, or real branches. Every branch
  multiplies writing and testing: keep it small and say why.
- **Tone and voice**, written as a short guide with two or three example lines.
- **Volume**: rough word count, because it drives localisation cost
  ([ui/localisation.md](../ui/localisation.md)).

## Choosing a solution

- Linear or lightly branching text: plain data files and a small dialogue player written
  for the game.
- Real branching with state: a dedicated narrative scripting language that has a
  maintained runtime for the stack, so that writers work without code.
- Whatever the choice, text lives in data files, never in code.

## Rules for the implementer

- Every line has a stable id, so that localisation, voice and saves can refer to it.
- Story state (flags, choices made) is part of the save data.
- Never put game logic in dialogue scripts beyond setting and reading named flags.

## How to verify

- A script check: every dialogue node is reachable, no branch dead-ends, every flag that
  is read is set somewhere.
- Text fits its box at the longest translation (captures).
- Quality of writing is the human's call; agents keep to the tone guide.
