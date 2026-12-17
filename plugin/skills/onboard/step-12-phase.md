# 12. phase

Step id `phase`, the last one. Ask the human which phase the project is in. The phases, in
order:
- `define`: idea, core loop, audience, market, platform, tech
- `prototype`: the core mechanics only, to prove the fun
- `production`: the game as defined
- `expansion` (optional): polish and extra features before release
- `release`: versioned builds, distribution, marketing
- `live` (optional): versions, patches, changelogs, devlogs, player feedback

1. The current phase is `phase` in `.tgma/config.json` (missing means `production`).
2. Ask with `AskUserQuestion`, which takes at most 4 options: the current phase first
   (recommended), then the three that follow it in the list above, going back to `define`
   after `live`. Name the two remaining phases in the question, so that the human can type
   one under "Other".
3. If the human keeps the current phase, nothing changes in `.tgma/config.json`. Otherwise
   write their answer as `phase` and commit it (through an issue and a PR if `main` is
   already on GitHub).
