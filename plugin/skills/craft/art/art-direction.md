# art: art direction

The look of the game as a whole: style, palette, shape language, readability, and the
coherence contract every asset follows.

## Design questions

- **Style and references** (checklist topic 17), with the files in
  `docs/design/references/` and what to take from each.
- **Palette**: a small set of colours in hex, with the role of each (player, danger,
  background, UI).
- **Readability**: the player, enemies, hazards and pickups stand out from the
  background by value (light against dark) before hue, and by silhouette.
- **Coherence contract**: camera perspective, outline weight and colour, shading and
  lighting model, contrast rules. The look serves the design doc's tone line, which the
  audio direction also cites.
- **Feasibility**: what agents can make in this style with the stack. A style agents can
  produce (geometric, code-drawn, vector, small pixel art, flat colours) beats an ambitious
  one nobody can deliver.
- **Originality**: a character that recalls a famous one (the same hat, colours and outfit) is
  redesigned before its animations are made.

## Choosing a solution

- Free asset packs only under a licence that allows the release; bought or commissioned art
  when the style needs a human; image generation is a human step, licence checked.
- Production details are in [asset-pipeline.md](asset-pipeline.md).

## Rules for the implementer

- Read the look and feel section and the existing art before making any visual change;
  reuse the shared style helpers and palette constants, never a new colour or outline
  style.
- Colours come from the palette, by role name, never as raw hex in drawing code.
- Gameplay-relevant objects keep their readability: test the value contrast, not only
  the hue.

## How to verify

- A capture compared with the references and the coherence contract, one line per point
  of the contract.
- A greyscale version of the capture: gameplay objects still stand out.
- A script can check that the drawn colours belong to the palette.
- Whether it looks good is the human's call.
