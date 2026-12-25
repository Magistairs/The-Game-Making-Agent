"""What a ticket run needs around Claude
(plugin folder, settings, worktree, base branch merge, run report helpers).

The functions that listed values through the pipeline return a list: move_scratch_files,
merge_base_branch (empty after a clean merge), get_unmerged_files, get_unresolved_files.
"""
import filecmp
import os
import re
import shutil
from decimal import Decimal

import block_triage
import improver_settings
import kit
import process_plugins
import ps_compat
import readonly_guard
import runner_native
import runner_state
import runner_status
import runner_test_check
import runner_ticket_run
import runner_update
import sensitive_changes
import stub_rule
import toolchain_files
import toolchain_line

# The plugin folder this runner runs from.
KIT_PLUGIN_DIR = kit.PLUGIN_ROOT

# What GitHub Actions runs from a pushed branch.
WORKFLOW_FOLDERS = ('.github/workflows', '.github/actions')

def _match(pattern, text):
    """text -match pattern: the pattern searched, case ignored."""
    return re.search(pattern, text, re.IGNORECASE)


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


def play_evidence(since=None):
    """Optional aggregates from the main checkout, never the agent's detached worktree."""
    project = runner_state.PROJECT_DIR
    if not os.path.isdir(kit.project_path(project, 'state', 'telemetry')):
        return ''
    parts = []
    try:
        import telemetry_summary
        summary = telemetry_summary.get_prompt_text(project, since)
        if summary:
            parts.append(summary)
    except Exception as error:
        runner_status.write_log('Warning: telemetry summary unavailable: {}'.format(type(error).__name__))
    try:
        import telemetry_report
        report = telemetry_report.get_prompt_text()
        if report:
            parts.append(report)
    except Exception as error:
        runner_status.write_log('Warning: telemetry report unavailable: {}'.format(type(error).__name__))
    return '\n' + '\n'.join(parts) if parts else ''


def get_role_effort(role=None, role_name='', default=''):
    effort = ps_compat.to_text(runner_native.get_opt(role, 'effort', default))
    if effort.lower() not in ('low', 'medium', 'high'):
        runner_status.write_log("Warning: roles.{}.effort '{}' is not low, medium or high. Using {}.".format(
            role_name, effort, default))
        return default
    return effort.lower()


def agy_image_command():
    return '{} {}'.format(kit.python_text(), os.path.join(kit.SCRIPTS_DIR, 'agy_image.py').replace('\\', '/'))


def implementer_plugin_commands(plugins):
    commands, warnings = [], []
    for _, folder in plugins:
        found, more = process_plugins.script_commands(folder)
        commands.extend(found)
        warnings.extend(more)
    return commands, warnings


def agy_drawing_hold(issue):
    """Reason to hold an image-generation ticket before allocating a run."""
    body = ps_compat.to_text(runner_native.get_opt(issue, 'body', ''))
    if not re.search(r'(?mi)^Requires:[ \t]*agy[ \t]*\r?$', body):
        return ''
    if not shutil.which('agy'):
        return 'agy is unavailable on PATH'
    if not os.path.isfile(os.path.join(kit.SCRIPTS_DIR, 'agy_image.py')):
        return 'agy_image.py is missing from the kit'
    for command in _brief_plugin_commands():
        rules = {'allow': ['Bash({} *)'.format(command)], 'deny': []}
        if not readonly_guard.test_read_only_command('Bash', command + ' --help', rules):
            return ''
    return ('no script command of a process plugin is available: enable an installed process plugin '
            'that declares a script the implementer may run')


def _brief_plugin_commands():
    """One form of each script command of the enabled process plugins."""
    plugins, _ = process_plugins.find_plugins(runner_state.PROJECT_DIR, kit.claude_folder(), KIT_PLUGIN_DIR)
    commands, _ = implementer_plugin_commands(plugins)
    return [command for command in commands if command.startswith(('python3 ', 'node '))
            and '"' not in command and '\\' not in command]


def implementer_script_brief():
    commands = _brief_plugin_commands()
    if shutil.which('agy'):
        commands.append(agy_image_command())
    if not commands:
        return ''
    return '\nPermitted script commands (append the documented arguments):\n' + '\n'.join(dict.fromkeys(commands))


