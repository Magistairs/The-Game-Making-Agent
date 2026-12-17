# 11. tray

On Windows and Linux, without asking, start the tray icon now and at every logon:
`python3 "${CLAUDE_SKILL_DIR}/../../scripts/start_tray.py" --project-dir . --at-logon`
If it says it cannot start here, pass the reason on and go on. When it created the logon
entry, say in one line that the tray now starts at logon, and that the same command with
`--remove-at-logon` in place of `--at-logon` removes it (give the full command). Say that
each session opened in this folder also starts the tray if it is not running.
On macOS no tray is available: skip this step and say so.
