---
name: engineering
description: Use when the user asks how game code should be built, or why it misbehaves. Game engineering craft - architecture (game loop, state, data), rendering, physics, saves, networking, performance, debug tools. To pick a library or engine, use tgma:tech.
argument-hint: "[question]"
---

# Engineering

The code under the game: how it runs, draws, collides, saves, talks over a network and
stays fast.

Engineering questions follow the [shared workflow](../../config/disciplines.md#workflow); read only
the engineering files they need:

| Engineering file | Read it for |
|---|---|
| [architecture.md](architecture.md) | the game loop, time steps, game state, scenes, data, structure of the code |
| [rendering.md](rendering.md) | drawing, resolution and scaling, layers, sprites, shaders, 3D lighting |
| [physics.md](physics.md) | collisions, rigid bodies, triggers, tunnelling, determinism |
| [saves.md](saves.md) | saving and loading progress and settings, save versions |
| [networking.md](networking.md) | multiplayer, servers, leaderboards, latency |
| [performance.md](performance.md) | frame rate, memory, load time, build size |
| [tools.md](tools.md) | debug overlays, cheats, replays, editors and scripts for content |

The project's stack document, `docs/design/stack.md`, gives the toolchain and the rules of
the stack as a whole; these files give the rules of each part.
