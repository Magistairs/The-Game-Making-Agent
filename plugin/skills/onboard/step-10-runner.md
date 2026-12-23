# 10. runner

Explain in two sentences what the runner does: it works through `status:ready` tickets,
pauses while the user uses Claude, opens PRs; the OS scheduler (Windows Task Scheduler, a
systemd user timer on Linux, launchd on macOS) starts it every 15 minutes. Say in one
line that by default (`selfUpdate`) it also fast-forwards the main checkout to what gets
merged and runs it (scripts, hooks, skills, agents), auto-lane PRs approved only by an agent
included, that `/tgma:present` fast-forwards it too, whoever pushed the commits, and that
`"selfUpdate": false` turns both off. Say in one more line that the runner never updates an
installed tgma plugin by itself: `/tgma:present` offers a newer release at the end of a pass, and
moves the runner and the tray to it only on their yes.

**Say what it can reach, in plain words, before asking**: the unattended sessions run as the user's own OS user, so they reach every folder of
the home folder, the `gh` login (its token scopes) and the Claude login; a browser profile or
password store is a folder like any other. Blocked: tools outside the allowlist, `git push`
and merging (the runner does them), package installs, the read-only agents' write tools.
Not blocked: an allowed command that runs code the agent edited (the test command), with all
the rights of that OS user. An allowlist is not a sandbox. Run
`python3 "${CLAUDE_SKILL_DIR}/../../scripts/isolation_check.py"` and tell what it found,
names only.

Offer three options with a recommendation: **this machine** (only for a machine with
nothing private), **a separate OS user** (recommended minimum when the check found a profile
or password store), **a VM or container** (recommended for a daily machine or with the auto
merge lane; give the user the recipe of [isolation.md](../../config/isolation.md)). Record it as `isolation` (`this-machine`,
`separate-user` or `vm`) in the config: that is the consent. Commit it (through an issue and
a PR if `main` is already on GitHub). For a separate user or a VM,
tell them to register the runner there, and do not register it here unless they say so.
Then ask for consent to register the runner. On macOS, when the project is under `~/Desktop`,
`~/Documents` or `~/Downloads`, first say that macOS can keep a background program out of these
folders, and advise to move it (for example to `~/dev`) before registering.

For an existing repository adopted in step 1, read
[First pass](compatibility.md#first-pass) before going on.

Whatever the answer, first add the project to the per-user registry so the tray lists it
(with "no runner" if declined). The command also records the `CLAUDE_CONFIG_DIR` of this
session (or none), which the registration below uses, so keep its environment as it is:
`python3 "${CLAUDE_SKILL_DIR}/../../scripts/list_projects.py" --add .`
When it prints an `Open a session with this project's Claude profile` line, give the user that
command as is: a plain `claude` uses another profile, which may lack tgma. To open it by a
short name, they can add it as a shell function: `<name>() <command>` in `~/.bashrc` (Linux) or `~/.zshrc` (macOS), or
`function <name> { <command> }` in the file `$PROFILE` names (PowerShell).

On yes to the registration, run
`python3 "${CLAUDE_SKILL_DIR}/../../scripts/register_runner.py" --project-dir .` (no plugin
setting is needed: the runner passes `--plugin-dir` to every `claude` call).

If the user consented and `status:ready` tickets exist (early kickoff included) or a first
pass was requested, start one detached run now instead of waiting for the next trigger
(later runs keep the user-activity pause):
`python3 "${CLAUDE_SKILL_DIR}/../../scripts/start_runner.py" --project-dir . --ignore-user-activity`
