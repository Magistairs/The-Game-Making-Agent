# gameplay: character

The character of the 3C: what the player controls, how it moves, its abilities and
states, and how it touches the world.

## Design questions

- **Abilities** and their parameters: speed, acceleration, jump height and duration, dash
  distance, attack range (checklist topic 4).
- **Movement model**: precise and snappy, or weighty with momentum.
- **Forgiveness**: coyote time, jump buffering, variable jump height, corner correction.
- **States**: idle, move, jump, fall, attack, hurt, dead, and which can cancel which.
- **Level metrics**: the distances the abilities allow, which level design must respect
  ([game-design/level-design.md](../game-design/level-design.md)).

## Choosing a solution

- No dependency for movement itself: it is the heart of the feel and must stay tunable.

## Rules for the implementer

- A kinematic controller for the player by default (physics-driven players feel loose); a
  physics-driven body only when momentum and pushes are the point.
- Movement parameters are named values in one place, in units per second, so that a
  designer can tune them; derive gravity and jump speed from the wanted height and time.
- States live in one state machine; animation and sound react to state changes, never
  the other way round.
- Hitboxes (what hurts) and hurtboxes (what can be hurt) are separate shapes.

## How to verify

- Unit tests on the movement maths: the jump reaches its designed height and duration,
  coyote time and buffering windows hold.
- A scripted run crosses a test course built from the level metrics.
- The feel is judged by the human in play.
