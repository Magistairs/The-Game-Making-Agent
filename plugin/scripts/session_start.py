"""tgma SessionStart hook: shows what awaits the user, and starts the tray icon if needed.

Run by Claude Code (see ../hooks/hooks.json), with no Claude call, also after a
compaction, which drops the context a hook gave. It prints nothing outside a tgma project
(no .tgma/config.json) and in the runner's unattended sessions (environment variable
TGMA_UNATTENDED). Otherwise it prints the hook's JSON output: the summary is shown to the
user (systemMessage) and given to Claude (additionalContext). The session is also named
after the project (sessionTitle), so that the windows of several projects can be told
apart. The summary lists ticket and PR numbers, never their titles: that text can come
from strangers. The hook never registers the runner's scheduled task, because that needs
the user's consent. A failure never stops the session.

It runs in every session of every project: keep its imports light.

--project-dir DIR  A folder of the project. Default: CLAUDE_PROJECT_DIR, else the current
                   folder.
--print            Print the summary as plain text, then what would be done with the tray.
                   Starts nothing.
"""
import kit

import argparse
import base64
import datetime
import os
import re
import sys
import threading
import time

import clean_project
import pause_flag
import project_registry
import ps_compat
import start_tray
import user_plugins

# Longest wait for GitHub, for all gh calls together. hooks.json allows the hook more.
GH_TIMEOUT_SECONDS = 15
# The end of that wait (time.monotonic), set by get_ticket_lines and shared with the plugin
# check.
GH_DEADLINE = None
# The numbers of the open issues, when get_ticket_lines read the complete list.
OPEN_ISSUES = None
# Between the project name and the name the session already had.
TITLE_SEPARATOR = ' - '


def _windows():
    return os.name == 'nt'


def test_tgma_folder(folder):
    return os.path.isfile(kit.config_path(folder))


def find_project_root(folder):
    """The folder, or its closest parent in the same repository, that has
    .tgma/config.json. None when there is none."""
    while folder:
        if test_tgma_folder(folder):
            return folder
        if os.path.lexists(os.path.join(folder, '.git')):
            return None
        parent = os.path.dirname(folder)
        if parent == folder:
            return None
        folder = parent
    return None


def get_main_checkout(folder):
    """The runner's state and task belong to the main checkout, even in another worktree."""
    try:
        lines = kit.run(['git', '-C', folder, 'worktree', 'list', '--porcelain']).lines
        match = re.search(r'^worktree (.+)$', lines[0] if lines else '', re.IGNORECASE)
        if match:
            main_checkout = os.path.abspath(match.group(1))
            if test_tgma_folder(main_checkout):
                return main_checkout
    except Exception:
        pass
    return folder


def start_gh(arguments, work_dir):
    """Starts a gh command (its argument list) without waiting for it. Returns the call,
    for receive_gh_list."""
    call = {'result': None, 'error': ''}

    def work():
        try:
            call['result'] = kit.run(['gh'] + list(arguments), cwd=work_dir, timeout=GH_TIMEOUT_SECONDS)
        except Exception as error:
            # Too slow (the command was killed), or it could not start.
            call['error'] = str(error)

    call['thread'] = threading.Thread(target=work, daemon=True)
    call['thread'].start()
    return call


def receive_gh_list(call, deadline, raw=False):
    """{'ok', 'items'}: ok, and the items of the JSON array that the command printed; on
    failure also 'error', why. No array is a failure, never an empty list. With raw, the
    printed text instead, or None on failure. 'deadline' is a time.monotonic value."""
    def failure(error):
        return None if raw else {'ok': False, 'items': [], 'error': ' '.join(error.split())[:200]}

    if not call:
        return failure('gh was not started')
    try:
        call['thread'].join(max(0.0, deadline - time.monotonic()))
        result = call['result']
        if call['thread'].is_alive():
            return failure('no answer within {} s'.format(GH_TIMEOUT_SECONDS))
        if result is None:
            return failure(call['error'])
        if result.code != 0:
            return failure(result.err.strip() or 'gh exit code {}'.format(result.code))
        if raw:
            return result.out
        parsed = ps_compat.parse_json(result.out)
        if not isinstance(parsed, list):
            return failure('gh gave no JSON list')
        return {'ok': True, 'items': [item for item in parsed if ps_compat.is_true(item)]}
    except Exception as error:
        return failure(str(error))


def get_label_names(item):
    return [ps_compat.get_member(label, 'name')
            for label in ps_compat.as_list(ps_compat.get_member(item, 'labels'))]


