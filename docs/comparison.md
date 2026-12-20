# Workflow comparison

[Back to the README](../README.md#how-it-compares)

The table compares the main advertised workflows, including how they coordinate agents and support game development. It is a feature comparison, with no claim about relative output quality or runtime cost.

- [Claude Code Game Studios](https://github.com/Donchitos/Claude-Code-Game-Studios) (README, checked 19 December 2026): a game studio project template with specialized agents, production and release skills, QA and play workflows. Its default terminal setup is collaborative, and it offers guided and autonomous automation settings. Browser-based play and screenshots are part of prototype verification.
- [Gas Town](https://github.com/gastownhall/gastown) (README, checked 19 December 2026): a general-purpose multi-agent workspace manager with an AI coordinator, worker agents, Git worktrees and persistent work tracking. It also offers manual runtime and scripted workflows. Game production and playtesting can be implemented in the project.
- [Claude Code's programmatic usage guide](https://code.claude.com/docs/en/headless) (checked 19 December 2026): Claude Code supports programmatic automation and CI/CD. Claude Code alone refers here to an interactive session where you configure the project and the delivery process yourself.

TGMA is designed around a locally scripted issue-to-merge pipeline and an integrated game lifecycle, with human decisions on the design, milestones and merge policy. You can combine it with other specialist plugins. See [requirements](requirements.md) to understand unattended plugin compatibility and the [ticket cost benchmark](benchmarks/ticket-cost.md) for a modelled comparison with custom interactive coordination.
