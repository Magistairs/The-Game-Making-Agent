"""tgma SessionStart hook: shows what awaits the user, and starts the tray icon if needed.

Run by Claude Code (see ../hooks/hooks.json), with no Claude call, also after a
compaction, which drops the context a hook gave. It prints nothing outside a tgma project
(no .tgma/config.json) and in the runner's unattended sessions (environment variable
TGMA_UNATTENDED). In a folder that holds tgma projects, Claude gets their names and the
workflow rules only. Otherwise it prints the hook's JSON output: the summary is shown to the
user (systemMessage) and given to Claude (additionalContext). The session is also named
after the project (sessionTitle), so that the windows of several projects can be told
apart. The summary lists ticket and PR numbers, never their titles: that text can come
from strangers. The hook never registers the runner's scheduled task, because that needs
the user's consent. A failure never stops the session.

Antigravity runs it too (see ../hooks.json): the project then comes from the hook input
(cwd, else the first of workspacePaths), and the summary and the rules are printed as one
injectSteps system message, or {} when there is nothing to say.

It runs in every session of every project: keep its imports light.

--project-dir DIR  A folder of the project. Default: CLAUDE_PROJECT_DIR, else the folder of
                   the Antigravity hook input, else the current folder.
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
import process_plugins
import project_registry
import project_scope
import ps_compat
import start_tray

# Longest wait for GitHub, for all gh calls together. hooks.json allows the hook more.
GH_TIMEOUT_SECONDS = 15
# The end of that wait (time.monotonic), set by get_ticket_lines and shared with the plugin
# check.
GH_DEADLINE = None
# The numbers of the open issues, when get_ticket_lines read the complete list.
OPEN_ISSUES = None
# The line label of each kind of item of your_turn.get_items. Titles are never shown.
TURN_LABELS = {'review': 'PRs to review', 'prototype': 'Prototypes to try', 'triage': 'To triage',
               'decide': 'To decide', 'tech': 'Tech guidance', 'phase': 'Milestone done', 'blocked': 'Blocked'}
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


def receive_gh_list(call, deadline, raw=False, paginated=False):
    """{'ok', 'items'}: ok, and the items of the JSON array that the command printed; on
    failure also 'error', why. No array is a failure, never an empty list. With raw, the
    printed text instead, or None on failure. With paginated, each output line is a JSON
    array from one API page. 'deadline' is a time.monotonic value."""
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
        texts = result.out.splitlines() if paginated else [result.out]
        pages = [ps_compat.parse_json(line) for line in texts if line.strip()]
        if not pages or not all(isinstance(page, list) for page in pages):
            return failure('gh gave no JSON list')
        return {'ok': True, 'items': [item for page in pages for item in page if ps_compat.is_true(item)]}
    except Exception as error:
        return failure(str(error))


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


def get_stuck_lines(root):
    """One line per ticket that holds ready tickets and never starts by itself, from the
    needsHuman items of status.json that carry a 'blocker' (the runner's wait chains)."""
    try:
        path = os.path.join(kit.state_dir(root), 'status.json')
        if not os.path.isfile(path):
            return []
        items = ps_compat.as_list(ps_compat.get_member(ps_compat.parse_json(ps_compat.read_all_text(path)), 'needsHuman'))
        first = {}
        for item in items:
            blocker = ps_compat.to_int(ps_compat.get_member(item, 'blocker'))
            if blocker and blocker not in first and (not OPEN_ISSUES or blocker in OPEN_ISSUES):
                first[blocker] = item
        return ['- #{} waits for #{} ({}): set #{} ready, or remove the dependency'.format(
            ps_compat.to_int(ps_compat.get_member(item, 'number')), blocker,
            ps_compat.to_text(ps_compat.get_member(item, 'blockerStatus')), blocker)
            for blocker, item in first.items()]
    except Exception:
        return []


def get_ticket_lines(root):
    """The lines of what awaits the user on GitHub."""
    global GH_DEADLINE, OPEN_ISSUES
    # gh issue list has no authorAssociation field. The REST API includes it, and also
    # returns pull requests, which must be filtered out of the issue list.
    commands = (['api', '--paginate', 'repos/{owner}/{repo}/issues?state=open&per_page=100', '--jq',
                 '[.[] | select(.pull_request | not) | {number, title, labels, body, author_association}]'],
                ['pr', 'list', '--state', 'open', '--limit', kit.GH_LIST_LIMIT, '--json',
                 'number,headRefName,headRefOid,baseRefName,labels,body,closingIssuesReferences,isCrossRepository,url'])
    calls = [start_gh(command, root) for command in commands]
    # Shared with the plugin check: one wait for all gh calls together.
    GH_DEADLINE = time.monotonic() + GH_TIMEOUT_SECONDS
    answers = []
    for command, call in zip(commands, calls):
        paginated = command[0] == 'api'
        answer = receive_gh_list(call, GH_DEADLINE, paginated=paginated)
        # Tried once more, within the same wait.
        if not answer['ok'] and time.monotonic() < GH_DEADLINE:
            answer = receive_gh_list(start_gh(command, root), GH_DEADLINE, paginated=paginated)
        answers.append(answer)
    issues, prs = answers
    for answer in answers:
        if not answer['ok']:
            return ['- Could not read GitHub ({}): check `gh auth status` and the network.'.format(answer['error'])]

    # Known only when the list is complete: a closed issue is then one that is not in it.
    if len(issues['items']) < 200:
        OPEN_ISSUES = [_number(issue) for issue in issues['items']]
    agy_waiting = []
    issue_labels = {}
    for issue in issues['items']:
        names = ps_compat.label_names(issue)
        lowered = _lowered(names)
        number = _number(issue)
        issue_labels[number] = names
        if 'backend:agy' in lowered and 'status:ready' in lowered:
            agy_waiting.append(number)
    # A backend:agy ticket runs only on agy: without an agy backend, the runner leaves it.
    if agy_waiting and test_agy_declared(root):
        agy_waiting = []

    # The same list as the tray (your_turn.py). Imported only here: it loads many modules.
    import your_turn
    # get_items may read more of GitHub (a finished prototype, the milestone epic) with no
    # timeout of its own: it runs under the same deadline as the lists.
    found = {}

    def work():
        try:
            found['items'] = your_turn.get_items(root, issues['items'], prs['items'])
        except Exception as error:
            found['error'] = str(error)

    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    worker.join(max(0.0, GH_DEADLINE - time.monotonic()))
    if 'items' not in found:
        return ['- Could not read GitHub ({}): check `gh auth status` and the network.'.format(
            ' '.join(found.get('error', 'no answer within {} s'.format(GH_TIMEOUT_SECONDS)).split())[:200])]
    items = found['items']
    lines = []
    total = your_turn.count_items(items)
    if total:
        lines.append('- Your turn: {} -> /tgma:present'.format(total))
    lines += [format_waiting(TURN_LABELS.get(item['kind'], item['kind']), item['numbers'],
                             '-> /tgma:present <n>' if item['kind'] == 'blocked' else '-> /tgma:' + item['skill'])
              for item in items]
    lines += [line for line in (format_waiting(
        'Waiting for an agy backend', agy_waiting,
        '-> labelled backend:agy: declare an agy backend in .tgma/config.json (docs/backends.md)'),) if line]
    lines += get_stuck_lines(root)
    if not lines:
        if clean_project.test_clean_project(root, list(issue_labels.values())):
            return ['- ' + clean_project.CLEAN_PROJECT_LINE]
        return ['- Nothing awaits you.']
    return lines


def start_phase_check(root):
    """For a project in phase define, starts looking for one merged PR. Returns the call for
    get_phase_line, or None."""
    try:
        if ps_compat.get_member(_config(root), 'phase') != 'define':
            return None
    except Exception:
        return None
    return start_gh(['pr', 'list', '--state', 'merged', '--limit', kit.GH_EXISTS_LIMIT, '--json', 'number'], root)


def get_phase_line(call):
    """A line when a project in phase define already has merged work, or None (also when
    GitHub cannot be read)."""
    if not receive_gh_list(call, GH_DEADLINE)['items']:
        return None
    return '- Phase is still define, but work is already merged -> /tgma:phase'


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


def get_runner_lines(root, compact=False):
    """The lines about the runner: what it does, or how to schedule it."""
    if kit.disabled_markers(kit.state_dir(root)):
        return ['- This project is disabled: its runner and tray are not started. To '
                're-enable it, run /tgma:onboard or register the runner again: {}'.format(get_register_command(root))]
    # registered, active and next (the OS timer or task), as project_registry reads them.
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
        if pause and pause['reason'] == 'drained':
            if compact:
                return ['- Runner: paused after draining.']
            return ['- Runner: paused itself after draining (its open PRs are done; the pause flag '
                    '.tgma/state/pause is set; resume it from the tray or delete the file)']
        if pause:
            if compact and pause['by'].lower() in ('', 'human'):
                details = pause_flag.format_pause_text(dict(pause, by=''))
                suffix = ' ({})'.format(details) if details else ''
                return ['- Runner: paused by the user{}.'.format(suffix)]
            who = pause_flag.format_pause_text(pause)
            if who:
                who += '; '
            return ['- Runner: paused ({}the pause flag .tgma/state/pause is set; resume it from '
                    'the tray or delete the file)'.format(who)]
        if pause_flag.get_drain_flag(os.path.join(state, 'drain')):
            return ['- Runner: draining (finishes its open PRs, starts nothing new, then pauses; '
                    'stop it from the settings window or delete .tgma/state/drain)']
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


def get_kit_line(root):
    """"- Kit repository: <owner>/<name>", where kit issues are tracked
    (kit.kit_issue_repository), or None."""
    try:
        repository = kit.kit_issue_repository(root)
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


def test_agy_declared(root):
    """True when the config declares a backend of kind agy (or cannot be read: no warning then)."""
    try:
        section = ps_compat.get_member(_config(root), 'backends')
    except Exception:
        return True
    if not isinstance(section, dict):
        return False
    return any(isinstance(value, dict) and str(value.get('kind', '')).lower() == 'agy' for value in section.values())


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
                '(shown once; see config/isolation.md in the plugin)').format(choice)
    except Exception:
        return None


