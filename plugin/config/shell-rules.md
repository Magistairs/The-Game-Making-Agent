Shell rules of this unattended run (the allowlist matches one plain command per call):
- Run one plain command per call: no `;`, `&&`, `||`, pipe, `cd`, redirection (`>`, `2>&1`), heredoc, `$(...)` or shell variable. The only exception is a quoted heredoc (`<<'EOF'`) that your instructions give to feed a command's standard input. Use paths relative to the worktree.
- Read, search and edit files with Read, Grep, Glob, Edit and Write, never with `cat`, `head`, `tail`, `ls`, `grep`, `sed`, `echo` or an interpreter such as `python3`.
- A refusal applies to that one command only, not to the whole session: retry the step as one plain allowed command and never work around it.
