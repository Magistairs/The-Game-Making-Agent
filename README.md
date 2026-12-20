# The Game Making Agent

**Keep designing your game while Claude Code builds the next playable change.**

The Game Making Agent (TGMA) runs **local CI/CD in the background**. Approve a GitHub issue, then come back to a tested, reviewed change you can play. From onboarding to release, the designer proposes work for each milestone and the improver suggests project rules based on your feedback. Git and GitHub keep the history.

- **Zero model calls** to check dependencies, set up worktrees or enforce merge rules.
- **[89% fewer orchestration tokens](docs/benchmarks/ticket-cost.md#agent-startup-tokens)** in a sequential workflow with four focused agents and four scripted steps.
- **[1,037 pull requests merged in 18 days](docs/activity.md)** while building TGMA and its two companion plugins.

[Install](#install) · [Local CI/CD](#local-cicd) · [Game project governance](#game-project-governance) · [How it compares](#how-it-compares)

![You approve an idea, agents build, test and review it in the background, and you play the result.](docs/readme/ticket-flow.png)

## Why use TGMA with Claude Code?

- **Stay in the game.** Queue a change and keep working in your editor. Each ticket gets its own Git worktree, so the runner can change files without taking over your checkout.
- **Keep control of the feel.** Play the change before merging. If the jump feels too floaty, send it back with that feedback.
- **Keep the project on track.** Set a goal for each phase, review progress at playable milestones and choose when to release. Your design decisions guide the next round of tickets.

### Why it exists

I built TGMA because I was running up to eight Claude Code sessions at once, manually asking each one to test, review, open a PR, update docs and check security. It was too much work. I wanted one window for design conversations while the implementation runs in the background, so I can close the window, go to sleep or to work, and it keeps going. Every part of TGMA answers a step I used to do by hand.

## Install

Open Claude Code (`claude`) in an empty folder or an existing project. Run these three commands inside Claude Code.

```text
/plugin marketplace add Magistairs/The-Game-Making-Agent
/plugin install tgma@game-making-agent
/tgma:onboard
```

Choose **user** scope to make TGMA available in every project. If the new command is missing, run `/reload-plugins`.

You choose the project, engine, merge policy and working hours. The background runner starts with your consent. Game publication, build uploads and payments require explicit user action. See the [requirements](docs/requirements.md) and [safety guide](docs/safety.md).

**Try a first ticket.** If your platformer already has a jump, set your merge policy to review gameplay changes and run this in Claude Code.

```text
/tgma:ticket Let the player jump for 100 ms after walking off a ledge. Allow only one jump before landing.
```

When it's ready, run `/tgma:present`. Walk off a ledge, jump a fraction late and decide whether the timing feels right.

## Local CI/CD

The runner takes an approved **GitHub issue → isolated worktree → implementation and tests → independent review → pull request → merge**. Failed checks send work back for fixes. Your merge policy determines what needs your approval.

Set working hours and quota limits, follow progress in the dashboard or pause the runner from the tray. An idle runner uses zero model tokens.

### Where the tokens go

At each handoff, an interactive coordinator reads the conversation and writes the next instruction. A local script can pass the result straight to the next step.

- **Smaller starting contexts** save about **56,000 input tokens** across four agents in our example. The code reviewer needs just three tools — Read, Grep and Glob.
- **Four scripted steps** replace four coordinator responses. The runner launches the implementer, requests security and final reviews, then checks merge eligibility. Together those steps save an estimated **364,392 input tokens and 7,064 output tokens**.

![Four agent starts and four scripted steps save an estimated 427,408 orchestration tokens, including coordinator input and output. Agent task work is excluded.](docs/readme/quota.png)

That's **about 427,000 fewer orchestration tokens** in this workflow. Most coordinator input came from cache. The estimate covers agent startup and coordination only. [See the four handoffs, the calculation and how batching changes it](docs/benchmarks/ticket-cost.md).

## Game project governance

- **Onboard.** Define the pitch, core loop, audience, game pillars, scope, technology and first playable milestone. Record your decisions in the project.
- **Develop in phases.** Move through definition, prototyping, production, optional expansion, release and live updates. Each milestone has testable goals, and you decide when to move on after playing the game.
- **Keep the project improving.** The designer proposes work aligned with the current milestone and keeps the design docs synchronized. The improver turns feedback, rejected changes and failures into proposals for better project rules. The playtester and gardener find bugs and technical debt.
- **Ship and iterate.** Prepare versioned builds, changelogs and release checklists. Every ticket, decision and change has a trace in your project documents and Git/GitHub history. Try experimental ideas on prototype branches and decide whether to adopt them.

<details>
<summary>All nine commands</summary>

| Command | When to use it |
|---|---|
| `/tgma:onboard` | Set up a new project or adopt an existing one. |
| `/tgma:present` | Review progress, decisions, playable changes and blocked tickets. |
| `/tgma:triage` | Decide which proposed tickets get built. |
| `/tgma:pr-review` | Try finished work, accept it or ask for changes. |
| `/tgma:ticket` | Report a bug or queue a change. |
| `/tgma:decide` | Discuss and record a design decision. |
| `/tgma:tech` | Choose a library, engine or technical approach. |
| `/tgma:phase` | Play the milestone and decide whether to move on. |
| `/tgma:release` | Prepare a version, changelog, builds and release checklist. |

</details>

<details>
<summary>Meet the seven agents</summary>

| Agent | Job |
|---|---|
| **implementer** | Builds a ticket and writes its tests. |
| **reviewer** | Independently checks changes against the ticket. |
| **security** | Reviews sensitive PRs and periodically scans the repository. |
| **playtester** | Plays the game headlessly and files bugs with evidence. |
| **gardener** | Finds technical debt, unnecessary code, slow tests and outdated docs. |
| **designer** | Proposes milestone features and maintains the design docs. |
| **improver** | Proposes workflow improvements based on feedback and failures. |

</details>

## Stacks and models

**Bring your own engine.** TGMA works through your project's install, build, test and headless play commands. Tested on web and Godot, it is designed to work with any stack that provides the relevant commands. Keep your preferred skills and plugins.

By default, agents use your Claude plan. Optionally, free OpenRouter models can handle simple tickets with Claude cross-review. The Antigravity CLI (`agy`) can generate images and can implement explicitly labelled tickets. See [setup and plugin compatibility](docs/requirements.md).

## Companion plugins

Add art and audio generation at any point in development, or use the companions on their own. For unattended use, choose **project** scope when installing a companion and commit `.claude/settings.json`. The runner [discovers supported project plugins automatically](docs/requirements.md#project-stacks-and-plugins) on each new ticket.

**[TGMA Art](https://github.com/Magistairs/The-Game-Making-Agent-Art)** (`tgma-art`) creates simple 2D sprites, icons, UI, effects and backgrounds through replayable processes.

```text
/plugin marketplace add Magistairs/The-Game-Making-Agent-Art
/plugin install tgma-art@the-game-making-agent-art
```

**[TGMA Audio](https://github.com/Magistairs/The-Game-Making-Agent-Audio)** (`tgma-audio`) produces sound effects and music loops locally, with ready-to-use OGG files and recorded licences. Free, with no API key.

```text
/plugin marketplace add Magistairs/The-Game-Making-Agent-Audio
/plugin install tgma-audio@the-game-making-agent-audio
```

## How it compares

| | TGMA | [Claude Code Game Studios](https://github.com/Donchitos/Claude-Code-Game-Studios) | [Gas Town](https://github.com/gastownhall/gastown) | Claude Code alone (interactive) |
|---|---|---|---|---|
| **Coordination** | Local Python runner | Studio agents, configurable automation | AI coordinator and worker agents | You and Claude |
| **Background delivery** | Issue-to-merge pipeline | Session-led studio workflow by default | Multi-agent orchestration | User-configured |
| **Game governance** | Onboarding, phases, milestones, releases, adaptive rules | Game studio roles, skills and templates | General-purpose workspace | User-defined |
| **Playtesting** | Scheduled headless playtester | QA and browser play workflows | Project-defined | User-defined |

[Comparison sources and scope](docs/comparison.md).

## Safety

You control which work is approved, what can merge automatically and when the runner is active. Agents execute locally with restricted commands, using the permissions of the OS user running them. See the [safety and isolation guide](docs/safety.md) before enabling unattended work.

## Contributing

If TGMA helps you ship a playable change, **[star the project on GitHub](https://github.com/Magistairs/The-Game-Making-Agent)**. To report a bug or contribute a fix, see [CONTRIBUTING.md](CONTRIBUTING.md).

## Licence

[Apache 2.0 with the Commons Clause](LICENSE). Free and source-available for use, modification and sharing, including commercial game development. The licence restricts selling TGMA or modified versions as a product or service. The games, code and assets you make with it are yours to sell.
