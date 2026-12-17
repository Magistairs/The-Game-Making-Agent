# ui: accessibility

Options and defaults that let more players play: motor, vision, hearing, cognition, and
motion or flash sensitivity.

## Design questions

- **Baseline for every game**: remappable controls, readable text size, colour never the
  only signal, subtitles for speech, volume per bus, and a setting to reduce shake and
  flashes.
- **Difficulty and assist options** that fit the pillars (slower game speed, more health,
  skip a section).
- **Hold and timing**: can held inputs be toggles, are there time limits a player can
  extend?
- References: the Game Accessibility Guidelines (basic level first) and the platform
  holders' accessibility guidelines.

## Choosing a solution

- No dependency: options live in the settings and the systems they change read them.
- Native UI (the engine's focus system, page elements in a browser) brings keyboard
  navigation and screen reader labels.

## Rules for the implementer

- Information shown by colour also has a shape, icon or text.
- No flashing more than three times a second, and large flashes obey the
  reduce-flashes setting.
- Text meets a contrast ratio of at least 4.5 to 1 against its background.
- Shake, hit stop and camera motion read the reduce-motion setting.
- New options go into the existing settings screen, never a separate one.

## How to verify

- A script checks text contrast from the palette or theme.
- A capture passed through a colour blindness simulation keeps gameplay objects
  distinguishable.
- Tests: with reduce-motion on, shake is zero; every action can be rebound.
- Real use by players who need the options is the human's call.