def _read_input():
    """The hook input (a dict) that Claude Code or Antigravity gives on the standard input,
    or {} when there is none."""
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


def get_workflow_rules():
    """The kit's workflow rules, '' when they are empty or cannot be read. The file
    config/workflow-rules.md is their single source (not copied into CLAUDE.md). The model
    receives the index only. The remaining sections are read as needed."""
    try:
        rules = ps_compat.read_all_text(os.path.join(kit.PLUGIN_ROOT, 'config', 'workflow-rules.md'))
        # <kit> in the rules is the plugin folder, so that its commands run as written.
        return ps_compat.trim((rules or '').partition('<!-- on demand -->')[0]).replace('<kit>', kit.PLUGIN_ROOT)
    except Exception:
        return ''


def get_workspace_output(folder, print=False):
    """What a session started in a folder that holds tgma projects gets: their names and the
    workflow rules, with no summary, tray or gh call. None when it holds none."""
    try:
        projects = project_scope.project_scope(folder)
    except OSError:
        return None
    if not projects:
        return None
    line = ('tgma projects in this folder: {}. The rules below hold in each: run its commands from its own '
            'folder.'.format(', '.join(os.path.basename(path) for path in projects)))
    if print:
        return line
    line += (' There is no summary in this folder: for a workflow or kit gap, take the kit repository from '
             'a project\'s own session summary (`session_start.py --print --project-dir <project>`).')
    rules = get_workflow_rules()
    if not rules:
        line += ("\n- Warning: the kit's workflow rules (config/workflow-rules.md) could not be "
                 'read, so they are missing from this session.')
    output = {'hookEventName': 'SessionStart', 'additionalContext': '\n\n'.join([line, rules]).rstrip()}
    return {'hookSpecificOutput': output}


