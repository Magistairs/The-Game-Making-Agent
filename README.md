# The Game Making Agent

Make a game with Claude Code without writing code: The Game Making Agent (TGMA) guides you from the idea to the release while you make the decisions, and in the background its agents code, test, playtest, review each other's work and check its security.

![Combat in Swarmfront, seen from above: two soldiers, Marcus and Jin, fight a swarm of large alien insects outlined in green, near an outpost among dark metal buildings.](docs/readme/swarmfront-combat.gif)

*This is Swarmfront, a game made with TGMA.*

**Light on your quota.** TGMA is not a swarm of agents spending your quota in parallel. Everything that needs no LLM judgment is a script: merge rules, checks, tests, briefs. A smaller model takes the tasks that allow it, and the strongest one only those that need judgment. On a Pro plan one ticket runs at a time, nothing runs when there is nothing to do, and the agents that look at the whole project start after events such as a merged PR, not on a timer.

**Tidy without you.** Each change is reviewed, and sent back when the review finds a defect. A playtester plays the game headless and files bugs with evidence, a gardener files cleanup tickets for dead code, weak tests and stale docs, and an improver turns your refusals and feedback into project rules, so mistakes are not repeated.

## Install

Check the [requirements](#requirements). In a terminal, go to an empty folder for your game (or to an existing project) and start Claude Code with `claude`. Then type these commands in that session, one at a time, not in the terminal itself:

```text
/plugin marketplace add Magistairs/The-Game-Making-Agent
/plugin install tgma@game-making-agent
/tgma:onboard
```

When prompted for the scope, pick **user** to have the plugin in every project folder. If `/tgma:onboard` is not recognised right after the install, run `/reload-plugins`.

## What it is

TGMA is a plugin for [Claude Code](https://claude.com/claude-code), Anthropic's coding agent. It is for solo developers and hobbyists who want to make a small game without writing or reading the code.

**It guides you.** A game made from one prompt is rarely a good one, so TGMA works on the game with you:

- Before any code, it helps you define the core loop, the pillars and the scope, and looks for games that are already close to yours.
- When you bring an idea, it gives an honest opinion, says what you forgot, and records your decision in the design docs.
- During production, it advises you on levels, controls, art, sound and technical choices.
- At the end of each milestone, it has you play the game before you choose what comes next.

**It builds in the background.** You decide what gets built and whether the result is good. A script on your computer starts Claude agents that do the rest: code, tests, code review, security checks, playtests, cleanup. They work while you use Claude as well as while you are away. All the work is kept in a GitHub repository that you own, as issues (called *tickets* here) and pull requests (PRs: proposed changes, each on its own branch).

![Two line charts by day for the three TGMA repositories, from 29 November to 16 December 2026. Pull requests merged: 1037 in total, with a peak of 175 on 14 December. Issues: 1439 opened and 1291 closed, with peaks of 245 opened on 12 December and 204 closed on 14 December. The last day, with 113 pull requests merged so far, is still in progress.](docs/readme/activity.png)

*TGMA working on itself: pull requests merged and issues opened and closed per day in the three TGMA repositories (the kit, its art plugin and its audio plugin), from 29 November to 16 December 2026 at 22:00.*

## How it works

Follow one idea, "the player should be able to double jump", from start to finish. The steps marked **You** are yours; the others need nobody.

![Three steps. You give an idea, such as "add a double jump", and accept the ticket. In the background, Claude agents code, test, review and merge it, even while you use Claude. You play it, then keep it or ask for changes.](docs/readme/ticket-flow.png)

1. **You give the idea** in a normal Claude session, in your own words.
2. **It becomes a ticket**: a GitHub issue that says what must be true when the work is done.
3. **You triage it.** Triage is where you accept, discuss, postpone or refuse proposed work. A small, clear ticket that you asked for yourself counts as accepted and skips this step. Claude splits an accepted ticket that is too big.
4. **The runner implements it.** The runner is a script that works through the accepted tickets in the background. It gives each one to an agent in its own *worktree*, a separate copy of the project's files, so your own copy is not touched while it works.
5. **Tests and reviews run.** The project's tests must pass, a second agent reviews the change, and a security agent checks it when it touches sensitive files (those that decide what runs on your computer, such as scripts, permissions and settings). Problems go back to the first agent; when it cannot solve them, the ticket waits for you.
6. **It is merged or presented to you.** By default, work you accepted at triage is merged once everything in step 5 passes. A change to sensitive files waits for you, and so does any ticket you asked to see first. **You** then try it and accept it, send it back with remarks, restart it or refuse it.
7. **Other agents look at the result.** The playtester plays the build and files bugs, the gardener files cleanup tickets, the improver turns your refusals and corrections into better rules, and the designer proposes the next features. Their tickets go back to step 3, and the improver's changes to the rules always wait for your verdict.

For an idea you are unsure about, ask for a **prototype**: its tickets are built on a branch of their own, and you adopt or drop the whole once you have played it.

## What you do

Open Claude Code in your game's folder. Each session starts with what waits for you. Talk normally, or type one of these commands:

| Command | When to use it |
|---|---|
| `/tgma:onboard` | Once, to set up a new project or adopt an existing one. |
| `/tgma:present` | Day to day: go through everything that waits for you, blocked tickets included. |
| `/tgma:triage` | Only decide which proposed tickets get built. |
| `/tgma:pr-review` | Only judge finished work: what changed, how to try it, what to watch. No code to read. |
| `/tgma:ticket` | Report a bug or ask for something to be done later. |
| `/tgma:decide` | Change the design: an idea, play feedback, a new rule or style. The decision is recorded in the design docs. |
| `/tgma:craft` | Ask how to design or improve a part of the game: levels, controls, camera, art, sound, menus. |
| `/tgma:tech` | Choose a library or an engine, or find how to add a technical part. |
| `/tgma:phase` | Play a finished milestone and choose whether to move to the next phase. |
| `/tgma:release` | Prepare a version: number, changelog, builds and a checklist per store or site. |

A usual day is `/tgma:present`, a few decisions, and a try of what is new.

## What runs in the background

**The runner.** Your system starts it every 15 minutes while you are logged in (Task Scheduler on Windows, a systemd timer on Linux). It stops at once when there is nothing to do; otherwise it takes one ticket after another (several at once on the larger plans) until none is left. When your Claude quota runs out, it waits for the reset or stops until a later start. It also works while you use Claude, on the same quota: an optional setting (`pauseWhenUserActiveMinutes`, off by default) makes it wait until you stop. You can limit it to some hours, such as the night, and pause it at any time. The runner is a plain script: only the agents it starts use your Claude quota.

**The agents.** Each is a Claude session with one job. Those that look at the whole project start after a number of events, such as merged PRs, not at fixed times.

| Agent | Job |
|---|---|
| **implementer** | Takes one ticket: writes the code and its tests, then commits. |
| **reviewer** | Reads the ticket and the change with a fresh eye, and approves it or asks for fixes. |
| **security** | Checks each PR that touches sensitive files, and the whole repository from time to time. |
| **playtester** | Builds and plays the game without a window, and files bugs with evidence. |
| **gardener** | Looks for dead code, duplicates, slow tests and outdated docs, and files cleanup tickets. |
| **designer** | Proposes features for the current milestone and keeps the design docs up to date. |
| **improver** | Learns from your sessions, refusals and blocked tickets, and proposes changes to the project's rules. |
| **marketing** | Writes drafts (pitch, store page, changelog) in the later phases. It never posts anything. |

**The tray icon** (Windows and Linux). A disc near the clock: green when an agent works, blue when none does, red when the runner is paused or an agent stopped on an error, orange when the runner is stuck. The number on it is how many items wait for you. Its menu opens the matching command, plays the latest version of the game, pauses the runner and opens a dashboard.

## Phases and milestones

A project is always in one **phase**, which decides which agents run and which documents are worth writing:

1. **define**: the idea, the audience, the platform and the technology.
2. **prototype**: only the core mechanics, to prove the fun.
3. **production**: the game as you defined it.
4. **expansion** (optional): polish and extra features.
5. **release**: versioned builds, store pages, marketing.
6. **live** (optional): updates and player feedback.

Inside a phase, work aims at one **milestone**: a short list of results that can be checked, such as "a run lasts under 10 minutes". When its tickets are done, the agents check that list, and what fails becomes new tickets. You then play it and have the last word, and `/tgma:phase` asks whether to stay or move on. No agent changes the phase for you.

## Requirements

- **Claude Code** with a **Claude plan** (Pro or Max)
- **GitHub CLI (`gh`)** logged in (`gh auth status` shows your user), and **git**
- **Python 3.9+**, standard library only (already on most Linux systems; on macOS `brew install python`; on Windows `winget install Python.Python.3.13` or the python.org installer)
- For the dashboard window, Python's **Tk**: part of the python.org installer on Windows; `apt install python3-tk` on Debian and Ubuntu. For the tray icon on Linux, **`python3-gi`** (`apt install python3-gi`). The runner works without them.
- A **GitHub account**: `/tgma:onboard` creates the repository of your game, or uses the one you have

PowerShell 7 is not needed. On Windows the kit calls the built-in Windows PowerShell 5.1 for a few system calls (notifications, registry): there is nothing to install.

## What `/tgma:onboard` asks

It is a conversation, with options to pick from. You can stop at any time: run the command again and it resumes where you left. It asks about:

1. **The project**: its name, the language of its documents, and a private or public GitHub repository. It also checks the tools above and gives the command for each missing one.
2. **The game**: pitch, core loop, controls, look, sound, scope and first milestone. Claude proposes options and challenges vague answers. You may leave a topic open.
3. **The technology**: where the game will be published, then the engine or libraries, compared with sources, and how the game is tested. You approve what gets installed.
4. **The way of working**: your Claude plan, what may be merged without showing you, and when the runner may work.
5. **The runner**: it tells you what the agents can reach on your computer, then asks before it schedules anything.

### What happens next

The first milestone is now a list of tickets on GitHub. If you agreed to the runner, it starts on them, beginning with an empty game that runs. Close the session if you like, but keep the computer on and stay logged in. Come back later, open Claude Code in the same folder and run `/tgma:present`.

## Supported stacks

TGMA imposes no engine. It works with any technology that can be installed, built, tested and, for the playtester, played without a window, each from one command. Tested so far on web and Godot.

## Other models (optional)

By default every agent uses your Claude plan. To save quota, simple tickets (docs, config, small chores) can go to free models through OpenRouter, and Claude reviews their work before it is merged. The Antigravity CLI (`agy`) can make images, and writes code only for tickets you label `backend:agy`. `/tgma:onboard` sets up OpenRouter if you want it.

## Companion plugins (optional)

Two companion plugins extend TGMA for art and audio. They are suggestions only: TGMA works with any plugin or MCP server you already have, and needs neither of these.

### [The Game Making Agent: Art](https://github.com/Magistairs/The-Game-Making-Agent-Art) (`tgma-art`)

Adds replayable processes to make simple 2D game art (sprites, icons, UI, effects, backgrounds). Each process ships a declaration that says what it needs and whether it runs unattended, so TGMA can pick one for your constraints.

```text
/plugin marketplace add Magistairs/The-Game-Making-Agent-Art
/plugin install tgma-art@the-game-making-agent-art
```

### [The Game Making Agent: Audio](https://github.com/Magistairs/The-Game-Making-Agent-Audio) (`tgma-audio`)

Makes the audio of a game: sound effects and music loops, written into your project as ready-to-use OGG files, measured, and with their licence recorded. It runs locally and for free, with no API key.

```text
/plugin marketplace add Magistairs/The-Game-Making-Agent-Audio
/plugin install tgma-audio@the-game-making-agent-audio
```

## Safety

- **Never automatic**: publishing, uploading or paying. An upload happens only when you ask for it in a session.
- **Merged without you, by default**: the tickets you accepted at triage, once the review, the security check and the tests pass. To see one first, label its ticket `merge:present`. The `autoMerge` setting in `.tgma/config.json` turns automatic merging off for fixes, changes or new features.
- **Not a sandbox**: the agents may only run an allowed list of commands, and cannot push or merge (the runner does). But they run as your own user, and the tests they run are code they wrote. `/tgma:onboard` explains this and offers a separate user or a virtual machine.

## How it compares

| | TGMA | Claude Code Game Studios | [Gas Town](https://github.com/gastownhall/gastown) | Claude Code alone |
|---|---|---|---|---|
| **Who drives** | A script, unattended; you decide at triage and review | You ("Collaborative, Not Autonomous") | Its agents, largely unattended | You |
| **Made for games** | Yes | Yes | No | No |
| **Playtesting** | Unattended, on any stack that can run without a window | Headless-browser smoke test (web builds only) | None | None |
| **Needs** | Claude Code, `gh`, Python 3, a GitHub repository | Python 3 and Bash | Go, tmux, Dolt (WSL on Windows) | Claude Code |

Facts about the other tools come from their READMEs, checked 2026-12-11.

## Limits (honest)

- **Early `v0.x`**: commands and workflows will change. Expect breaking updates before `v1.0`.
- **Quota-bound**: the 5-hour usage window of your Claude plan is the bottleneck, on Pro most of all. Free models help but are weaker at long tickets.
- **Platforms**: the kit runs daily on Linux and Windows. macOS is the least tested: it has no tray icon and no automatic start of the runner yet.

## Contributing

Issues and pull requests are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md).

## Licence

[Apache 2.0 with the Commons Clause](LICENSE): free to use, modify and share. Not open source: you may not sell TGMA
or a modified version of it, as a product or as a hosted or paid service.
What you make with TGMA (games, code, assets) is yours, and you may sell it.
