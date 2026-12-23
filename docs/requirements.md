# Requirements and compatibility

[Back to installation](../README.md#install)

## Core requirements

- [Claude Code](https://claude.ai/download) with a signed-in Claude plan (Pro or Max, including the larger plan options).
- [Git](https://git-scm.com/) and [GitHub CLI](https://cli.github.com/) (`gh`). Check the login with `gh auth status`, or sign in with `gh auth login`.
- [Python](https://www.python.org/) 3.9 or later. The runner uses the standard library.
- A GitHub account and a new or existing project repository, public or private. Onboarding can set this up for you.

Onboarding checks the installed tools and asks before installing missing dependencies. Use a current GitHub CLI version where practical.

## Platforms

The unattended runner is supported on Windows (Task Scheduler), Linux (systemd user timer) and macOS (launchd). By default the scheduler starts it at login and every 15 minutes. Keep the computer on and logged in while it works. On macOS, keep the project outside `Desktop`, `Documents` and `Downloads`: macOS can keep background programs out of these folders. Daily use is on Linux. Windows and macOS are tested on GitHub's machines: TGMA ran on a real Windows PC only for a few days at the start, and has not yet run a full project on a user's Mac.

| Tool | Windows | Debian/Ubuntu | macOS |
|---|---|---|---|
| Git | `winget install Git.Git` | `apt install git` | `brew install git` |
| GitHub CLI | `winget install GitHub.cli` | `apt install gh` from the [official GitHub CLI apt repository](https://cli.github.com/packages) (Ubuntu's own `gh` package is too old) | `brew install gh` |
| Python | `winget install Python.Python.3.13` | `apt install python3` | `brew install python` |
| GUI (optional) | Tk is included in the Python installer | `apt install python3-tk python3-gi` | `brew install python-tk` for the settings window; the tray needs nothing |

The tray icon and settings window (Pause, Drain, Disable) are optional. The runner works without Tk or GI. Windows uses its built-in PowerShell for system calls.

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

### Setting the OpenRouter key

The runner runs as a systemd user service (Linux), a scheduled task (Windows) or a launchd job (macOS), so it does not read a key exported in your shell (`export OPENROUTER_API_KEY=...` in `~/.bashrc` or `~/.zshrc` is not seen). Put the key in one of these places, then run `/tgma:onboard` again to add the backend:

- **Any system:** the file `~/.tgma/secrets.json` (in your home folder), holding `{ "OPENROUTER_API_KEY": "<key>" }`. Make it readable by you only (`chmod 600 ~/.tgma/secrets.json` on Linux and macOS). On macOS, use this one.
- **Linux service environment:** one line, `OPENROUTER_API_KEY=` followed by the key, in `~/.config/environment.d/60-openrouter.conf`, `chmod 600` it, then run `systemctl --user daemon-reload`.
- **Windows user environment:** in PowerShell, `[Environment]::SetEnvironmentVariable('OPENROUTER_API_KEY', '<key>', 'User')`, then log out and in.

The key is never given to the agents' environment: Claude Code reads it through a helper script.

The Antigravity CLI (`agy`) is optional for image generation. To use it for code, configure its backend and explicitly label a ticket `backend:agy`. Image generation uses its own quota.

### Configuring the backends

Onboarding writes the `backends` key of `.tgma/config.json` for you. To write it by hand, start from these minimal examples. The model names are placeholders: free models come and go, so pick current ones. Keep the `claude` entry.

OpenRouter, for simple tickets (the key is read as described above, never written in the config):

```json
"backends": {
  "claude": { "kind": "subscription", "tier": "top" },
  "openrouter": {
    "kind": "anthropic-api",
    "tier": "basic",
    "baseUrl": "https://openrouter.ai/api",
    "keyEnv": "OPENROUTER_API_KEY",
    "models": {
      "opus": "nvidia/nemotron-3-ultra-550b-a55b:free",
      "sonnet": "nvidia/nemotron-3-ultra-550b-a55b:free",
      "haiku": "google/gemma-4-31b-it:free"
    }
  }
}
```

Antigravity CLI, for tickets labelled `backend:agy` (`agy` must be on `PATH`, no key is needed):

```json
"backends": {
  "claude": { "kind": "subscription", "tier": "top" },
  "agy": {
    "kind": "agy",
    "tier": "top",
    "timeoutSeconds": 600,
    "models": {
      "opus": "gemini-4-carbon-high",
      "sonnet": "gemini-4-neon-medium",
      "haiku": "gemini-4-hydrogen-medium"
    }
  }
}
```

To use both, put both entries in the same `backends` object. The `backend:agy` label is created with the other tgma labels at onboarding, and the runner adds it at its next start to a repository set up before it existed.

See the [project configuration schema](../plugin/config/settings-schema.json) for working hours, `pauseWhenUserActiveMinutes`, `parallelism`, `maintenanceLanes`, agent roles, `autoMerge` and backend options.

[Safety and isolation](safety.md)
