---
name: craft
description: Use when the user asks how to design, build or improve part of the game (mechanics, levels, story, controls, camera, enemies, feel, code, art, sound, music, menus, accessibility, translations), or why it misbehaves. To pick a library or engine, use tgma:tech.
argument-hint: "[question]"
---

# Craft

Craft questions follow the [shared workflow](../../config/disciplines.md#workflow). Read only
the files the question needs:

| Discipline | The question is about | Read |
|---|---|---|
| Game design | the verbs, the core loop, the core tension, mechanics and how they combine, pillars | [core-loop.md](game-design/core-loop.md) |
| Game design | resources, economy, progression, difficulty, tuning numbers | [systems-and-balance.md](game-design/systems-and-balance.md) |
| Game design | levels, maps, encounters, pacing inside a level | [level-design.md](game-design/level-design.md) |
| Game design | story, characters, dialogue, writing, world, lore | [narrative.md](game-design/narrative.md) |
| Game design | generated levels, loot, worlds, seeds | [procedural-generation.md](game-design/procedural-generation.md) |
| Gameplay | input devices, actions, bindings, remapping, input buffering (the 3C controller) | [controls.md](gameplay/controls.md) |
| Gameplay | movement, abilities, states, hitboxes (the 3C character) | [character.md](gameplay/character.md) |
| Gameplay | framing, following, bounds, shake, 3D camera collision (the 3C camera) | [camera.md](gameplay/camera.md) |
| Gameplay | enemies, NPCs, behaviours, pathfinding, difficulty of opponents | [ai.md](gameplay/ai.md) |
| Gameplay | juice: hit stop, shake, squash, particles and sound in sync | [game-feel.md](gameplay/game-feel.md) |
| Engineering | the game loop, time steps, game state, scenes, data, structure of the code | [architecture.md](engineering/architecture.md) |
| Engineering | drawing, resolution and scaling, layers, sprites, shaders, 3D lighting | [rendering.md](engineering/rendering.md) |
| Engineering | collisions, rigid bodies, triggers, tunnelling, determinism | [physics.md](engineering/physics.md) |
| Engineering | saving and loading progress and settings, save versions | [saves.md](engineering/saves.md) |
| Engineering | multiplayer, servers, leaderboards, latency | [networking.md](engineering/networking.md) |
| Engineering | frame rate, memory, load time, build size | [performance.md](engineering/performance.md) |
| Engineering | debug overlays, cheats, replays, editors and scripts for content | [tools.md](engineering/tools.md) |
| Art | style, references, palette, shapes, readability, the coherence contract | [art-direction.md](art/art-direction.md) |
| Art | sprite frames, skeletal animation, tweens, animation states and timing | [animation.md](art/animation.md) |
| Art | particles, flashes, trails, shaders used as effects | [vfx.md](art/vfx.md) |
| Art | producing, generating, buying, importing, naming and licensing assets | [asset-pipeline.md](art/asset-pipeline.md) |
| Audio | sound effects, feedback sounds, variation, producing them | [sound-design.md](audio/sound-design.md) |
| Audio | music style, loops, transitions, adaptive music, producing it | [music.md](audio/music.md) |
| Audio | buses, volumes, ducking, loudness, spatial sound, audio settings | [mixing.md](audio/mixing.md) |
| UI | HUD, menus, screens, layout, scaling, gamepad navigation | [hud-and-menus.md](ui/hud-and-menus.md) |
| UI | readability, feedback, information shown, tutorial, first use | [ux.md](ui/ux.md) |
| UI | options for players with other abilities: input, vision, hearing, motion, difficulty | [accessibility.md](ui/accessibility.md) |
| UI | translations, text tables, fonts, plurals, text expansion | [localisation.md](ui/localisation.md) |

## Warnings per discipline

- **Game design**: check every answer against the principles below. This skill gives the
  craft; the `decide` skill records the decision in the design docs. Prefer a playable test
  over a debate: when two options stay close, propose a prototype.
- **Gameplay**: the three Cs are designed together (checklist topic 4): a change to one is
  checked against the other two.
- **Engineering**: the project's stack document, `docs/design/stack.md`, gives the toolchain
  and the rules of the stack as a whole; these files give the rules of each part.
- **Art**: this is where agents are weakest: they cannot see without a capture and cannot
  draw freehand. Always say what agents can produce with the stack and what needs a human,
  bought assets or a generation step.
- **Audio**: agents cannot listen. They can wire, name and measure sounds, but every
  judgement of how something sounds goes to the human: say so in each PR that adds audio.
- **UI**: accessibility and localisation are cheap when planned at the start and costly when
  added at the end: raise them at the first milestone even if the user does not.

## Game design principles

Say which one a design answer breaks:

- **Meaningful choices**: a decision matters when its options differ in cost and outcome,
  and the player can foresee part of it. A dominant option is no choice.
- **Clear goals and feedback**: the player always knows what to aim for, sees the result
  of every action at once, and understands why they failed.
- **Challenge matched to skill**: difficulty rises with mastery, with rest beats between
  peaks; boredom below, anxiety above.
- **Easy to learn, hard to master**: few rules, deep combinations. Depth comes from
  interactions between mechanics, not from their number.
- **Teach, test, twist**: introduce one idea safely, test it, then combine or subvert it.
- **Risk and reward**: greater risk pays more, and the player chooses how much to take.
- **Readability before detail**: what matters for play is seen first, in sound and image.
- **Respect the player's time**: short time to fun, little repetition, fair failure with a
  quick retry.
- **Verbs before content**: the loop is fun with grey boxes before any level or art is
  made.
