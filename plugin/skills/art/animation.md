# art: animation

What moves and how: sprite frames, skeletal animation, tweens, and how animation follows
the game state.

## Design questions

- **Animation needs** per entity (checklist topic 17): none, tweens, sprite frames or
  skeletal.
- **State list**: idle, move, jump, attack, hurt, death, and which loop.
- **Timing**: frame counts and durations; anticipation and recovery on attacks, which
  are also the player's telegraph ([gameplay/ai.md](../gameplay/ai.md)).
- **Feasibility**: hand-drawn frames need a human or bought assets; tweens and skeletal
  rigs on simple parts are within agents' reach.

## Choosing a solution

- Tweens and code motion first: agents produce them well.
- Frame animation when the art comes as frames, in a sprite-sheet format the stack loads,
  exported by the tool the artist uses.
- Skeletal animation for many characters sharing rigs; check the runtime's licence and
  price, since some animation editors are paid.

## Rules for the implementer

- Animation follows the game state machine; it never decides the rules. Hit frames and
  footsteps are events emitted at named frames, which the logic listens to only for
  feedback.
- Animation speed is in time, not in rendered frames, so that it does not depend on the
  frame rate.
- A missing animation falls back to idle with a logged warning, never a crash.

## How to verify

- Unit tests on the animation state machine: this game state plays this animation.
- A short frame sequence from `toolchain.capture` for the PR when motion changed.
- The quality of motion is the human's call.
