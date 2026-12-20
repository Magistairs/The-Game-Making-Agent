# Changelog

## v0.4.0

A minor release that slims down the core plugin, stabilizes PR finalization and merges, and overhauls the README and tray.

### Upgrade and breaking changes

- `/tgma:craft`, built-in marketing, and the balance and telemetry setup templates are removed from the core kit and moved out to optional project plugins and manual skills, keeping the core plugin standalone and lean.
- The designer notes store (left without an input since the dashboard Notes tab was removed) and remaining references to removed dashboard tabs are gone.

### Lean plugin and project plugins

- Lower startup and presentation token overhead while keeping manual review gates intact.
- The runner discovers supported project plugins automatically from `.claude/settings.json` on each new ticket, loading specialist guidance without bundling it into the core plugin.

### Runner, review and security

- The runner retries a merge when the base branch moves meanwhile, and accepts a release PR with a merge commit while keeping its branch.
- One shared check reader covers the runner, presentation brief and Accept action, and one rule handles heads that only gained clean base merges so sensitive-file confirmations stay valid across base merges and confirm the exact diff shown.
- A PR that closes both a ticket and its dependency no longer deadlocks the queue, and explicit dependencies take priority over prototype sibling order.
- Every game measures its worst-case frame time in its headless run so the playtester can flag regressions against the frame budget.
- The runner reports which files it committed after review, masks secrets in implementer and security agent output before publishing to issues or PRs, and names read-only toolchain files to the implementer instead of sending PRs back for them.
- `gatePaths` is trimmed to the real merge, permission and security gates; `autoMerge.sensitive` is turned on for the kit repository.
- Optional Antigravity (`agy`) backend groundwork: cross-review works without a Claude backend and names its model in the PR, transient HTTP failures and denied actions are reported and retried, and `session_start.py` with root `hooks.json` supports the Antigravity `SessionStart` hook contract (full Antigravity-only support is still in progress).

### Present, triage, onboarding and skills

- Batch CLI mode for `read_conversation`, `present_brief`, `present_action` and `triage_action`.
- `/tgma:present` opens with what merged since the last pass (automatic merges first), and session start lists waiting items from `your_turn.py`, matching the tray.
- Owner tickets whose dependencies are still open are announced separately as waiting for you; PR file names appear on one safe line across briefs, reports and comments.
- Onboarding asks whether to enable the security agent, asks tool projects for their user story, and states the public repository rules before creating a public repository; config lint warns when `toolchain.capture` is unset despite a capture command.
- Forwarding kit proposals still works when the kit repository lacks a label.

### Tray and settings window

- Drain toggle and badge in the settings window and tray, plus explicit display of an unscheduled runner.
- Project submenu entries are grouped, waiting work is shown count-first, and a *Resume last Claude session* action is added.
- The tray uses the project's recorded Claude profile and prints a launcher warning when that profile lacks `tgma`.
- The settings window tracks unsaved changes, protects edits from reload and plan changes, and makes Basic settings and working-hours labels easier to read.

### README and documentation

- Reorganized README featuring the owner's user story, the local CI/CD workflow, the orchestration token-savings breakdown, and updated workflow and quota infographics.
- `docs/runner.md` is split into focused topic documents under `docs/runner/` with an index.

Full release: https://github.com/Magistairs/The-Game-Making-Agent/compare/v0.3.1...v0.4.0

## v0.3.1

A patch release.

- The README picture of the feature ticket flow is published: v0.3.0 linked to it without shipping it.
- Publishing refuses to run from a copy of the script that differs from the one at the tag.

Full release: https://github.com/Magistairs/The-Game-Making-Agent/compare/v0.3.0...v0.3.1

## v0.3.0

A minor release that fixes the critical runner bugs first and adds features. The kit is in active development.

### Runner fixes

