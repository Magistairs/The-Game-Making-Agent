# The Game Making Agent

**Keep designing your game while Claude Code builds the next playable change.**

The Game Making Agent (TGMA) is a Claude Code plugin that runs **local CI/CD in the background**. Approve a GitHub issue, then come back to a tested, reviewed change you can play. From onboarding to release, the designer proposes work for each milestone and the improver suggests project rules based on your feedback. Git and GitHub keep the history.

- **Zero model calls** to check dependencies, set up worktrees or enforce merge rules.
- **[45% lower cost](docs/benchmarks/ticket-cost.md#what-did-ten-typical-tickets-cost)** on ten typical tickets, each run with and without TGMA with the same steps.
- **[91% fewer orchestration tokens](docs/benchmarks/ticket-cost.md#agent-startup-tokens)** in a sequential workflow with three focused agents and four scripted steps.
- **[1,020 pull requests merged in 11 days](docs/activity.md)** while building TGMA and its two companion plugins. Half of all pull requests opened were merged within 1.6 hours.
- **[26% of the security checks](docs/activity.md#security-checks)** sent the change back before it could be merged.

[Install](#install) · [Local CI/CD](#local-cicd) · [Game project governance](#game-project-governance) · [How it compares](#how-it-compares)

![You approve an idea, agents build, test and review it in the background, and you play the result.](docs/readme/ticket-flow.png)

**Two commands to know**, after a one-time setup with `/tgma:onboard`:

- `/tgma:ticket`: report a bug or queue a change.
- `/tgma:present`: review progress, decisions, playable changes and blocked tickets.

## Why use TGMA with Claude Code?

- **Stay in the game.** Queue a change and keep working in your editor. Each ticket gets its own Git worktree, so the runner can change files without taking over your checkout.
- **Keep control of the feel.** Play the change before merging. If the jump feels too floaty, send it back with that feedback.
- **Keep the project on track.** Set a goal for each phase, review progress at playable milestones and choose when to release. Your design decisions guide the next round of tickets.

### Why it exists

I built TGMA because I was running up to eight Claude Code sessions at once, manually asking each one to test, review, open a PR, update docs and check security. It was too much work. I wanted one window for design conversations while the implementation runs in the background, so I can close the window, go to sleep or to work, and it keeps going. Every part of TGMA answers a step I used to do by hand.

## Install

TGMA needs Claude Code signed in with a Claude Pro or Max plan, Git, the GitHub CLI (`gh`) and Python 3.9 or later. The background runner and the tray icon work on Windows, Linux and macOS.

> **On Windows or a Mac?** I use TGMA every day on Linux. I ran it on Windows for a few days at the start, and never on a real Mac: both are now tested automatically, on GitHub's CI machines. If something does not work, please tell me by [opening an issue](https://github.com/Magistairs/The-Game-Making-Agent/issues).

Open Claude Code (`claude`) in an empty folder or an existing project. Run these three commands inside Claude Code.

```text
/plugin marketplace add Magistairs/The-Game-Making-Agent
/plugin install tgma@game-making-agent
/tgma:onboard
```

If Claude Code asks for a scope, choose **user** to make TGMA available in every project. If the new command is missing, run `/reload-plugins`.

From a terminal, one command replaces the first two (Claude Code 2.1.292 or later). Then run `/tgma:onboard` in Claude Code.

```sh
claude plugin install tgma --marketplace Magistairs/The-Game-Making-Agent
```

You choose the project, engine, merge policy and working hours. The background runner starts with your consent. Game publication, build uploads and payments require explicit user action. See the [requirements](docs/requirements.md) and [safety guide](docs/safety.md).

**Try a first ticket.** If your platformer already has a jump, set your merge policy to review gameplay changes and run this in Claude Code.

```text
/tgma:ticket Let the player jump for 100 ms after walking off a ledge. Allow only one jump before landing.
```

When it's ready, run `/tgma:present`. Walk off a ledge, jump a fraction late and decide whether the timing feels right.

## Local CI/CD

The runner takes an approved **GitHub issue → isolated worktree → implementation and tests → independent review → pull request → merge**. Failed checks send work back for fixes. Your merge policy determines what needs your approval.

Set working hours and quota limits in the settings window, and follow progress or pause the runner from the tray. An idle runner uses zero model tokens.

### Where the tokens go

We took ten typical tickets, small and medium, and ran each one both ways: with TGMA, then with one interactive session that launches an agent for each step. The steps and the models were the same.

![Cost of ten typical tickets, small and medium, with and without TGMA, at API prices. All ten together: $9.90 with TGMA, $17.84 without, 45% less. Per ticket, the saving goes from 30% to 62%.](docs/readme/quota.png)

[See the cost of each ticket and step, the method and its limits](docs/benchmarks/ticket-cost.md#what-did-ten-typical-tickets-cost). TGMA is made for short tickets: it splits large requests, so we do not compare long ones.

We left out the cost of expired prompt caches, which favors the side without TGMA: caches expired only there. With that cost, TGMA saves 54% instead of 45%.

**Where does the difference come from?** 56% from the coordinator, 37% from the reviews and the rest from the implementation. TGMA replaces the coordinator with a script, and its reviewers read about a third as much. Writing the code costs nearly the same both ways, so TGMA saves on the other steps. At each handoff, an interactive coordinator reads the conversation and writes the next instruction. A local script can pass the result straight to the next step.

- **Smaller starting contexts** save about **38,000 input tokens** across three agents in our example. The reviewer needs just three tools — Read, Grep and Glob.
- **Four scripted steps** replace four coordinator responses. The runner launches the implementer, requests security and final reviews, then checks merge eligibility. Together those steps save an estimated **364,392 input tokens and 7,064 output tokens**.

That's **about 409,000 fewer orchestration tokens** in this workflow. Most coordinator input came from cache. The estimate covers agent startup and coordination only. [See the four handoffs, the calculation and how batching changes it](docs/benchmarks/ticket-cost.md).

## Game project governance

- **Onboard.** Define the pitch, core loop, audience, game pillars, scope, technology and first playable milestone. Record your decisions in the project.
- **Develop in phases.** Move through definition, prototyping, production, optional expansion, release and live updates. Each milestone has testable goals, and you decide when to move on after playing the game.
- **Keep the project improving.** The designer proposes work aligned with the current milestone and keeps the design docs synchronized. The improver turns feedback, rejected changes and failures into proposals for better project rules. The playtester and gardener find bugs and technical debt.
- **Ship and iterate.** Prepare versioned builds, changelogs and release checklists. Every ticket, decision and change has a trace in your project documents and Git/GitHub history. Try experimental ideas on prototype branches and decide whether to adopt them.

Used by Claude when needed: `/tgma:triage`, `/tgma:pr-review`, `/tgma:decide`, `/tgma:phase` and `/tgma:release`.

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
| **Coordination** | Local Python runner | Your session by default, optional studio agents, configurable automation | AI coordinator, scales to 20-30 agents | You and Claude |
| **Background delivery** | Issue-to-merge pipeline | Session-led: a prototype, then one feature a sitting | Worker agents and a merge queue to main | User-configured |
| **Game governance** | Onboarding, phases, milestones, releases, adaptive rules | Game studio roles, skills and templates | General-purpose workspace | User-defined |
| **Playtesting** | Scheduled headless playtester | QA and browser play workflows | Project-defined | User-defined |

[Comparison sources and scope](docs/comparison.md).

## Safety

You control which work is approved, what can merge automatically and when the runner is active. Agents execute locally with restricted commands, using the permissions of the OS user running them. See the [safety and isolation guide](docs/safety.md) before enabling unattended work.

## Contributing

If TGMA helps you ship a playable change, **[star the project on GitHub](https://github.com/Magistairs/The-Game-Making-Agent)**. To report a bug or contribute a fix, see [CONTRIBUTING.md](CONTRIBUTING.md).

## Licence

[Apache 2.0 with the Commons Clause](LICENSE). Free and source-available for use, modification and sharing, including commercial game development. The licence restricts selling TGMA or modified versions as a product or service. The games, code and assets you make with it are yours to sell.
