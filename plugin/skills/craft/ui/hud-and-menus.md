# ui: HUD and menus

The screens around play (title, settings, pause, game over) and the HUD during play:
their layout, scaling and navigation.

## Design questions

- **Screen list** and the flow between them
  ([engineering/architecture.md](../engineering/architecture.md)).
- **HUD content**: what the player must know at a glance, and when each item shows
  (checklist topic 15).
- **Inputs**: every menu is usable with each input device of the targets, gamepad
  included.
- **Sizes**: the smallest and largest window or screen, and the safe area on TVs and
  phones.

## Choosing a solution

- The engine's UI system when there is one (anchors, containers, themes, focus).
- In a browser, page elements over the canvas give crisp text, focus and screen reader
  support; menus drawn on the canvas lose them.
- A UI library only for complex screens (inventories, editors).

## Rules for the implementer

- UI reads game state and sends actions; it holds no game rules.
- Layout by anchors and containers, never by absolute positions tuned to one size.
- Every menu has a default focused element and works with keyboard, gamepad and pointer.
- Pause stops the simulation, not the UI.
- All text comes from the string tables ([localisation.md](localisation.md)); fonts,
  colours and sizes come from one theme or style sheet. The game ships its font: a system font
  has other widths on each device, so a text that fits in a capture overflows on a phone.

## How to verify

- UI tests drive menus through actions (confirm, back, move focus), not clicks only.
- Captures at the smallest and largest supported sizes, and of every variant of a card or
  list item, the longest text included.
- Clarity and look are the human's call.