- The runner sees every ready ticket, not only the 100 newest: the oldest, often the iterations of open PRs, never started. The lists of open PRs and issues no longer stop at 100 either.
- A gh or git call that hangs no longer freezes the runner: past 2 minutes for gh and 10 for git it is killed and fails as a transient error, retried under the usual rules. An expired credential fails at once instead of waiting for an answer nobody sees.
- An accepted PR whose tests fail goes back to the implementer instead of blocking its ticket. Each PR is retested on the base left by the previous merge in the same pass, and accepted PRs that delete confirmed tests merge without a manual base merge.
- A block bug carries the refused calls, not only a log path the implementer cannot read. Blocks are classified as kit bug, project bug, human or by design.
- A ticket of the top floor is no longer given to the cheaper implementer; a ticket stopped by an external tool quota waits for the reset.
- A final review by the strongest model can send a PR back to iterate on objective defects before it is presented, with a cap.
- Runner liveness: `runner_health.py` tells whether a runner is running, idle, stuck (a gh, git or test child past its time limit, or a silent runner with no agent) or stopped, with evidence. `/tgma:present` leads with a stuck or stopped runner, and the tray shows a stuck runner in orange.
- A ticket can wait for an issue or PR of another repository with a `Depends on owner/repo#N.` line: the runner starts it once that one is closed. One it cannot read counts as open, and `runner.log` says so.
- A drain mode finishes the open PRs, starts nothing new, then pauses. Maintenance agents have their own rhythms and a cool-down after a run that started no session.

### Review and security

- A PR with a blocking or `fix` security verdict is refused until you have seen the findings and explicitly accept them. A sensitive PR without a verdict on its current head is not presented.
- The security agent does not run again when the new head only merged the base cleanly. A widening you already accepted is not raised again after such a merge; any other change is a new decision.
- A generator declared by an implementer is a sensitive change; an accepted PR's generator runs in a sandbox and its assets are committed.
- New option `autoMerge.sensitive` (off by default): a sensitive PR of the auto merge lane merges alone when every gate is clean (review, security verdict, tests, scan). The gate scripts and toolchain files stay with the human.
- An accepted toolchain PR stays accepted when the base only moves the line numbers of its change.
- Tweaks and new features now merge automatically by default, like fixes: `autoMerge.featureChanges` and `autoMerge.newFeatures` default to `true` when they are missing. Accepting a ticket at triage is the decision; label it `merge:present`, or make it a prototype, to check the work first. A key set to `false` still turns its lane off, and sensitive changes are still presented.

### Present, triage and skills

- Present shows the balance criteria table and asks for a playtest once the numbers are met; it skips a PR decided elsewhere and does not ask for a verdict on a PR the scripts refuse.
- The skill that presents finished work is now `/tgma:pr-review`, the `design` skill is `/tgma:decide`, and the six craft skills are one `/tgma:craft`. The old names no longer exist, and there is no alias.
- The decide and ticket skills check older decisions and the backlog first; triage forwards kit proposals to the kit repository and imports verified public issues.
- The release skill runs the publish command when asked, has a dev-build path and a first-public-release step; present tracks services awaiting deploy and offers to run the deploy.
- Accepting a milestone epic in `/tgma:triage` now records it as the current milestone: triage files a small documents ticket that replaces the `to be proposed` marker of the design docs, with no manual edit.
- A session started in the folder that holds several tgma projects now gets the workflow rules, like a session started in a project.

### Agents

- The implementer can tune a constant to meet a measured target (a drift over 20 % goes to you), may call the Antigravity CLI to generate images only for tickets that ask for it, and reads git state read-only.
- The designer reviews the dashboard and tray captures when new ones arrive; the improver reads the sessions of watched projects, and an optional `toolchain.balance` runs before a designer proposal.
- Art pipelines generate unattended only through the configured backend, and an asset process is chosen from the art plugin's declarations.
- The designer proposes a balance tool for the project when a set of options the player picks between has no measure yet, with a `balance` project skill made from the kit's new template. Once measured, an option outside its tolerance gets one proposed tweak with the numbers.

### Tray and dashboard

