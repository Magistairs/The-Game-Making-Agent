# Changelog

## v0.5.2

### Starting a project and planning work

- Onboarding offers to play an existing game before discussing design, explains save risks and checks which Python command works on your machine.
- Ticket planning flags work likely to exceed 800 changed lines and lets you choose which prerequisites can proceed despite questions of taste.
- Triage warns about scripts outside the allowed commands. When a rule changes, the session checks related tickets for outdated criteria and alerts anyone already working on them.

### Testing and reviewing changes

- The runner waits for a missing project scaffold before testing and skips the playtester when no headless command is configured.
- The runner updates eligible session branches and tests the new commit. After a drain, accepting a ticket PR can finish that PR while the rest of the queue stays paused.
- Reviewers can reuse a recorded playtest when the player experience is unchanged. Once a screen is merged, the session can offer a capture command ticket and remembers a refusal.
- The presentation pack checks for plugin updates and saves a separate diff without tests alongside a list of added, changed and deleted test files.

### Runner reports

- The runner reports when approvals hold up the whole queue. The improver separates these waits from other idle time, reports tokens per presentation pass and lists successful runs above the turn limit separately from failures.

[Compare v0.5.1 to v0.5.2](https://github.com/Magistairs/The-Game-Making-Agent/compare/v0.5.1...v0.5.2)

## v0.5.1

- On Windows, background commands no longer open a console window each time they run.
- The designer sees work already in progress on other branches and checks for new work when the base branch changes, even if the ticket list stays the same.
- When two ready tickets compete for a slot, the runner prefers one that leaves files in open PRs alone. If all eligible tickets overlap, work can still start. `/tgma:present` points out shared files and suggests which PR to review first.
- Tickets that change the core loop, player movement or level layout now recommend a playtest by default. You can still decide from the captures. The review shows which tickets are waiting for your decision.
- If GitHub refuses a playtest report, the runner keeps the findings and retries later.
- Before-and-after captures now use the base branch for the first picture, even when the implementer is revising an existing PR.
- `/tgma:decide` records a decision in the design docs before starting work that depends on it.
- PR reviews use labels in your language. During a long review across projects, `/tgma:present` checks that a PR is still open before asking about it.
- The improver can see reviewer remarks from rejected runs and how much information was left out of a report.

Full release: https://github.com/Magistairs/The-Game-Making-Agent/compare/v0.5.0...v0.5.1

## v0.5.0

A minor release that adds macOS, makes the runner faster and more resilient, and brings you fewer questions and fewer repeats.

### Upgrade and breaking changes

- The `/tgma:tech` command is removed: `/tgma:decide` now covers technical choices too (how to do a technical part, which library or engine to use).
- The settings `models.reviewer` and `roles.reviewer.effort` are removed: delete them from `.tgma/config.json` if the lint reports them. The final review runs on Opus and the cross-review on Sonnet, both at medium effort.
- On macOS, run `/tgma:onboard` again in a project set up earlier, to register the runner and the tray icon.

### Skills

What Claude uses when you talk to it.

- `/tgma:present` is faster. One command reads all your projects at once, and the runner prepares the presentations in advance. Each PR line says where its checks and reviews stand and whether you can decide now. Opened from the parent folder of your projects, it covers all of them in one list.
- `/tgma:present` goes through one list per pass: work that finishes meanwhile waits for the next one. At the end of a pass it offers the newest TGMA release and, if you say yes, updates the plugin, then moves the schedule and the tray to it. Nothing is updated without your yes.
- `/tgma:pr-review` shows images and sounds in the conversation, with a link to listen to each changed sound. A security finding that only needs your consent reads *needs your OK* instead of looking like a flaw.
- When you accept a deviation from a ticket, your verdict is written on the ticket. The implementer and the reviewers follow it and no longer send the PR back for that point.
- Feedback that needs another PR first now waits for that PR.
- `/tgma:present` updates the main checkout of each project first, so that you look at the latest version. It leaves a checkout with changes of yours alone and names it.
- A PR that changes sounds comes with a before and after to listen to.
- No question about a merge comes while the final review is still running.
- When you adopt or drop a prototype, the decision is written in the design docs.
- `/tgma:decide` updates the open tickets whose criteria a new decision makes out of date, and lists them.
- `/tgma:ticket` writes why a ticket needs an interactive session and explains how to start a prototype in the session.
- An urgent fix that you ask for in a session is carried through to the merge instead of going back to the runner. A change to a sensitive path still waits for its security check.
- `/tgma:onboard` asks what you want to learn from your players, and telemetry is offered before the first public build. It writes the configuration only once the project folder is chosen, checks it before the setup PR, and does not repeat a question when you resume.
- `/tgma:onboard` shows the hooks of the project's plugins and says that they also run in every unattended session.
- `/tgma:triage` sends a ticket that only merges branches to a session, never to an unattended run.
- `/tgma:triage` checks who can do the work before it asks you, so a ticket that only a session can do is not promised to the runner.
- `/tgma:release` also updates the version in the marketplace file, tests the installation of a plugin, asks the licence question itself and closes its ticket with the release PR.

### UI

The tray icon and its settings window.

- The runner's lanes appear directly in the menu, with the title of the ticket each one works on.
- The runner line has four states: *Working*, *Idle*, *Off* and *Blocked*, with the number of errors and the reason. A single stopped lane no longer shows the whole runner as off, and waiting for quota shows as idle.
- *N items waiting for you* opens `/tgma:present`. When the count is unknown, the line says why.
- Tickets that already have an open PR, or that wait for another ticket, no longer appear among the sessions to start.
- *Quit* stops this project's runner at once. During a run it asks first, because work that is not pushed yet is lost. Everything comes back at the next login or Claude session.
- A lane at work shows its turns and its time, such as `[30/150 turns] (for 5 min)`.
- One session handles all the blocked tickets, instead of one session per ticket.
- *Resume last Claude session* is hidden when there is no session to resume.
- *Play* updates your main checkout and runs the game there, or says why it cannot. It is hidden when the project has no play command. Previews of a PR go to a separate folder next to the project and are removed completely afterwards.
- The two ways to pause have clearer names: *Pause after current work* and *Finish PRs, then pause*.
- Only the runner line keeps a coloured dot, and the waiting items are indented under their count.
- The settings window says *On* or *Off* beside each checkbox. *Reset* and *Commit through a ticket* are greyed out when they have nothing to do.
- The settings window says in plain words what *Save* does (it changes this PC only, and *Commit through a ticket* keeps the change in the repository) and what 0 minutes means.
- Plan names: Max 5x is now *Max* and Max 20x is *Ultra*. Your settings do not change.
- On Xfce, the tray opens Claude with its full command.
- A wrong value in one setting no longer stops the settings window from saving the others.

### Runner

The scripts, and everything that runs without you.

**Updates and speed**

- macOS is supported: the runner starts at login and every 15 minutes, the tray icon sits in the menu bar with the same menu and notifications as on Windows and Linux, and the Mac stays awake while the runner works.
- `stop_runner.py` stops a project's runner at once and leaves it paused until you resume it.
- Unattended runs keep their prompt cache for 5 minutes instead of 1 hour, which costs less to write. The improver watches how often it expires.
- Free lanes share the work: they also run final reviews, security reviews and cross-reviews, and merge one PR at a time.
- An implementer starts with about 3,800 fewer tokens per request, because it loads only the tools it uses.
- The runner makes fewer GitHub calls, so several projects use up the hourly limit less often.
- The runner takes an update of TGMA while its lanes work, instead of waiting for them all to finish.
- When a ready ticket does not start, the log says why.

**Fewer blocked tickets**

- An API backend whose provider is down (HTTP 5xx, an empty or malformed answer) rests longer after each failure in a row, from 5 to 160 minutes, until a run succeeds on it. Its tickets go to another backend of their floor or wait, and the improver no longer counts these runs as model failures or quota stops.
- Temporary GitHub errors and two fetches at the same moment are retried.
- A run that answers a review without changing a file no longer blocks the ticket at once: the final review reads the answer, or you get the disagreement to settle.
- A push that fails on a damaged Git object blocks the ticket and gives the repair, instead of trying again for nothing.
- A ticket branch held by another worktree is freed when nothing would be lost, or reported with its place.
- Fixed: a prototype that waited for itself, a PR that stayed pending on a finished check, and an issue that stayed open after its PR was merged by hand.
- Fixed on Windows: hidden folders such as `.git` were read as ordinary ones, files got Windows line endings at checkout, and previews of a PR that failed on the form of the folder's path.
- The `backend:agy` label is created with the others, and the requirements page shows how to set up each optional backend.
- A fault of TGMA itself is reported on the TGMA repository, once per cause, instead of in your project.
- After two blocks in a row with the same cause, similar tickets wait instead of failing one after the other, with one notification.
- After an abrupt stop of the machine (a power cut), the runner downloads again the Git objects that were left empty, by itself, and says so when it cannot.
- A ticket that needs a protected tool file, or that asks to change something that no longer exists, comes to you instead of becoming a bug. The language of the report no longer matters for a protected file.
- An image ticket works with any art plugin, not only The Game Making Agent: Art.
- A proposal of an agent that a temporary GitHub error stopped is kept and filed later.
- An agent's timed pause never replaces yours, and a missing GitHub login is no longer taken for a used-up quota.

**Reviews and merges**

- A ticket gets one review, the final one. The implementer checks its own work and no longer calls a reviewer before its final commit. The final review now also compares the captures taken before and after the change. A PR opened before this change still merges.
- A fix commit on an accepted PR that changes a toolchain file comes back to you for a second Accept.
- `needs:human` and `merge:present` work on the PR as well as on its issue, and `needs:human` always keeps a PR out of the automatic merge.
- A PR that conflicts with the base branch is sent back before you accept it, not after.
- Your Accept stays valid when the base branch is merged into the PR afterwards, even with a conflict, as long as its sensitive changes stay the same and the reviews pass again.
- The reviewers read the files and the images of the PR itself, prototype branches included.
- A PR whose tests need files that are generated after your Accept waits for them, instead of failing.
- The final review reads your recorded decisions before it calls an old criterion a defect.
- When a run makes too many captures, the new and changed ones are kept first and a comment names the others.
- New projects keep sound changes out of the automatic merge, so that you hear them first.
- The branch of a merged or refused PR is deleted. Prototype branches and forks are never touched.

**Security**

- On Windows, a program placed in the project folder can no longer run in place of `gh`, `claude` or `python`.
- Secrets are masked in every report that the runner publishes, and e-mail addresses in the improver's proposals. Invisible characters are removed from the text that agents read.
- The scan of a diff now reads lines hidden behind a carriage return, and the capture command counts as a sensitive file.
- A line break hidden in a file name can no longer keep a sensitive file out of the list you confirm, in a PR into a prototype branch.

**Maintenance agents**

- The designer can rebalance the game from the figures of real players.
- The gardener no longer runs again after every merge when the test suite is slow.
- The playtester, the gardener and the security sweep start only when there is something new for them to examine, and the log says why each one starts.
- The improver compares the cost of each agent with what it brings, and groups technical pitfalls in one PR. For a plugin project, `watchedSessions: all` lets it read whole sessions of the games that use the plugin.
- A maintenance ticket is not created when an open one already covers the same job.

Full release: https://github.com/Magistairs/The-Game-Making-Agent/compare/v0.4.0...v0.5.0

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
