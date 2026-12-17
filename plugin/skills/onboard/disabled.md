# Disabled project

If `.tgma/state/disabled.json` (or an older `archived.json`) exists, the project is disabled
(tray *Disable project...*). Say so, with the date in the file,
and ask whether to re-enable it. On no, change nothing. On yes, check steps 2 (tools), the
config (`.tgma/config.json` and its [missing fields](compatibility.md#missing-fields)) and
[the labels](step-4-repository.md) again, ask the consent of step 10, and run its
`register_runner.py` command (it restores the registry entry and deletes the file), then its
`list_projects.py --add .` command (it records the profile again). Then offer to start the
tray at logon again, and on yes run
`python3 "${CLAUDE_SKILL_DIR}/../../scripts/start_tray.py" --project-dir . --at-logon`.
