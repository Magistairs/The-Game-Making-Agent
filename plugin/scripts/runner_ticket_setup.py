"""What a ticket run needs around Claude
(plugin folder, settings, worktree, base branch merge, run report helpers).

The functions that listed values through the pipeline return a list: move_scratch_files,
merge_base_branch (empty after a clean merge), get_unmerged_files, get_unresolved_files.
"""
import os
import re
import shutil

import improver
import kit
import process_plugins
import ps_compat
import readonly_guard
import runner_native
import runner_state
import runner_status
import runner_test_check
import runner_ticket_run
import stub_rule
import toolchain_files
import toolchain_line

# The plugin folder this runner runs from (it holds the discipline files the implementer reads).
KIT_PLUGIN_DIR = kit.PLUGIN_ROOT

# Manifests and lockfiles.
_MANIFEST = re.compile(
    r'(^|/)(package(-lock)?\.json|[^/]*\.lock|[^/]*-lock\.(json|ya?ml)|requirements[^/]*\.txt|pyproject\.toml'
    r'|go\.(mod|sum)|Cargo\.toml|Gemfile|composer\.json|packages\.config|[^/]*\.(cs|fs)proj)$', re.IGNORECASE)


def _match(pattern, text):
    """text -match pattern: a .NET pattern, searched, case ignored."""
    return re.search(ps_compat.regex(pattern), text, re.IGNORECASE)


def _is_path_rooted(path):
    """.NET's IsPathRooted."""
    if os.name == 'nt':
        return path[:1] in ('\\', '/') or (len(path) >= 2 and path[0].isalpha() and path[1] == ':')
    return path.startswith('/')


def _install_command():
    toolchain = runner_native.get_opt(runner_state.CONFIG, 'toolchain', None)
    return ps_compat.trim(ps_compat.to_text(runner_native.get_opt(toolchain, 'install', '')))


def _refused_prefix(prefix):
    """True for an entry of toolchain.allow that is not the start of a toolchain line."""
    try:
        toolchain_line.split(prefix, prefix=True)
    except kit.KitError:
        return True
    return False


def _install_passed(run):
    return (not runner_native.get_opt(run, 'timed_out', False)) and runner_native.get_opt(run, 'code', None) == 0


def resolve_plugin_dir(path=''):
    """pluginDir of the config: an absolute path is used as is, a relative one starts at the
    project folder. Without a pluginDir, it is the plugin this runner runs from, so that
    `--agent tgma:...` resolves even when the project does not enable the plugin."""
    if not path:
        return os.path.dirname(runner_state.SCRIPTS_DIR)
    if _is_path_rooted(path):
        return path
    return os.path.join(runner_state.PROJECT_DIR, path)


def get_role_effort(role=None, role_name='', default=''):
    effort = ps_compat.to_text(runner_native.get_opt(role, 'effort', default))
    if effort.lower() not in ('low', 'medium', 'high'):
        runner_status.write_log("Warning: roles.{}.effort '{}' is not low, medium or high. Using {}.".format(
            role_name, effort, default))
        return default
    return effort.lower()


def get_review_diff_command(base='main', worktree=''):
    """The command that writes the diff the reviewer reads, as the run prompt names it and as
    the settings allow it: a project not migrated keeps its state in the old folder."""
    return kit.for_project('git diff --cached --merge-base origin/{} --output=.tgma/state/review.diff'.format(base),
                           worktree)


