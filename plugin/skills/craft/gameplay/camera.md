# gameplay: camera

The camera of the 3C: what the player sees, how the view follows the action, and how it
behaves at the edges of the world.

## Design questions

- **Perspective and framing**: side view, top-down, isometric, third or first person;
  how much is visible ahead of the player (checklist topics 4 and 17). On touch, the thumb
  covers the bottom of the screen: keep the character above it, near the middle.
- **Follow behaviour**: fixed rooms, dead zone, look-ahead in the direction of movement,
  smoothing.
- **Bounds**: the camera never shows outside the level.
- **Shake and zoom**: when, how strong, and the reduce-motion setting that tones them
  down ([ui/accessibility.md](../ui/accessibility.md)).

## Choosing a solution

- The engine's camera when it has follow, limits and smoothing; an addon only for complex
  framing (several targets, cinematic rails).
- Without an engine, a small camera object: one transform applied before the world and
  removed before the HUD.
- In 3D, collision avoidance (a spring arm or a ray cast), or the camera clips into walls.

## Rules for the implementer

- The camera follows a target point, not the character's raw position: add look-ahead
  and a dead zone there.
- Smoothing is frame-rate independent (exponential decay using the frame's delta time).
- For pixel art, round the final camera position to whole pixels, after smoothing.
- Shake is an offset added on top of the follow position, decaying over time, never a
  change to the follow position itself.

## How to verify

- Unit tests: the camera stays inside the bounds, and the target stays inside the dead
  zone after it settles.
- Captures at the level edges and while moving.
- Motion comfort is judged by the human.
