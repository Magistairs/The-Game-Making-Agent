# engineering: physics

Collisions and motion: overlap tests, rigid bodies, triggers and their reliability.

## Design questions

- **What needs physics**: often only collisions (characters, bullets, walls). Real rigid
  bodies (stacking, ragdolls, ropes) only when play needs them (checklist topic 19).
- **Collision groups**: who collides with whom, who only detects whom.
- **Determinism**: needed for replays, networking or reproducible tests?

## Choosing a solution

- Simple shapes (boxes, circles, tiles) written for the game cover most 2D games and stay
  deterministic.
- A physics engine (the engine's own, or a popular maintained library) when play needs
  rigid bodies, joints or stacking.
- When determinism matters, check that the candidate guarantees it across machines: many
  do not.

## Rules for the implementer

- Physics runs in the fixed simulation step, never with a variable frame delta.
- One unit system (pixels or metres) for the whole game, written down.
- Never teleport a rigid body by setting its position: use the engine's way (velocity,
  or a kinematic body).
- Fast small objects tunnel through thin walls: use continuous collision, sub-steps or a
  ray cast for bullets.
- Collision layers are named in one place, never as bare numbers in the code.

## How to verify

- Unit tests on the collision code: overlaps, resolution, and a fast object against a
  thin wall.
- A headless scenario repeats with the same result when determinism is required.
- Strange behaviour in play (jitter, stuck bodies) is reported by the human; ask for the
  situation and reproduce it in a test.