- The tray's `Your turn: N` line opens the full presentation, and each kind of waiting item has its own line that opens its own skill: PRs to review, prototypes to try, to triage, to decide, tech guidance, milestone done, and blocked tickets one by one. `your_turn.py --json` prints the same list.
- The tray menu has a `Play` entry: it starts the latest base branch of the project and opens it in the browser, even when `node` is only on the PATH of your shell. `Stop the game` stops it.
- The project line of the tray is a submenu with Pause, Phase, Milestone, Release and Ambition.
- The runner is registered with the Claude profile recorded for the project.
- The tray lists every lane and has Chat with Claude and Open GitHub repo; the Your turn counts refresh every minute and the badge shows 9+ more clearly.

### Scripts and tests

- `python3 tools/test.py` runs test files in parallel and finds a script's tests by their imports.
- The runner can update itself without a `toolchain.test`.
- The runner's test and install runs no longer inherit the model backend API keys.
- The test-bed check marks a test bed unreachable only on the report's own marker line, no longer on any line that holds the word "incomplete".

### Licence and upgrade

- Licence: Apache 2.0 with the Commons Clause.
- The README leads with the promise, a clip of a real game made with the kit and the install block, then a current activity picture and a picture of the feature ticket flow. The plugin and marketplace descriptions put the guidance first and name the background work.
- The `userLanguage` setting is removed: the tray, notifications and runner messages are in English only, and a session still follows the language you write in. A config that still holds the key works as before.

Full release: https://github.com/Magistairs/The-Game-Making-Agent/tree/v0.3.0

## v0.2.0

### Name

- The kit is renamed `tgma`: the plugin (`/tgma:<skill>`, agents `tgma:<agent>`), the project folder `.tgma/`, the user folder `~/.tgma/`, ticket branches `tgma/issue-<n>`, commit statuses `tgma/test` and `tgma/scan`, `TGMA_*` environment variables, and the runner's scheduled task, timer, tray and logon entry. The marketplace keeps its name (`game-making-agent`).

### Scripts

- Kit scripts are Python 3 (3.9 or later, standard library only): runner, hooks, skill scripts and tests. PowerShell 7 is no longer required; on Windows a few system calls go through the built-in Windows PowerShell 5.1.
- One tray and one dashboard, the same programs on Windows and Linux.
- Toolchain lines run without a shell: one program and its arguments, no pipe, `&&` or variable (see *Toolchain lines* in `docs/runner.md`).
- To update an installed project, run `python3 <kit>/scripts/register_runner.py --project-dir .` once in each project: it replaces the scheduled task or the systemd timer that started PowerShell.

### Runner

- Merges and conflict resolutions come before new tickets; a PR is merged only when its `tgma/test` ran on the current base, and the base is merged into a ticket branch before each run.
- An implementer session cut by a reboot resumes instead of starting the ticket over.
- Transient GitHub errors no longer block a ticket or file a bug. Blocks that need the human (a toolchain file, a missing voice file, a damaged git store) go to the human instead of becoming bug tickets, and one shared cause files one bug.
- Self update keeps your local edits when they do not overlap the update.
- Stale worktrees and local branches of closed issues are swept.
- Unattended agents can read and run the process plugins (art, audio...) that the project enables, and an asset generator an implementer declares runs after the security review.
- Prototype children start only from a reviewed `proto/*` tip, and can merge automatically (`autoMerge.prototypes`).
- A milestone gate runs in rounds until nothing blocks; present then offers the phase change, and the human plays first.

### Onboarding

- A market step: a short study, four buckets and the questions it raises.
- Asks whether bug fixes merge automatically (`autoMerge.fixes`), proposes the CI that fits the repository, starts the tray at logon by default, and ends with the phase question.
- On an existing project, one first gardener and designer pass; design docs outside `docs/design/` are read.
- Records the Claude profile used for the project, and warns when a plugin is enabled only at user scope, where unattended runs would not load it.

### Present, review and triage

