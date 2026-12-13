---
name: gameplay
description: Use when the user asks how to make movement, controls, the camera, enemies or the feel of actions work or feel better. Gameplay craft - the 3C (controls, character, camera), enemy and NPC AI, and game feel (juice).
argument-hint: "[question]"
---

# Gameplay

How the player acts in the world, what acts against them, and how every action feels.

Gameplay questions follow the [shared workflow](../../config/disciplines.md#workflow); read only
the gameplay files they need:

| Gameplay file | Read it for |
|---|---|
| [controls.md](controls.md) | input devices, actions, bindings, remapping, input buffering (the 3C controller) |
| [character.md](character.md) | movement, abilities, states, hitboxes (the 3C character) |
| [camera.md](camera.md) | framing, following, bounds, shake, 3D camera collision (the 3C camera) |
| [ai.md](ai.md) | enemies, NPCs, behaviours, pathfinding, difficulty of opponents |
| [game-feel.md](game-feel.md) | juice: hit stop, shake, squash, particles and sound in sync |

The three Cs are designed together (checklist topic 4): a change to one is checked
against the other two.
