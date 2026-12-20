# Requirements and compatibility

[Back to installation](../README.md#install)

## Core requirements

- [Claude Code](https://claude.ai/download) with a signed-in Claude plan (Pro or Max, including the larger plan options).
- [Git](https://git-scm.com/) and [GitHub CLI](https://cli.github.com/) (`gh`). Check the login with `gh auth status`, or sign in with `gh auth login`.
- [Python](https://www.python.org/) 3.9 or later. The runner uses the standard library.
- A GitHub account and a new or existing project repository, public or private. Onboarding can set this up for you.

Onboarding checks the installed tools and asks before installing missing dependencies. Use a current GitHub CLI version where practical.

## Platforms

The unattended runner is supported on Windows (Task Scheduler) and Linux (systemd user timer). By default the scheduler starts it at login and every 15 minutes. Keep the computer on and logged in while it works. On macOS the Python runner can be run manually, but automatic scheduling and the tray are not provided.

| Tool | Windows | Debian/Ubuntu | macOS |
|---|---|---|---|
| Git | `winget install Git.Git` | `apt install git` | `brew install git` |
| GitHub CLI | `winget install GitHub.cli` | `apt install gh` or use the official CLI repository | `brew install gh` |
| Python | `winget install Python.Python.3.13` | `apt install python3` | `brew install python` |
| GUI (optional) | Tk is included in the Python installer | `apt install python3-tk python3-gi` | Tk for the dashboard, if available |

The tray icon and dashboard are optional. The runner works without Tk or GI. Windows uses its built-in PowerShell for system calls.

## Project stacks and plugins

TGMA has been tested with web games and Godot. For other stacks, provide the project-specific commands for installing dependencies, building and testing. Headless playtesting requires a non-interactive play command. Onboarding helps define this toolchain.

The runner checks the main checkout for supported project plugins each time it starts an implementation. Add a trusted plugin at any stage of development by running this command in the main checkout and committing `.claude/settings.json`.

```sh
claude plugin install <plugin>@<marketplace> --scope project
```

Discovery is automatic. Use `/tgma:onboard plugins` only if you want to check compatibility or ask for recommendations. Research into new plugins is opt-in.

User-only plugins, manual skills, interactive steps, MCP servers and interactive auto-memory stay in your interactive Claude Code session. Unattended plugins follow TGMA's test, review and permission gates. Launch copy is a manual task.

## Optional model backends

Claude is the default. Onboarding can configure a free OpenRouter key for simple tickets, such as documentation, configuration and small chores eligible for the basic model tier. These changes receive Claude cross-review before merging. Free models have their own usage limits and availability.

The Antigravity CLI (`agy`) is optional for image generation. To use it for code, configure its backend and explicitly label a ticket `backend:agy`. Image generation uses its own quota.

See the [project configuration schema](../plugin/config/settings-schema.json) for working hours, `pauseWhenUserActiveMinutes`, `parallelism`, `maintenanceLanes`, agent roles, `autoMerge` and backend options.

[Safety and isolation](safety.md)