- An iterated PR is shown as a follow-up: the feedback checklist and the diff since the last human review.
- Design questions are shown in the PR presentation instead of a separate issue.
- Files are handed to you as `file://` links; review and triage start with the Skill tool.
- Every auto-lane PR the runner cannot finish is presented, with its reason.

### Agents

- Designer: a UX mode that reviews the dashboard and tray captures; no duplicate docs-sync tickets.
- Security and review agents report a finding only with a named attack path.
- Playtester and gardener file proposals only; the marketing agent runs at phase changes and before a release.
- Implementers name and follow every applicable skill, and the reviewer checks it.
- Unattended agents share one block of shell rules, and secrets are kept from them (no telemetry token, no `gh --jq`).

### Dashboard and tray

- A Notes tab, Run now for each periodic agent, and blocked tickets as one clickable counter.
- Disable project replaces Archive project.

### Licence

- Source-available: free to use and modify, including for commercial games, not to redistribute. What you make with tgma is yours.

Full release: https://github.com/Magistairs/The-Game-Making-Agent/tree/v0.2.0

## v0.1.0

First public release of the `gma` Claude Code plugin.

### Skills

- Onboarding: `/gma:onboard` with game name, design checklist, scope, market study, look and feel, voice, distribution targets, backlog adoption, first milestone as an epic, OS install commands, tray step, optional backend choice, neutral kit defaults.
- Design and decisions: `design`, `phase`, `tech`, `release` skills and the design docs rules.
- Present, review and triage: present lists everything waiting for the human, review presents PRs and prototypes, triage splits tickets and picks merge lanes.
- Skill plumbing: kit scripts called with `pwsh`, present/triage briefs, Antigravity compatibility, description rules.

### Agents

- Implementer and reviewer: reviewer called before the final commit, code and test budgets, KISS and YAGNI, criteria as the tests' source, gameplay evidence, no silent design choices, art coherence, before/after captures.
- Designer: proposals with ambition level, fun and friction check, cuts of weak mechanics, milestone exit criteria, design sync.
- Playtester (headless play, captures, bug tickets), gardener (code and test health, cleanup tickets) and security agent (sensitive paths, sweeps).
- Improver: reads new sessions, refusals and failures, tracks cost per role, proposes changes to the kit.
- Marketing agent: changelog and devlog drafts, store texts, weekly digest.

### Runner

- Unattended loop: one ticket at a time then up to several in parallel lanes, claims, dependency and file-overlap checks, quota awareness and resume, scheduled start on Windows and Linux.
- Pull requests: local `gma/test` status, merge of the base branch before iterations, auto-merge lane, reviewer verdict in the PR body, presentation per PR, retry on network errors, stall brake.
- Blocked work: blocked agents get a bug ticket or an alert, orphaned and stale blocks are triaged and freed, design questions become one `status:discuss` issue.
- Prototypes: `proto/<slug>` branches kept merged with the base branch.
- Test entry point `tools/test.ps1` with `-Changed` and a test lane.
- Safety: only trusted ticket text reaches the implementer, scoped read access, deny lists, guard hooks, deterministic diff scan for a lowered bar.

### Tray and dashboard

- Tray for Windows and Linux: per-project icons, agent list, your-turn counters and badge, notifications, actions (present, triage, new session, run now, pause), project registry and archive.
- Dashboard window per project with Agents, Tickets, PRs, Triage, Present and Settings tabs, runner log, last runs and schedules, plan presets.

### Backends

- Model backends with a quality floor: Claude is required; OpenRouter free models and the Antigravity CLI (`agy`) are both optional add-ons. Plan presets and settings schema.
- Config: userLanguage, project phase, merge lanes, quota reserve, parallelism.

### Release and marketing

- Release skill with upload scripts per target, versions and checklist per target.
- Public preview: README with pitch, comparison and one-block install, marketplace description, pre-public audit of secrets and private data.
- Market and product docs, positioning against other agentic workflows, telemetry decision, fun pillars.
- Art and stack support: pixel-art pipeline, Godot 4 and web stack profiles, art tool recommendations.
