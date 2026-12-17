# engineering: performance

Frame rate, memory, load time and download size, measured against budgets.

## Design questions

- **Budgets**: target frame rate (frame time 16.6 ms at 60 frames per second) on the
  weakest target device, maximum load time, maximum download size (checklist topic 20).
- **Worst case**: the largest entity count, effect count and level size of the final
  scope (checklist topic 19).

## Choosing a solution

- The stack's own profiler first, then a debug overlay with frame and step times.
- No optimisation library before a measurement shows the need, on the weakest target
  rather than the development machine.

## Rules for the implementer

- Measure before optimising, and say in the PR what was measured, before and after.
- No allocation in the per-frame path of hot code: reuse objects (pools) for bullets,
  particles and enemies.
- A spatial grid or hash for proximity queries once entities count in the hundreds.
- Load assets once, at start or at level load, never during play.
- Keep the build within the size budget: compress images and audio, drop unused assets.

## How to verify

- A stress scenario (the worst case of the final scope) run headless reports the
  simulation time per step in the metrics line. Headless runs measure the rules, not
  the rendering.
- Rendering cost is measured with a window, by `toolchain.capture` or by the human.
- Other work on the PC (the runner's agents, a test run) inflates a frame time, CPU time
  included: keep the fastest of several short series, and when the load exceeds the number of
  cores, report the figure as unreliable instead of failing.
- Frame rates collected from players are the worst second of a session, not its average, which
  hides the drops.
- Build size is checked after `toolchain.build`.
