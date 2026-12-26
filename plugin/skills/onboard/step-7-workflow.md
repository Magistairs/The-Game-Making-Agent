# 7. workflow

Ask:
- Claude plan: **Pro**, **Max**, **Ultra** or **Other**, with the quota
  trade-off in three sentences: "Parallel tickets get no more work out of a plan, they only use
  up its quota sooner. Lanes beyond what the project can use in parallel produce conflicting
  PRs, not more work. A bigger model uses the quota up much faster too, so Sonnet does the
  frequent work and Opus is kept for the designer, which runs rarely."
- On **Pro** (or a small **Other**): offer the pause as a usage saver. With
  `pauseWhenUserActiveMinutes` `0` (default) the runner works while the user uses Claude;
  with `15`, a ticket starts only after 15 idle minutes. Write `0` unless they pick a number.
- "Use the security agent?": **Yes** or **No**. Explain it in two sentences: "It checks each PR
  that changes hooks, permissions, scripts or dependencies, and regularly sweeps the whole
  repository for vulnerabilities. Each check and each sweep uses your plan's quota." Read the
  visibility with `gh repo view --json visibility`, and recommend:
  - **private** (or internal) repository: **No**, because nobody outside can open an issue or
    a PR there. On **Pro**, also give the quota as a reason: the plan's is small, and the
    tickets need it;
  - **public** repository: **Yes**.

  Say what **No** means: the user sees every PR that touches a sensitive file and confirms
  these files, and none of them merges alone; nobody but the final review looks at them first.
- Backends (optional, say so): **Claude only** (recommended, nothing to set up) or
  **Claude + OpenRouter free models**. One line each: Claude only uses the plan's quota
  alone, at top quality; OpenRouter adds a free `basic` tier for mechanical tickets
  (`floor:basic`): no Claude quota, a free key, a small daily limit, lower quality, a Claude
  cross-review of every PR. Do not offer `agy` as a backend: it makes images by default, and
  runs code only for tickets the human labels `backend:agy`. Once
  the config is written, run
  `python3 "${CLAUDE_SKILL_DIR}/../../scripts/onboard_backends.py" --choice <claude|openrouter> --config-path .tgma/config.json`
  and relay what it says is missing (never ask for the key itself); it can be rerun later.
- Designer ambition. First explain: the `designer` is an unattended agent that reads the
  design docs and proposes tickets (`status:proposed`) for the user to accept or refuse in
  triage; it never writes code or merges. The ambition says how far it proposes:
  **Essential** (recommended: only what the current milestone needs), **Beneficial** (also
  what clearly improves the core loop) or **Optional** (also nice-to-haves and experiments).
- Working window: always (recommended on a PC that stays on), or a night window such as
  22:00 to 07:00.
- "Merge changes to existing features automatically?": **Yes** (default, recommended) or No.
- "Merge new features automatically?": **Yes** (default, recommended) or No.
- "Merge bug fixes automatically?": **Yes** (default, recommended) or No.

Before asking the last three, explain them: the user decides at triage, where accepting a
ticket is the decision. Apply the [ticket batch question](../ticket/SKILL.md) here. Explain that size, taste and sensitive files can still stop a merge. Normally the runner merges an eligible PR once the
final review approved and the tests passed; on no every such PR waits for `/tgma:present`. With
yes, there are two ways to check work before it is merged:
- label the ticket `merge:present` at triage, to see that one PR first;
- make the idea a prototype, to try it on its own branch before adopting it.

PRs that touch sensitive files (hooks, `.claude/`, the config, the toolchain...) always come
back to the user, whatever the answers. Chores and workflow tickets follow the bug fix
answer (same key).

Write the plan as `claudePlan` (`pro`, `max5`, `max20` or `other`; `max5` is Max, `max20` is Ultra) and
propose the preset's `parallelism` and `maintenanceLanes` from `presets.<plan>` of
[settings-schema.json](../../config/settings-schema.json) (`other` uses `pro`). Say that a
run mostly waits for the tests, so a second lane can use that time (Pro starts with one to
spare quota), and that more lanes burn the 5-hour quota faster. The user may change each
value. Copy from the preset `roles.<role>.model` and `.effort`, `triggers.<agent>` and its
`settings` (each sets `lint.maxEffort` to `high`, so that the config lint accepts its efforts).
A dotted key of `presets.<plan>.settings` expands into nested JSON objects in
`.tgma/config.json`: `"lint.maxEffort": "high"` is written `"lint": { "maxEffort": "high" }`,
never as a flat `"lint.maxEffort"` key. The example below is the `pro` preset.

Then write `.tgma/config.json`. The `toolchain` values are placeholders: write the commands
of step 6, its `distribution` and `ci`, and on a pre-existing project its `phase` and
`designDocs`. The three merge answers are `autoMerge.featureChanges`, `autoMerge.newFeatures`
and `autoMerge.fixes`; add no other `autoMerge` key, except for *Audio paths* below. Always write the security agent answer as
`securityAgent` (`true` or `false`). With `false`, leave out `roles.security`,
`roles.securitySweep` and `triggers.security`, those of the preset included.

**Audio paths.** When the project has an audio direction (step `audio` done) or an audio
source (step 6d), add the globs of its audio files to `autoMerge.excludedPaths` and say so in
one line: tests cannot hear a sound, so the user hears each change before it merges. Take the
folders from the **Pipeline** line, the stack document or the existing files, else
`assets/audio/**`. In a folder that mixes types, use one entry per extension, such as
`assets/*.ogg` (a `*` only in the last name). Keep the entries already there. When you create
the key and `autoMerge.sensitive` is not `true`, it replaces its default: also add the entries of `paths` of
[sensitive-paths.json](../../config/sensitive-paths.json) that its `alwaysPresent` lacks,
only those the project has (for `tools/test.py`, its own test script).

```json
{
  "documentLanguage": "<code>",
  "projectType": "<game or tool, from step 1>",
  "baseBranch": "main",
  "phase": "define",
  "claudePlan": "pro",
  "parallelism": 1,
  "maintenanceLanes": 1,
  "window": null,
  "pauseWhenUserActiveMinutes": 0,
  "ambition": "essential",
  "securityAgent": true,
  "autoMerge": { "fixes": true, "featureChanges": true, "newFeatures": true },
  "distribution": ["web-static"],
  "ci": "runner",
  "toolchain": {
    "install": "<install command>",
    "build": "<build command>",
    "test": "<test command>",
    "headless": "<headless command>",
    "capture": "<capture command>",
    "serve": null,
    "play": "<play command>",
    "allow": ["<build command>", "<test command>"]
  },
  "lint": { "maxEffort": "high" },
  "roles": {
    "implementer": { "model": "sonnet", "effort": "medium", "maxTurns": 150 },
    "security": { "model": "sonnet", "effort": "medium" },
    "securitySweep": { "model": "opus", "effort": "high" },
    "improver": { "model": "opus", "effort": "high" },
    "designer": { "model": "opus", "effort": "medium" },
    "gardener": { "model": "opus", "effort": "medium" },
    "playtester": { "model": "sonnet", "effort": "medium" }
  },
  "triggers": {
    "gardener": { "mergedPrs": 10 },
    "security": { "mergedPrs": 5 },
    "designer": { "mergedPrs": 10 },
    "improver": { "mergedPrs": 10 },
    "playtester": { "mergedPrs": 5 }
  }
}
```
