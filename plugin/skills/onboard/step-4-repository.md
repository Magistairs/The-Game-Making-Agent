# 4. repository

- `git init -b main` if needed.
- Ask: private (recommended) or public GitHub repository. Then
  `gh repo create <owner>/<repo> --private --source . --remote origin`.
- Create the labels: `python3 "${CLAUDE_SKILL_DIR}/../../scripts/setup_labels.py"`.
- Add `.gitignore` with at least `.tgma/state/`, `.claude/settings.local.json` and `node_modules/`.