def _number(item):
    return ps_compat.to_int(ps_compat.get_member(item, 'number'))


def _lowered(names):
    return [name.lower() for name in names if isinstance(name, str)]


def format_waiting(label, numbers, hint):
    """"<label>: 2 (#3, #5) <hint>", or None when there is no number."""
    ordered = sorted(number for number in numbers if number)
    if not ordered:
        return None
    shown = ', '.join('#{}'.format(number) for number in ordered[:10])
    if len(ordered) > 10:
        shown += ', ...'
    return '- {}: {} ({}) {}'.format(label, len(ordered), shown, hint).rstrip()


def get_ticket_lines(root):
    """The lines of what awaits the user on GitHub."""
    global GH_DEADLINE, OPEN_ISSUES
    commands = (['issue', 'list', '--state', 'open', '--limit', '200', '--json', 'number,labels'],
                ['pr', 'list', '--state', 'open', '--limit', '100', '--json',
                 'number,headRefName,baseRefName,labels,body,closingIssuesReferences,isCrossRepository,url'])
    calls = [start_gh(command, root) for command in commands]
    # Shared with the plugin check: one wait for all gh calls together.
    GH_DEADLINE = time.monotonic() + GH_TIMEOUT_SECONDS
    answers = []
    for command, call in zip(commands, calls):
        answer = receive_gh_list(call, GH_DEADLINE)
        # Tried once more, within the same wait.
        if not answer['ok'] and time.monotonic() < GH_DEADLINE:
            answer = receive_gh_list(start_gh(command, root), GH_DEADLINE)
        answers.append(answer)
    issues, prs = answers
    for answer in answers:
        if not answer['ok']:
            return ['- Could not read GitHub ({}): check `gh auth status` and the network.'.format(answer['error'])]

    # Known only when the list is complete: a closed issue is then one that is not in it.
    if len(issues['items']) < 200:
        OPEN_ISSUES = [_number(issue) for issue in issues['items']]
    to_triage = []
    blocked = []
    issue_labels = {}
    for issue in issues['items']:
        names = get_label_names(issue)
        lowered = _lowered(names)
        number = _number(issue)
        issue_labels[number] = names
        if ('status:proposed' in lowered or 'status:discuss' in lowered
                or not [name for name in lowered if name.startswith('status:')]):
            to_triage.append(number)
        if 'status:blocked' in lowered:
            blocked.append(number)

    # The same selection as the present skill (auto_lane_filter.py).
    to_present = []
    if prs['items']:
        # Imported only here: it loads the runner's merge rules, a second of work that most
        # sessions (no open PR) do not need.
        import auto_lane_filter
        to_present = [_number(pr) for pr in auto_lane_filter.get_prs_to_present(root, prs['items'], issues['items'])]

    lines = [line for line in (
        format_waiting('PRs to present', to_present, '-> /tgma:present'),
        format_waiting('Proposals to triage', to_triage, '-> /tgma:triage'),
        format_waiting('Blocked tickets', blocked, '-> read the reason in their last comment'),
    ) if line]
    if not lines:
        if clean_project.test_clean_project(root, list(issue_labels.values())):
            return ['- ' + clean_project.CLEAN_PROJECT_LINE]
        return ['- Nothing awaits you.']
    return lines


def get_role_texts(path, stopped_at):
    """{'name', 'text', 'since'} for each role that matters: text is "<state> - <activity>"
    and since a local "yyyy-MM-dd HH:mm" or ''. 'stopped_at' is the local time the runner
    stopped at, or None while it runs."""
    roles = []
    try:
        if not os.path.isfile(path):
            return []
        agents = ps_compat.get_member(ps_compat.parse_json(ps_compat.read_all_text(path)), 'agents')
        if not isinstance(agents, dict):
            return []
        for name, value in agents.items():
            state = ps_compat.to_text(ps_compat.get_member(value, 'state'))
            if not name.lower().startswith('implementer') and state.lower() != 'stopped':
                continue
            # The runner is gone: the last state is history, not what the lane does now.
            if stopped_at and state.lower() != 'stopped':
                roles.append({'name': name, 'text': 'stopped - the runner is not running',
                              'since': stopped_at.strftime('%Y-%m-%d %H:%M')})
                continue
            # Only what precedes the colon: a ticket title or an error message may follow.
            activity = ps_compat.to_text(ps_compat.get_member(value, 'activity')).split(':')[0]
            activity = ps_compat.trim(re.sub(r'\s+', ' ', activity))
            # A wait on an issue that is closed now is out of date.
            match = re.search(r'Waiting on #(\d+)', activity, re.IGNORECASE)
            if match and OPEN_ISSUES and int(match.group(1)) not in OPEN_ISSUES:
                activity += ' - out of date, #{} is closed'.format(match.group(1))
            since = kit.parse_time(ps_compat.to_text(ps_compat.get_member(value, 'since')))
            since_text = since.astimezone().strftime('%Y-%m-%d %H:%M') if since else ''
            roles.append({'name': name, 'text': '{} - {}'.format(state, activity), 'since': since_text})
    except Exception:
        pass
    return roles


