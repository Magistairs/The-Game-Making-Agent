# 4. repository

- `git init -b main` if needed.
- Ask: private (recommended) or public GitHub repository. Say why private is recommended:
  the agents work in this repository, so it stays private, and a public repository only
  receives releases (`/tgma:release` makes that copy at the first public release).
- When the user picks public, before creating anything, tell them the three rules for a
  public repository, quoted from step 2 of the [release skill](../release/SKILL.md)
  (*The first public release*), never reworded here. Then ask:
  1. private repository plus a separate public copy (recommended): the agents work in the
     private one, and the public copy is made at the first public release and only
     receives releases;
  2. the agents work directly on the public repository, against the first rule.

  Option 2 needs an explicit yes to a second question that says it breaks the first rule
  and that public issues and pull requests then sit next to the agents' work. On yes,
  append its entry to `docs/design/decisions.md` in the format of the `decide` skill
  (create the file with a `# Design decisions` title if missing; **Refused:** the private
  repository plus a public copy), and commit it with the project. Without that yes, create
  the private repository.
- Create it: `gh repo create <owner>/<repo> --private --source . --remote origin`
  (`--public` only after the yes above).
- For a private repository, say that before it ever becomes public, the security agent
  (step 7) must be on: `securityAgent` is not `false` in `.tgma/config.json` on the base branch.
- Create the labels: `python3 "${CLAUDE_SKILL_DIR}/../../scripts/setup_labels.py"`.
- Add `.gitignore` with at least `.tgma/state/`, `.claude/settings.local.json` and `node_modules/`.
