# Changelog

## v0.2.0

### Name

- The kit is renamed `tgma`: the plugin (`/tgma:<skill>`, agents `tgma:<agent>`), the project folder `.tgma/`, the user folder `~/.tgma/`, ticket branches `tgma/issue-<n>`, commit statuses `tgma/test` and `tgma/scan`, `TGMA_*` environment variables, and the runner's scheduled task, timer, tray and logon entry. The marketplace keeps its name: install the plugin again with `/plugin install tgma@game-making-agent` and remove the one of the former name.
- A project or a machine set up under the former name keeps working: its folders, branches, statuses, variables, comment markers, telemetry envelopes and runner schedule are still read, registering the runner replaces its schedule, and setting the tray to start at logon replaces its logon entry. The session start says in one line when the former name is still in use and how to migrate (`python3 <kit>/scripts/migrate_tgma.py`).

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
