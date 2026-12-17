# gameplay: controls

The controller of the 3C: input devices, the actions the player triggers, bindings and
remapping, and how input reaches the game.

## Design questions

- **Devices** per platform: keyboard and mouse, gamepad, touch (checklist topic 20).
- **Action list**: each action, its default binding per device, and whether it is
  pressed, held or toggled.
- **Forgiveness**: input buffering and its window (a jump pressed just before landing).
- **Remapping**: required on desktop; say if the scope leaves it out and why.

## Choosing a solution

- The engine's input mapping (named actions, runtime rebinding) when there is one;
  otherwise a small action layer written for the game.
- Layout-independent key codes, so that bindings follow key positions on every keyboard.
- Gamepad support for the common controllers of the targets, with a mapping database when
  the platform does not standardise them.

## Rules for the implementer

- Gameplay reads **actions**, never keys or buttons: one input layer maps devices to
  actions, and is the only code that knows about devices.
- Sample input once per simulation step, and keep buffered presses for a few steps.
- Stick input has a dead zone; diagonal movement is normalised.
- Stop the platform's default action for the game's keys (in a browser, arrows and space
  scroll the page); some platforms report a gamepad only after its first button press.
- The input layer accepts scripted input, so that bots, tests and replays drive the game
  the same way a player does.

## How to verify

- Unit tests drive actions through the input layer, never through device events.
- The headless run plays through scripted actions.
- How responsive the controls feel is judged by the human, on each target device.