def new_implementer_settings(model='', worktree='', ticket_file='', base='main'):
    """Writes the settings file of an implementer run and returns its path. The file is
    passed with --settings, so its model overrides the one in the human's user settings. The
    effort is not in it: the --effort flag outranks any effortLevel setting."""
    config = runner_state.CONFIG
    prefixes = ['git status', 'git diff', 'git log', 'git show', 'git add', 'git commit', 'git rm', 'git mv',
                'git restore', 'git update-index --chmod=+x', 'git update-index --chmod=-x', 'git ls-files',
                'git grep', 'gh pr diff']
    toolchain = runner_native.get_opt(config, 'toolchain', None)
    prefixes += [ps_compat.to_text(entry) for entry in ps_compat.as_list(runner_native.get_opt(toolchain, 'allow', []))]
    # Reads are scoped to the worktree, the ticket file (outside it) and the kit's plugin folder
    # (discipline files). The shell has no file-reading rule: Read, Glob and Grep cover that.
    read_scopes = [improver.convert_to_improver_scope(worktree)]
    if KIT_PLUGIN_DIR:
        read_scopes.append(improver.convert_to_improver_scope(KIT_PLUGIN_DIR))
    # The process plugins the project enables (art, audio): their folders are readable and
    # the scripts their skills name run as plain commands (see process_plugins.py). The list
    # comes from the main checkout, never from the ticket branch the implementer edits.
    claude_dir = kit.claude_folder()
    plugins, warnings = process_plugins.find_plugins(runner_state.PROJECT_DIR, claude_dir, KIT_PLUGIN_DIR) \
        if worktree else ([], [])
    plugin_commands = []
    for _, folder in plugins:
        read_scopes.append(improver.convert_to_improver_scope(folder))
        commands, more = process_plugins.script_commands(folder)
        plugin_commands += commands
        warnings += more
    for warning in warnings:
        runner_status.write_log(warning)
    if ticket_file:
        read_scopes.append(improver.convert_to_improver_scope(ticket_file).rstrip('*').rstrip('/'))
    allow = ['Edit(./**)', 'Write(./**)', 'Agent(tgma:reviewer)']
    # Claude Code resolves a file tool's path to its POSIX absolute form, which ./** may not match
    # (edits to tools/tests/ files were denied that way): scope Edit and Write to the worktree too.
    worktree_scope = improver.convert_to_improver_scope(worktree)
    if worktree:
        allow += ['Edit({})'.format(worktree_scope), 'Write({})'.format(worktree_scope)]
    for tool in ('Read', 'Glob', 'Grep'):
        for scope in read_scopes:
            allow.append('{}({})'.format(tool, scope))
    for prefix in prefixes:
        # Claude Code never matches a nested shell (powershell -File x) or a folder glob: list each script.
        # The project's own lines: pwsh is named here to warn about it, the kit never starts it.
        if _match(r'^(powershell|pwsh|cmd|bash)(\.exe)?\s', prefix) or _match(r'[\\/*]$', prefix):
            runner_status.write_log(
                "Warning: toolchain.allow entry '{}' can never match. Use the script path itself, "
                'for example ./tools/test.py (see docs/runner.md).'.format(prefix))
        elif _refused_prefix(prefix):
            runner_status.write_log(
                "Warning: toolchain.allow entry '{}' is not the start of one command. An entry is a program and "
                "its first arguments, without a pipe, '&&', ';', a redirection or a variable (see "
                'docs/runner.md).'.format(prefix))
        allow += ['Bash({})'.format(prefix), 'Bash({} *)'.format(prefix),
                  'PowerShell({})'.format(prefix), 'PowerShell({} *)'.format(prefix)]
    for command in plugin_commands:
        allow += ['Bash({})'.format(command), 'Bash({} *)'.format(command),
                  'PowerShell({})'.format(command), 'PowerShell({} *)'.format(command)]
    # The diff the reviewer reads. The command guard refuses '--output' but lets a command
    # written exactly as a rule pass: this one writes that file and nothing else.
    review_diff = get_review_diff_command(base, worktree)
    allow += ['Bash({})'.format(review_diff), 'PowerShell({})'.format(review_diff)]
    deny = []
    # Credentials and parent traversal, never a blanket //** or ~/** (it would override the allow
    # rules above and lock the worktree out).
    # The Claude folder stays closed: to the read tools, all of it but the folders they may read
    # (the kit or a process plugin installed there), each entry beside the way to them denied.
    home = kit.user_home()
    protected = [('~/.claude/**', os.path.join(home, '.claude') if home else '')]
    if claude_dir and not process_plugins.same_path(claude_dir, protected[0][1]):
        protected.append((improver.convert_to_improver_scope(claude_dir), claude_dir))
    readable = [folder for _, folder in plugins] + ([KIT_PLUGIN_DIR] if KIT_PLUGIN_DIR else [])
    claude_denies = []
    for entry in protected:
        claude_denies += process_plugins.read_denies(entry, readable, improver.convert_to_improver_scope)
    for tool in ('Read', 'Edit', 'Write', 'Glob', 'Grep'):
        paths = (['../*', '../**', '~/.ssh/**', '~/.aws/**', '~/.gnupg/**', '~/.config/gh/**']
                 + kit.user_rule_paths('secrets.json'))
        paths += claude_denies if tool in ('Read', 'Glob', 'Grep') else [entry[0] for entry in protected]
        for path in paths:
            deny.append('{}({})'.format(tool, path))
    # The toolchain scripts (see toolchain_files.get_toolchain_file): the implementer must not
    # rewrite them. Commands like 'npm test' name no file and add nothing. A folder is not
    # denied, only the script names beside it (tests/unit.ps1).
    files = []
    if worktree and config:
        files = ps_compat.unique(toolchain_files.get_toolchain_file(
            kit.to_json(config), worktree.replace('\\', '/'), files_only=True))
    for file in files:
        for tool in ('Edit', 'Write'):
            deny += ['{}(./{})'.format(tool, file), '{}({})'.format(tool, file)]
            deny.append('{}({}/{})'.format(tool, worktree_scope.rstrip('*').rstrip('/'), file))
    # The view commands would show untrusted text: deny them even if user settings allow them.
    for prefix in ('git push', 'gh pr merge', 'gh pr create', 'gh issue view', 'gh pr view'):
        deny += ['Bash({})'.format(prefix), 'Bash({} *)'.format(prefix),
                 'PowerShell({})'.format(prefix), 'PowerShell({} *)'.format(prefix)]
    # One file per worker slot: lanes write theirs at the same moment, with their own model.
    name = 'implementer-settings.json'
    slot = runner_state.SLOT
    if slot and slot['id'] != runner_status.MAIN_SLOT_ID:
        name = 'implementer-settings-{}.json'.format(slot['id'])
    path = os.path.join(runner_state.STATE_DIR, name)
    settings = {'model': model, 'permissions': {'allow': allow, 'deny': deny},
                'hooks': readonly_guard.get_read_only_guard_hooks(path)}
    runner_status.write_utf8_file(path, kit.to_json(settings))
    return path