def format_role_texts(roles):
    """"<names> <state> - <activity> (since <date>)": lanes in the same state share one
    entry. The entries are sorted by their text, as Group-Object did."""
    groups = {}
    for role in roles:
        groups.setdefault(role['text'].lower(), []).append(role)
    lines = []
    for group in sorted(groups.values(), key=lambda members: ps_compat.sort_key(members[0]['text'])):
        line = '{} {}'.format(', '.join(role['name'] for role in group), group[0]['text'])
        if group[0]['since']:
            line += ' (since {})'.format(group[0]['since'])
        lines.append(line)
    return lines


def get_runner_lines(root):
    """The lines about the runner: what it does, or how to schedule it."""
    if kit.disabled_markers(kit.state_dir(root)):
        return ['- This project is disabled: its runner and tray are not started. To '
                're-enable it, run /tgma:onboard or register the runner again: {}'.format(get_register_command(root))]
    # registered, active and next (the OS timer or task), as the dashboard reads them.
    schedule = project_registry.get_runner_schedule(root)
    state = kit.state_dir(root)
    status_file = os.path.join(state, 'status.json')
    lock = os.path.join(state, 'runner.lock')
    # The runner deletes its lock when it stops (a crash leaves it: not detected here, and
    # the lock file must not be opened, which would drop its lock outside Windows).
    # status.json was last written at the stop.
    stopped_at = None
    if os.path.isfile(status_file) and not os.path.lexists(lock):
        stopped_at = datetime.datetime.fromtimestamp(os.path.getmtime(status_file))
    roles = '; '.join(format_role_texts(get_role_texts(status_file, stopped_at)))

    if schedule['registered'] and schedule['active']:
        pause = pause_flag.get_pause_flag(os.path.join(state, 'pause'))
        if pause:
            who = pause_flag.format_pause_text(pause)
            if who:
                who += '; '
            return ['- Runner: paused ({}the pause flag .tgma/state/pause is set; resume it from '
                    'the dashboard or delete the file)'.format(who)]
        if os.path.lexists(lock):
            return ['- Runner: {}'.format(roles or 'running')]
        # Between two scheduled runs: the lanes' last states are history.
        when = 'within 15 minutes'
        if schedule['next']:
            following = schedule['next']
            if following.tzinfo is not None:
                following = following.astimezone()
            when = 'at ' + following.strftime('%H:%M')
        return ['- Runner: idle, next run {}'.format(when)]
    lines = []
    if roles:
        lines.append('- Runner: {}'.format(roles))
    if schedule['registered']:
        lines.append('- Runner not scheduled: its timer or task is inactive. To enable it, '
                     'register it again: {}'.format(get_register_command(root)))
    else:
        lines.append('- Runner not scheduled. To register it: {}'.format(get_register_command(root)))
    return lines


def get_register_command(root):
    """The command line, shown to the user, that registers the runner of the project."""
    return kit.script_command_text('register_runner', '--project-dir', root, windows=_windows())


def _manifest():
    """The plugin's manifest (plugin.json). Raises when it cannot be read."""
    path = os.path.join(kit.PLUGIN_ROOT, '.claude-plugin', 'plugin.json')
    return ps_compat.parse_json(ps_compat.read_all_text(path))


def get_old_name_line(root):
    """One line when the project or the user folder still uses the kit's old name, with the
    command that migrates them. None otherwise."""
    old = kit.old_name_in_use(root)
    if not old:
        return None
    # The machine first, then the project (docs/plugin-updates.md); --dry-run shows each step.
    commands = []
    if kit.old_name_in_use(None):
        commands.append(kit.script_command_text(kit.MIGRATE_SCRIPT, '--machine'))
    if kit.old_name_in_use(root, home=''):
        commands.append(kit.script_command_text(kit.MIGRATE_SCRIPT, '--project-dir', root))
    return ("- The kit's old name is still in use ({}): migrate with {} (add --dry-run to see the steps first; "
            "see docs/plugin-updates.md of the kit)").format(', '.join(old), ', then '.join(commands))