def new_implementer_settings(model='', worktree='', ticket_file='', out_file=None):
    """Writes the settings file of an implementer run and returns its path ('out_file', by
    default the file of the worker slot in the state folder). The file is
    passed with --settings, so its model overrides the one in the human's user settings. The
    effort is not in it: the --effort flag outranks any effortLevel setting."""
    config = runner_state.CONFIG
    prefixes = ['git status', 'git diff', 'git log', 'git show', 'git add', 'git commit', 'git rm', 'git mv',
                'git restore', 'git update-index --chmod=+x', 'git update-index --chmod=-x', 'git ls-files',
                'git grep', 'git rev-parse', 'git for-each-ref', 'git worktree list', 'git branch --list', 'gh pr diff']
    # agy is never run directly: only through the kit script that fixes its options, and only
    # when agy is installed.
    if shutil.which('agy'):
        prefixes.append(agy_image_command())
    toolchain = runner_native.get_opt(config, 'toolchain', None)
    prefixes += [ps_compat.to_text(entry) for entry in ps_compat.as_list(runner_native.get_opt(toolchain, 'allow', []))]
    # Reads are scoped to the worktree, the ticket file (outside it) and the kit's plugin folder.
    # The shell has no file-reading rule: Read, Glob and Grep cover that.
    read_scopes = [improver_settings.convert_to_improver_scope(worktree)]
    if KIT_PLUGIN_DIR:
        read_scopes.append(improver_settings.convert_to_improver_scope(KIT_PLUGIN_DIR))
    # The process plugins the project enables (art, audio): their folders are readable and
    # the scripts their skills name or they declare run as plain commands (see
    # process_plugins.py). The list comes from the main checkout, never from the ticket branch the implementer edits.
    claude_dir = kit.claude_folder()
    plugins, warnings = process_plugins.find_plugins(runner_state.PROJECT_DIR, claude_dir, KIT_PLUGIN_DIR) \
        if worktree else ([], [])
    for _, folder in plugins:
        read_scopes.append(improver_settings.convert_to_improver_scope(folder))
    plugin_commands, more = implementer_plugin_commands(plugins)
    warnings += more
    for warning in warnings:
        runner_status.write_log(warning)
    if ticket_file:
        read_scopes.append(improver_settings.convert_to_improver_scope(ticket_file).rstrip('*').rstrip('/'))
    allow = ['Edit(./**)', 'Write(./**)']
    # Claude Code resolves a file tool's path to its POSIX absolute form, which ./** may not match
    # (edits to tools/tests/ files were denied that way): scope Edit and Write to the worktree too.
    worktree_scope = improver_settings.convert_to_improver_scope(worktree)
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
                "Warning: toolchain.allow entry '{}' can never match: a shell wrapper, a folder or a glob "
                'is never matched. Use the script path itself, for example ./tools/test.py.'.format(prefix))
        elif _refused_prefix(prefix):
            runner_status.write_log(
                "Warning: toolchain.allow entry '{}' is not the start of one command. An entry is a program and "
                "its first arguments, without a pipe, '&&', ';', a redirection or a variable.".format(prefix))
        allow += ['Bash({})'.format(prefix), 'Bash({} *)'.format(prefix),
                  'PowerShell({})'.format(prefix), 'PowerShell({} *)'.format(prefix)]
    for command in plugin_commands:
        allow += ['Bash({})'.format(command), 'Bash({} *)'.format(command),
                  'PowerShell({})'.format(command), 'PowerShell({} *)'.format(command)]
    deny = []
    # Credentials and parent traversal, never a blanket //** or ~/** (it would override the allow
    # rules above and lock the worktree out).
    # The Claude folder stays closed: to the read tools, all of it but the folders they may read
    # (the kit or a process plugin installed there), each entry beside the way to them denied.
    home = kit.user_home()
    protected = [('~/.claude/**', os.path.join(home, '.claude') if home else '')]
    if claude_dir and not process_plugins.same_path(claude_dir, protected[0][1]):
        protected.append((improver_settings.convert_to_improver_scope(os.path.abspath(claude_dir)), claude_dir))
    readable = [folder for _, folder in plugins] + ([KIT_PLUGIN_DIR] if KIT_PLUGIN_DIR else [])
    claude_denies = []
    for entry in protected:
        claude_denies += process_plugins.read_denies(entry, readable, improver_settings.convert_to_improver_scope)
    for tool in ('Read', 'Edit', 'Write', 'Glob', 'Grep'):
        paths = ['../*', '../**', '~/.ssh/**', '~/.aws/**', '~/.gnupg/**', '~/.config/gh/**',
                 '~/.tgma/secrets.json']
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
    # Nor the workflows: stop_workflow_push refuses to push them.
    for file in files + [folder + '/**' for folder in WORKFLOW_FOLDERS]:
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
    path = out_file or os.path.join(runner_state.STATE_DIR, name)
    settings = {'model': model, 'permissions': {'allow': allow, 'deny': deny},
                'hooks': readonly_guard.get_read_only_guard_hooks(path)}
    runner_status.write_utf8_file(path, kit.to_json(settings))
    return path


def remove_worktree(path=''):
    """Removes the worktree at 'path': its folder and what git keeps about it, so that the next
    'git worktree add' there works. A 'git worktree add' that was killed leaves its entry
    locked, often without a folder: 'git worktree prune' skips it, and only a removal forced
    twice clears it."""
    if path:
        remove = ['worktree', 'remove', '--force', '--force', path]
        removed = runner_native.invoke_git(remove, allow_fail=True)
        if os.path.lexists(path):
            shutil.rmtree(path, ignore_errors=True)
            if removed.code != 0:
                # git refuses a locked folder without a .git file, and takes it once it is gone.
                runner_native.invoke_git(remove, allow_fail=True)
    runner_native.invoke_git(['worktree', 'prune'], allow_fail=True)


class BranchHeld(Exception):
    """The ticket branch is checked out in a folder the runner leaves alone (its text)."""


