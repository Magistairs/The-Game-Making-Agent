# gameplay: game feel

Juice: the immediate feedback that makes an action feel strong, from screen shake to a
sound in sync with a hit.

## Design questions

- **Which actions need feedback**, ranked: the core verbs first (checklist topic 16).
- **Feedback per action**: visual (flash, particles, squash and stretch), motion (hit
  stop, shake, knockback), audio (a sound on the same frame).
- **Strength**: subtle or loud, in line with the art direction and the audience.
- **Comfort**: which effects can be reduced in the settings.

## Choosing a solution

- The engine's tween and animation tools, or a small tween helper; a tween library only for
  many chained timelines.
- Hit stop pauses the simulation step only: a global time scale also slows the UI and the
  input in some engines.

## Rules for the implementer

- Feedback is triggered by game events (hit, pickup, death), in one place per event, never
  sprinkled in the logic.
- Each effect's strength and duration is a named value, and the shake and flash ones obey
  the reduce-motion setting.
- Hit stop pauses the simulation, not the input layer: buffered input survives it.
- Effects never change the game's rules: turning all of them off gives the same results.

## How to verify

- A test turns every effect off and checks the headless run gives the same results.
- Captures or a short frame sequence of the action for the PR.
- The feel itself is judged by the human, in play.