def remove_worktree(path=''):
    if os.path.lexists(path):
        runner_native.invoke_git(['worktree', 'remove', '--force', path], allow_fail=True)
        if os.path.lexists(path):
            shutil.rmtree(path, ignore_errors=True)
    runner_native.invoke_git(['worktree', 'prune'], allow_fail=True)


def get_denial_section(json=None):
    """The tool calls the permission rules denied during a run, from the result JSON of
    claude, as a Markdown section. Empty when there were none. The human then sees whether
    the allowlist or the agent is at fault."""
    lines = []
    for denial in ps_compat.as_list(runner_native.get_opt(json, 'permission_denials', [])):
        if not ps_compat.is_true(denial):
            continue
        tool = ps_compat.to_text(runner_native.get_opt(denial, 'tool_name', '?'))
        tool_input = runner_native.get_opt(denial, 'tool_input', None)
        what = ps_compat.to_text(runner_native.get_opt(
            tool_input, 'command', runner_native.get_opt(tool_input, 'file_path', '')))
        what = ps_compat.trim(what.split('\n')[0])
        if len(what) > 120:
            what = what[:120] + ' [...]'
        what = what.replace('`', "'")
        lines.append('- ' + tool + (': `{}`'.format(what) if what else ''))
    if not lines:
        return ''
    return '\n\nDenied by the permission rules during the run:\n\n' + '\n'.join(lines)


def get_excerpt(text='', max=1500):
    text = ps_compat.trim(text or '')
    if len(text) > max:
        return text[:max] + ' [...]'
    return text