def release_branch(branch='', worktree=''):
    """Frees 'branch' for 'git worktree add -B' into 'worktree', which git refuses while
    another worktree has it checked out. One in the runner's worktrees folder (a killed run,
    an older folder name) is detached at its commit: its files, changes and commits stay.
    Returns (blocked, leftover). 'blocked' is the folder of any other one that the runner
    never touches (the main checkout, a dirty worktree, one with unpushed commits), else ''.
    A worktree of another folder whose folder is gone is pruned. 'leftover' is True when one
    that is clean with its HEAD on origin/<branch> (a finished session's leftover) holds the
    branch: it stays untouched, and the caller runs in a detached worktree instead."""
    root = os.path.normcase(os.path.realpath(runner_state.WORKTREES_ROOT)) + os.sep
    target = os.path.normcase(os.path.realpath(worktree))
    path = ''
    first = ''
    pruned = False
    leftover = False
    for line in runner_native.invoke_git(['worktree', 'list', '--porcelain']).out.splitlines():
        if line.startswith('worktree '):
            path = line[len('worktree '):]
            first = first or path
        elif line == 'branch refs/heads/{}'.format(branch):
            real = os.path.normcase(os.path.realpath(path))
            if real == target:
                continue
            if not real.startswith(root):
                if path == first:
                    return path, False
                if not os.path.isdir(path):
                    pruned = True
                    continue
                status = runner_native.invoke_git(['status', '--porcelain'], work_dir=path, allow_fail=True)
                if (status.code != 0 or status.out.strip()
                        or runner_native.invoke_git(
                            ['merge-base', '--is-ancestor', 'HEAD', 'origin/{}'.format(branch)],
                            work_dir=path, allow_fail=True).code != 0):
                    return path, False
                leftover = True
                runner_status.write_log('Worktree {} has {} checked out and is clean and pushed: left alone, '
                                        'the run uses a detached worktree.'.format(path, branch))
                continue
            elif not os.path.isdir(path):
                return path, False
            # update-ref works mid-merge too, where 'checkout --detach' refuses.
            runner_native.invoke_git(['update-ref', '--no-deref', 'HEAD', 'HEAD'], work_dir=path)
            runner_status.write_log('Worktree {} had {} checked out: detached it.'.format(path, branch))
    if pruned:
        runner_native.invoke_git(['worktree', 'prune'], allow_fail=True)
    return '', leftover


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
        # Masked whole, before the cut: a refused command can hold a credential.
        what = ps_compat.trim(block_triage.mask_published_text(what).split('\n')[0])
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


def _get_report_section(message, title):
    """The body of the last "## <title>" section of the implementer's final message, outside
    fenced code blocks, up to the next # or ## heading. None when there is no such section."""
    if not message:
        return None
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
        if _match(r'^ {0,3}#{1,2}\s+' + title + r'\s*$', line):
            found = index
            headings.append(index)
        elif _match(r'^ {0,3}#{1,2}\s', line):
            headings.append(index)
    if found < 0:
        return None
    end = len(lines)
    for heading in headings:
        if heading > found:
            end = heading
            break
    return ps_compat.trim('\n'.join(lines[found + 1:end]))


def _says_none(text):
    """A first line "None", "None. <explanation>", "- None: ..." (or a translated "none")
    means nothing to report, unless a list follows."""
    rows = text.split('\n')
    return bool(_match(r'^\s*(?:[-*+]\s+)?[*_`]*(?:none|aucune?)\b', rows[0])) and not any(
        _match(r'^\s*(?:[-*+]|\d+[.)])\s', row) for row in rows[1:])


def get_design_questions(message=''):
    """The "## Design questions" section of the implementer's final message. Empty when
    missing or "None"."""
    text = _get_report_section(message, r'Design\s+questions')
    if not text or _says_none(text):
        return ''
    return text


_NUMBER = r'([-+]?(?:\d{1,30}(?:\.\d{0,30})?|\.\d{1,30})(?:e[-+]?\d{1,3})?)(?:\s*[^\s\d,;(]+)?'
_TUNED_VALUE = r'\btuned\s+[-+]?\.?\d'
# A second tuned value after the first makes the row unreadable: one row is one constant.
_TUNED_ROW = (r'^\s*[-*+]\s+[^:]+:\s*ticket\s+' + _NUMBER + r'\s*,\s*tuned\s+' + _NUMBER
              + r'\s*(?:[;(](?!.*' + _TUNED_VALUE + r').*)?$')


def get_tuned_constants(message=''):
    """The lines of the "## Tuned constants" section ("- `name`: ticket 10, tuned 13") whose
    tuned value differs from the ticket's by more than 20 %. A line that cannot be read counts
    too: the human judges it. None when the report has no such section."""
    text = _get_report_section(message, r'Tuned\s+constants')
    if not text:
        return None
    # "None except: ..." followed by a value is not "None".
    if _says_none(text) and not _match(_TUNED_VALUE, text):
        return []
    over = []
    for row in text.split('\n'):
        if not ps_compat.trim(row):
            continue
        match = _match(_TUNED_ROW, row)
        if match:
            ticket, tuned = Decimal(match.group(1)), Decimal(match.group(2))
            if abs(tuned - ticket) * 5 <= abs(ticket):
                continue
        over.append(ps_compat.trim(row))
    return over


