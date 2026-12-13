"""What the dashboard window shows, as plain data: no widget, no display.

dashboard.py draws what these functions return. Each one takes the document of
dashboard_data.py (or the answer of an action) and returns texts, rows, cards and button
states as dicts and lists, so that the tests check the content of the window without
opening one. The commands of the buttons that change something on GitHub or in the
configuration are built here too: present_action, triage_action and settings_edit, the
entry points shared with the skills.
"""
import kit

import datetime
import json
import os


ON_WINDOWS = os.name == 'nt'

REFRESH_SECONDS = 5  # the local data: files only
GITHUB_EVERY = 6  # the GitHub data: every sixth refresh, or at once after an action
LOG_DEFAULT_HEIGHT = 200
LOG_MIN_HEIGHT = 40
DEFAULT_SIZE = (620, 620)
MIN_SIZE = (360, 380)
CAPTURE_SIZE = (820, 760)

TABS = ('Agents', 'PRs', 'Tickets', 'Present', 'Triage', 'Notes', 'Settings')

STATE_COLORS = {
    'running': '#3caa3c',
    'idle': '#3282dc',
    'paused': '#dca01e',
    'quota wait': '#dc781e',
    'not registered': '#808080',
    'folder missing': '#c83232',
}
STATE_TIPS = {
    'running': 'An agent is working now.',
    'idle': 'The runner is registered and nothing is running.',
    'paused': 'The pause flag is set: the runner starts nothing.',
    'quota wait': 'The runner waits for the Claude quota to reset.',
    'not registered': 'No scheduled task or timer for this project: the runner never starts by itself.',
    'folder missing': 'The project folder or its .tgma/config.json is missing.',
}
AGENT_DOT_COLORS = {
    'working': '#3caa3c',
    'idle': '#3282dc',
    'paused': '#dc8c1e',
    'stopped': '#c83232',
    'never run': '#808080',
}
GRAY = '#808080'
GREEN_BADGE = ('#0e8a16', '#ffffff')
RED_BADGE = ('#b60205', '#ffffff')
AMBER_BADGE = ('#d97706', '#ffffff')

# The notes that --smoke and --capture-dir show, so that a picture never holds a real note.
SAMPLE_NOTES = [
    {'id': 'sample02', 'createdAt': '2026-12-09T21:40:00Z', 'text': 'The jump feels floaty.\nCan the fall be faster?'},
    {'id': 'sample01', 'createdAt': '2026-12-09T20:15:00Z', 'text': 'Add a pause menu.'},
]

# The colours of the window, for the light and the dark theme of the system.
PALETTES = {
    'light': {'back': '#f3f3f3', 'panel': '#ffffff', 'fore': '#202020', 'muted': '#606060', 'link': '#005ab4',
              'border': '#c8c8c8', 'select': '#cfe3fa', 'button': '#e6e6e6', 'tipBack': '#ffffe1', 'tipFore': '#202020'},
    'dark': {'back': '#202020', 'panel': '#2d2d2d', 'fore': '#ebebeb', 'muted': '#a0a0a0', 'link': '#6eaaff',
             'border': '#505050', 'select': '#234a70', 'button': '#3a3a3a', 'tipBack': '#3a3a3a', 'tipFore': '#ebebeb'},
}


def _text(value):
    return '' if value is None else str(value)


def _list(value):
    return value if isinstance(value, list) else []


def _dict(value):
    return value if isinstance(value, dict) else {}


# ---------------------------------------------------------------- small texts

def project_name(project_dir):
    return _text(project_dir).rstrip('\\/').replace('\\', '/').rsplit('/', 1)[-1] or 'tgma'


def window_title(project_dir):
    return 'The Game Making Agent : {}'.format(project_name(project_dir))


def note_time(created_at):
    """The creation time of a note (UTC, ISO 8601) in local time, 'YYYY-MM-DD HH:MM'."""
    try:
        moment = datetime.datetime.strptime(created_at, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=datetime.timezone.utc)
        return moment.astimezone().strftime('%Y-%m-%d %H:%M')
    except (TypeError, ValueError):
        return _text(created_at)


def failed_doc(error):
    """The answer of an action that could not run or print JSON."""
    return {'ok': False, 'message': 'The action failed: {}'.format(error), 'errors': [str(error)]}


