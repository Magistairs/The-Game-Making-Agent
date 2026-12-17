# engineering: tools

The tools that make the game easier to build and test: debug overlays, cheats, replays,
and scripts or editors for content.

## Design questions

- **Debug needs**: what a developer or tester must see (hitboxes, state, frame time, seed).
- **Cheats for testing**: invincibility, level skip, give resources.
- **Content tools**: does content need an editor, or can it stay as data files written by
  agents and checked by scripts?

## Choosing a solution

- The engine's debug drawing and editor extensions when it has them; otherwise an overlay
  drawn last.
- A build flag or debug-build check that strips debug code from release builds.
- Content validators as plain scripts run by the project's test command.

## Rules for the implementer

- Debug tools and cheats are compiled or exported out of release builds.
- An input recorder: the scripted input layer can save a session's actions with its seed
  and replay them, which turns a bug report into a test.
- Content validators run in `toolchain.test`, so that a broken data file fails CI.
- A tool exists for a need the tickets show; never build an editor in advance.

## How to verify

- A release build has no debug overlay or cheat (a test or a check of the build flag).
- A recorded session replays to the same final state.