def get_kit_line():
    """"- Kit repository: <owner>/<name>", where kit issues are tracked
    (kit.kit_issue_repository), or None."""
    try:
        repository = kit.kit_issue_repository()
        match = re.search(r'github\.com/([^/\s]+/[^/\s]+?)(\.git)?/?$', repository, re.IGNORECASE)
        if match:
            return '- Kit repository (for workflow or kit gaps): {}'.format(match.group(1))
    except Exception:
        pass
    return None


def start_plugin_check(work_dir):
    """Starts reading the plugin.json of the kit repository's default branch. Returns the
    call for get_plugin_update_line, or None."""
    try:
        repository = ps_compat.to_text(ps_compat.get_member(_manifest(), 'repository'))
        match = re.search(r'github\.com/([A-Za-z0-9._-]+/[A-Za-z0-9._-]+?)(\.git)?/?$', repository, re.IGNORECASE)
        if not match:
            return None
        return start_gh(['api', 'repos/{}/contents/plugin/.claude-plugin/plugin.json'.format(match.group(1)),
                         '--jq', '.content'], work_dir)
    except Exception:
        return None


def _version(text):
    """A version as [version] reads it: two to four numbers. Raises for anything else."""
    # [version] cannot read a pre-release suffix (-rc.N).
    parts = re.sub(r'-.*$', '', ps_compat.to_text(text)).strip().split('.')
    if not 2 <= len(parts) <= 4 or not all(re.match(r'^[0-9]+$', part) for part in parts):
        raise ValueError('Not a version: {}'.format(text))
    return tuple(int(part) for part in parts)


def get_plugin_update_line(call):
    """A line when the running plugin's `version` is older than the one on the kit
    repository's default branch, with the update command, or None (also when GitHub cannot
    be read)."""
    if not call:
        return None
    try:
        manifest = _manifest()
        result = receive_gh_list(call, GH_DEADLINE, raw=True)
        if not result:
            return None
        content = base64.b64decode(re.sub(r'\s', '', result), validate=True).decode('utf-8', errors='replace')
        latest = _version(ps_compat.get_member(ps_compat.parse_json(content), 'version'))
        running = _version(ps_compat.get_member(manifest, 'version'))
        if running < latest:
            return ('- The tgma plugin is out of date (running {}, latest {}). Update it: /plugin marketplace '
                    'update game-making-agent, then /plugin update tgma@game-making-agent (see '
                    'docs/plugin-updates.md).').format('.'.join(str(part) for part in running),
                                                       '.'.join(str(part) for part in latest))
    except Exception:
        pass
    return None


def _config(root):
    """The project's .tgma/config.json. Raises when it cannot be read."""
    return ps_compat.parse_json(ps_compat.read_all_text(kit.config_path(root)))


def get_isolation_line(root, mark):
    """Once per project: the isolation the user consented to at onboarding (`isolation` of
    .tgma/config.json), so that they remember where the unattended agents run. The marker
    file is in the gitignored state folder. Without 'mark' (--print), the line is shown and
    no marker is left."""
    try:
        choice = ps_compat.to_text(ps_compat.get_member(_config(root), 'isolation'))
        if not choice:
            return None
        marker = kit.project_path(root, 'state', 'isolation-shown')
        if os.path.lexists(marker):
            return None
        if mark:
            os.makedirs(os.path.dirname(marker), exist_ok=True)
            # The local time in .NET's round-trip format: 2026-12-10T19:48:00.0000000+01:00.
            now = datetime.datetime.now().astimezone()
            offset = now.strftime('%z')
            stamp = '{}.{:06d}0{}:{}'.format(now.strftime('%Y-%m-%dT%H:%M:%S'), now.microsecond,
                                            offset[:3], offset[3:5])
            with open(marker, 'w', encoding='utf-8', newline='') as stream:
                stream.write(stamp + os.linesep)
        return ('- Unattended agents run in this isolation, which you chose at onboarding: {} '
                '(shown once; see docs/isolation.md)').format(choice)
    except Exception:
        return None