def is_antigravity_input(hook_input):
    """True for the input of an Antigravity SessionStart hook: its keys are camelCase
    (hookEventName, cwd, workspacePaths), while Claude Code always gives hook_event_name."""
    if not isinstance(hook_input, dict) or 'hook_event_name' in hook_input:
        return False
    event = hook_input.get('hookEventName')
    if event is not None:
        return event == 'SessionStart'
    return any(hook_input.get(key) for key in ('cwd', 'workspacePaths'))


def get_antigravity_folder(hook_input):
    """The absolute existing folder of an Antigravity session, or None. Never the current
    folder: Antigravity runs the hook in the plugin folder."""
    paths = hook_input.get('workspacePaths')
    for folder in [hook_input.get('cwd')] + (paths[:1] if isinstance(paths, list) else []):
        if isinstance(folder, str) and folder and os.path.isabs(folder) and os.path.isdir(folder):
            return folder
    return None


def session_start(project_dir=None, print=False):
    """The text that the hook prints: the JSON output for Claude Code or Antigravity, or with
    'print' the summary and the tray lines as plain text. When there is nothing to say (see
    get_output), None, or '{}' for Antigravity, which always expects JSON."""
    project_dir = project_dir or os.environ.get('CLAUDE_PROJECT_DIR')
    hook_input = None
    if not project_dir and not print:
        hook_input = _read_input()
        if is_antigravity_input(hook_input):
            folder = get_antigravity_folder(hook_input)
            output = get_output(folder, False, hook_input) if folder else None
            if not isinstance(output, dict) or 'hookSpecificOutput' not in output:
                return '{}'
            context = output['hookSpecificOutput']['additionalContext']
            # Antigravity refuses any other key.
            return kit.to_json({'injectSteps': [{'systemMessage': {'systemMessage': context}}]}, None)
    output = get_output(project_dir or os.getcwd(), print, hook_input)
    return output if output is None or print else kit.to_json(output, None)


