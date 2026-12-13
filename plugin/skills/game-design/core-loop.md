# game-design: core loop

The player's verbs, the loops they form (seconds, minutes, session), the core tension, the
mechanics and how they combine, and the pillars that keep the game focused.

## Design questions

- **Verbs**: the few actions the player repeats (move, jump, shoot, place, trade). Fewer
  verbs that combine beat many that do not.
- **Loops**: what happens every few seconds, every minute, every session, and what feeds
  the next loop (checklist topic 5).
- **Core tension**: the trade-off the player keeps making (risk against reward, speed
  against safety), checkable by a playtest (topic 6).
- **Mechanics**: each one says which verb or loop it serves and how it combines with the
  others; a mechanic that serves nothing is cut (topic 8).
- **Pillars and anti-pillars** (topic 7) and their measurable fun proxies (topic 22).
- Missing answers block every gameplay ticket: do not write mechanics before the loop.

## Choosing a solution

Usually nothing to choose: the loop is design, built on
[engineering/architecture.md](../engineering/architecture.md) so that a bot can play it
headless. A dependency is justified only for a system the genre needs and the stack lacks,
and only once the loop is proven with placeholders.

## Rules for the implementer

- Build the smallest playable loop first, with placeholder art, before any content.
- Every rule value (damage, speed, timer) is a named constant or a data entry, never a
  number inside the logic, so that design changes are one-line edits.
- A mechanic is done when the player can use it, see its result and feel its cost: a
  verb with no feedback or no trade-off is not done.

## How to verify

- The headless run plays the loop with a scripted bot and reports the fun metrics of the
  design doc's `Fun pillars`.
- Trivial strategies (do nothing, random input, repeat one action) must do worse than a
  reasonable one; when they do not, the tension is missing.
- Whether the loop is fun is the human's call, at review: say what to try in play.