def get_tuned_report(message=''):
    """The "## Tuned constants" and "## Measurements" sections of a report or PR body, the
    evidence a reviewer checks. Empty without the first one."""
    tuned = _get_report_section(message, r'Tuned\s+constants')
    if not tuned:
        return ''
    measurements = _get_report_section(message, r'Measurements') or ''
    return '## Tuned constants\n{}\n\n## Measurements\n{}'.format(tuned, measurements)


def new_ticket_worktree(worktree='', branch='', base='', start_point='', log_base='', base_ref='',
                        install_on_start=False):
    """Creates the worktree of a ticket. Without a branch name, it is detached, so that no
    local branch is created or moved. The implementer cannot install packages, so the runner
    runs toolchain.install (from the main checkout's config) while the worktree is on the base
    branch: only dependencies already there are installed, never those a ticket branch adds.
    Ignored files, such as node_modules/, then stay for the ticket branch. Returns False if
    the install failed. Before it, the stub rule is checked (stub_rule.get_stub_violation): on
    a violation nothing is installed, runner_ticket_run.STUB_VIOLATIONS lists them and the
    result is False. 'base_ref', a checked SHA, stands for origin/<base> when set.
    install_on_start: install on 'start_point' instead, for a head whose toolchain files the
    human confirmed."""
    command = _install_command()
    holder, leftover = release_branch(branch, worktree) if branch else ('', False)
    if holder:
        raise BranchHeld(holder)
    # A clean, pushed worktree of another folder keeps the branch: this one is detached, and
    # the runner pushes its HEAD to the branch.
    head = ['-B', branch] if branch and not leftover else ['--detach']
    if not command:
        runner_native.add_worktree(head + [worktree, start_point])
        return True
    runner_native.add_worktree(['--detach', worktree,
                                start_point if install_on_start else base_ref or 'origin/{}'.format(base)])
    runner_ticket_run.STUB_VIOLATIONS = list(stub_rule.get_stub_violation(worktree))
    if runner_ticket_run.STUB_VIOLATIONS:
        return False
    run = runner_test_check.invoke_test_command(command, worktree, '{}.install.log'.format(log_base), 15)
    # Drop any other change made by the install, so that it never ends up in a commit.
    runner_native.invoke_git(['reset', '--hard', '--quiet'], work_dir=worktree)
    runner_native.invoke_git(['clean', '-fdq'], work_dir=worktree)
    # The install may have run long: a session can have taken the branch since the first check.
    holder, leftover = release_branch(branch, worktree) if branch else ('', False)
    if holder:
        raise BranchHeld(holder)
    if leftover:
        head = ['--detach']
    runner_native.invoke_git(['checkout', '--quiet'] + head + [start_point], work_dir=worktree)
    runner_native.update_submodules(worktree)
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


# Capture validation constants (kept here so present_brief.py can import them).
_CAPTURE_EXTS = ('.png', '.jpg', '.jpeg', '.gif', '.webp')
_CAPTURE_NAME_RE = re.compile(r'[a-zA-Z0-9._-]{1,100}')
_MAX_CAPTURE_FILES = 50
_MAX_CAPTURE_FILE_SIZE = 10 * 1024 * 1024  # 10 MB
_MAX_CAPTURE_TOTAL_SIZE = 50 * 1024 * 1024  # 50 MB
_MAX_CAPTURE_LOG_NAME = 120
_MAX_CAPTURE_NAMES_LISTED = 200  # in the PR comment, far under GitHub's body limit
_BEFORE_TIMEOUT_MINUTES = 10  # each of the build and the capture of make_before_captures


def _sanitize_for_log(name):
    """Strip control characters and cap length for safe logging."""
    # Remove control characters
    clean = re.sub(r'[\x00-\x1f\x7f-\x9f]', '', name)
    if len(clean) > _MAX_CAPTURE_LOG_NAME:
        clean = clean[:_MAX_CAPTURE_LOG_NAME] + ' [...]'
    return clean


def valid_capture_name(rel_path):
    """True if every component of the relative path passes the capture checks.

    Each folder and the file name must match the safe character set and length,
    and the file extension must be an allowed image type.
    """
    # Split into components and validate each
    for component in rel_path.split(os.sep):
        if not _CAPTURE_NAME_RE.fullmatch(component):
            return False
    # Check extension of the final component (the file)
    ext = os.path.splitext(rel_path)[1].lower()
    return ext in _CAPTURE_EXTS


def captures_folder(pr=''):
    """Where the runner keeps the captures of the implementer's last run on PR 'pr'."""
    return os.path.join(runner_state.STATE_DIR, 'present', 'pr-{}'.format(pr), 'captures')


def list_captures(folder=''):
    """The captures kept in 'folder' (keep_captures), as sorted relative paths."""
    files = sorted(os.path.relpath(os.path.join(root, name), folder)
                   for root, _, names in os.walk(folder) for name in names)
    return [name for name in files if valid_capture_name(name)]


# By their definition (labels.json) these change nothing on screen, unless the text says so.
_NOT_VISUAL_TYPES = ('type:chore', 'type:workflow')
_VISUAL_WORDS = re.compile(r'\b(captures?|screenshots?|visual\w*|render\w*|graphic\w*|ui|hud|art|sprites?|shaders?|canvas|'
                           r'animat\w*|layouts?|screens?|windows?|menus?|icons?|colou?rs?|themes?|styles?)\b', re.IGNORECASE)


