# game-design: systems and balance

Resources, economy, progression, difficulty and the numbers behind them: what grows, what
is spent, and how fast.

## Design questions

- **Resources**: each one, its sources and sinks, and what it lets the player do
  (checklist topic 9). A resource with no sink inflates; one with no source frustrates.
- **Progression**: what grows (power, options, mastery, content) and how the player
  feels it (topic 10).
- **Difficulty curve**: how challenge ramps, the expected failure rate, and what the
  player can do about it (retry, grind, adapt).
- **Curves**: linear, exponential or stepped growth for costs and rewards, and why.
- **Rough numbers**: time to the first reward, to the first upgrade, to the end of a run.

## Choosing a solution

- Tuning data in a plain, diffable text format the stack loads natively, one file per system.
- A simulation that reuses the game's own logic beats a spreadsheet model that drifts away
  from it; a spreadsheet is fine for the first draft only.

## Rules for the implementer

- Keep formulas in one place per system, named after what they compute
  (`upgradeCost(level)`), with their constants next to them.
- Random rewards use a seeded generator, so that tests and simulations repeat.
- Never balance by changing code paths: change the data and say which values moved, from
  what to what, in the PR.

## How to verify

- Unit tests on the formulas at a few levels, including the extremes.
- The simulation (or the headless run) reports the metrics the design doc names, such as
  time to first upgrade or the bot's loss rate; compare them with the targets.
- Whether a curve feels right is judged in play by the human.
