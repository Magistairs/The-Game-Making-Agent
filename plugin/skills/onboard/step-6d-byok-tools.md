# 6d. byok-tools

Step id `byok-tools`. Run only for a game whose owner requests this pass or whose
project requires an asset pipeline. Skipping keeps the agreed direction and grants
no permission to generate, purchase or license assets. Never ask for, read or commit keys.

Use the [shared workflow](../../config/plugins.md#workflow) for existing processes.
Keep approved sources. Research new ones only when the user explicitly asks.

1. **Read** the `Look and feel` and `Audio direction` sections of `docs/design/game.md`:
   style, perspective, palette, animation needs; music style, effects, procedural or
   authored.
2. **Research and present (only on request).** Name no site, library or API from memory and recommend none by
   default. Research the current options (WebSearch, WebFetch), as the `decide` skill does for a technical choice,
   for each kind of source the direction needs: **generation APIs with the user's key**
   (BYOK, Bring Your Own Key: their own account or key, no tgma billing) for images, music,
   effects or voice; **free or royalty-free asset packs**; **procedural or code-based
   generation** (no external account); **manual creation**. Judge each on licence and attribution, cost, quality for
   the coherence contract, fit with the stack document, and whether agents can run it
   unattended. Say what each produces and how assets enter the repository (manual download,
   a script the user runs, build-time generation, committed by the user). Keep each URL;
   mark unverified claims (price, licence, API) "unverified".
3. **Select and record.** Ask for the **art** and **audio** sources (one or more each, or
   "pure procedural"). The selections include the installed processes chosen: their
   *Pipeline* line points to `docs/design/art-pipeline.md` rather than repeating it. Write
   them to `docs/design/game.md` under **Art direction** and **Audio direction** (created if
   missing), each with a **Pipeline:** line (source, what it makes, where it lands,
   committed or runtime), and its references and style lines from step 5. Record them in
   `.tgma/onboarding.json` as kebab-case identifiers, no fixed list:
   `"byokTools": {"art": ["<source-id>"], "audio": ["<source-id>"]}`. It is a record of the
   choice only: never write it to `.tgma/config.json`. When that file already exists and an
   audio source was chosen, apply *Audio paths* of [step 7](step-7-workflow.md) now.
