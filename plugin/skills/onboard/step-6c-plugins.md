# 6c. plugins

Step id `plugins`, skippable, after `tests` and before `workflow`. Propose Claude Code plugins
that fit the game, and show what each one costs and runs before the user decides. Redoing it
asks again for every plugin.

First, even when the user skips the step, run
`python3 "${CLAUDE_SKILL_DIR}/../../scripts/process_plugins.py" --project-dir . --user-only` and
pass on each line it prints, with its command: unattended runs would not load that plugin.

Nothing is installed or configured here: never run an install command and never edit plugin
settings.

1. **Candidates.** Name no plugin or repository from memory, and recommend none by
   default: lists rot and steer every project to the same products. Research the current
   options (WebSearch, WebFetch), as the `tech` skill does, and keep only what fits the
   stack document (`docs/design/stack.md`) and the genre in the design doc; say nothing
   about the others. Kinds to search:
   - **engine bridge** (an MCP server that drives the editor), for the project's engine.
     None for a project without an engine;
   - **workflow or design plugin** (skills, agents or whole-workflow plugins for that
     engine, stack or genre);
   - **one-shot generator** (builds a game from a prompt): at most a prototype before the
     ticket flow, never a replacement for it;
   - **sound or art plugin** (BYOK included), only when the design doc calls for generated
     art or sound.

   Judge each on: fit with the stack document and genre; maintenance (recent commits or
   releases); popularity (stars, installs, mentions); overlap with tgma roles; what it runs
   on the PC (hooks, MCP servers, scripts); cost in context; a clear licence and cost. Keep
   each candidate's URL. Mark any claim you could not verify (that it exists, what it
   installs, that it meets a criterion) "unverified" instead of guessing. With no candidate
   that fits, say so and mark the step done.
2. **Cost card.** Before asking, show for each candidate, read from its manifest
   (`.claude-plugin/plugin.json`, `skills/`, `agents/`, `hooks/`, `.mcp.json`) when it can
   be fetched, and "unknown" otherwise:
   - **Context**: the number of skills and agents, whose names and descriptions are added
     to every session and so use context and quota;
   - **Overlap**: which tgma role it overlaps (`designer`, `implementer`, `reviewer`...)
     and which one wins: tgma's flow stays the default, so the plugin is used only where it
     adds something tgma does not do;
   - **Runs on your PC**: hooks, MCP servers (command and arguments) and scripts it ships.
     Say plainly that these run with the user's rights.
3. **Consent.** Ask for each plugin separately (AskUserQuestion: install, later, no), with
   "no" recommended when the cost card shows a large overlap or an unknown. Record the
   answers in `.tgma/onboarding.json` (`"plugins": {"<name>": "install"}`, or `later`,
   `no`).
4. **Install.** The user installs it themselves. For each "install", only print the
   commands, for example
   `claude plugin marketplace add <owner>/<repo>` then `claude plugin install <plugin>@<marketplace>`,
   and never run them nor edit any plugin settings.
