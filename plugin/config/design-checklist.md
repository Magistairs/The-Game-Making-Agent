# Design checklist

The topics that `/tgma:onboard` (step 5) and `/tgma:onboard design` explore with the user.
Each topic ends in one state: **decided**, **open** or **not relevant** (see *How to explore
a topic* below). Each row says what a decision must hold and what an open topic blocks.

| # | Topic | A decision holds | While open, it blocks |
|---|---|---|---|
| 1 | Pitch and hook | one or two sentences, and the hook: why play this rather than its references, in one sentence a player would say, checkable by a playtest | every other topic's tone |
| 2 | References and differences | close games (mechanics only), and what differs | the original mechanics, the hook |
| 3 | Audience | who plays, session length, skill level | difficulty, tutorial, UI |
| 4 | 3C | character abilities and feel, camera, controls per input device | the scaffold and any gameplay ticket |
| 5 | Core loop | what the player does every few seconds, every minute, every session | all gameplay tickets |
| 6 | Core tension | the trade-off the player keeps making, and what they risk, checkable by a playtest | mechanics, economy, difficulty |
| 7 | Pillars and anti-pillars | up to 3 things the game does, and up to 3 it will never do, each checkable by a playtest; a game also gets one **tone** line: the feeling it aims at, in the user's words, or the pillar that already says it (topics 17 and 18 cite it) | feature triage |
| 8 | Mechanics and interactions | each mechanic, why it serves the loop, how mechanics combine | tickets for that mechanic |
| 9 | Economy and resources | resources, sources, sinks, rough numbers | rewards, shops, upgrades |
| 10 | Progression and difficulty | what changes over time and how success is checked | levels and unlocks |
| 11 | Content plan | levels, units, items, with rough counts | content tickets, the tech choice |
| 12 | Failure and win states | how a run ends, what failing costs | the final goal, game-over flow |
| 13 | Session structure and meta | run length, saves, what persists between sessions | save system, menus |
| 14 | Player onboarding (tutorial) | how the player learns the rules | tutorial tickets |
| 15 | UI and HUD | what is shown, when, on each input | UI tickets |
| 16 | Feedback and juice | how actions feel (effects, shake, sound cues) | polish tickets |
| 17 | Look and feel | visual direction and production constraints agreed in step `look` | art tickets |
| 18 | Audio direction | sound direction and production constraints agreed in step `audio` | audio tickets |
| 19 | Final scope | 2D or 3D, content size, entity count, physics, networking, saves, what is out | the tech step |
| 20 | Platforms and inputs | targets and input devices | the tech step, controls |
| 21 | First milestone | the smallest version that proves the core loop, and which pillar (or, for a game, tension) it proves; what is in and out | the first tickets |
| 22 | Fun pillars | intended experience, how to test it and any measurable targets | playtest report and designer follow-up |

## Applies to

Topics 1, 2, 3, 5, 7, 19, 20 and 21 apply to every project type, read with the tool wording
below for a `tool` (`projectType` in `.tgma/config.json`). The others are **game only**
(4, 6, 8 to 18 and 22): skip them for a tool, or replace them as follows.

| Game topic | Tool transposition |
|---|---|
| 1 Pitch and hook | Pitch: what the tool does, for whom, and why it is worth using |
| 2 References and differences | Comparable tools, and what differs |
| 4 3C, 15 UI and HUD | Interface: how the user drives the tool (commands, files, screens) |
| 5 Core loop | Core loop: what the user does every minute, every day, every project |
| 6 Core tension, 8 Mechanics | Main features, and the trade-off they keep hard |
| 14 Player onboarding | First use: how a new user gets to a first result |

A tool also gets a topic of its own, **User story**, right after the pitch: who the user is, what
they did by hand, why it failed and what they want instead, as one short story they confirmed.
Ask for it as [step 5](../skills/onboard/step-5-definition.md) says, not with options. While
open, it blocks the main features and feature triage.

For a tool, add the project's **test strategy** (functional tests that exercise the product
as a user does) to the first milestone's topic, or as a topic of its own. A game gets the
same topic: headless playthroughs and captures.

## How to explore a topic

Use matching project or installed guidance when available. Keep open decisions explicit
and continue with the project brief when no specialist skill applies.

1. Propose 2 to 3 concrete options with their trade-off, the recommended one first (no open
   questions). Build them from what the user already said.
2. Challenge weak or generic answers, and propose a twist when the answer is the genre
   average.
3. Record the state:
   - **decided**: the user confirmed an option. Write it in the design doc (`docs/design/game.md`, or `product.md` for a tool).
   - **open**: the user wants to decide later, maybe after a prototype. Say what it blocks
     (last column). Never force a decision.
   - **not relevant**: the topic does not apply to this project. Write one line why.

A topic must be visited at least once before onboarding moves to the tech step.
