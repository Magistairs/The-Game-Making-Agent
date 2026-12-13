# The Game Making Agent

Make a game with Claude Code agents: you decide, they design, code, test and open pull requests between your sessions. Works on Claude Pro.

## Why tgma

- **Async studio on your Pro plan** — deterministic scripts do the mechanical work for free, cheap/free backends absorb basic tickets, and a top-tier Claude cross-review guards quality.
- **Headless playtester, any stack** — runs unattended through the toolchain contract, files bugs with evidence and captures.
- **Improver that learns from your refusals** — every rejected PR, iteration or blocked run is mined into durable rules, skills and scripts, so the studio adapts to your taste over time.

## Who this is for

Solo developers and hobbyists who want to make a small game with Claude Code. You bring the design decisions; tgma runs the studio that builds it while you are away.

## What a session looks like

You open an issue or a prototype. At **triage**, you approve, iterate or drop it. The runner picks up approved work, spins up isolated worktrees, and agents **design, implement, test and open PRs** in the background. At **review**, you merge or send it back. The auto lane can merge fixes and chores on its own once the reviewer approved, the security check passed, and the tests are green.

## How it compares

| | tgma | Claude Code Game Studios | [Gas Town](https://github.com/gastownhall/gastown) | Raw Claude Code |
|---|---|---|---|---|
| **Plan and cost** | Pro or Max plan (free backends can stretch it) | No plan stated; its director agents ask for Opus | No plan or cost stated in its README | Included in your Claude subscription |
| **Game roles** | Yes | Yes (game studio, with directors) | No (generic orchestrator) | No |
| **Who drives** | A runner, unattended; you decide at triage and review | You ("Collaborative, Not Autonomous") | Its agents, largely unattended (Mayor, Deacon patrols, Refinery auto-merges) | You (no runner) |
| **State** | GitHub issues, labels and PRs | Markdown/YAML files in the repo (`design/`, `production/`) | Beads ledger (Dolt), SQLite and git worktrees | Whatever you keep |
| **Playtesting** | Unattended playtester on any stack that fulfils the toolchain contract; files bugs with evidence | Headless-browser smoke test with screenshots in `/prototype` (web builds only) | None | No playtester |
| **Needs** | Claude Code, `gh`, Python 3, a GitHub repository | Python 3 and Bash | Go, tmux, Dolt (WSL on Windows) | Claude Code |

Facts about the other tools come from their READMEs, checked 2026-12-11.

tgma also learns from you: an improver agent turns refusals and corrections into changes to the project's rules (CCGS's `/skill-improve` works on its own skills, not on your feedback). And tgma works with any domain plugin you already have.

## Requirements

- **Claude Code** with a **Claude plan** (the subscription is the default backend)
- **GitHub CLI (`gh`)** logged in (`gh auth status` shows your user)
- **Python 3.9+**, standard library only (already on Linux and macOS; on Windows `winget install Python.Python.3.13` or the python.org installer). The kit scripts are Python: run them with `python3`, or `py` on Windows.
- For the dashboard window, Python's **Tk**: part of the python.org installer on Windows; `apt install python3-tk` on Debian and Ubuntu. For the tray icon on Linux, **`python3-gi`** (`apt install python3-gi`). The runner works without them.
- A **GitHub repository** for your game (the runner uses issues, labels and PRs for all state)

PowerShell 7 is not needed. On Windows the kit calls the built-in Windows PowerShell 5.1 for a few system calls (notifications, registry): there is nothing to install.

## Supported stacks

tgma works with any stack that fulfils the toolchain contract (build, test, headless play), tested so far on web and Godot.

## Optional backends

Stretch your Claude quota with free models. OpenRouter free tiers and the Antigravity CLI (`agy`) can take basic tickets (docs, config, mechanical chores) while a top-tier Claude cross-review guards quality. `/tgma:onboard` walks you through their setup.

## Install

Run inside a Claude Code session:

```text
/plugin marketplace add Magistairs/The-Game-Making-Agent
/plugin install tgma@game-making-agent
/tgma:onboard
```

When prompted for the scope, pick **user** (recommended) to have the plugin available in every project folder.

## Companion plugins (optional)

Two companion plugins extend tgma for art and audio. They are suggestions only — tgma works with any domain (process) plugin or MCP server you already have, and needs neither of these.

### [The Game Making Agent: Art](https://github.com/Magistairs/The-Game-Making-Agent-Art) (`the-game-making-agent-art`)

Adds replayable processes to make simple 2D game art (sprites, icons, UI, effects, backgrounds). Each process ships a declaration that says what it needs and whether it runs unattended, so tgma can pick one for your constraints.

```text
/plugin marketplace add Magistairs/The-Game-Making-Agent-Art
/plugin install the-game-making-agent-art@the-game-making-agent-art
```

### [The Game Making Agent: Audio](https://github.com/Magistairs/The-Game-Making-Agent-Audio) (`the-game-making-agent-audio`)

Makes the audio of a game: sound effects and music loops, written into your project as ready-to-use OGG files, measured, and with their licence recorded. It runs locally and for free, with no API key.

```text
/plugin marketplace add Magistairs/The-Game-Making-Agent-Audio
/plugin install the-game-making-agent-audio@the-game-making-agent-audio
```

## First steps

Run `/tgma:onboard` in your game repository. It walks you through stack choice, optional backends, and the first milestone, then kicks off the scaffold tickets in the background.

## Safety

What runs unattended: ticket implementation, tests, playtest runs, code review, gardener cleanup, self-improvement from your refusals — all in isolated Git worktrees.

What **never** happens automatically: publishing, uploading, or paying.

By default, fixes and chores from the auto merge lane are merged by the runner once the reviewer approved, the security check passed, and the tests are green. Features and everything touching sensitive paths wait for your review. The `autoMerge` setting in `.tgma/config.json` decides.

## Limits (honest)

- **Early `v0.x`**: APIs and workflows will change. Expect breaking updates before `v1.0`.
- **Quota-bound on Claude Pro**: the 5-hour window is the bottleneck. Optional backends help but are weaker at long, tool-heavy tickets.
- **Platforms**: the kit runs daily on Linux and Windows; macOS is the least tested.

## Licence

Source-available: free to use and modify, not to redistribute. See [LICENSE](LICENSE).
What you make with tgma (games, code, assets) is yours.
