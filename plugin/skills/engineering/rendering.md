# engineering: rendering

Drawing the game: resolution and scaling, layers and draw order, sprites and meshes,
shaders and lighting.

## Design questions

- **Perspective and style**: 2D, 2.5D or 3D, pixel art or smooth, from the look and feel
  (checklist topic 17).
- **Resolution strategy**: a fixed internal resolution scaled to the window (integer
  steps for pixel art), or drawing at the window's size.
- **Layers**: background, world, effects, HUD, and what draws on top of what.
- **Targets**: the weakest device to support (checklist topic 20).

## Choosing a solution

- The simplest renderer for the final scope: a 2D drawing API for small 2D games, a
  GPU-accelerated 2D renderer for many sprites or shaders, a 3D engine for 3D.
- Check the renderer on the weakest target: web exports often run a reduced renderer.
- One resolution and scaling mode, chosen once for the whole game.

## Rules for the implementer

- Draw from state only: rendering never changes the game state.
- Render at the display's pixel density, and turn texture filtering off for pixel art.
- Load and decode every image before the game starts; never draw a missing image
  silently.
- Group draws by texture (sprite sheets, atlases) once there are many sprites.
- Respect the coherence contract of the look and feel: camera perspective, outline,
  shading and palette ([art/art-direction.md](../art/art-direction.md)).

## How to verify

- A capture (`toolchain.capture`) compared with `docs/design/references/` and the look and
  feel section. Without it, say the rendering is unchecked.
- Captures at two window sizes when scaling changed.
- The visual result is the human's call at review.