def format_seconds(seconds):
    if seconds is None:
        return ''
    seconds = max(0, int(seconds))
    if seconds >= 3600:
        return '%dh %02dm' % (seconds // 3600, seconds % 3600 // 60)
    return '%dm %02ds' % (seconds // 60, seconds % 60)


def badge_colors(hex_color):
    """(background, text colour) of a label badge with a readable contrast, or (None, None)
    when the label has no colour."""
    if not isinstance(hex_color, str) or len(hex_color) != 7 or not hex_color.startswith('#'):
        return None, None
    try:
        red, green, blue = int(hex_color[1:3], 16), int(hex_color[3:5], 16), int(hex_color[5:7], 16)
    except ValueError:
        return None, None
    luminance = (0.299 * red + 0.587 * green + 0.114 * blue) / 255.0
    return hex_color, ('#111111' if luminance > 0.6 else '#ffffff')


def ellipsize(text, width, measure):
    """'text' cut with '...' so that measure(text) fits in 'width' pixels."""
    text = _text(text)
    if measure(text) <= width:
        return text
    low, high = 0, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        if measure(text[:middle].rstrip() + '...') <= width:
            low = middle
        else:
            high = middle - 1
    return text[:low].rstrip() + '...' if low else ''


def capture_name(tab_label):
    """The file name of the picture of one tab: 'PRs (1 to present / 2 open)' gives
    'dashboard-prs.png'."""
    return 'dashboard-{}.png'.format(_text(tab_label).split(' (')[0].strip().lower())


# ---------------------------------------------------------------- window place

def config_dir():
    """The folder of the user's tgma files: the place and size of the windows, and the files
    that keep one window per project."""
    if ON_WINDOWS:
        base = os.environ.get('APPDATA') or os.path.join(os.path.expanduser('~'), 'AppData', 'Roaming')
    else:
        base = os.environ.get('XDG_CONFIG_HOME') or os.path.join(os.path.expanduser('~'), '.config')
    # The folder under the kit's old name while only that one exists.
    return os.path.join(base, kit.folder_name(base, ''))


def settings_path():
    return os.path.join(config_dir(), 'dashboard.json')


def read_window_settings():
    value = kit.read_json(settings_path(), default=None)
    return value if isinstance(value, dict) else {}


def window_geometry(saved, project_dir):
    """Where the window of a project opens: {width, height, logHeight} and, when they were
    saved, x and y."""
    windows = saved.get('windows') if isinstance(saved.get('windows'), dict) else {}
    place = windows.get(project_dir) if isinstance(windows.get(project_dir), dict) else saved

    def number(name, default):
        value = place.get(name)
        return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else default

    geometry = {'width': max(MIN_SIZE[0], number('width', DEFAULT_SIZE[0])),
                'height': max(MIN_SIZE[1], number('height', DEFAULT_SIZE[1])),
                'logHeight': LOG_DEFAULT_HEIGHT}
    if number('logHeight', 0) > LOG_MIN_HEIGHT:
        geometry['logHeight'] = number('logHeight', 0)
    if number('x', None) is not None and number('y', None) is not None:
        geometry['x'], geometry['y'] = number('x', 0), number('y', 0)
    return geometry


def with_window_geometry(saved, project_dir, x, y, width, height, log_height):
    """The settings with the place of one project's window replaced."""
    saved = dict(saved)
    windows = dict(saved['windows']) if isinstance(saved.get('windows'), dict) else {}
    windows[project_dir] = {'x': int(x), 'y': int(y), 'width': int(width), 'height': int(height),
                            'logHeight': int(log_height)}
    saved['windows'] = windows
    return saved


# ---------------------------------------------------------------- agents tab

def current_project(doc):
    """The row of the project that the window shows, or None."""
    for project in _list(doc.get('projects')):
        if isinstance(project, dict) and project.get('path') == doc.get('selected'):
            return project
    return None


def chip_tip(project):
    tip = '{}: {} Last run: {}. Next run: {}.'.format(
        project.get('name'), STATE_TIPS.get(project.get('state'), ''),
        '{} ({})'.format(project['lastRun'], project.get('lastOutcome')) if project.get('lastRun') else 'never',
        project.get('next') or 'none planned')
    if project.get('pauseText'):
        tip += ' Paused {}.'.format(project['pauseText'])
    return tip


def header(doc):
    """The top of the Agents tab: the state badge, the line about the runs and the state of
    the Pause and Run now buttons. None when the document does not hold the project."""
    project = current_project(doc)
    if not project:
        return None
    paused = bool(project.get('paused'))
    return {
        'runInfo': 'Last run: {}   Next run: {}'.format(
            '{} - {}'.format(project['lastRun'], project.get('lastOutcome')) if project.get('lastRun') else 'never',
            project.get('next') or 'none planned'),
        'pauseAction': 'resume' if paused else 'pause',
        'pauseLabel': 'Resume' if paused else 'Pause',
        'runEnabled': bool(project.get('registered')),
        'state': _text(project.get('state')),
        'stateColor': STATE_COLORS.get(project.get('state'), GRAY),
        'stateTip': chip_tip(project),
    }


def agent_detail(agent):
    """The phase and last tool of a working agent, else what it says it does."""
    if agent.get('phase'):
        return '{} - {}'.format(agent['phase'], agent.get('lastTool') or '')
    if agent.get('lastTool'):
        return '{} ({})'.format(agent.get('activity') or '', agent['lastTool'])
    return agent.get('activity') or ''


def agent_row(agent):
    state = _text(agent.get('state'))
    state_text = state
    if agent.get('queueState') == 'next' and state != 'working':
        state_text = '{} (next)'.format(state)
    # The Run now button of a periodic agent. It is off while the agent works: the end of
    # that run would clear a request made during it.
    run_now = None
    if agent.get('requested') is not None:
        run_now = {'text': 'Run now', 'enabled': state != 'working'}
        if agent['requested'] and state != 'working':
            state_text = '{} (requested)'.format(state)
            run_now = {'text': 'Requested', 'enabled': False}
    progress = None
    if state == 'working' and agent.get('turns') is not None and agent.get('maxTurns'):
        progress = {'fraction': min(1.0, agent['turns'] / float(agent['maxTurns'])),
                    'text': '{}/{}  {}'.format(agent['turns'], agent['maxTurns'],
                                               format_seconds(agent.get('elapsedSeconds')))}
    detail = agent_detail(agent) or (agent.get('queueReason') or '')
    schedule = agent.get('scheduleText') or ''
    last = agent.get('lastRunText') or ''
    tip = ['{}: {}'.format(agent.get('role'), state_text)]
    if agent.get('queueReason'):
        tip.append(agent['queueReason'])
    elif detail:
        tip.append(detail)
    if schedule:
        tip.append(schedule)
    tip.append(last)
    linked = bool(agent.get('ticket') and agent.get('ticketUrl'))
    return {
        'role': _text(agent.get('role')),
        'dotColor': AGENT_DOT_COLORS.get(state, GRAY),
        'stateText': state_text,
        'runNow': run_now,
        'ticketText': '#{}'.format(agent['ticket']) if linked else '',
        'ticketUrl': agent['ticketUrl'] if linked else '',
        'progress': progress,
        'detail': detail,
        'detailTip': agent.get('queueReason') or detail,
        'schedule': schedule,
        'lastText': last,
        'lastLog': agent.get('lastRunLog') or '',
        'lastTip': agent.get('lastRunTip') or '',
        'tooltip': '\n'.join(tip),
    }


def agent_rows(doc):
    return [agent_row(agent) for agent in _list(doc.get('agents')) if isinstance(agent, dict)]


def log_text(doc):
    return '\n'.join(_text(line) for line in _list(doc.get('log')))


def github_age_text(seconds):
    """How old the GitHub data is. None: never fetched."""
    if seconds is None:
        return 'GitHub: not fetched yet'
    seconds = int(seconds)
    return 'GitHub: {} ago'.format('%d s' % seconds if seconds < 60 else '%d min' % (seconds // 60))


def github_error(doc):
    """The line that says GitHub could not be read, or '' when it was."""
    github = doc.get('github')
    if doc.get('yourTurn') or not isinstance(github, dict) or github.get('ok'):
        return ''
    return 'GitHub is not reachable: {}'.format(' '.join(_text(github.get('error')).split()))


def run_log_allowed(project_dir, path):
    """True for the log of a run: a .json file inside the project's .tgma/state/logs. The
    link of the last run opens nothing else."""
    if not path or not _text(path).lower().endswith('.json') or not os.path.isfile(path):
        return False
    logs = os.path.realpath(kit.project_path(project_dir, 'state', 'logs'))
    target = os.path.realpath(path)
    return os.path.normcase(target).startswith(os.path.normcase(logs + os.sep))


def is_web_url(url):
    return _text(url).lower().startswith(('http://', 'https://'))


# ---------------------------------------------------------------- lists

PR_COLUMNS = ('#', 'Title', 'Your turn', 'Type', 'Priority', 'Merge', 'Floor')
TICKET_COLUMNS = ('#', 'Title', 'Status', 'Type', 'Priority', 'Merge', 'Floor', 'Milestone')
TICKET_SECTIONS = (('triage', 'To triage', False), ('queue', 'Runner queue', False), ('frozen', 'Frozen', True))


def _cell(text, colors=(None, None)):
    return {'text': _text(text), 'bg': colors[0], 'fg': colors[1]}


def _label_cells(item, label_colors):
    return [_cell(item.get(name) or '', badge_colors(label_colors.get('{}:{}'.format(name, item.get(name) or ''))))
            for name in ('type', 'priority', 'merge', 'floor')]


def pr_rows(doc):
    """One row per open pull request: its cells in the order of PR_COLUMNS, its address
    and the text of its tooltip."""
    label_colors = _dict(doc.get('labelColors'))
    rows = []
    for pr in _list(doc.get('prs')):
        reason = pr.get('reason') or ('to present' if pr.get('toPresent') else '')
        turn = GREEN_BADGE if pr.get('toPresent') else RED_BADGE if reason == 'blocked' else (None, None)
        tip = [_text(pr.get('title'))]
        if pr.get('ticket'):
            tip.append('Ticket: #{} ({})'.format(pr['ticket'], reason))
        else:
            tip.append('Status: {}'.format(reason))
        if pr.get('labels'):
            tip.append('Labels: ' + ', '.join(_text(label) for label in pr['labels']))
        presentation = pr.get('presentation')
        tip.append('Summary: ' + (' '.join(_text(line) for line in _list(presentation.get('summary')))
                                  if isinstance(presentation, dict) and presentation else 'no summary'))
        rows.append({
            'number': pr.get('number'),
            'cells': [_cell('#{}'.format(pr.get('number'))), _cell(pr.get('title')), _cell(reason, turn)]
                     + _label_cells(pr, label_colors),
            'url': _text(pr.get('url')),
            'tooltip': '\n'.join(tip),
        })
    return rows


def pr_counts(doc):
    prs = _list(doc.get('prs'))
    return sum(1 for pr in prs if pr.get('toPresent')), len(prs)


def pr_summary(doc):
    return 'To present: %d  •  Open: %d' % pr_counts(doc)


def ticket_row(ticket, label_colors):
    status = ticket.get('status') or ''
    if ticket.get('blockedCause'):
        state = _cell('blocked: ' + _text(ticket['blockedCause']), RED_BADGE)
    elif ticket.get('waitingText'):
        state = _cell(ticket['waitingText'], AMBER_BADGE)
    else:
        state = _cell(status.replace('status:', ''), badge_colors(label_colors.get(status)))
    tip = [_text(ticket.get('title'))]
    if ticket.get('milestone'):
        tip.append('Milestone: ' + _text(ticket['milestone']))
    if ticket.get('dependsOn'):
        tip.append('Depends on: ' + ', '.join('#{}'.format(number) for number in ticket['dependsOn']))
    if ticket.get('createdAt'):
        tip.append('Created: ' + _text(ticket['createdAt'])[:10])
    if ticket.get('blockedDetail'):
        tip.append('Blocked: ' + _text(ticket['blockedDetail']))
    if ticket.get('labels'):
        tip.append('Labels: ' + ', '.join(_text(label) for label in ticket['labels']))
    return {
        'number': ticket.get('number'),
        'cells': [_cell('#{}'.format(ticket.get('number'))), _cell(ticket.get('title')), state]
                 + _label_cells(ticket, label_colors) + [_cell(ticket.get('milestone') or '')],
        'url': _text(ticket.get('url')),
        'tooltip': '\n'.join(tip),
        'status': status,
        'blocked': 'blocked' in state['text'],
    }


def ticket_sections(doc):
    """The three lists of the Tickets tab: [{key, title, collapsible, rows}]."""
    label_colors = _dict(doc.get('labelColors'))
    grouped = {key: [] for key, _title, _collapsible in TICKET_SECTIONS}
    for ticket in _list(doc.get('tickets')):
        section = ticket.get('section')
        grouped[section if section in grouped else 'queue'].append(ticket_row(ticket, label_colors))
    return [{'key': key, 'title': '{} ({})'.format(title, len(grouped[key])), 'collapsible': collapsible,
             'rows': grouped[key]} for key, title, collapsible in TICKET_SECTIONS]


def ticket_summary(sections):
    counts = {section['key']: len(section['rows']) for section in sections}
    return 'To triage: %d  •  Runner queue: %d  •  Frozen: %d' % (
        counts.get('triage', 0), counts.get('queue', 0), counts.get('frozen', 0))


def tab_labels(doc):
    """The labels of the tabs that count something, once GitHub was read: {tab: label}."""
    if not doc.get('yourTurn'):
        return {}
    to_present, opened = pr_counts(doc)
    tickets = len(_list(doc.get('tickets')))
    blocked = _dict(doc.get('yourTurn')).get('blocked') or 0
    return {
        'PRs': 'PRs (%d to present / %d open)' % (to_present, opened),
        'Tickets': 'Tickets (%d, %d blocked)' % (tickets, blocked) if blocked else 'Tickets (%d)' % tickets,
        'Present': 'Present (%d)' % len(_list(doc.get('present'))),
        'Triage': 'Triage (%d)' % len(_list(doc.get('triage'))),
    }


def set_ready_refusal(row):
    """Why 'Set ready' does nothing for the selected ticket row, or '' when it may run."""
    if not row:
        return 'Select a blocked ticket first.'
    if not row.get('blocked'):
        return 'Only a blocked ticket can be set ready.'
    return ''


def set_ready_question(row):
    return 'Move ticket #{} back to status:ready?'.format(row['number'])


# ---------------------------------------------------------------- present tab

PRESENT_BUTTONS = (
    ('Accept', 'accept', 'Merge the PR once CI is green (the runner merges it when CI is still running). '
                         'A PR with sensitive changes or deleted tests needs a second confirmation.'),
    ('Iterate', 'iterate', 'Open a text box for feedback, then send the PR back to the implementer (status:ready).'),
    ('Restart', 'restart', 'Close this PR and implement the ticket again from scratch; asks what went wrong.'),
    ('Refuse', 'refuse', 'Close the PR and the ticket as not planned; asks for the reason.'),
)
OPEN_BUTTON = {'text': 'Open on GitHub', 'action': 'open', 'tip': 'Open the pull request in the browser.'}
PRESENT_HINTS = {
    'iterate': 'Feedback for the implementer, then click Iterate again.',
    'restart': 'What went wrong, then click Restart again.',
    'refuse': 'The reason, then click Refuse again.',
}
NO_PRESENT = 'No pull request waits for you.'


def present_signature(doc):
    """What makes the cards of the Present tab change. They are rebuilt only then, so that
    a typed text is never lost."""
    return [(card.get('number'), card.get('head'), _dict(card.get('ci')).get('state'), card.get('mergeable'),
             _dict(card.get('reviewer')).get('verdict')) for card in _list(doc.get('present'))]


def _line(text, tip, dim=False):
    return {'text': _text(text), 'tip': tip, 'dim': dim}


def present_card(card):
    """One pull request that waits for the human: links, lines of text, the block about
    sensitive files, the text box and the buttons."""
    model = {'number': card.get('number'), 'head': card.get('head') or '', 'url': _text(card.get('url')),
             'untrusted': bool(card.get('untrusted')), 'links': [], 'lines': [], 'sensitive': None,
             'hint': '', 'text': '', 'buttons': [dict(OPEN_BUTTON)]}
    if model['untrusted']:
        model['lines'].append(_line(
            'PR #{} by {}: untrusted author, review it by hand.'.format(card.get('number'), card.get('author')),
            'Not a tgma/issue-<n> branch and its author is not an owner, member or collaborator.'))
        return model
    model['links'].append({'text': 'PR #{} {}'.format(card.get('number'), card.get('title')), 'url': model['url'],
                           'tip': 'The pull request. Click to open it on GitHub.'})
    if card.get('ticketUrl'):
        model['links'].append({'text': 'Issue #{}'.format(card.get('ticket')), 'url': card['ticketUrl'],
                               'tip': 'The ticket of this pull request. Click to open it on GitHub.'})
    model['lines'].append(_line(
        '{}   lane: {} ({})'.format(card.get('type') or 'no type', card.get('lane'), card.get('laneReason')),
        'The type of the ticket, its merge lane, and why the auto lane did not merge this PR.', True))
    ci = _dict(card.get('ci'))
    conflict = card.get('mergeable') == 'CONFLICTING'
    merge_text = ('CONFLICTS with {}'.format(card.get('base')) if conflict
                  else 'mergeable' if card.get('mergeable') == 'MERGEABLE' else 'mergeable: unknown')
    failed = ' ({})'.format(', '.join(_text(name) for name in ci['failed'])) if ci.get('failed') else ''
    model['lines'].append(_line(
        'tgma/test: {}   CI: {}{}   {}'.format(ci.get('tgmaTest'), ci.get('state'), failed, merge_text),
        'The runner status tgma/test, the other checks, and whether the PR merges cleanly into its base branch.'))
    reviewer = _dict(card.get('reviewer'))
    verdict = 'Reviewer: ' + (reviewer.get('verdict') or 'no verdict')
    if reviewer.get('verdict') and not reviewer.get('current', True):
        verdict += ' (about an older version)'
    for remark in _list(reviewer.get('remarks')):
        verdict += '\n  - ' + _text(remark)
    model['lines'].append(_line(verdict, 'The verdict of the reviewer agent and its remarks (data written by the runner).'))
    presentation = card.get('presentation')
    if isinstance(presentation, dict) and presentation:
        model['lines'].append(_line('\n'.join(_text(line) for line in _list(presentation.get('summary'))),
                                    'The summary the runner stored for this PR.'))
        for name, gauge in _dict(presentation.get('gauges')).items():
            gauge = _dict(gauge)
            try:
                value = max(0, min(5, int(gauge.get('value') or 0)))
            except (TypeError, ValueError):
                value = 0
            model['lines'].append(_line(
                '{}: {}{} {}'.format(name, '■' * value, '□' * (5 - value), gauge.get('reason') or ''),
                'A gauge from 1 to 5 written by the runner.', True))
    else:
        model['lines'].append(_line('No summary stored for this version.',
                                    'The runner stores a summary per head; none matches this one.', True))
    sensitive = _list(card.get('sensitive'))
    if sensitive:
        model['sensitive'] = {
            'text': 'CHANGES WHAT RUNS ON YOUR PC:' + ''.join(
                '\n  {}: {}'.format(_dict(item).get('path'), _dict(item).get('change')) for item in sensitive),
            'tip': 'Sensitive files of this PR and what they change. Accept asks you to confirm them.',
            'button': 'Show the diff of hooks, permission rules and workflows',
            'buttonTip': 'Load the exact change of the hooks, permission rules and workflows of this PR.',
        }
    if conflict:
        model['hint'] = ("This PR conflicts with {}: Iterate is proposed with 'merge the base branch' as "
                         'feedback.').format(card.get('base'))
        model['text'] = ('Merge the current {} branch into this branch (never rebase or force push), '
                         'resolve the conflict and check the tests.').format(card.get('base'))
    model['buttons'] = [{'text': text, 'action': action, 'tip': tip} for text, action, tip in PRESENT_BUTTONS]
    model['buttons'].append(dict(OPEN_BUTTON))
    return model


def present_cards(doc):
    return [present_card(card) for card in _list(doc.get('present')) if isinstance(card, dict)]


def present_click(action, box_open, asked):
    """What a click on a Present button does: 'ask' opens the text box (the first click on
    Iterate, Restart or Refuse), 'send' runs the action."""
    if action in PRESENT_HINTS and (not box_open or asked != action):
        return 'ask'
    return 'send'


def sensitive_question(number, answer):
    """The second confirmation of Accept: (title, text, files to confirm)."""
    files = [_text(name) for name in _list(answer.get('files'))]
    return ('PR #{} {}'.format(number, answer.get('reason')),
            '\n'.join(files) + '\n\nAccept these changes too?', ','.join(files))


def sensitive_diff_text(answer):
    shown = ['===== {} =====\n{}'.format(item.get('path'), item.get('diff'))
             for item in _list(answer.get('files')) if isinstance(item, dict) and item.get('diff')]
    return '\n\n'.join(shown) or 'No hook, permission rule or workflow changed.'


def present_reloads(answer):
    """True when the cards are to be read again: the action worked, or the PR moved."""
    return bool(answer.get('ok') or answer.get('stale'))


# ---------------------------------------------------------------- triage tab

ALL_TYPES = 'all types'
TRIAGE_BUTTONS = (
    ('Accept', 'accept', 'Accept the ticket: it goes to the work queue and triage splits it.'),
    ('Discuss', 'discuss', 'Post the text above as a question on the ticket and set status:discuss.'),
    ('Later', 'later', 'Keep the ticket for later (status:icebox).'),
    ('Refuse', 'refuse', 'Close the ticket as not planned, with the text above as the reason.'),
)
TRIAGE_PICKERS = (
    ('priority', ('high', 'normal', 'low'), 'Set the priority label of the ticket.'),
    ('lane', ('auto', 'present'), 'Override the merge lane (merge:auto or merge:present).'),
)


def lane_counts(cards):
    auto = sum(1 for card in cards if card.get('lane') == 'auto')
    return auto, len(cards) - auto


def triage_types(doc):
    return [ALL_TYPES] + sorted({card['type'] for card in _list(doc.get('triage')) if card.get('type')})


def triage_signature(doc, chosen):
    return ([(card.get('number'), card.get('title'), card.get('status'), card.get('priority'), card.get('lane'),
              card.get('type')) for card in _list(doc.get('triage'))], chosen)


def triage_card(card):
    note = ''
    if card.get('dependsOn'):
        note = 'Open dependencies: ' + ', '.join('#{}'.format(number) for number in card['dependsOn'])
    if card.get('toSplit'):
        note = ('Accepted: will be split by triage. ' + note).strip()
    decide = not card.get('toSplit')
    return {
        'number': card.get('number'),
        'url': _text(card.get('url')),
        'title': '#{} {}'.format(card.get('number'), card.get('title')),
        'titleTip': 'The ticket. Click to open it on GitHub.',
        'meta': '{}{}   {}   {}   lane: {}'.format(
            card.get('author') or '', '' if card.get('trusted') else ' (UNTRUSTED author)',
            card.get('type') or 'no type', card.get('priority') or 'no priority', card.get('lane')),
        'metaTip': 'Author, type, priority and merge lane ({}).'.format(card.get('laneReason')),
        'bodyHead': card.get('bodyHead') or '',
        'body': card.get('body') or card.get('bodyHead') or '',
        'bodyMore': bool(card.get('bodyMore')),
        'note': note,
        'noteTip': 'The open tickets this one depends on, and whether it waits for the triage split.',
        'decide': decide,
        'buttons': [{'text': text, 'action': action, 'tip': tip} for text, action, tip in TRIAGE_BUTTONS] if decide else [],
        'pickers': [{'name': name, 'label': name + '...', 'choices': list(choices), 'tip': tip}
                    for name, choices, tip in TRIAGE_PICKERS] if decide else [],
    }


def triage_view(doc, chosen=ALL_TYPES):
    """The Triage tab: the choices of the type filter, the one that applies, the count per
    merge lane and the cards of the tickets that the filter keeps."""
    cards = [card for card in _list(doc.get('triage')) if isinstance(card, dict)]
    types = triage_types(doc)
    if chosen not in types:
        chosen = ALL_TYPES
    return {
        'types': types,
        'chosen': chosen,
        'counts': 'Lane auto: %d   Lane present: %d' % lane_counts(cards),
        'cards': [triage_card(card) for card in cards if chosen == ALL_TYPES or card.get('type') == chosen],
    }


def triage_text(action, text):
    """The text sent with a triage button: only Discuss and Refuse use the text box."""
    return _text(text).strip() if action in ('discuss', 'refuse') else ''


# ---------------------------------------------------------------- notes tab

NO_NOTES = 'No note waits for the designer.'


def note_rows(notes):
    return [{'id': _text(note.get('id')), 'time': note_time(note.get('createdAt')), 'text': note.get('text') or ''}
            for note in _list(notes) if isinstance(note, dict)]


def note_error(answer):
    return 'The note was not saved: {}'.format('; '.join(_text(e) for e in _list(answer.get('errors')) or ['unknown error']))


# ---------------------------------------------------------------- settings tab

PLANS = (('pro', 'Pro'), ('max5', 'Max 5x'), ('max20', 'Max 20x'), ('other', 'Other'))
BASIC_SETTINGS = ('pauseWhenUserActiveMinutes', 'window', 'autoMerge.fixes', 'autoMerge.featureChanges',
                  'autoMerge.newFeatures')
SETTING_GROUPS = ('Runner', 'Roles', 'Triggers', 'Merge lanes', 'Toolchain (read-only)')


def settings_group(key):
    """The group of an advanced setting."""
    if key.startswith('roles.'):
        return 'Roles'
    if key.startswith('triggers.'):
        return 'Triggers'
    if key.startswith('autoMerge.'):
        return 'Merge lanes'
    if key.startswith('toolchain.'):
        return 'Toolchain (read-only)'
    return 'Runner'


def settings_tooltip(setting):
    allowed = setting.get('allowed')
    if isinstance(allowed, dict):
        allowed_text = ', '.join('{} {}'.format(name, allowed[name]) for name in ('min', 'max') if name in allowed)
    elif isinstance(allowed, list):
        allowed_text = ', '.join(str(value) for value in allowed)
    else:
        allowed_text = 'any {}'.format(setting.get('type'))
    text = '{}\nDefault: {}\nAllowed: {}'.format(setting.get('description'), json.dumps(setting.get('default')),
                                               allowed_text)
    if setting.get('restart'):
        text += '\nNeeds a runner restart.'
    return text


def editor_text(row, value):
    """A value as the editor of a settings row shows it: a boolean for a switch, else text."""
    kind = row['editor']
    if kind == 'switch':
        return bool(value)
    if kind == 'choice':
        return str(value) if value is not None and str(value) in row['choices'] else ''
    if kind == 'number':
        if value is None:
            return ''
        return str(int(value)) if row['type'] == 'integer' or float(value) == int(value) else str(value)
    if kind == 'text':
        return '' if value is None else str(value)
    return json.dumps(value)


def editor_value(row, shown):
    """The value that the editor of a settings row holds. ValueError says what is wrong."""
    kind = row['editor']
    if kind == 'switch':
        return bool(shown)
    text = _text(shown)
    if kind in ('choice', 'text'):
        return text or None
    if kind == 'number':
        if not text.strip():
            return None
        try:
            return int(text.strip()) if row['type'] == 'integer' else float(text.strip())
        except ValueError:
            raise ValueError('{} is not a number.'.format(row['key']))
    try:
        return json.loads(text or 'null')
    except ValueError:
        raise ValueError('{} is not valid JSON.'.format(row['key']))


def settings_row(setting, advanced=False):
    """One setting: its label, its tooltip, the kind of editor and what it shows."""
    key, kind, allowed = setting['key'], setting.get('type'), setting.get('allowed')
    label = key + (' *' if setting.get('modified') else '') + (' (restart)' if setting.get('restart') else '')
    row = {'key': key, 'type': kind, 'label': label, 'bold': bool(setting.get('modified')),
           'tooltip': settings_tooltip(setting), 'value': setting.get('value'), 'default': setting.get('default'),
           'isSet': bool(setting.get('isSet')), 'readOnly': bool(setting.get('readOnly')), 'choices': [],
           'defaultText': 'default: {}'.format(json.dumps(setting.get('default'))) if advanced else '',
           'resetTip': 'Puts the default back: {}'.format(json.dumps(setting.get('default')))}
    if kind == 'boolean':
        row['editor'] = 'switch'
    elif isinstance(allowed, list) and kind == 'string':
        row['editor'] = 'choice'
        row['choices'] = [str(item) for item in allowed] + ['']
        if row['value'] is not None and str(row['value']) not in row['choices']:
            # A stored value outside the list stays shown: Save must not remove it unasked.
            row['choices'].insert(-1, str(row['value']))
    elif kind in ('integer', 'number'):
        row['editor'] = 'number'
        limits = allowed if isinstance(allowed, dict) else {}
        row['min'], row['max'] = limits.get('min', -1e9), limits.get('max', 1e9)
        row['step'] = 1 if kind == 'integer' else 0.5
    elif kind == 'string':
        row['editor'] = 'text'
    else:
        row['editor'] = 'json'
    row['shown'] = editor_text(row, row['value'])
    return row


def settings_view(data):
    """The Settings tab: {ok, status, note, plan, plans, planTip, basic, groups}. 'basic'
    holds rows, 'groups' holds {title, rows}. A setting of 'basic' is also in its group."""
    if not data.get('ok'):
        return {'ok': False, 'note': '', 'plan': '', 'plans': list(PLANS), 'planTip': '', 'basic': [], 'groups': [],
                'status': 'Could not read the settings: {}'.format('; '.join(_text(e) for e in _list(data.get('errors'))))}
    settings = [setting for setting in _list(data.get('settings')) if isinstance(setting, dict)]
    by_key = {setting['key']: setting for setting in settings}
    plan = by_key['claudePlan'].get('value') if 'claudePlan' in by_key else data.get('plan')
    groups = {}
    for setting in settings:
        groups.setdefault(settings_group(setting['key']), []).append(settings_row(setting, advanced=True))
    return {
        'ok': True,
        'status': '',
        'note': data.get('note') or '',
        'plan': 'max5' if plan == 'max' else _text(plan),
        'plans': list(PLANS),
        'planTip': by_key['claudePlan'].get('description') if 'claudePlan' in by_key else 'Your Claude plan.',
        'basic': [settings_row(by_key[key]) for key in BASIC_SETTINGS if key in by_key],
        'groups': [{'title': '{} ({})'.format(name, len(groups[name])), 'rows': groups[name]}
                   for name in SETTING_GROUPS if name in groups],
    }


def collect_settings_changes(entries, reset=()):
    """The keys whose editor differs from the loaded value, or that were reset: {key:
    value}, None for a key to remove. 'entries' holds (row, what its editor shows) for
    every row of the tab. ValueError names the editor that holds no valid value."""
    by_key = {}
    for row, shown in entries:
        by_key.setdefault(row['key'], []).append((row, shown))
    changes = {}
    for key, items in by_key.items():
        setting = items[0][0]
        if setting['readOnly']:
            continue
        for row, shown in items:
            now = editor_value(row, shown)
            if now != setting['value'] and not (key in reset and now == setting['default']):
                changes[key] = now
        if key in reset and key not in changes and setting['isSet']:
            changes[key] = None
    return changes


def plan_question(preview):
    """What 'Apply plan...' asks: {ok, error, title, text, hand, keepTitle, keepText}."""
    if not preview.get('ok'):
        return {'ok': False, 'error': 'Preview failed: {}'.format('; '.join(_text(e) for e in _list(preview.get('errors'))))}
    lines = ['{}: model {}, effort {}, runs every {} merged PRs'.format(
        agent.get('agent'), agent.get('model'), agent.get('effort'), agent.get('mergedPrs'))
        for agent in _list(preview.get('agents'))]
    changed = [change for change in _list(preview.get('changes')) if change.get('from') != change.get('to')]
    lines += ['', '{} setting(s) change.'.format(len(changed))]
    if any(change.get('restart') for change in changed):
        lines.append('A runner restart is needed.')
    hand = [change.get('key') for change in _list(preview.get('changes')) if change.get('handModified')]
    return {'ok': True, 'error': '', 'title': 'Apply the {} plan?'.format(preview.get('plan')),
            'text': '\n'.join(lines), 'hand': hand, 'keepTitle': 'Keep your own values?',
            'keepText': 'Changed by hand: {}.\n\nYes keeps them, No replaces them with the plan.'.format(', '.join(hand))}


def lint_question(answer):
    """The findings of the config lint to confirm before a save, or '' when it has none."""
    if answer.get('ok') and not answer.get('written') and answer.get('findings'):
        return '\n'.join(_text(line) for line in answer['findings']) + '\n\nSave anyway?'
    return ''


def save_result(answer):
    """(saved, the status line) after a write of the settings."""
    if not answer.get('ok') or not answer.get('written'):
        return False, 'Not saved: {}'.format('; '.join(_text(e) for e in _list(answer.get('errors')) or ['nothing written']))
    return True, 'Saved locally.' + (' A runner restart is needed for some of these.' if answer.get('restart') else '')


def ticket_result(answer):
    return answer.get('message') or '; '.join(_text(e) for e in _list(answer.get('errors')))


# ---------------------------------------------------------------- commands of the buttons

def present_command(project_dir, pr, head, action, text='', confirm=''):
    """One Present button: present_action, shared with the review skill."""
    command = kit.script_command('present_action', '--project-dir', project_dir, '--pr', pr, '--head=' + _text(head),
                                 '--action', action)
    if text:
        command.append('--text=' + text)
    if confirm:
        command.append('--confirm-sensitive=' + confirm)
    return command


def triage_command(project_dir, number, action, text='', value=''):
    """One Triage button: triage_action, shared with the triage skill."""
    command = kit.script_command('triage_action', '--project-dir', project_dir, '--number', number, '--action', action)
    if text:
        command.append('--text=' + text)
    if value:
        command.append('--value=' + value)
    return command


def settings_command(project_dir, action, plan='', changes=None, keep_modified=False, accept=False):
    """The Settings tab: settings_edit reads, checks and writes .tgma/config.json."""
    command = kit.script_command('settings_edit', '--project-dir', project_dir, '--action', action)
    if plan:
        command += ['--plan', plan]
    if changes:
        command.append('--changes=' + json.dumps(changes))
    if keep_modified:
        command.append('--keep-modified')
    if accept:
        command.append('--accept-findings')
    return command


def launch_message(skill, data, project_dir, command):
    """What the status line says before a terminal starts for an interactive session, or
    '' when it may start. 'command' is the terminal command, None when none was found."""
    if not data.get('ok'):
        return data.get('message') or 'Could not launch {}.'.format(skill)
    if not data.get('exe'):
        return 'No CLI executable was returned for {}.'.format(skill)
    folder = data.get('cwd') or project_dir
    if not folder or not os.path.isdir(folder):
        return 'Project folder is missing: {}'.format(folder)
    if not command:
        return 'No supported terminal emulator found on PATH.'
    return ''
