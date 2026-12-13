# engineering: architecture

The structure every other part sits on: the game loop, time, game state, the flow between
screens, and where data lives.

## Design questions

- **Simulation rate**: a fixed step (for example 60 per second) for the rules, whatever
  the display rate.
- **Game flow**: the screens and states (boot, menu, play, pause, game over) and their
  transitions.
- **Scale**: entity counts from the final scope (checklist topic 19), which decide
  between plain objects and an entity-component system.
- **Determinism**: needed for replays, networking or reproducible bot runs?

## Choosing a solution

- With an engine, its own structure (scenes or nodes, its fixed-rate update): never a
  second architecture fighting it.
- Without one, a display-driven loop with a fixed-step accumulator and plain objects; an
  entity-component system only when entity counts demand it.
- The simplest structure that keeps the rules testable headless wins.

## Rules for the implementer

- **Simulation apart from presentation**: the rules run without rendering, audio or
  input devices, so that tests and headless bots run them; drawing reads state, never
  changes it.
- Fixed simulation step with an accumulator; rendering may interpolate between steps.
- One owner per piece of state; other code asks it or listens to its events.
- Tuning values and content (levels, items, enemies) are data files, not code.
- One seeded random generator for everything that must repeat.
- The headless entry point builds the same game as the real one, minus display.

## How to verify

- Unit tests run the rules with no canvas, scene tree or window.
- The same seed and the same scripted input give the same final state on two runs.
- The headless run exercises the game flow from boot to game over.
