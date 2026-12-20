"""Writes the permission settings of an unattended tgma:improver run, and the path scopes
that the implementer's settings (runner_ticket_setup.py) share. Kept out of improver.py so
that the scripts writing an agent's permissions stay in gatePaths of sensitive-paths.json
while improver.py does not.
"""
import os
import re

import kit
import ps_compat
import readonly_guard
import runner_state
import runner_status


def convert_to_improver_scope(path=''):
    """Claude Code resolves tool file paths to POSIX absolute paths (/home/... or /c/... on
    Windows), so ./ rules match only when explicitly scoped to the worktree's POSIX path."""
    if not path:
        return './**'
    p = path.rstrip('\\/')
    drive = re.match(r'^([A-Za-z]):[\\/]?(.*)$', p)
    if drive:
        p = '/' + drive.group(1).lower() + '/' + drive.group(2)
    p = p.replace('\\', '/')
    if not p.startswith('/'):
        p = '/' + p
    return '/{}/**'.format(p.rstrip('/'))


def get_claude_deny_scopes():
    """Claude Code's folders (credentials, settings, transcripts) no unattended agent may
    touch: ~/.claude, and the CLAUDE_CONFIG_DIR profile when set."""
    configured = os.environ.get('CLAUDE_CONFIG_DIR')
    custom = [convert_to_improver_scope(os.path.abspath(configured))] if configured else []
    return ['~/.claude/**'] + custom


def new_improver_settings(model='', worktree='', out_file=None):
    """The permissions of an improver run, passed with --settings. Returns the path of the
    file, 'out_file' or improver-settings.json in the state folder."""
    scope = convert_to_improver_scope(worktree)
    allow = ['{}({})'.format(tool, scope) for tool in ('Read', 'Edit', 'Write', 'Glob', 'Grep')]
    for p in ['git status', 'git diff', 'git log', 'git show', 'git add', 'git commit', 'git rm', 'git mv',
              'git restore', 'git ls-files', 'git grep']:
        allow += ['Bash({})'.format(p), 'Bash({} *)'.format(p), 'PowerShell({})'.format(p), 'PowerShell({} *)'.format(p)]
    # Deny sensitive user config/credentials and parent traversal without matching the worktree itself
    # (blanket //** or ~/** denies would override allow rules and lock out the worktree).
    deny = []
    for tool in ['Read', 'Edit', 'Write', 'Glob', 'Grep']:
        for deny_scope in ['../*', '../**', '~/.ssh/**', '~/.aws/**', '~/.gnupg/**', '~/.tgma/secrets.json'] + get_claude_deny_scopes():
            deny.append('{}({})'.format(tool, deny_scope))
    for p in ['git push', 'gh']:
        deny += ['Bash({})'.format(p), 'Bash({} *)'.format(p), 'PowerShell({})'.format(p), 'PowerShell({} *)'.format(p)]
    for p in ['git add -f', 'git add --force', 'git add -f *', 'git add * -f', 'git add * -f *', 'git add *--force*']:
        deny += ['Bash({})'.format(p), 'PowerShell({})'.format(p)]
    # Block git config overrides, external workdirs, file writes, external diff/textconv, and grep pagers.
    for p in ['git -c *', 'git * -c *', 'git -C *', 'git * -C *',
              'git *--output*', 'git *--ext-diff*', 'git *--textconv*', 'git *--no-index*',
              'git grep -O*', 'git grep * -O*', 'git grep *--open-files-in-pager*']:
        deny += ['Bash({})'.format(p), 'PowerShell({})'.format(p)]
    path = out_file or os.path.join(runner_state.STATE_DIR, 'improver-settings.json')
    settings = {'model': model, 'permissions': {'allow': allow, 'deny': ps_compat.unique(deny)},
                'hooks': readonly_guard.get_read_only_guard_hooks(path)}
    runner_status.write_utf8_file(path, kit.to_json(settings))
    return path