def test_visual_ticket(issue=None):
    """False only for a ticket that surely changes nothing visual: its type says so and no word
    of its title or body speaks of the display. True when that cannot be told."""
    names = [name.lower() for name in ps_compat.label_names(issue)]
    if not any(name in _NOT_VISUAL_TYPES for name in names):
        return True
    return any(_VISUAL_WORDS.search(ps_compat.to_text(runner_native.get_opt(issue, key, ''))) for key in ('title', 'body'))


def _is_unlinked(worktree, path):
    """True when no part of 'path' under 'worktree' is a link: the agent made these files, and
    a link leads to any file of the PC."""
    return os.path.realpath(path) == os.path.join(os.path.realpath(worktree), os.path.relpath(path, worktree))


def _capture_limit(size, copied, total_size):
    """The limit that an image of 'size' bytes breaks after 'copied' images of 'total_size'
    bytes in all, or None."""
    if size > _MAX_CAPTURE_FILE_SIZE:
        return '{} bytes per file'.format(_MAX_CAPTURE_FILE_SIZE)
    if total_size + size > _MAX_CAPTURE_TOTAL_SIZE:
        return '{} bytes in total'.format(_MAX_CAPTURE_TOTAL_SIZE)
    if copied >= _MAX_CAPTURE_FILES:
        return '{} files'.format(_MAX_CAPTURE_FILES)
    return None


def clear_before_captures(worktree='', number=0):
    """Removes .tgma/state/captures/before of the ticket's worktree: an image committed on its
    branch must not pass for one of the base. False, with a log line, when a link or an error
    prevents it. Never raises."""
    target = os.path.join(kit.state_dir(worktree), 'captures', 'before')
    try:
        if not _is_unlinked(worktree, target):
            raise kit.KitError('{} goes through a link'.format(target))
        if os.path.isdir(target):
            shutil.rmtree(target)
        return True
    except Exception as error:
        runner_status.write_log('Warning: could not clear the before captures of issue #{}: {}'.format(number, error))
        return False


def make_before_captures(worktree='', number=0, base='', log_base='', base_ref=''):
    """Before an implementer's run: runs toolchain.capture on origin/<base> ('base_ref', a
    checked SHA, stands for it when set) in a worktree of its own, after toolchain.install and
    toolchain.build, and copies its images to .tgma/state/captures/before of the ticket's
    'worktree', emptied first. Returns that folder, or '' when no image could be made: it never
    raises, as the run goes on without them."""
    if not clear_before_captures(worktree, number):
        return ''
    toolchain = runner_native.get_opt(runner_state.CONFIG, 'toolchain', None)
    source = os.path.join(runner_state.WORKTREES_ROOT, 'before-{}'.format(number))
    target = os.path.join(kit.state_dir(worktree), 'captures', 'before')
    try:
        remove_worktree(source)
        if not new_ticket_worktree(source, '', base, base_ref or 'origin/{}'.format(base), log_base + '.before', base_ref):
            raise kit.KitError('toolchain.install failed')
        for step in ('build', 'capture'):
            command = ps_compat.trim(ps_compat.to_text(runner_native.get_opt(toolchain, step, '')))
            if command and not _install_passed(runner_test_check.invoke_test_command(
                    command, source, '{}.before.{}.log'.format(log_base, step), _BEFORE_TIMEOUT_MINUTES)):
                raise kit.KitError('toolchain.{} failed'.format(step))
        folder = os.path.join(kit.state_dir(source), 'captures')
        copied = 0
        total_size = 0
        skipped = []
        for name in list_captures(folder):
            image = os.path.join(folder, name)
            # The base may hold a link too, and copyfile would follow it.
            if not (_is_unlinked(source, image) and os.path.isfile(image)):
                skipped.append('not a plain file')
                continue
            size = os.path.getsize(image)
            limit = _capture_limit(size, copied, total_size)
            if limit:
                skipped.append(limit)
                continue
            copy = os.path.join(target, name)
            if not _is_unlinked(worktree, copy):
                raise kit.KitError('{} goes through a link'.format(copy))
            os.makedirs(os.path.dirname(copy), exist_ok=True)
            shutil.copyfile(image, copy)
            copied += 1
            total_size += size
        if skipped:
            runner_status.write_log('Warning: skipped {} before capture(s) of issue #{} ({})'.format(
                len(skipped), number, ', '.join(dict.fromkeys(skipped))))
        if not copied:
            raise kit.KitError('toolchain.capture saved no usable image')
        return target
    except Exception as error:
        runner_status.write_log('Warning: no before capture for issue #{}: {}'.format(number, error))
        # Never half a set: the run is told that there is none.
        clear_before_captures(worktree, number)
        return ''
    finally:
        remove_worktree(source)


def test_only_after_captures(worktree=''):
    """True when the run of this worktree has captures, but none of them from before the change."""
    names = list_captures(os.path.join(kit.state_dir(worktree), 'captures'))
    return bool(names) and not any(_is_before(name) for name in names)


