# art: animation

What moves and how: sprite frames, skeletal animation, tweens, and how animation follows
the game state.

## Design questions

- **Animation needs** per entity (checklist topic 17): none, tweens, sprite frames or
  skeletal.
- **State list**: idle, move, jump, attack, hurt, death, and which loop.
- **Timing**: frame counts and durations; anticipation and recovery on attacks, which
  are also the player's telegraph ([gameplay/ai.md](../gameplay/ai.md)).
- **Feasibility**: hand-drawn frames need a human or bought assets; tweens first, then
  skeletal rigs on simple parts, are within agents' reach.

## Choosing a solution

- Frame animation when the art comes as frames, in a sprite-sheet format the stack loads,
  exported by the tool the artist uses.
- Skeletal animation for many characters sharing rigs; check the runtime's licence and
  price, since some animation editors are paid.

## Rules for the implementer

- Animation follows the game state machine; it never decides the rules. Hit frames and
  footsteps are events emitted at named frames, which the logic listens to only for
  feedback.
- Animation speed is in time, not in rendered frames, so that it does not depend on the
  frame rate. A walk or run follows the distance covered instead, or the feet slide: ground
  per frame = ground covered by one full cycle / its number of frames. Set the moving speed from
  that and a natural cadence (about 10 to 12 frames per second), start on a frame with a foot
  planted, and go back to idle when the character does not move, blocked by a wall included.
- Idle and walk frames of one direction share one head width, not only one height, and one
  outline, or the character shrinks and flickers when it starts to walk. Generated sheets differ:
  build the idle from the walk frames, and check the head width in the script that cuts them.
- No wide disc shadow under a walking character.
- On a character built from moving parts, draw no outline at a joint inside one limb (upper
  and lower arm): it shows the seam. Distinct pieces (boots, belt, armour) keep theirs, or the
  character turns bland.
- A missing animation falls back to idle with a logged warning, never a crash.

## How to verify

- Unit tests on the animation state machine: this game state plays this animation.
- A short frame sequence from `toolchain.capture` for the PR when motion changed.
- The quality of motion is the human's call.
