# 6c. plugins

Step id `plugins`. Run only on request or when required by the project.

1. **Start with the user's choices.** Match the skills already named in project rules,
   design docs or this session to their tasks. Local guidance needs no marketplace.
   For background use, check project scope with
   `python3 "${CLAUDE_SKILL_DIR}/../../scripts/process_plugins.py" --project-dir . --summary`.
   For each plugin with a `hooks:` line, say in one sentence, with no question, that its hooks
   run in every unattended session of the project, reviews included.
   Use `--user-only` to diagnose interactive-only plugins. Report only relevant gaps.
   With consent record each preferred skill's exact name and scope in the existing rules.
   Stop here unless the user wants new plugins.

   Research alternatives with WebSearch and WebFetch only when explicitly requested.
   Keep candidates relevant to the stated need, design and stack. Cite sources for
   maintenance, licence and price. Label unknowns and unverified claims.
2. **Cost card.** Before asking, show for each candidate, read from its manifest
   (`.claude-plugin/plugin.json`, `skills/`, `agents/`, `hooks/`, `.mcp.json`) when it can
   be fetched, and "unknown" otherwise:
   - **Context**: the number of skills and agents, whose names and descriptions are added
     to every session and so use context and quota;
   - **Overlap**: which tgma role it overlaps (`designer`, `implementer`, `reviewer`...)
     and let the user pick which skill to use for each task. Keep runner checks and
     permissions. Include cross-cutting preferences such as coding and comment style.
     With consent record the exact skill name and scope in existing project rules.
   - **Runs on your PC**: hooks, MCP servers (command and arguments) and scripts it ships.
     Say plainly that these run with the user's rights.
3. **Consent.** Ask for each plugin separately (AskUserQuestion: install, later, no), with
   "no" recommended when the cost card shows an unresolved conflict or an unknown. Record the
   answers in `.tgma/onboarding.json` (`"plugins": {"<name>": "install"}`, or `later`,
   `no`).
4. **Install.** The user installs it themselves. For each "install", only print the
   commands, for example
   `claude plugin marketplace add <owner>/<repo>` then `claude plugin install <plugin>@<marketplace>`,
   and never run them nor edit any plugin settings. For unattended use show the project
   scope command from [the plugin guide](../../config/plugins.md) and explain the settings commit.
   Once the user has installed one at project scope, run the summary of item 1 again and say
   the same sentence about its hooks.
   Enable no unattended agent implicitly. Revisit other skipped steps only on request.
