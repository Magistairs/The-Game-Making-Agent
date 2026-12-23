# 1. name

- Ask for `projectType`: **game** (recommended, default) or **tool** (a project like tgma
  itself: its product is a tool). Nothing else is supported. Write nothing yet: the folder
  is chosen below.
- Ask for the project's name (the argument if given; a working title is fine), derive a
  kebab-case repository name (`Sky Hopper` -> `sky-hopper`) and confirm it.
- Folder: use the current one if it is empty (or only holds `.tgma/` or
  `.claude/settings.local.json`, which the local install below writes), or if it is already
  the project's repository (a remote or a `.tgma/config.json`). Otherwise create
  `<parent of the current folder>/<repo name>`, then:
  1. Run `python3 "${CLAUDE_SKILL_DIR}/../../scripts/check_tgma_plugin.py" --folder <new folder>`,
     which prints `installed` or `none` for the `user` scope or that folder.
  2. On `none`, ask whether to install the plugin in the new folder itself with
     `claude plugin install tgma@game-making-agent --scope local`. On yes, run it in the new
     folder and check its exit code.
  3. On no, a failed install or a failed script, print the fallback command for the user to
     run: `cd "<new folder>" && claude plugin install tgma@game-making-agent --scope local`.
  4. In all cases, tell the user to open Claude in the new folder and run `/tgma:onboard`
     again (a session's folder cannot change), and stop: write no `.tgma/config.json`.
- Only once the current folder is kept, write `projectType` to its `.tgma/config.json`, with
  `"phase": "define"` for a new project, a placeholder that step 12 confirms.
- An existing repository: go on with
  [compatibility.md](compatibility.md#adopting-an-existing-repository).
