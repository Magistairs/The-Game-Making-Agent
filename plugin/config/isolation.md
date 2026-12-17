# Isolating the unattended agents

The runner starts `claude -p --permission-mode dontAsk` sessions on its own, as the OS user
who registered it, with that user's home folder and `gh` login. This page says what that
means for your machine and gives a recipe to run the runner somewhere else.

## What an unattended session can reach

| | Reach |
|---|---|
| Folders | The project's worktrees are its working folders. But it runs as your OS user, so any file in your home folder is readable by a command that the allowlist lets through. |
| Tokens | The `gh` login of that user (it can open pull requests, comment, and use the scopes of the token). The Claude login (your subscription). Any environment variable the runner inherits. |
| Browser profiles | Not opened by tgma. But a profile (cookies, saved passwords, payment methods) is a folder of the same OS user. |
| Blocked | Tools not in the allowlist and permission rules in your user settings, shell commands that are not allowed, `git push` and merging (the runner does them), and any dependency install by the agent. Agents that only read (reviewer, security, gardener, playtester) have no write tools. |
| **Not** blocked | An allowed command that runs code the agent edited (`python3 tools/test.py`, `npm test`): it runs with all the rights of your OS user. A deny rule or an allowlist is not a sandbox. A prompt injection in an issue or a dependency could try to use this. |

## Three options

| Option | Protects | Cost | Verdict |
|---|---|---|---|
| This machine, same user | Nothing beyond the allowlist | None | Fine for a throwaway account on a machine with nothing private, nothing else. |
| A separate OS user | Your files, browser profile and passwords: the agent's user cannot read your home folder | Low: one account, `gh` and `claude` logged in there | **Recommended minimum** when this PC holds a browser profile with passwords or payments. |
| A VM or container | Everything on the host, and a bad command ruins only the VM | Several hours of setup if done by hand, then low | **Recommended** when the machine is also your daily one, or when you let the auto merge lane run. |

Whatever you pick, keep nothing else logged in. A `gh` token limited to this repository is
one more option, with any of the three: it reduces what a misused login can reach, and it is
not required. Once you have recorded a choice, agents do not propose the others again. Run `python3 <plugin>/scripts/isolation_check.py` on the machine where the runner
runs: it lists, by name only, the browser profiles and password stores in the same OS
user (exit code 3 when it finds some).

For unattended runs, use a git credential without the `workflow` scope: GitHub then refuses a push that changes a workflow.

## Recipe: a Linux VM with Python, `gh` and Claude Code

This is written for an Ubuntu 24.04 guest. The agent that wrote this
page could not rebuild a VM: the human must re-run it once and fix the page. Any hypervisor
works (VirtualBox, VMware, Hyper-V, QEMU).

1. **Create the VM.** 2 CPUs, 4 GB of memory and 30 GB of disk are enough. Install Ubuntu
   Server or Desktop. Use a NAT network: the VM reaches the internet, your LAN does not
   reach it. Do not share a folder with the host and do not share the clipboard.
2. **Install the tools** (as the VM's own user):
   ```bash
   sudo apt update
   sudo apt install -y git curl python3
   # GitHub CLI: from the official GitHub CLI apt repository (cli.github.com/packages),
   # not Ubuntu's own `gh` package, whose version is too old for the kit
   sudo mkdir -p -m 755 /etc/apt/keyrings
   curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg | sudo tee /etc/apt/keyrings/githubcli-archive-keyring.gpg > /dev/null
   sudo chmod go+r /etc/apt/keyrings/githubcli-archive-keyring.gpg
   echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" | sudo tee /etc/apt/sources.list.d/github-cli.list > /dev/null
   sudo apt update
   sudo apt install -y gh
   # Node, then Claude Code (see the official Claude Code setup page)
   sudo apt install -y nodejs npm
   sudo npm install -g @anthropic-ai/claude-code
   ```
3. **Log in inside the VM.** `gh auth login` (if you chose a limited token: a fine-grained
   one for the project repository, with contents, issues and pull requests), then run
   `claude` once and sign in. Never copy your host's `~/.config/gh` or `~/.claude`.
4. **Get the project.** `gh repo clone <owner>/<name>`, then in a `claude` session in the
   folder, install the plugin (`/plugin marketplace add Magistairs/The-Game-Making-Agent`,
   then `/plugin install tgma@game-making-agent`), or set `pluginDir` in `.tgma/config.json`.
5. **Register the runner** in the VM: `python3 <plugin>/scripts/register_runner.py
   --project-dir .`. On Linux it creates a systemd user timer. Run `loginctl enable-linger
   $USER` so that it works without a login session.
6. **Audio (optional, only to playtest with sound).** Add a virtual sound card in the
   hypervisor's settings, or leave it out: headless runs need no audio.
7. **Check.** `python3 <plugin>/scripts/isolation_check.py` inside the VM should say
   `Nothing found`. Take a snapshot now, to go back to a clean VM.
8. **Record it.** Set `"isolation": "vm"` in the host project's `.tgma/config.json` (or
   ask onboarding to), so that the session-start hook reminds you once.

A separate OS user works the same way from step 3 on, on the same machine: create the user
(`sudo adduser tgma-agent`, or a standard Windows account), deny others read access to your home folder
(`chmod 700 ~`), and log in there for `gh`, `claude` and the runner.
