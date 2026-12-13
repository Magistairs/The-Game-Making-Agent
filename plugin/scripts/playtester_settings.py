"""Writes the permission settings of an unattended tgma:playtester run.

Pass the file to 'claude --settings', with '--permission-mode dontAsk'. The playtester may
read the files of the project, its worktrees and the plugin, run the plugin's
telemetry_summary.py, run toolchain.build, .test, .headless and .capture exactly as written in
<project-dir>/.tgma/config.json, and run 'gh issue create'. It may not edit files or push, nor
read the telemetry logs (.tgma/state/telemetry/).
Prints the path of the file.

--project-dir: root of the project's main checkout.
--out-file: default <project-dir>/.tgma/state/playtester-settings.json.
"""
import kit
import ps_compat
import readonly_guard
import toolchain_line

import argparse
import os
import sys

def get_shell_rules(command):
    return ['Bash({})'.format(command), 'PowerShell({})'.format(command)]


def get_toolchain_commands(line):
    """The commands a toolchain line lets the playtester run: the line itself, which is one
    program and its arguments (toolchain_line.split). Nothing for a line the kit refuses to
    start: it gets no rule, and the config lint says why."""
    try:
        toolchain_line.split(line)
    except kit.KitError:
        return []
    return [line]


def write_playtester_settings(project_dir, out_file=None):
    """Writes the settings file and returns its path."""
    project_dir = ps_compat.resolve_path(project_dir)
    if not out_file:
        out_file = kit.project_path(project_dir, 'state', 'playtester-settings.json')
    with open(kit.config_path(project_dir), 'r', encoding='utf-8-sig', errors='replace', newline='') as handle:
        config = ps_compat.parse_json(handle.read())

    # Read rules also limit Glob and Grep: the project, its worktrees and the plugin only.
    allow = list(readonly_guard.get_project_read_rules(project_dir))

    # The one script the run may execute: the telemetry summary of the plugin (never one of the
    # working directory), exactly as the agent definition writes it.
    plugin = kit.PLUGIN_ROOT
    for python in ps_compat.unique(['python3', kit.python_text()]):
        for root in ps_compat.unique([plugin, plugin.replace('\\', '/')]):
            command = '{} "{}/scripts/telemetry_summary.py" --project-dir . --days 30'.format(python, root)
            allow += get_shell_rules(command)

    # Read-only commands, plus the only one that changes something: gh issue create.
    for prefix in ['git status', 'git log', 'git diff', 'git show', 'git ls-files', 'git rev-parse',
                   'gh issue list', 'gh issue create']:
        allow += get_shell_rules(prefix)
        allow += get_shell_rules(prefix + ' *')
    # No cat, ls, Get-Content or Get-ChildItem: their path arguments are not limited to the
    # folders above, and 'Get-ChildItem Env:' prints secrets. Files go through Read, Glob and Grep.
    allow += ['PowerShell(Test-Path *)']

    # Toolchain commands, without added arguments. A line is one command, so one rule covers it.
    toolchain = ps_compat.get_member(config, 'toolchain')
    for key in ['build', 'test', 'headless', 'capture']:
        line = ps_compat.trim(ps_compat.to_text(ps_compat.get_member(toolchain, key)))
        if not line:
            continue
        for command in get_toolchain_commands(line):
            allow += get_shell_rules(command)

    # Deny wins over any allow rule of the user's own settings.
    deny = ['Edit', 'Write', 'NotebookEdit']
    # The telemetry logs are written by the game: only the summary script reads them (it cleans and
    # caps them). The playtester's own worktree is also named for agy, which may not take a '*'.
    for checkout in [project_dir, project_dir + '.worktrees/*', project_dir + '.worktrees/playtester']:
        for name in kit.names():
            deny.append(readonly_guard.convert_to_read_rule('{}/.{}/state/telemetry'.format(checkout, name)))
    for prefix in ['git push', 'gh pr merge', 'gh pr create']:
        deny += get_shell_rules(prefix)
        deny += get_shell_rules(prefix + ' *')
    # 'git diff --output=<file>' writes a file.
    deny += get_shell_rules('git *--output*')

    # The hook reads each command as the shell will, which the rules above cannot.
    settings = {'permissions': {'allow': ps_compat.unique(allow), 'deny': deny},
                'hooks': readonly_guard.get_read_only_guard_hooks(out_file, proposals_only=True)}
    kit.write_text_atomic(out_file, kit.to_json(settings))
    return out_file


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description='Writes the permission settings of an unattended tgma:playtester run.')
    parser.add_argument('--project-dir', required=True)
    parser.add_argument('--out-file', default='')
    arguments = parser.parse_args(argv)
    try:
        print(write_playtester_settings(arguments.project_dir, arguments.out_file))
    except (OSError, ValueError, kit.KitError) as error:
        sys.stderr.write('{}\n'.format(error))
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
