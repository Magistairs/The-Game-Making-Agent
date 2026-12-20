"""Writes the permission settings of an unattended tgma:security run.

Pass the file to 'claude --settings', with '--permission-mode dontAsk'. The security
agent may read the files of the project, its worktrees and the plugin, and run
read-only git commands, which the read-only guard hook checks. It may not edit files, change
anything on GitHub or run the project's code. Anyone can write in an issue or pull
request conversation, so 'gh pr view' and 'gh issue view' are always denied.
Prints the path of the file.

--project-dir: root of the project's main checkout.
--out-file: default <project-dir>/.tgma/state/security-settings.json.
--mode: 'pr' (default): every gh command is denied. 'sweep': also allows 'gh issue list' and
the command that lists the Dependabot alerts.
"""
import kit
import ps_compat
import readonly_guard

import argparse
import os
import sys

MODES = ['pr', 'sweep']


def get_shell_rules(command):
    return ['Bash({})'.format(command), 'PowerShell({})'.format(command)]


def write_security_settings(project_dir, out_file=None, mode='pr', guidance=None):
    """Writes the settings file and returns its path."""
    if mode.lower() not in MODES:
        raise ValueError("Cannot validate argument on parameter 'Mode'. The argument \"{}\" does not belong "
                         'to the set "{}".'.format(mode, ','.join(MODES)))
    sweep = mode.lower() == 'sweep'
    project_dir = ps_compat.resolve_path(project_dir)
    if not out_file:
        out_file = kit.project_path(project_dir, 'state', 'security-settings.json')

    # Read rules also limit Glob and Grep: the project, its worktrees and the plugin only.
    allow = list(readonly_guard.get_project_read_rules(project_dir))
    if guidance:
        for _, _, files in guidance:
            for guide in files:
                allow.append(readonly_guard.convert_to_read_rule(guide).replace('/**)', ')'))
    prefixes = ['git status', 'git log', 'git diff', 'git show', 'git ls-files', 'git rev-parse']
    if sweep:
        prefixes.append('gh issue list')
    for prefix in prefixes:
        allow += get_shell_rules(prefix)
        allow += get_shell_rules(prefix + ' *')
    # Exact: other arguments of 'gh api' can change anything on GitHub.
    if sweep:
        allow += get_shell_rules('gh api "repos/{owner}/{repo}/dependabot/alerts?state=open&per_page=100"')

    # Deny wins over any allow rule of the user's own settings.
    deny = ['Edit', 'Write', 'NotebookEdit']
    deny += readonly_guard.get_telemetry_deny_rules(project_dir)
    denied = ['git commit', 'git push', 'gh pr create', 'gh pr merge', 'gh pr comment', 'gh pr review',
              'gh pr edit', 'gh issue create', 'gh issue comment', 'gh issue edit', 'gh pr view', 'gh issue view']
    # A PR check needs nothing from GitHub: its prompt names the commits.
    if not sweep:
        denied.append('gh')
    for prefix in denied:
        deny += get_shell_rules(prefix)
        deny += get_shell_rules(prefix + ' *')
    # These options of allowed commands write a file or run another program.
    for pattern in ['git *--output*', 'git *--ext-diff*', 'gh *--web*', 'gh * -w', 'gh * -w *']:
        deny += get_shell_rules(pattern)

    # The hook reads each command as the shell will, which the rules above cannot.
    settings = {'permissions': {'allow': ps_compat.unique(allow), 'deny': deny},
                'hooks': readonly_guard.get_read_only_guard_hooks(out_file)}
    kit.write_text_atomic(out_file, kit.to_json(settings))
    return out_file


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description='Writes the permission settings of an unattended tgma:security run.')
    parser.add_argument('--project-dir', required=True)
    parser.add_argument('--out-file', default='')
    parser.add_argument('--mode', default='pr')
    arguments = parser.parse_args(argv)
    try:
        print(write_security_settings(arguments.project_dir, arguments.out_file, arguments.mode))
    except (OSError, ValueError) as error:
        sys.stderr.write('{}\n'.format(error))
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
