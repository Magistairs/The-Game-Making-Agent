# gameplay: AI

Enemies, allies and NPCs: what they decide, how they move through the world, and how
hard they are to beat.

## Design questions

- **Role of each opponent**: what it asks of the player (dodge, chase, block, prioritise).
- **Readability**: how the player sees what an enemy is about to do (telegraph, timing).
- **Behaviours**: patrol, chase, attack, flee, and what triggers each.
- **Difficulty levers**: reaction time, accuracy, numbers, aggression. Fair opponents
  are predictable, not perfect.

## Choosing a solution

- A finite state machine per agent covers most small games; behaviour trees or utility
  scores only when behaviours multiply, and a library for them only with many agent types.
- Pathfinding: the engine's navigation or grid search when it has them; otherwise A* on a
  grid is a few dozen lines.

## Rules for the implementer

- AI reads the same game state as the player sees and acts through the same actions as
  the player, so that it cannot cheat by accident.
- Decisions run at a fixed rate (several times a second), not every frame, and pathfinding
  is cached or spread over frames.
- Every attack has a telegraph that lasts long enough to react to, as a named value.
- AI randomness uses the seeded generator.

## How to verify

- Unit tests on decisions: in this state, the agent picks this behaviour.
- Headless fights between a scripted player and the AI report win rate and time to kill,
  compared with the design targets.
- Whether opponents feel fair and readable is the human's call.
