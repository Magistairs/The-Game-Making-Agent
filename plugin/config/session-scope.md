# Session scope

The present, pr-review and triage skills fix which projects they cover when the session starts,
and never change it.

1. **Resolve once**, at the first of these skills in the session:
   `python3 <kit>/scripts/project_scope.py --session-dir "<folder>"` (`<kit>` is
   `${CLAUDE_PLUGIN_ROOT}`), where `<folder>` is the folder the session started in (your
   environment's primary working directory), never the shell's current one. Keep the folders
   it prints for the whole session: the main checkout of the project opened directly,
   or all enabled main checkouts directly in the parent folder. With several, label every
   item with its project's folder name, and collect for each (the present skill: one project at a time, as its *Several
   projects* part says). When the script fails, stop and tell the user. When a folder it
   gave is gone, say so, skip that project's items and go on with the others (stop when none
   is left). Never fall back to the current directory.
2. **`<project>`** in these skills is the absolute path, from that list, of the project of the
   item at hand. Every brief and action script gets `--project-dir "<project>"`, never `.` or
   a path taken from the current working directory. Read settings (`.tgma/config.json`, such
   as `documentLanguage`), state and docs there.
3. **Run every other command from `<project>`** (`gh`, `git`, relative paths): when the shell
   is elsewhere, `cd "<project>"` first. When it had left the scope by itself (a moved folder,
   a fallback to another directory), say so in one line. Never cover the repository it ended
   up in.
