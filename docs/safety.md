# Safety and user control

[Back to the README](../README.md#safety)

## Consent and merge policy

Onboarding explains what the runner can reach, asks where it should run and requests your consent before registering or starting it. You can pause it, limit its working hours or choose whether it should wait until your interactive Claude session is idle.

Approve tickets at triage. By default `autoMerge.fixes`, `autoMerge.featureChanges` and `autoMerge.newFeatures` are all `true` in `.tgma/config.json`: the runner merges fixes, changes to existing features and new features without presenting them, once the configured checks and reviews pass. Set any of them to `false` to have that kind of pull request presented to you first. Use `merge:present` on an individual ticket to review a playable change before merging it. `autoMerge.sensitive` defaults to `false`: a pull request with sensitive changes, including the project's `sensitivePaths`, then waits for your approval. Set to `true` (with `securityAgent` on), it lets such a pull request merge once every gate is clean (review, security verdict, tests, scan). Changes to the gate paths and the toolchain files always require your approval, and `autoMerge.excludedPaths` lists further paths that never merge without it. By default `selfUpdate` fast-forwards the local main checkout to merged changes, including project scripts and rules. `/tgma:present` fast-forwards that checkout too, without checking who pushed or merged the commits. Set `selfUpdate` to `false` to disable both. The runner never updates an installed TGMA plugin by itself: at the end of a pass, `/tgma:present` offers you the newest release, and moves the plugin, the schedule and the tray to it only if you say yes.

TGMA never automatically publishes a game, uploads release builds to a store or pays for services. You explicitly ask for publication or uploads in an interactive session. The normal workflow does push code branches, open pull requests, update issues and merge approved changes in the configured GitHub repository. Optional external services use their own accounts and quotas.

## Restricted commands

The runner uses role-specific tool permissions and runs unattended Claude sessions with `dontAsk`. Implementer commands include:

- Git inspection (`git status`, `git diff`, `git log`, `git show`, `git ls-files`, `git grep`, `git rev-parse`, `git for-each-ref`, `git worktree list`, `git branch --list`).
- Local changes (`git add`, `git commit`, `git rm`, `git mv`, `git restore`, `git update-index --chmod=+x` or `--chmod=-x`).
- Pull request inspection (`gh pr diff`) and the project's approved `toolchain.allow` commands, such as its test command.
- Approved process plugin commands and the restricted image-generation script when `agy` is available.

The runner handles pushing, PR creation and merging. Agents cannot install arbitrary packages or directly push or merge. Read-only roles have narrower permissions. See the [implementer settings](../plugin/scripts/runner_ticket_setup.py) and [shell rules](../plugin/config/shell-rules.md) for the command definitions and restrictions.

## OS-level isolation

The runner and any build or test code it executes have the operating-system permissions of the user who launched them. Separate Git worktrees isolate branches. Command allowlists restrict agent tool use, but executing agent-written code has the full permissions of its OS process. Local files, inherited credentials and logins may therefore be reachable through executed code.

Onboarding offers three environments:

- Your current OS account, for a dedicated machine or account without private data.
- A separate OS user, with its own limited GitHub and Claude logins.
- A VM or container for stronger isolation, particularly on a daily-use machine or with automatic merges enabled.

The [isolation guide and VM setup recipe](../plugin/config/isolation.md) explains the trade-offs, how to inspect the environment and how to register the runner under a separate account. See [SECURITY.md](../SECURITY.md) for vulnerability reporting.
