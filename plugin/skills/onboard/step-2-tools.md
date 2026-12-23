# 2. tools

Check: `git --version`, `gh --version`, `gh auth status`, `claude --version`, and Python 3.9
or newer (`python3 --version`; on Windows `py --version`, then `python --version`: a line that
mentions the Microsoft Store means it is not installed). For a missing one, give the install
command for the user's OS only, and wait; install nothing silently. Never ask for or type a
password or token: if `gh` is not logged in, ask the user to run `gh auth login` and sign in
in the browser. On Linux, also check `python3 -c "import tkinter, gi"` (only the settings
window and the tray need it; the runner works without them); on macOS
`python3 -c "import tkinter; assert tkinter.TkVersion >= 8.6"` (only the settings window needs it).

| | Windows | Linux (Debian/Ubuntu, else the distro's equivalent) | macOS |
|---|---|---|---|
| git | `winget install Git.Git` | `apt install git` | `brew install git` |
| gh | `winget install GitHub.cli` | `apt install gh` after adding the official GitHub CLI apt repository (`https://cli.github.com/packages`; Ubuntu's own `gh` is too old) | `brew install gh` |
| Python | `winget install Python.Python.3.13` (or the Microsoft Store, no admin rights; Tk included) | `apt install python3` (usually there); tray: `apt install python3-tk python3-gi` | `brew install python` (a system `python3` 3.9+ works); settings window: `brew install python-tk` |
| Claude Code | `winget install Anthropic.ClaudeCode` | the official install script below, or `https://claude.ai/download` | `brew install claude-code` if available, else the install script |

The install script: `curl -fsSL https://claude.ai/install.sh | sh`.

On Windows, PowerShell 7 is not needed: the kit calls the built-in Windows PowerShell 5.1 for
a few system calls.
