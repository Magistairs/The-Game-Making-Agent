"""Writes the permission settings of an unattended tgma:marketing run.

Pass the file to 'claude --settings', with '--permission-mode dontAsk'. The agent may read
the worktree of its run and the playtester's captures of the project, run read-only git
commands, 'git add docs/marketing', 'git commit --no-verify -m "<message>"', and edit files
under docs/marketing/ only. No gh command, no push, no merge, no pull request. The
read-only guard hook refuses every other shell command, whatever the quoting, and git
paths outside the worktree. Claude Code only: the role never runs on agy. Prints the path
of the file.

--project-dir: root of the project's main checkout.
--out-file: default <project-dir>/.tgma/state/marketing-settings.json.
"""
import kit
import ps_compat
import readonly_guard

import argparse
import os
import sys


def get_shell_rules(command):
    return ['Bash({})'.format(command), 'PowerShell({})'.format(command)]


def write_marketing_settings(project_dir, out_file=None):
    """Writes the settings file and returns its path."""
    project_dir = ps_compat.resolve_path(project_dir)
    if not out_file:
        out_file = kit.project_path(project_dir, 'state', 'marketing-settings.json')

    # Read only inside the worktree, plus the captures of the project (.tgma/state is not in a
    # worktree). Grep and Glob follow the Read rules.
    captures = readonly_guard.convert_to_read_rule(kit.project_path(project_dir, 'state', 'captures'))
    allow = ['Read(./**)', captures, 'Edit(./docs/marketing/**)', 'Write(./docs/marketing/**)']
    prefixes = ['git status', 'git log', 'git diff', 'git show', 'git ls-files', 'git rev-parse']
    # One form of commit only: git groups short flags and abbreviates long ones (-qF <file>,
    # --fil=<file>), which no deny pattern can list. The guard hook holds this rule to the five
    # words the shell passes.
    allow += get_shell_rules('git commit --no-verify -m "*"')
    # 'git tag' alone would create tags: only the listing is allowed.
    allow += get_shell_rules('git tag --list *')
    allow += get_shell_rules('git add docs/marketing')
    allow += get_shell_rules('git add docs/marketing/*')
    deny = ['NotebookEdit']
    denied = ['gh', 'git push', 'git fetch', 'git merge', 'git rebase', 'git add -A', 'git add .', 'git add --all']
    for prefix in prefixes:
        allow += get_shell_rules(prefix)
        allow += get_shell_rules(prefix + ' *')

    # Deny wins over any allow rule of the user's own settings.
    for prefix in denied:
        deny += get_shell_rules(prefix)
        deny += get_shell_rules(prefix + ' *')
    # 'git diff --output=<file>' writes a file; 'git diff --no-index' reads any file of the PC.
    for pattern in ['git *--output*', 'git *--ext-diff*', 'git *--no-index*']:
        deny += get_shell_rules(pattern)
    # 'git commit' may read any file of the PC, or rewrite history. Should the hook not run, the
    # known forms stay denied, even if the user's own settings allow 'git commit', and the shell
    # may not expand anything in the message ($(cat <file>), $VAR, backticks).
    for pattern in ['git commit *$*', 'git commit *`*']:
        deny += get_shell_rules(pattern)
    for pattern in ['git commit *-F*', 'git commit *--file*', 'git commit *-t *', 'git commit *--template*',
                    'git commit *-C *', 'git commit *-c *', 'git commit *--reuse-message*',
                    'git commit *--reedit-message*', 'git commit *--amend*']:
        deny += get_shell_rules(pattern)
    for pattern in ['git commit -a*', 'git commit * -a*', 'git commit *--all*']:
        deny += get_shell_rules(pattern)

    settings = {'permissions': {'allow': ps_compat.unique(allow), 'deny': ps_compat.unique(deny)},
                'hooks': readonly_guard.get_read_only_guard_hooks(out_file)}
    kit.write_text_atomic(out_file, kit.to_json(settings))
    return out_file


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description='Writes the permission settings of an unattended tgma:marketing run.')
    parser.add_argument('--project-dir', required=True)
    parser.add_argument('--out-file', default='')
    arguments = parser.parse_args(argv)
    try:
        print(write_marketing_settings(arguments.project_dir, arguments.out_file))
    except (OSError, ValueError) as error:
        sys.stderr.write('{}\n'.format(error))
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