def _read_input():
    """The hook input (a dict) that Claude Code gives on the standard input, or {} when
    there is none."""
    try:
        if sys.stdin is None or sys.stdin.isatty():
            return {}
        stream = getattr(sys.stdin, 'buffer', None)
        text = sys.stdin.read() if stream is None else stream.read().decode('utf-8-sig', errors='replace')
        given = ps_compat.parse_json(text)
        return given if isinstance(given, dict) else {}
    except Exception:
        return {}


def get_session_title(root, current):
    """The session name that starts with the project's folder name and keeps 'current', the
    name the session already has. None when 'current' needs no change."""
    project = os.path.basename(root)
    current = ps_compat.trim(ps_compat.to_text(current))
    if not current:
        return project or None
    # A whole word: "gameplay" does not start with the project "game".
    if not project or re.match(re.escape(project) + r'(?!\w)', current, re.IGNORECASE):
        return None
    return project + TITLE_SEPARATOR + current


def session_start(project_dir=None, print=False):
    """The text that the hook prints: the JSON output for Claude Code, with 'print' the
    summary and the tray lines as plain text, and None when there is nothing to say
    (outside a tgma project and in an unattended session)."""
    global GH_DEADLINE, OPEN_ISSUES
    GH_DEADLINE = None
    OPEN_ISSUES = None
    if kit.getenv('UNATTENDED'):
        return None
    project_dir = project_dir or os.environ.get('CLAUDE_PROJECT_DIR') or os.getcwd()
    found = find_project_root(os.path.abspath(project_dir))
    if not found:
        return None
    root = get_main_checkout(found)
    # Before anything reads the state: what a checkout kept under the kit's old folder.
    adopted = kit.adopt_old_state(root)

    plugin_check = start_plugin_check(root)

    # The tray first, so that a slow GitHub cannot delay it. A failure keeps the summary.
    # After a compaction the tray is left alone: the user may have quit it on purpose. A
    # disabled project has none.
    tray = []
    hook_input = _read_input()
    if ps_compat.to_text(hook_input.get('source')).lower() != 'compact' and not kit.disabled_markers(kit.state_dir(root)):
        try:
            tray = start_tray.start_tray(root, print=print)
        except Exception as error:
            tray = ['Could not start the tray: {}'.format(error)]

    lines = ['tgma - your turn:'] + get_ticket_lines(root) + get_runner_lines(root)
    lines += user_plugins.get_lines(root)
    lines += [line for line in ('- ' + adopted if adopted else None, get_old_name_line(root), get_kit_line(), get_plugin_update_line(plugin_check),
                                get_isolation_line(root, not print)) if line]
    summary = '\n'.join(lines)

    if print:
        return '\n'.join([summary] + tray)
    # Claude gets the kit's workflow rules too. config/workflow-rules.md is their single source
    # (not copied into CLAUDE.md). The model receives the whole file: notes for maintainers go
    # here, not in it.
    rules = ''
    try:
        rules = ps_compat.read_all_text(os.path.join(kit.PLUGIN_ROOT, 'config', 'workflow-rules.md'))
        if not rules:
            # As the PowerShell did: an empty file counts as one that cannot be read.
            raise ValueError('empty')
        rules = ps_compat.trim(rules)
    except Exception:
        rules = ''
        summary += ("\n- Warning: the kit's workflow rules (config/workflow-rules.md) could not be "
                    'read, so they are missing from this session.')
    context = summary
    if rules:
        context += '\n\n' + rules
    output = {'hookEventName': 'SessionStart', 'additionalContext': context}
    # The window name too. Claude Code ignores it after /clear and a compaction.
    title = get_session_title(root, hook_input.get('session_title'))
    if title:
        output['sessionTitle'] = title
    return kit.to_json({'systemMessage': summary, 'hookSpecificOutput': output}, None)


class _Parser(argparse.ArgumentParser):
    """A wrong argument must not end the hook with code 2, which Claude Code takes as a
    blocking error."""

    def error(self, message):
        raise ValueError(message)


def main(argv=None):
    try:
        kit.utf8_stdio()
        parser = _Parser(description=__doc__.split('\n\n')[0])
        parser.add_argument('--project-dir')
        parser.add_argument('--print', action='store_true')
        options = parser.parse_args(argv)
        text = session_start(options.project_dir, options.print)
        if text is not None:
            sys.stdout.write(text + '\n')
            sys.stdout.flush()
    except Exception as error:
        # Exit code 1 only warns the user: the session goes on.
        sys.stderr.write('tgma session summary failed: {}\n'.format(error))
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
