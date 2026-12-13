# engineering: saves

Saving and loading: progress, settings, and how a save survives a new version of the game.

## Design questions

- **What persists** between sessions (checklist topic 13): progress, unlocks, settings,
  a run in progress.
- **When**: checkpoints, autosave, manual save, save on quit.
- **Slots** and cloud saves (a store feature, see the release targets).

## Choosing a solution

- The platform's local storage for small saves, a file in the user data folder on desktop;
  know its size limit and whether writes block.
- A plain format the game controls and can version.
- A store's cloud save mirrors local files; it does not replace them.

## Rules for the implementer

- Every save has a `version` number, and loading runs migrations from older versions.
- Settings and progress are separate files: resetting one keeps the other.
- Write to a temporary file, then rename it over the old save, so that a crash never
  leaves a half-written save.
- Save data, never code: no save format that can run scripts when loaded (some engine
  resource formats can).
- A save that fails to load is reported to the player and kept aside, never overwritten.

## How to verify

- A round-trip test: save, load, and compare the state.
- A test loads a committed save of each older version through the migrations.
- A test loads a corrupt save and checks the game starts with defaults.
