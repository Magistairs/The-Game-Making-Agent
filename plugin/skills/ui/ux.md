# ui: UX

How the player understands the game: readability, feedback, the information shown, and
how a new player learns the rules.

## Design questions

- **First minutes**: what a new player does first, and what they must learn, in order
  (checklist topic 14).
- **Teaching**: by doing (a safe space to try each verb) rather than by text; text only
  for what play cannot show.
- **Feedback**: every action has a visible answer; every failure says why it happened.
- **Information hierarchy**: what matters now is the most visible; the rest waits.
- **Audience** (checklist topic 3): session length and skill level shape all of the above.

## Choosing a solution

Nothing to choose: UX is design. Tutorials use the game's own systems (levels, triggers,
prompts showing the current binding from [gameplay/controls.md](../gameplay/controls.md)).

## Rules for the implementer

- Prompts show the binding of the device in use, read from the input layer, never a
  hard-coded key name.
- A tutorial step ends when the player does the action, not after a timer.
- Errors and refusals (not enough gold, door locked) always give feedback, never a
  silent no-op.
- A first-time flag in the save skips taught steps on later runs.

## How to verify

- A headless bot that knows nothing but the prompts finishes the tutorial.
- A test checks each refused action produces feedback.
- Whether new players understand is learned from human playtests: propose one at each
  milestone.