def _is_before(rel):
    return rel.split(os.sep)[0] == 'before' or os.path.basename(rel).startswith('before-')


def _before_copy(rel, names):
    """The before copy of the capture 'rel' among 'names', or None: before-<name> in its
    folder, or the same path under before/ (an after/ capture pairs with it too)."""
    parts = rel.split(os.sep)
    if parts[0] == 'before':
        return None
    if parts[0] == 'after' and len(parts) > 1:
        parts = parts[1:]
    folder, name = os.path.split(rel)
    for copy in (os.path.join(folder, 'before-' + name), os.path.join('before', *parts)):
        if copy != rel and copy in names:
            return copy
    return None


def _same_bytes(first, second):
    try:
        return filecmp.cmp(first, second, shallow=False)
    except OSError:
        return False


def _order_captures(source, found):
    """'found' (sorted) in the order the limits keep them: new shots, then changed shots each
    with its before copy, then before copies of removed shots, then unchanged shots. The
    before copy of an unchanged shot is left out."""
    names = set(found)
    pairs = {rel: _before_copy(rel, names) for rel in found}
    copies = set(pairs.values())
    new, changed, removed, unchanged = [], [], [], []
    for rel in found:
        if rel in copies:
            continue
        copy = pairs[rel]
        if copy is None:
            (removed if _is_before(rel) else new).append(rel)
        elif _same_bytes(os.path.join(source, rel), os.path.join(source, copy)):
            unchanged.append(rel)
        else:
            changed += [rel, copy]
    # One before copy can serve two shots: list it once.
    return list(dict.fromkeys(new + changed + removed + unchanged))


