"""Writes the permission settings of an unattended tgma:gardener run.

Pass the file to 'claude --settings', with '--permission-mode dontAsk'. The gardener may
read files, run read-only git and gh queries, run toolchain.test exactly as written in
<project-dir>/.tgma/config.json, and run 'gh issue create'. It may not edit files, run other
toolchain commands, push, merge, or modify existing issues or PRs.
Prints the path of the file.

--project-dir: root of the project's main checkout.
--out-file: default <project-dir>/.tgma/state/gardener-settings.json.
"""
import kit
import playtester_settings
import ps_compat
import readonly_guard

import argparse
import os
import sys


def get_shell_rules(command):
    return ['Bash({})'.format(command), 'PowerShell({})'.format(command)]


def write_gardener_settings(project_dir, out_file=None):
    """Writes the settings file and returns its path."""
    project_dir = ps_compat.resolve_path(project_dir)
    if not out_file:
        out_file = kit.project_path(project_dir, 'state', 'gardener-settings.json')

    # Read rules also limit Glob and Grep: the project, its worktrees and the plugin only.
    allow = list(readonly_guard.get_project_read_rules(project_dir))

    # Read-only commands, plus the only write command allowed: gh issue create.
    for prefix in ['git status', 'git log', 'git diff', 'git show', 'git ls-files', 'git rev-parse', 'git grep',
                   'git for-each-ref', 'git worktree list', 'gh issue list', 'gh issue create', 'gh pr list']:
        allow += get_shell_rules(prefix)
        allow += get_shell_rules(prefix + ' *')
    # Exact: other arguments of ls-remote can run a program.
    allow += get_shell_rules('git ls-remote --heads origin')
    # No cat, ls, Get-Content or Get-ChildItem: their path arguments are not limited to the
    # folders above, and 'Get-ChildItem Env:' prints secrets. Files go through Read, Glob and Grep.
    # Exact: other arguments of ps ('e', 'eww') print process environments, which hold secrets.
    allow += ['PowerShell(Test-Path *)', 'PowerShell(Get-Process *)', 'Bash(ps -A)']

    # toolchain.test backs the test-cost claims. Exact rules only: a '*' would widen them.
    toolchain = ps_compat.get_member(kit.read_config(project_dir), 'toolchain')
    test_line = ps_compat.trim(ps_compat.to_text(ps_compat.get_member(toolchain, 'test')))
    if test_line and '*' not in test_line:
        for command in playtester_settings.get_toolchain_commands(test_line):
            allow += get_shell_rules(command)

    # Deny wins over any allow rule of the user's own settings.
    deny = ['Edit', 'Write', 'NotebookEdit']
    deny += readonly_guard.get_telemetry_deny_rules(project_dir)
    for prefix in ['git push', 'gh pr merge', 'gh pr create', 'gh issue edit', 'gh issue close',
                   'gh issue delete', 'gh issue comment', 'gh pr edit', 'gh pr close', 'gh pr comment',
                   'gh issue view', 'gh pr view', 'gh pr diff']:
        deny += get_shell_rules(prefix)
        deny += get_shell_rules(prefix + ' *')
    # 'git diff --output=<file>' writes a file; '--ext-diff' and '--no-index' escape the repo;
    # 'git grep -O' and '--open-files-in-pager' run a program.
    for pattern in ['git *--output*', 'git *--ext-diff*', 'git *--no-index*',
                    'git grep -O*', 'git grep * -O*', 'git grep *--open-files-in-pager*']:
        deny += get_shell_rules(pattern)

    # Tickets are filed in the project's own repository only.
    for pattern in ['gh issue create --repo*', 'gh issue create -R*', 'gh issue create *--repo*']:
        deny += get_shell_rules(pattern)

    # The hook reads each command as the shell will, which the rules above cannot.
    settings = {'permissions': {'allow': ps_compat.unique(allow), 'deny': ps_compat.unique(deny)},
                'hooks': readonly_guard.get_read_only_guard_hooks(out_file, proposals_only=True)}
    kit.write_text_atomic(out_file, kit.to_json(settings))
    return out_file


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description='Writes the permission settings of an unattended tgma:gardener run.')
    parser.add_argument('--project-dir', required=True)
    parser.add_argument('--out-file', default='')
    arguments = parser.parse_args(argv)
    try:
        print(write_gardener_settings(arguments.project_dir, arguments.out_file))
    except (OSError, ValueError) as error:
        sys.stderr.write('{}\n'.format(error))
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