def get_design_questions(message=''):
    """The body of the last "## Design questions" section of the implementer's final message,
    outside fenced code blocks, up to the next # or ## heading. Empty when missing or "None"."""
    if not message:
        return ''
    lines = re.split('\r?\n', message)
    fence = ''
    headings = []
    found = -1
    for index, line in enumerate(lines):
        fenced = _match(r'^\s*(`{3,}(?=[^`]*$)|~{3,})(.*)$', line)
        if fenced:
            marker = fenced.group(1)
            if not fence:
                fence = marker
            elif marker.startswith(fence) and not ps_compat.trim(fenced.group(2)):
                fence = ''
            continue
        if fence:
            continue
        if _match(r'^ {0,3}#{1,2}\s+Design\s+questions\s*$', line):
            found = index
            headings.append(index)
        elif _match(r'^ {0,3}#{1,2}\s', line):
            headings.append(index)
    if found < 0:
        return ''
    end = len(lines)
    for heading in headings:
        if heading > found:
            end = heading
            break
    text = ps_compat.trim('\n'.join(lines[found + 1:end]))
    if not text:
        return ''
    # A first line "None", "None. <explanation>", "- None: ..." (or a translated "none")
    # means no question, unless a list of questions follows.
    rows = text.split('\n')
    if _match(r'^\s*(?:[-*+]\s+)?[*_`]*(?:none|aucune?)\b', rows[0]) and not any(
            _match(r'^\s*(?:[-*+]|\d+[.)])\s', row) for row in rows[1:]):
        return ''
    return text


def new_ticket_worktree(worktree='', branch='', base='', start_point='', log_base='', base_ref=''):
    """Creates the worktree of a ticket. Without a branch name, it is detached, so that no
    local branch is created or moved. The implementer cannot install packages, so the runner
    runs toolchain.install (from the main checkout's config) while the worktree is on the base
    branch: only dependencies already there are installed, never those a ticket branch adds.
    Ignored files, such as node_modules/, then stay for the ticket branch. Returns False if
    the install failed. Before it, the stub rule is checked (stub_rule.get_stub_violation): on
    a violation nothing is installed, runner_ticket_run.STUB_VIOLATIONS lists them and the
    result is False. 'base_ref', a checked SHA, stands for origin/<base> when set."""
    command = _install_command()
    head = ['-B', branch] if branch else ['--detach']
    if not command:
        runner_native.invoke_git(['worktree', 'add'] + head + [worktree, start_point])
        return True
    runner_native.invoke_git(['worktree', 'add', '--detach', worktree, base_ref or 'origin/{}'.format(base)])
    runner_ticket_run.STUB_VIOLATIONS = list(stub_rule.get_stub_violation(worktree))
    if runner_ticket_run.STUB_VIOLATIONS:
        return False
    run = runner_test_check.invoke_test_command(command, worktree, '{}.install.log'.format(log_base), 15)
    # Drop any other change made by the install, so that it never ends up in a commit.
    runner_native.invoke_git(['reset', '--hard', '--quiet'], work_dir=worktree)
    runner_native.invoke_git(['clean', '-fdq'], work_dir=worktree)
    runner_native.invoke_git(['checkout', '--quiet'] + head + [start_point], work_dir=worktree)
    return _install_passed(run)


def move_scratch_files(worktree='', folder=''):
    """The untracked files of a finished run are scratch (the implementer adds its work with
    git): they are moved to 'folder', so that none gets committed and nothing is lost.
    Returns the paths moved."""
    out = runner_native.invoke_git(['ls-files', '--others', '--exclude-standard', '-z'], work_dir=worktree).out
    moved = []
    for path in (out or '').split('\0'):
        if not ps_compat.trim(path):
            continue
        try:
            target = os.path.join(folder, path)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            shutil.move(os.path.join(worktree, path), target)
            moved.append(path)
        except Exception as error:
            # It stays out of the commit anyway: never lose the run's work over it.
            runner_status.write_log('Warning: could not move the untracked file {}: {}'.format(path, error))
    return moved


def install_merged_dependencies(worktree='', base='', log_base='', base_ref=''):
    """Before a merge of origin/<base> into a clean worktree: when the merge changes a
    manifest or a lockfile, runs toolchain.install on origin/<base> (never on the ticket
    branch, which may not bring packages) and puts the worktree back where it was. Ignored
    files, such as node_modules/, stay. Returns False if the install failed. 'base_ref', a
    checked SHA, stands for origin/<base> when set."""
    base_ref = base_ref or 'origin/{}'.format(base)
    command = _install_command()
    if not command or not log_base:
        return True
    changed = runner_native.invoke_git(['-c', 'core.quotepath=false', 'diff', '--name-only', 'HEAD',
                                        base_ref], work_dir=worktree).out
    if not any(_MANIFEST.search(line) for line in re.split('\r?\n', changed or '')):
        return True
    restore = ps_compat.trim(runner_native.invoke_git(['symbolic-ref', '-q', '--short', 'HEAD'],
                                                      work_dir=worktree, allow_fail=True).out)
    if not restore:
        restore = ps_compat.trim(runner_native.invoke_git(['rev-parse', 'HEAD'], work_dir=worktree).out)
    runner_native.invoke_git(['checkout', '--quiet', '--detach', base_ref], work_dir=worktree)
    run = runner_test_check.invoke_test_command(command, worktree, '{}.install-merge.log'.format(log_base), 15)
    runner_native.invoke_git(['reset', '--hard', '--quiet'], work_dir=worktree)
    runner_native.invoke_git(['clean', '-fdq'], work_dir=worktree)
    runner_native.invoke_git(['checkout', '--quiet', restore], work_dir=worktree)
    return _install_passed(run)