def _report_left_out(pr, left_out):
    """Says on the PR which captures the limits left out. A failure only warns."""
    if not left_out:
        return
    try:
        body = ('tgma runner: {} capture(s) of this run are not kept for review (limits: {} files, {} MB per file, '
                '{} MB in total; new and changed shots are kept first):\n').format(
                    len(left_out), _MAX_CAPTURE_FILES, _MAX_CAPTURE_FILE_SIZE // (1024 * 1024),
                    _MAX_CAPTURE_TOTAL_SIZE // (1024 * 1024))
        body += ''.join('\n- `{}`'.format(name.replace(os.sep, '/')) for name in left_out[:_MAX_CAPTURE_NAMES_LISTED])
        if len(left_out) > _MAX_CAPTURE_NAMES_LISTED:
            body += '\n- and {} more'.format(len(left_out) - _MAX_CAPTURE_NAMES_LISTED)
        runner_update.add_pr_comment(pr, body)
    except Exception as error:
        runner_status.write_log('Warning: could not report the skipped captures on PR #{}: {}'.format(pr, error))


def keep_captures(worktree='', pr='', replace=True):
    """Copies the run's captures (.tgma/state/captures of its worktree, which is removed when
    the run ends) to .tgma/state/present/pr-<n>/captures of the main checkout, where
    present_brief.py and the final review's prompt list them, instead of an earlier run's. Without 'replace', a run that
    captured nothing keeps those. Links are left out: the agent made these files, and a link
    could bring any file of the PC here. Only image files with safe names and sizes are kept;
    the rest are logged and skipped. The limits keep new and changed shots first (see
    _order_captures), and a PR comment lists the images they left out."""
    try:
        source = os.path.join(kit.state_dir(worktree), 'captures')
        found = []
        for folder, _, names in os.walk(source):
            for name in names:
                path = os.path.join(folder, name)
                if os.path.isfile(path) and _is_unlinked(worktree, path):
                    rel = os.path.relpath(path, source)
                    found.append(rel)
        # Sort for deterministic behavior: which captures are dropped at count/total-size cap
        found.sort()
        # The runner makes the before captures itself: alone, they show no change.
        if all(rel.split(os.sep)[0] == 'before' for rel in found):
            found = []
        if not found and not replace:
            return
        target = captures_folder(pr)
        # Best effort: an old file that cannot be removed must not lose the new ones.
        shutil.rmtree(target, ignore_errors=True)
        if os.path.exists(target):
            runner_status.write_log('Warning: could not remove all the earlier captures of PR #{}'.format(pr))
        copied = 0
        total_size = 0
        # Only names that passed valid_capture_name, so safe to write in a comment.
        left_out = []
        # The limit of each capture left out by one: a single log line sums them up.
        over_limit = []
        for name in _order_captures(source, found):
            if not valid_capture_name(name):
                safe_name = _sanitize_for_log(name)
                runner_status.write_log('Warning: skipped capture {} of PR #{} (invalid name or extension)'.format(safe_name, pr))
                continue
            src_path = os.path.join(source, name)
            try:
                size = os.path.getsize(src_path)
            except OSError:
                safe_name = _sanitize_for_log(name)
                runner_status.write_log('Warning: could not read size of capture {} of PR #{}'.format(safe_name, pr))
                continue
            limit = _capture_limit(size, copied, total_size)
            if limit:
                left_out.append(name)
                over_limit.append(limit)
                continue
            try:
                copy = os.path.join(target, name)
                os.makedirs(os.path.dirname(copy), exist_ok=True)
                shutil.copyfile(src_path, copy)
                copied += 1
                total_size += size
            except Exception as error:
                left_out.append(name)
                safe_name = _sanitize_for_log(name)
                runner_status.write_log('Warning: could not keep the capture {} of PR #{}: {}'.format(safe_name, pr, error))
        if over_limit:
            runner_status.write_log('Warning: skipped {} capture(s) of PR #{} (limit reached: {})'.format(
                len(over_limit), pr, ', '.join(dict.fromkeys(over_limit))))
        _report_left_out(pr, left_out)
    except Exception as error:
        # Never lose the run's work over its evidence.
        runner_status.write_log('Warning: could not keep the captures of PR #{}: {}'.format(pr, error))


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
    if not any(toolchain_files.MANIFEST.search(line) for line in re.split('\r?\n', changed or '')):
        return True
    restore = ps_compat.trim(runner_native.invoke_git(['symbolic-ref', '-q', '--short', 'HEAD'],
                                                      work_dir=worktree, allow_fail=True).out)
    if not restore:
        restore = ps_compat.trim(runner_native.invoke_git(['rev-parse', 'HEAD'], work_dir=worktree).out)
    runner_native.invoke_git(['checkout', '--quiet', '--detach', base_ref], work_dir=worktree)
    # Also the submodules: the install runs on the commits the base branch records.
    runner_native.update_submodules(worktree)
    run = runner_test_check.invoke_test_command(command, worktree, '{}.install-merge.log'.format(log_base), 15)
    runner_native.invoke_git(['reset', '--hard', '--quiet'], work_dir=worktree)
    runner_native.invoke_git(['clean', '-fdq'], work_dir=worktree)
    runner_native.invoke_git(['checkout', '--quiet', restore], work_dir=worktree)
    runner_native.update_submodules(worktree)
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
    files = get_unmerged_files(worktree) if merge.code != 0 else []
    if merge.code != 0 and not files:
        raise kit.KitError('Could not merge origin/{}. {} {}'.format(base, merge.err, merge.out))
    # The merge may move a submodule: left behind, `git add -u` would move it back.
    if '.gitmodules' in files:
        runner_native.move_submodules(worktree)
    else:
        runner_native.update_submodules(worktree)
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


def _diff_workflow_files(worktree, revisions):
    """The GitHub workflow files that differ in 'revisions', a range of git diff."""
    out = runner_native.invoke_git(
        ['diff', '--name-only', '--no-renames', '--no-ext-diff', '--ignore-submodules=none', '-z',
         revisions, '--'] + list(WORKFLOW_FOLDERS), work_dir=worktree).out
    return {name for name in (out or '').split('\0') if name}


def _read_remote_head(worktree, branch):
    """The commit of 'branch' on origin, read there: the local origin/<branch> may be stale.
    '' when origin has no such branch."""
    ref = 'refs/heads/{}'.format(branch)
    for line in runner_native.invoke_git(['ls-remote', 'origin', ref], work_dir=worktree).out.splitlines():
        # The pattern also matches the end of a longer name.
        sha, _, name = line.partition('\t')
        if name == ref:
            return sha
    return ''


def _get_own_workflow_changes(worktree, bases, head):
    """The workflow files that 'head' changed itself against every branch of 'bases' on origin:
    what a merge of one of them brought is no change."""
    return set.intersection(*(_diff_workflow_files(worktree, 'origin/{}...{}'.format(base, head)) for base in bases))


def _get_pushed_workflow_files(worktree, bases, head, pushed):
    """The workflow files that 'head' leaves as they are in 'pushed', the head of the ticket
    branch on origin. A file missing from both counts only when 'pushed' deleted it: else it is
    one of the base branch that the ticket branch never had, and that 'head' deletes."""
    differ = _diff_workflow_files(worktree, '{}..{}'.format(pushed, head))
    tree = runner_native.invoke_git(['ls-tree', '-r', '--full-tree', '--name-only', '-z', head, '--'] + list(WORKFLOW_FOLDERS),
                                    work_dir=worktree).out
    return (set(tree.split('\0')) | _get_own_workflow_changes(worktree, bases, pushed)) - differ


def get_workflow_changes(worktree='', bases=(), head='HEAD', branch=''):
    """The GitHub workflow files that 'head' adds, changes, renames or deletes, and that are the
    same neither on a branch of 'bases' nor on 'branch', the ticket's own, on origin."""
    changed = _get_own_workflow_changes(worktree, bases, head)
    for base in bases:
        if changed:
            changed &= _diff_workflow_files(worktree, 'origin/{}..{}'.format(base, head))
    if changed:
        try:
            pushed = _read_remote_head(worktree, branch)
            if pushed:
                changed -= _get_pushed_workflow_files(worktree, bases, head, pushed)
        except kit.KitError as error:
            # Not compared: every change against the base branch counts, so the push is refused.
            runner_status.write_log('Warning: could not compare the workflow files with {} on origin: {}'.format(branch, error))
    return sorted(changed)


def stop_workflow_push(number=0, worktree='', bases=(), head='HEAD', kept='', note=''):
    """Called before every push of an agent's branch: a pushed workflow runs with the secrets
    of the repository before any review. True when the push would bring a workflow content that
    neither the ticket branch nor a base branch has on origin: the caller must not push, and the
    issue is blocked for the human. 'kept' says where the commits are. Without it, they are kept
    on the local branch of the ticket, which is made when 'head' is another one."""
    changed = get_workflow_changes(worktree, bases, head, kit.ticket_branch(number))
    if not changed:
        return False
    if not kept:
        branch = kit.ticket_branch(number)
        if head != branch:
            runner_native.invoke_git(['branch', '-f', branch, head], work_dir=worktree)
        kept = "The commits are kept on the local branch `{}` of the runner's PC.".format(branch)
    # Names chosen by the agent: one line each, in a code span, no mention.
    names = ['- `{}`'.format(sensitive_changes.safe_file_name(name)) for name in changed[:20]]
    if len(changed) > 20:
        names.append('- ... and {} more.'.format(len(changed) - 20))
    runner_status.write_log('Issue #{}: {} GitHub workflow file(s) changed, nothing pushed.'.format(number, len(changed)))
    runner_native.set_issue_status(number, 'status:blocked')
    runner_native.add_issue_comment(number, (
        'tgma runner: the branch of this ticket changes GitHub workflow files, which can run with the secrets of the '
        'repository as soon as they are pushed, so nothing was pushed. {}\n\nWorkflow files changed:\n\n{}\n\nIf you '
        'want these changes, review them and finish this ticket by hand. If not, undo them on the branch, then set '
        'the ticket back to `status:ready`.{}').format(kept, '\n'.join(names), note))
    reason = 'The branch changes GitHub workflow files, so nothing was pushed.'
    block_triage.invoke_block_triage('runner', number, reason, None, 'human', reason)
    return True


def _test_tree_readable(head, object_id, worktree):
    """Whether git can read every folder and file of the tree of 'head', where 'object_id' is
    known to be damaged."""
    # 'BAD' stands for the size of a file whose header cannot be read.
    tree = runner_native.invoke_git(['ls-tree', '-r', '-t', '-l', head], work_dir=worktree, allow_fail=True)
    if tree.code != 0 or object_id in tree.out or re.search(r'(?m)^\d+ blob \S+ +BAD\t', tree.out):
        return False
    # A search reads every file in full, and names on stderr those it cannot read.
    search = runner_native.invoke_git(['-c', 'submodule.recurse=false', 'grep', '-a', '-l', '-F', '-e', object_id, head],
                                      work_dir=worktree, allow_fail=True)
    return search.code in (0, 1) and 'error:' not in search.err


def block_damaged_push(number, worktree, base, damage, kept='', note=''):
    """A push to the ticket branch failed on a damaged local object ('damage', a
    runner_native.DamagedObjectError): no retry nor other run can push the commits, so the
    issue is blocked for the human, with the repair. The runner never rewrites a branch. 'kept'
    is the local branch that holds the commits: without it, a backup branch is made of HEAD."""
    branch = kit.ticket_branch(number)
    if not kept:
        sha = runner_native.invoke_git(['rev-parse', '--short', 'HEAD'], work_dir=worktree).out.strip()
        kept = 'tgma/backup/issue-{}-{}'.format(number, sha)
        runner_native.invoke_git(['branch', '-f', kept, 'HEAD'], work_dir=worktree)
    readable = _test_tree_readable(kept, damage.object_id, worktree)
    if readable:
        repair = (
            'The final tree of `{0}` is readable, so the finished work is intact. Repair, in the repository on the '
            "runner's PC: replace the history of the branch with one commit that has the same tree, on top of the "
            'base branch, then push it:\n\n```sh\n'
            'git branch -f {0} "$(git commit-tree -p "$(git merge-base origin/{1} {0})" -m "Issue #{2}: finished work" "{0}^{{tree}}")"\n'
            'git push --force-with-lease origin {0}:refs/heads/{3}\n```\n\n'
            'Then set this ticket back to `status:ready`. The runner never rewrites the branch by itself.').format(
                kept, base, number, branch)
    else:
        repair = ('The final tree of `{}` is not readable either, so squashing the branch cannot repair it: restore the '
                  'object from another copy of the repository, or delete the local branch to do the ticket again.').format(kept)
    runner_status.write_log('Issue #{}: the push of {} failed on the {} git object {}: blocked, not retried. Final tree readable: {}.'.format(
        number, branch, damage.state, damage.object_id, 'yes' if readable else 'no'))
    runner_native.set_issue_status(number, 'status:blocked')
    runner_native.add_issue_comment(number, (
        'tgma runner: the push of `{}` failed because the local git object `{}` is {}, not because of the network. '
        "It is not retried. The commits are kept on the local branch `{}` of the runner's PC.\n\n{}{}").format(
            branch, damage.object_id, damage.state, kept, repair, note))
    reason = 'A local git object of the branch is {}, so it cannot be pushed: see the repair in the comment above.'.format(damage.state)
    block_triage.invoke_block_triage('runner', number, reason, None, 'human', reason)


def new_review_folder(worktree=''):
    """The state folder of a worktree, where a run writes its scratch files. The folder ignores
    itself, so nothing in it gets committed, whatever the project ignores."""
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
