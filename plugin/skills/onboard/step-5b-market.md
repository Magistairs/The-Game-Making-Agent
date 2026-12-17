# 5b. market

Step id `market`, skippable, after the definition and before the tech. For a `tool`, the
market is the **comparable tools** and their users: read "game" as "tool" and "gameplay" as
"use". When the design doc or the user says the project is not published, this step and
`voice` are not offered: add both to `skipped`, and step 6 writes `distribution` `["none"]`.

1. Ask the **target audience**, the **target platforms** (from the design doc), the
   **business model** (free, paid, free to play, none) and **what gets published**: game
   only (recommended) or game and source code. Then propose a licence and say why:
   - game only: all rights reserved, `"license": "UNLICENSED"` (or the stack manifest's
     equivalent), no open-source `LICENSE` file;
   - game and source code: a permissive licence for the code (such as MIT or Apache-2.0) and
     a separate one for the assets and the name (all rights reserved, or a non-commercial
     Creative Commons licence), so nobody can republish the game as it is.

   Say that AI-generated assets may not be protected by copyright in some countries (US
   Copyright Office guidance), so the code, the name and the design are what is protected.
2. Pick **4 to 6 popular or representative comparable games** close to the pitch and core
   loop, look them up (WebSearch, WebFetch) and keep each source URL. Without web access,
   mark every claim `estimate`. Never invent sales or player figures. Say what each does
   that matters for this game.
3. Say **what this game brings that they do not**, then sort the takeaways into **What works
   / what we take**, **What we improve**, **What we ignore** (deliberate out-of-scope
   choices, candidate anti-pillars) and **What we do differently**, and finish with
   **Conclusions** for the scope and first milestone. **Present the comparables, buckets and
   conclusions in chat before writing any file**: never write `market.md` silently.
4. **Market-driven questions**, always: at least one AskUserQuestion round of 2 to 4
   questions on these findings, with trade-offs: which proven pattern to adopt, which
   competitor pain point to target, which feature trap to ignore, how to sharpen the
   differentiation.
5. **Too close check**: start from the `originality` matches of `.tgma/onboarding.json`
   (step 5) and search again only for comparables they miss. If the idea is nearly one
   existing game (same core loop, theme and hook, no clear difference), say so, name it, and
   ask how to make it their own (a twist on the loop, setting, audience or constraint).
   Update the design doc with the answer.
6. Write `docs/design/market.md`, in the document language, with the sections **Target
   audience**, **Comparable games** (what it is, link, what we take), the four buckets,
   **What this game brings**, **Conclusions**, **Decisions** (answers of item 4),
   **Platforms**, **Business model** and **Licence** (what gets published, the code licence,
   the assets and name licence). Every claim has a source link or says "estimate". Show the
   draft and get the user's confirmation before committing it.
7. **Sync back** into the design doc what the answers change: pillars and anti-pillars,
   references, scope or first milestone.