def merge_base_branch(worktree='', base='', message='', log_base='', base_ref=''):
    """Merges origin/<base> into the branch of the worktree. A merge, not a rebase, so that a
    plain push still works. A clean merge is committed. On conflicts, the worktree stays in
    the middle of the merge and the conflicted files are returned. 'base_ref', a checked SHA,
    stands for origin/<base> when set."""
    # The merge may bring dependencies: install them first (see install_merged_dependencies).
    if not install_merged_dependencies(worktree, base, log_base, base_ref):
        runner_status.write_log('Warning: toolchain.install failed after merging origin/{}. Log: {}.install-merge.log'.format(
            base, log_base))
    # Without rerere, so that no conflict gets resolved from an earlier recording.
    arguments = ['-c', 'rerere.enabled=false', 'merge', '--no-ff', '--no-edit']
    # git's own message would not name the branch of a detached worktree.
    if message:
        arguments += ['-m', message]
    merge = runner_native.invoke_git(arguments + [base_ref or 'origin/{}'.format(base)], work_dir=worktree,
                                     allow_fail=True)
    if merge.code == 0:
        return []
    files = get_unmerged_files(worktree)
    if not files:
        raise kit.KitError('Could not merge origin/{}. {} {}'.format(base, merge.err, merge.out))
    return files


def get_unmerged_files(worktree=''):
    out = runner_native.invoke_git(['-c', 'core.quotepath=false', 'diff', '--name-only', '--diff-filter=U'],
                                   work_dir=worktree).out
    return [line for line in re.split('\r?\n', out or '') if line]


def get_unresolved_files(worktree='', base='', conflicts=None):
    """The files of a conflicting merge that are still not resolved: not marked as resolved in
    git, or still holding the conflict markers of this merge, committed or not."""
    # A merge of a checked SHA (merge_base_branch) names the SHA in its closing marker.
    marker = re.compile('^(<{7} HEAD|>{7} (' + re.escape('origin/{}'.format(base)) + '|[0-9a-f]{40,64}))(:[^\\r\\n]*)?\\r?$',
                        re.MULTILINE | re.IGNORECASE)
    marked = []
    for name in conflicts or []:
        path = os.path.join(worktree, name)
        if os.path.isfile(path) and marker.search(ps_compat.read_all_text(path)):
            marked.append(name)
    # Sort-Object -Unique: case ignored for the order and for what counts as the same file.
    result = []
    for name in sorted((name for name in get_unmerged_files(worktree) + marked if name),
                       key=lambda name: ps_compat.sort_key(name)[:2]):
        if not result or result[-1].lower() != name.lower():
            result.append(name)
    return result


def new_review_folder(worktree=''):
    """The implementer writes there the diff its reviewer reads (git does not create the
    folder). The folder ignores itself, so nothing in it gets committed, whatever the project
    ignores."""
    folder = kit.state_dir(worktree)
    os.makedirs(folder, exist_ok=True)
    ignore = os.path.join(folder, '.gitignore')
    if not os.path.exists(ignore):
        runner_status.write_utf8_file(ignore, '*\n')


def test_has_delivery(mode='', new_commits=0, ahead_commits=0):
    """True if a run that reports done has commits to deliver. Mode is 'fresh' (no remote
    branch), 'resume' (remote branch, no open PR) or 'iteration' (open PR). A resume also
    delivers the commits of earlier runs; the other modes need new ones."""
    if (mode or '').lower() == 'resume':
        return ahead_commits > 0
    return new_commits > 0
