# audio: mixing

How everything is played together: buses, volumes, ducking, loudness, spatial sound and
the audio settings.

## Design questions

- **Buses**: master, music, effects, interface, voice; the player can set at least
  master, music and effects.
- **Priorities**: which sounds duck the music (dialogue, important cues).
- **Loudness target**: one level for all music and one for effects, so that no file is
  much louder than the others.
- **Spatial sound**: does distance or direction matter for play?

## Choosing a solution

- The stack's bus or gain system: a small game needs no mixing library.
- A loudness normalisation tool run on new files, when the human has installed one.

## Rules for the implementer

- Every sound plays on a bus; volumes set in the settings apply to buses, never to single
  sounds.
- Volumes are stored as linear values in the settings and converted to decibels in one
  place.
- Audio settings are saved with the other settings ([engineering/saves.md](../engineering/saves.md)).
- The game starts at a moderate master volume, never at full scale.

## How to verify

- A test sets each bus volume and checks the bus gain.
- A loudness script reports each file against the target, when the tool exists.
- The balance of the mix is the human's call, with headphones and speakers.
