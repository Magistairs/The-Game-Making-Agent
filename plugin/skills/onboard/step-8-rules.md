# 8. rules

**Existing instructions first.** If `CLAUDE.md` or `.claude/CLAUDE.md` exists (the root one
wins if both do), write no second file and no template. Add or update one short section
between `<!-- tgma:begin -->` and `<!-- tgma:end -->` (replace what lies between them, else
append it): the conversation and `documentLanguage` rule, the design doc location
(`docs/design/` or where the definition step found it), and "Keep features inside the current
milestone.". Show the diff and write only after the user agrees.
Never delete or rewrite the user's own rules, agents, commands or skills. Warn, changing
nothing, when a file in `.claude/agents/`, `.claude/commands/` or `.claude/skills/` has the
name of a tgma role or skill (`implementer`, `reviewer`, `designer`, `gardener`, `improver`,
`playtester`, `security`, `marketing`, `onboard`, `ticket`, `triage`, `pr-review`, `present`,
`decide`, `phase`, `release`, `tech`): the plugin ones are namespaced `tgma:`, so the
project's keeps its bare name and the runner calls the namespaced one; the user may rename it.
Commit on a branch with a PR, never on `main`.

Otherwise (a new project) write a short `CLAUDE.md` in English from this template (a `tool`:
"the product" and `product.md`), filling in the `<...>` parts and adding only project-specific
rules (stack, milestone).

**Plugin at the repository root.** When `distribution` includes `claude-plugin` and the plugin
root is the repository root (`"source": "./"` in `.claude-plugin/marketplace.json`, existing
or planned), write it to `.claude/CLAUDE.md` instead and start its relative links with `../`
(`[docs/design/product.md](../docs/design/product.md)`): these rules are for developing the
plugin, not for its users, and `claude plugin validate .` warns about a `CLAUDE.md` at a
plugin root. In every other case, a plugin in a subfolder included, keep the root `CLAUDE.md`.

```markdown
# <Project name>

<One line on the project.> Design: [docs/design/game.md](docs/design/game.md).

## Rules

- Be critical: say plainly when a better option exists, and point out what the user forgot.
- Talk to the user in the language they write in, question and button text included. Write documents, issues and PRs in `<documentLanguage>`.
- Keep features inside the current milestone.
- Every change goes through an issue and a PR. Never push to `main`.
```

Keep the last rule: unattended agents (`TGMA_UNATTENDED`) get no injected rules. Do not copy
the kit's other workflow rules: the session-start hook injects them. For a new project,
commit, then push `main` once to create it on GitHub: the only push to `main`.
