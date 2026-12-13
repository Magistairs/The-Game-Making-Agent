# art: VFX

Visual effects: particles, flashes, trails, screen effects and shaders used to give
feedback or set a mood.

## Design questions

- **Purpose of each effect**: feedback on an action, a telegraph of danger, or mood.
  Effects that hide gameplay are cut.
- **Budget**: how many effects at once in the worst case.
- **Comfort**: flashes and full-screen effects respect the accessibility settings
  ([ui/accessibility.md](../ui/accessibility.md)).

## Choosing a solution

- The engine's particle system when it has one, with a CPU fallback where GPU particles are
  not supported (often web exports).
- Without an engine, a small pooled particle system written for the game is enough in 2D.
- Shaders only when the renderer supports them on every target.

## Rules for the implementer

- Particles come from a pool with a cap; an effect never allocates per particle per
  frame.
- Effects draw on their own layer, above or below gameplay as the art direction says,
  never covering the player's character.
- Colours come from the palette; effect strength and count are named values.
- Effects are presentation: removing them changes no game result.

## How to verify

- A frame sequence from `toolchain.capture` with the effect playing.
- The stress scenario of [engineering/performance.md](../engineering/performance.md)
  includes the worst case of effects.
- Whether an effect reads well is the human's call.