def get_output(project_dir, print=False, hook_input=None):
    """The output for Claude Code as a dict, with 'print' the plain text, and None when there
    is nothing to say (outside a tgma project or a folder of them, and in an unattended
    session). 'hook_input' is read here when the caller did not."""
    global GH_DEADLINE, OPEN_ISSUES
    GH_DEADLINE = None
    OPEN_ISSUES = None
    if kit.getenv('UNATTENDED'):
        return None
    found = find_project_root(os.path.abspath(project_dir))
    if not found:
        return get_workspace_output(project_dir, print)
    root = project_scope.get_main_checkout(found)
    if kit.disabled_markers(kit.state_dir(root)):
        # Disable wins over startup, resume and compaction. No tray, network or model context.
        if print:
            return '\n'.join(get_runner_lines(root))
        return {'systemMessage': 'TGMA disabled. Run /tgma:onboard to enable it.'}
    plugin_check = start_plugin_check(root)
    phase_check = start_phase_check(root)

    # The tray first, so that a slow GitHub cannot delay it. A failure keeps the summary.
    # After a compaction the tray is left alone: the user may have quit it on purpose. A
    # disabled project has none.
    tray = []
    if hook_input is None:
        hook_input = _read_input()
    if ps_compat.to_text(hook_input.get('source')).lower() != 'compact':
        try:
            tray = start_tray.start_tray(root, print=print)
        except Exception as error:
            tray = ['Could not start the tray: {}'.format(error)]

    lines = ['tgma - your turn:'] + get_ticket_lines(root)
    # After get_ticket_lines, which sets the deadline.
    phase_line = get_phase_line(phase_check)
    if phase_line:
        lines.append(phase_line)
    lines += get_runner_lines(root, compact=not print)
    lines += process_plugins.get_lines(root, compact=not print)
    lines += [line for line in (get_kit_line(root), get_plugin_update_line(plugin_check),
                                get_isolation_line(root, not print)) if line]
    summary = '\n'.join(lines)

    if print:
        return '\n'.join([summary] + tray)
    rules = get_workflow_rules()
    if not rules:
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
    return {'systemMessage': summary, 'hookSpecificOutput': output}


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
