"""The tgma tray icon: what the tgma agents of one project are doing, as an icon in the
notification area with a hover text, a menu and desktop notifications. The same program on
Windows and Linux.

Everything the icon shows and does is decided here, with no window code: the data of one
project (get_tray_data), the menu and what a click does (open_menu_target), when the data is
read again, what is notified, the colours and the pixels of the icon. Two small backends
draw it: tray_icon_windows.py (the notification area, with ctypes) and tray_icon_linux.py
(a StatusNotifierItem over D-Bus, with Gio). The tray takes no decision: it shows, opens and
notifies.

The icon is green when an agent is working, blue when the runner is on and idle (or not
yet run), and red when paused (Runner Off) or when a role is stopped (error). A role that
says 'working' while the runner is not running (runnerPid in status.json) shows as
'stopped', with the reason 'runner not running'.

  --project-dir  Root of the project's main checkout. Alone: show the icon, one per project
                 (a second start exits at once).
  --check        Exit 0 if the tray of this project runs, 3 if it does not, 2 (with the
                 reason) if this desktop cannot show it.
  --print-once   Print what the icon would show (colour, hover lines, menu with what a
                 click does), and exit.
  --print        Print how one tray per project is kept (on Windows, also whether one runs),
                 the hover lines, then each menu line with what a click does, and exit.
                 Nothing is opened, and the tray's mutex is not taken.
  --json         Print the same data as one JSON document, and exit: color (green, blue, red
                 or gray), tooltip (lines), items (text, enabled, action: url, file,
                 register, disable, dashboard, session, runner or none, target) and agents
                 (role, state, activity, since).
  --register     First add this project to the per-user registry (~/.tgma/projects.json),
                 when it is a tgma project, so that existing projects get listed.
  --notifications OLD NEW
                 Print the notifications between two --json documents (files), and exit.
                 --runner-log names the runner.log that says how a ticket ended.

The values read from status.json are those PowerShell had (dashboard_data.from_json): a
'since' time comes out as PowerShell showed a date.
"""
import kit

import argparse
import datetime
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time

import auto_lane_filter
import clean_project
import dashboard_data
import gh_lib
import pause_flag
import project_registry
import ps_compat
import request_agent
import scheduler
import tray_icon_linux
import tray_icon_windows
import tray_mutex
import triage_rule
import usage_lib

ON_WINDOWS = os.name == 'nt'
YOUR_TURN_REFRESH_SECONDS = 300
AGENTS_DIR = os.path.join(kit.PLUGIN_ROOT, 'agents')
# Longest tooltip Windows shows, and the limit of the public NotifyIcon.Text.
TOOLTIP_MAX = 127
REQUEST_TIMEOUT_SECONDS = 30  # request_agent.py only writes a file
PUBLIC_TOOLTIP_MAX = 63
# Width of the runner lines of the menu, in characters, their indent included: the systems
# size a menu to its longest line, so the tray sets the limit (about 420 pixels).
RUNNER_LINE_MAX = 64
MENU_INDENT = '  '


def status_file(project_dir):
    return kit.project_path(project_dir, 'state', 'status.json')


def runner_log(project_dir):
    return kit.project_path(project_dir, 'state', 'runner.log')


def pause_file(project_dir):
    return kit.project_path(project_dir, 'state', 'pause')


def your_turn_cache(project_dir):
    return kit.project_path(project_dir, 'state', 'your-turn.json')


def _get(data, name):
    """$data.name."""
    return ps_compat.get_property(data, name)


def _text(value):
    """[string]$value."""
    return dashboard_data.to_text(value)


_WHITE_SPACE = re.compile(ps_compat.regex(r'\s+'))
_DIGITS = re.compile(ps_compat.regex(r'^\d+$'))
_TICKET = re.compile(ps_compat.regex(r'#(\d+)'))


# ---------------------------------------------------------------- data (no window code here)

def limit_text(text, max):
    """Puts the text on one line and shortens it to 'max' characters with '...', between two
    words when the text that fits holds more than one."""
    text = ps_compat.trim(_WHITE_SPACE.sub(' ', _text(text)))
    if dashboard_data.utf16_length(text) <= max:
        return text
    cut = dashboard_data.utf16_cut(text, max - 3)
    if text[len(cut)] != ' ' and ' ' in cut:
        cut = cut[:cut.rindex(' ')]
    return cut.rstrip() + '...'


def read_status_document(path):
    """The content of status.json, or None if the file is missing or invalid."""
    try:
        if not os.path.isfile(path):
            return None
        doc = dashboard_data.from_json(ps_compat.read_all_text(path))
        if not isinstance(_get(doc, 'agents'), dict):
            return None
        return doc
    except Exception:
        return None


def read_needs_human(path):
    """The numbers of the items that need you (the runner lists them in status.json, from the
    needs:human label), empty if there are none or the file cannot be read."""
    numbers = []
    try:
        if not os.path.isfile(path):
            return numbers
        doc = dashboard_data.from_json(ps_compat.read_all_text(path))
        for item in dashboard_data.as_array(_get(doc, 'needsHuman')):
            if ps_compat.is_true(item) and ps_compat.is_true(_get(item, 'number')):
                numbers.append(ps_compat.to_int(_get(item, 'number')))
    except Exception:
        pass
    return numbers


def _parse_int(text):
    """[int]::TryParse: the number of a text, or None."""
    match = re.fullmatch(r'\s*([+-]?[0-9]+)\s*', text)
    if not match:
        return None
    number = int(match.group(1))
    return number if -2147483648 <= number <= 2147483647 else None


def test_process_running(id):
    """False too when 'id' is not a process id at all."""
    number = _parse_int(_text(id))
    if number is None or number <= 0:
        return False
    return dashboard_data.process_exists(number)


def get_gone_roles(document):
    """The names of the roles that say 'working' while the process that owns them is not
    running. An entry with its own 'pid' (worker and maintenance lanes) is checked against
    it, any other against the runnerPid of the document."""
    gone = []
    for name, value in _get(document, 'agents').items():
        if not dashboard_data.equals(_get(value, 'state'), 'working'):
            continue
        owner = _get(document, 'runnerPid')
        if _get(value, 'pid') is not None:
            owner = _get(value, 'pid')
        if not test_process_running(_text(owner)):
            gone.append(name)
    return gone


def read_agent_status(path):
    """The roles listed in status.json: a list of {role, state, activity, since, turns,
    max_turns}, empty if the file is missing or invalid. A 'working' role whose process is
    gone comes back as 'stopped': it would stay so forever."""
    doc = read_status_document(path)
    if not doc:
        return []
    gone = get_gone_roles(doc)
    if gone:
        # The process may have written its last state and exited since the read above. Read
        # again, now that it cannot write anymore.
        doc = read_status_document(path)
        if not doc:
            return []
        gone = get_gone_roles(doc)
    gone = [name.lower() for name in gone]
    entries = []
    for name, value in _get(doc, 'agents').items():
        state = _text(_get(value, 'state'))
        activity = _text(_get(value, 'activity'))
        if name.lower() in gone and state.lower() == 'working':
            state = 'stopped'
            activity = 'runner not running'
        entries.append({'role': name, 'state': state, 'activity': activity, 'since': _text(_get(value, 'since')),
                        'turns': _get(value, 'turns'), 'max_turns': _get(value, 'maxTurns')})
    return entries


def format_age(since, now):
    date = dashboard_data.parse_time(_text(since))
    if date is None:
        return 'unknown time'
    age = (now - date).total_seconds()
    if age < 60:
        return 'just now'
    if age < 3600:
        return '{} min ago'.format(int(math.floor(age / 60)))
    if age < 86400:
        return '{} h ago'.format(int(math.floor(age / 3600)))
    return '{} d ago'.format(int(math.floor(age / 86400)))


def get_overall_state(agents, paused=False):
    """'stopped', 'working', 'paused', 'quiet' (idle/on) or 'norun'. An error wins;
    user-paused is never red."""
    states = [_text(agent.get('state')).lower() for agent in agents or []]
    if 'stopped' in states:
        return 'stopped'
    if 'working' in states:
        return 'working'
    if paused:
        return 'paused'
    if not agents:
        return 'norun'
    if not [state for state in states if state != 'paused']:
        return 'paused'
    return 'quiet'


_FRONT_MATTER = re.compile(r'\A---\r?\n(.*?)\r?\n---', re.DOTALL | re.IGNORECASE)
_NAME_LINE = re.compile(r'^name:[ \t]*([^\r\n]+)', re.MULTILINE | re.IGNORECASE)


def read_agent_names(dir):
    """The name of each agent file: the "name" of its front matter, else the file name."""
    try:
        files = [file for file in os.listdir(dir)
                 if (file.lower() if ON_WINDOWS else file).endswith('.md') and os.path.isfile(os.path.join(dir, file))]
    except OSError:
        return []
    names = []
    for file in sorted(files, key=lambda item: ps_compat.sort_key(item)[:2]):
        name = os.path.splitext(file)[0]
        try:
            text = ps_compat.read_all_text(os.path.join(dir, file))
            front = _FRONT_MATTER.search(text)
            line = _NAME_LINE.search(front.group(1)) if front else None
            if line:
                name = ps_compat.trim(line.group(1)).strip('"\'')
        except Exception:
            pass
        names.append(name)
    return names


def get_agent_list(names, entries, last_runs=None):
    """The agent files first, then the other roles of status.json. Names are not case
    sensitive. An agent without an entry in status.json gets the state "never run", unless
    counters.json has its lastRunAt (last_runs, see read_last_run_times): then it is idle,
    since that time."""
    last_runs = dashboard_data.Table(last_runs or {}) if not isinstance(last_runs, dashboard_data.Table) else last_runs
    by_role = dashboard_data.Table()
    for entry in entries or []:
        by_role[entry['role']] = entry
    seen = dashboard_data.Table()
    agents = []
    for role in list(names or []) + [entry['role'] for entry in entries or []]:
        if not role or role in seen:
            continue
        seen[role] = True
        if role in by_role:
            agents.append(by_role[role])
        elif role in last_runs:
            agents.append({'role': role, 'state': 'idle', 'activity': 'last run', 'since': last_runs[role],
                           'last_run_at': last_runs[role]})
        else:
            agents.append({'role': role, 'state': 'never run', 'activity': '', 'since': ''})
    return agents


def read_last_run_times(path):
    """Role name -> lastRunAt (text) of each agent of counters.json that has run."""
    times = dashboard_data.Table()
    try:
        doc = dashboard_data.from_json(ps_compat.read_all_text(path))
        for name, value in _get(doc, 'agents').items():
            at = _get(_get(value, 'cursor'), 'lastRunAt')
            if ps_compat.is_true(at):
                times[name] = dashboard_data.date_time_offset(at)
    except Exception:
        pass
    return times


def get_hover_text(lines, max):
    """Joins hover lines within 'max' characters. When they do not all fit, ends with
    '+<n> more'."""
    all = [line for line in (_text(line) for line in lines or []) if line]
    if not all:
        return 'tgma'
    text = '\n'.join(all)
    shown = len(all)
    while dashboard_data.utf16_length(text) > max and shown > 1:
        shown -= 1
        text = '\n'.join(all[:shown] + ['+{} more'.format(len(all) - shown)])
    if dashboard_data.utf16_length(text) > max:
        return limit_text(text, max)
    return text


def convert_to_web_url(remote):
    """Web address of the repository behind the "origin" remote, or ''."""
    return dashboard_data.convert_to_web_url(remote)


def get_repository_url(dir):
    return dashboard_data.get_web_url(dir)


def format_next_run_text(project_info):
    """'project_info' is a dict of project_registry.get_project_info, or None."""
    if not project_info or not project_info.get('registered'):
        return 'runner not scheduled'
    next = project_info.get('next')
    if next:
        if next.tzinfo is not None:
            next = next.astimezone()
        today = kit.utc_now().astimezone().date()
        return 'next run: ' + next.strftime('%H:%M' if next.date() == today else '%Y-%m-%d %H:%M')
    return 'next run: none planned'


def new_menu_line(text, kind='label', target='', tooltip='', icon=''):
    """One menu line. 'kind' is 'url', 'log', 'dashboard', 'session', 'runner', 'register',
    'disable', 'agent' (asks for a run of the agent 'target'), 'submenu' (its lines are in
    'children'), 'separator', or 'label' (no click). 'icon' names the color of its dot
    ('green', 'red') or is empty."""
    return {'text': text, 'kind': kind, 'target': target, 'tooltip': tooltip, 'icon': icon}


def get_run_agent_line(entries, requested):
    """The 'Run agent now' submenu: one line per periodic agent. A label while the agent works
    (the end of that run would clear a request) or once its run is requested. 'entries' are
    those of read_agent_status, 'requested' those of request_agent.get_requested_agents."""
    working = {entry['role'].lower() for entry in entries if entry['state'].lower() == 'working'}
    children = []
    for name in scheduler.PERIODIC_ORDER:
        if name in working:
            children.append(new_menu_line('{} - running'.format(name)))
        elif name in requested:
            children.append(new_menu_line('{} - requested'.format(name)))
        else:
            children.append(new_menu_line(name, 'agent', name,
                                          'Ask the runner to run the {} at its next step'.format(name)))
    line = new_menu_line('Run agent now', 'submenu')
    line['children'] = children
    return line


def new_log_line(text, log, tooltip='', icon=''):
    """A line that opens the runner log, or a label with the 'reason' why it cannot when
    there is no log."""
    if os.path.isfile(log):
        return new_menu_line(text, 'log', log, tooltip, icon)
    return dict(new_menu_line(text, 'label', '', tooltip, icon), reason='No runner log yet')


def read_queue_by_role(document):
    """Maps status.json queue entries to each agent role, keeping the highest-priority state
    (next > queued > waiting > idle > unknown), ties broken by lowest order: role ->
    {state, reason, order, step, rank}."""
    return dashboard_data.get_queue_by_role(document)


_QUEUE_RANKS = {'next': 2, 'queued': 3, 'waiting': 4, 'idle': 5, 'unknown': 6}


def sort_agents_by_queue(agents, queue_by_role):
    """Attaches queue metadata and orders agents: working -> stopped -> next -> queued ->
    waiting -> idle -> unknown -> other. Each is {role, state, activity, since, turns,
    max_turns, last_run_at, queue_state, queue_reason, queue_order}."""
    seen = dashboard_data.Table()
    found = []
    for agent in agents or []:
        role = agent['role']
        seen[role] = True
        queued = queue_by_role.get(role) if queue_by_role and role in queue_by_role else None
        q_state = ''
        q_reason = ''
        q_order = None
        if queued:
            q_state, q_reason, q_order = queued['state'], queued['reason'], queued['order']
        state = _text(agent.get('state')).lower()
        rank = 7
        if state == 'working':
            rank = 0
        elif state == 'stopped':
            rank = 1
        elif q_state.lower() in _QUEUE_RANKS:
            rank = _QUEUE_RANKS[q_state.lower()]
        elif state == 'never run':
            rank = 8
        item = {'role': role, 'state': agent.get('state'), 'activity': agent.get('activity'), 'since': agent.get('since'),
                'turns': agent.get('turns'), 'max_turns': agent.get('max_turns'), 'last_run_at': agent.get('last_run_at'),
                'queue_state': q_state, 'queue_reason': q_reason, 'queue_order': q_order}
        found.append((rank, 9999 if q_order is None else q_order, item))
    if queue_by_role:
        for role in list(queue_by_role.keys()):
            if role in seen:
                continue
            queued = queue_by_role[role]
            item = {'role': role, 'state': 'idle', 'activity': queued['reason'], 'since': '',
                    'turns': None, 'max_turns': None, 'last_run_at': None,
                    'queue_state': queued['state'], 'queue_reason': queued['reason'], 'queue_order': queued['order']}
            found.append((_QUEUE_RANKS.get(queued['state'].lower(), 7), queued['order'], item))
    # Python's sort is stable: agents of the same rank and order keep the order above.
    return [item for _, _, item in sorted(found, key=lambda entry: (entry[0], entry[1]))]


def get_agent_icon_color(agent):
    state = _text(agent.get('state')).lower()
    if state == 'working':
        return 'green'
    if state == 'stopped':
        return 'red'
    return ''


def get_agent_menu_line(agent, repo_url, log, now):
    icon = get_agent_icon_color(agent)
    state = _text(agent.get('state'))
    q_state = _text(agent.get('queue_state'))
    q_reason = _text(agent.get('queue_reason'))
    if q_state and state.lower() not in ('working', 'stopped'):
        text = '{}: {} - {}'.format(agent['role'], q_state, limit_text(q_reason, 100))
        if ps_compat.is_true(agent.get('last_run_at')):
            text += ' (last run {})'.format(format_age(_text(agent.get('last_run_at')), now))
        text = limit_text(text, 200)
        if q_state.lower() in ('next', 'queued'):
            return new_log_line(text, log, q_reason, icon)
        return new_menu_line(text, 'label', '', q_reason, icon)
    text = '{}: {}'.format(agent['role'], state)
    activity = _text(agent.get('activity'))
    if state.lower() != 'never run':
        # A running agent shows its turns, as turns/maxTurns.
        turns = ''
        if agent.get('turns') is not None and agent.get('max_turns') is not None and state.lower() == 'working':
            turns = ' [{}/{}]'.format(_text(agent.get('turns')), _text(agent.get('max_turns')))
        # A long activity gives way, so that the turns and the age stay on the menu line.
        end = '{} ({})'.format(turns, format_age(agent.get('since'), now))
        room = max(RUNNER_LINE_MAX - len(MENU_INDENT) - len(text + ' - ' + end), 12)
        short = limit_text(activity, room)
        number = _TICKET.search(activity)
        if number and number.group(0) not in short:
            # The ticket number stays: the words before it give way.
            short = limit_text(activity[number.start():], room)
        text = '{} - {}{}'.format(text, short, end)
    tip = activity
    if q_reason:
        tip = q_reason
    ticket = _TICKET.search(activity)
    if ticket:
        if repo_url:
            return new_menu_line(text, 'url', '{}/issues/{}'.format(repo_url, ticket.group(1)), tip, icon)
        return dict(new_menu_line(text, 'label', '', tip, icon), reason='No origin remote')
    return new_log_line(text, log, tip, icon)


def register_current_project(project_dir='.'):
    """Adds this project to the registry when it is a tgma project. Never fails the tray."""
    try:
        if os.path.isfile(kit.config_path(project_dir)):
            project_registry.add_tgma_project(project_dir)
    except Exception as error:
        print('WARNING: {}'.format(error), file=sys.stderr)


def read_your_turn_cache(path):
    """The cached Your turn counts of .tgma/state/your-turn.json: {ok, prs, proposals,
    needs_human, clean, fetched_at}, or None if missing/invalid."""
    try:
        if not os.path.isfile(path):
            return None
        doc = dashboard_data.from_json(ps_compat.read_all_text(path))
        if doc is None or _get(doc, 'ok') is None:
            return None
        ok = ps_compat.is_true(_get(doc, 'ok'))
        fetched_at = None
        if ps_compat.is_true(_get(doc, 'fetchedAt')):
            fetched_at = dashboard_data.parse_time(_text(_get(doc, 'fetchedAt')))
        if ok:
            prs = _get(doc, 'prs')
            proposals = _get(doc, 'proposals')
            if prs is None or proposals is None:
                return None
            if not _DIGITS.search(_text(prs)) or not _DIGITS.search(_text(proposals)):
                return None
            prs_value = _parse_int(_text(prs))
            proposals_value = _parse_int(_text(proposals))
            if prs_value is None or proposals_value is None:
                return None
            # None for an older cache without the list: the tray then falls back to
            # status.json.
            needs = None
            if isinstance(doc, dict) and _get(doc, 'needsHuman') is not None:
                needs = [ps_compat.to_int(item) for item in dashboard_data.as_array(_get(doc, 'needsHuman'))
                         if _DIGITS.search(_text(item))]
            return {'ok': True, 'prs': prs_value, 'proposals': proposals_value, 'needs_human': needs,
                    'clean': ps_compat.is_true(_get(doc, 'clean')), 'fetched_at': fetched_at}
        return {'ok': False, 'prs': None, 'proposals': None, 'needs_human': None, 'clean': False,
                'fetched_at': fetched_at}
    except Exception:
        return None


def write_your_turn_cache(path, ok, prs, proposals, needs_human, clean, now):
    """Writes the Your turn cache without BOM; filesystem failures never crash the tray."""
    try:
        dir = os.path.dirname(path)
        if dir and not os.path.isdir(dir):
            os.makedirs(dir, exist_ok=True)
        payload = dashboard_data.to_json({
            'ok': bool(ok),
            'prs': prs,
            'proposals': proposals,
            'needsHuman': needs_human,
            'clean': bool(clean),
            'fetchedAt': dashboard_data.round_trip(now.astimezone(datetime.timezone.utc)),
        })
        with open(path, 'w', encoding='utf-8', newline='') as handle:
            handle.write(payload)
    except Exception:
        pass


def test_your_turn_cache_fresh(cache, now):
    if not cache or cache.get('fetched_at') is None:
        return False
    return (now - cache['fetched_at']).total_seconds() < YOUR_TURN_REFRESH_SECONDS


def test_your_turn_stale(cache, path):
    """True when a present or triage action marked the counts stale (your-turn-stale, next
    to the cache, see gh_lib.set_your_turn_stale) after the cache was fetched."""
    marker = os.path.join(os.path.dirname(path), 'your-turn-stale')
    if not os.path.isfile(marker):
        return False
    if not cache or cache.get('fetched_at') is None:
        return True
    written = datetime.datetime.fromtimestamp(0, datetime.timezone.utc) + datetime.timedelta(
        microseconds=os.stat(marker).st_mtime_ns // 1000)
    return written > cache['fetched_at']


def get_your_turn_from_github(dir):
    """Queries gh for PRs to present (auto_lane_filter.get_prs_to_present) and
    proposals to triage (the rule of triage_rule). Returns {ok, prs, proposals,
    needs_human, clean}, or None on any error."""
    try:
        if not shutil.which('gh'):
            return None
        issues = dashboard_data.get_open_issues(dir)
        pulls = gh_lib.read_list(
            ['pr', 'list', '--state', 'open', '--limit', '100', '--json',
             'number,headRefName,baseRefName,labels,body,closingIssuesReferences,isCrossRepository,url'], cwd=dir)

        needs_human = []
        issue_labels = {}
        for issue in issues:
            names = [_text(_get(label, 'name')) for label in dashboard_data.as_array(_get(issue, 'labels'))]
            lowered = [name.lower() for name in names]
            number = _get(issue, 'number')
            if number is not None:
                issue_labels[ps_compat.to_int(number)] = names
            if 'needs:human' in lowered and number is not None:
                needs_human.append(ps_compat.to_int(number))
        proposals = len(triage_rule.get_to_triage(issues))
        prs = len(auto_lane_filter.get_prs_to_present(dir, pulls, issues))
        # Clean project (clean_project): only when nothing waits for the user either.
        clean = (prs == 0 and proposals == 0 and not needs_human
                 and clean_project.test_clean_project(dir, list(issue_labels.values())))
        return {'ok': True, 'prs': prs, 'proposals': proposals, 'needs_human': needs_human, 'clean': bool(clean)}
    except Exception:
        return None


def update_your_turn_cache_if_due(dir, path, now):
    cached = read_your_turn_cache(path)
    if test_your_turn_cache_fresh(cached, now) and not test_your_turn_stale(cached, path):
        return cached
    live = get_your_turn_from_github(dir)
    if live and live['ok']:
        write_your_turn_cache(path, True, live['prs'], live['proposals'], list(live['needs_human']), live['clean'], now)
        return {'ok': True, 'prs': live['prs'], 'proposals': live['proposals'],
                'needs_human': list(live['needs_human']), 'clean': live['clean'], 'fetched_at': now}
    write_your_turn_cache(path, False, None, None, None, False, now)
    return {'ok': False, 'prs': None, 'proposals': None, 'needs_human': None, 'clean': False, 'fetched_at': now}


def get_blocked_count(your_turn, status_path):
    """How many items need you: the live needs:human issues of the Your turn cache when it
    has them, otherwise those of status.json."""
    if not your_turn or not your_turn.get('ok') or your_turn.get('needs_human') is None:
        return len(read_needs_human(status_path))
    return len(your_turn['needs_human'])


def get_attention_count(your_turn, needs_human):
    """What waits for the human: PRs to present + proposals to triage + items that need
    you. 0 when the Your turn counts are unknown, never a guess."""
    if not your_turn or not your_turn.get('ok'):
        return 0
    return ps_compat.to_int(your_turn.get('prs')) + ps_compat.to_int(your_turn.get('proposals')) + needs_human


def get_badge_label(attention):
    """The badge text for a count: nothing for 0, the number up to 9, then '9+'."""
    if attention <= 0:
        return ''
    if attention > 9:
        return '9+'
    return str(attention)


def format_attention_text(your_turn, needs_human):
    """The first tooltip line when something waits, e.g. 'Your turn: 2 PRs, 1 proposal, 1
    blocked'."""
    your_turn = your_turn or {}
    parts = []
    for value, one, many in ((your_turn.get('prs'), 'PR', 'PRs'), (your_turn.get('proposals'), 'proposal', 'proposals'),
                             (needs_human, 'blocked', 'blocked')):
        count = ps_compat.to_int(value)
        if count <= 0:
            continue
        parts.append('{} {}'.format(count, one if count == 1 else many))
    return 'Your turn: ' + ', '.join(parts)


def format_your_turn_text(prs, proposals):
    parts = []
    if prs > 0:
        parts.append('{} {} to present'.format(prs, 'PR' if prs == 1 else 'PRs'))
    if proposals > 0:
        parts.append('{} {} to triage'.format(proposals, 'proposal' if proposals == 1 else 'proposals'))
    return ', '.join(parts)


def get_your_turn_notification(previous, current):
    """A notification message when either count increased since the previous valid reading,
    else None."""
    if previous is None or current is None or not previous.get('ok') or not current.get('ok'):
        return None
    if current['prs'] > previous['prs'] or current['proposals'] > previous['proposals']:
        text = format_your_turn_text(current['prs'], current['proposals'])
        if text:
            return text
    return None


# ---------------------------------------------------------------- next trigger

# Words for each counter of status.json (triggers.<agent>.missingBy), singular and plural.
TRIGGER_NOUNS = dashboard_data.Table({
    'mergedPrs': ('merged PR', 'merged PRs'),
    'userSessions': ('session', 'sessions'),
    'refusals': ('refusal', 'refusals'),
    'blockedTickets': ('blocked ticket', 'blocked tickets'),
    'setbacks': ('setback', 'setbacks'),
})


def format_trigger_text(trigger):
    """The next trigger of one agent in events, from its triggers entry of status.json, for
    example 'after 2 more sessions'. Empty when the agent has no counters."""
    try:
        if trigger is None or _get(trigger, 'missing') is None:
            return ''
        due = _get(trigger, 'due')
        if due is True or (isinstance(due, str) and due.lower() == 'true') or (
                isinstance(due, (int, float)) and not isinstance(due, bool) and due == 1):
            return 'due now'
        best = None
        missing_by = _get(trigger, 'missingBy')
        if isinstance(missing_by, dict):
            for name, value in missing_by.items():
                if best is None or ps_compat.to_int(value) < ps_compat.to_int(best[1]):
                    best = (name, value)
        if best and ps_compat.to_int(best[1]) > 0:
            nouns = TRIGGER_NOUNS.get(best[0], (best[0], best[0]))
            count = ps_compat.to_int(best[1])
            return 'after {} more {}'.format(count, nouns[0] if count == 1 else nouns[1])
    except Exception:
        pass
    return ''


def read_trigger_texts(document):
    """Role name -> trigger text, for the agents of status.json that have counters."""
    texts = dashboard_data.Table()
    if not document or not isinstance(_get(document, 'triggers'), dict):
        return texts
    for name, value in _get(document, 'triggers').items():
        text = format_trigger_text(value)
        if text:
            texts[name] = text
    return texts


def get_tray_data(refresh_your_turn=False, project_dir='.'):
    """Everything the tray shows: the overall state, the hover lines and the strictly
    single-project menu lines. Returns {overall, project, paused, hover_lines, lines,
    agents, your_turn, attention}."""
    status_path = status_file(project_dir)
    log = runner_log(project_dir)
    cache = your_turn_cache(project_dir)
    project_name = os.path.basename(project_dir.rstrip('\\/' if ON_WINDOWS else '/'))
    doc = read_status_document(status_path)
    entries = read_agent_status(status_path)
    queue_by_role = read_queue_by_role(doc)
    last_runs = read_last_run_times(os.path.join(os.path.dirname(status_path), 'counters.json'))
    agents = sort_agents_by_queue(get_agent_list(read_agent_names(AGENTS_DIR), entries, last_runs), queue_by_role)
    repo_url = get_repository_url(project_dir)
    now = kit.utc_now()
    flag = pause_flag.get_pause_flag(pause_file(project_dir))
    paused = bool(flag)
    pause_text = pause_flag.format_pause_text(flag)
    overall = get_overall_state(entries, paused)
    project_info = None
    try:
        project_info = project_registry.get_project_info(project_dir)
    except Exception:
        pass
    if refresh_your_turn and repo_url:
        your_turn = update_your_turn_cache_if_due(project_dir, cache, now)
    else:
        your_turn = read_your_turn_cache(cache)
    trigger_texts = read_trigger_texts(doc)

    # Section 1: Runner On/Off toggle and Open dashboard.
    lines = []
    if paused:
        lines.append(new_menu_line('{}: Runner Off'.format(project_name), 'runner', 'resume',
                                   'Click to resume the runner for this project', 'red'))
    else:
        lines.append(new_menu_line('{}: Runner On'.format(project_name), 'runner', 'pause',
                                   'Click to pause the runner for this project', 'green'))
    if project_info and project_info.get('exists') and not project_info.get('registered'):
        lines.append(new_menu_line('Register runner for {}...'.format(project_name), 'register', project_dir,
                                   'Register the scheduled runner for this project'))
    lines.append(new_menu_line('Open dashboard', 'dashboard', project_dir))
    lines.append(get_run_agent_line(entries, request_agent.get_requested_agents(project_dir)))

    # Section 2: the runner: its active agents, or idle / no agent running.
    lines.append(new_menu_line('', 'separator'))
    lines.append(new_menu_line('Runner:'))
    active_agents = [agent for agent in agents if _text(agent.get('state')).lower() in ('working', 'stopped')]
    if active_agents:
        for active in active_agents:
            line = get_agent_menu_line(active, repo_url, log, now)
            # Indented after limit_text, which trims.
            line['text'] = MENU_INDENT + limit_text(line['text'], RUNNER_LINE_MAX - len(MENU_INDENT))
            lines.append(line)
            # Why there is no click, then the next trigger: each ends the last line, or takes
            # its own one when it does not fit.
            for note in (line.get('reason'), trigger_texts.get(active['role'])):
                if not note:
                    continue
                joined = '{} - {}'.format(lines[-1]['text'], note)
                if len(joined) <= RUNNER_LINE_MAX:
                    lines[-1]['text'] = joined
                else:
                    lines.append(new_menu_line(MENU_INDENT * 2 + note))
    elif paused:
        lines.append(new_menu_line('  no agent running'))
    else:
        lines.append(new_menu_line('  idle - ' + format_next_run_text(project_info)))

    # Section 3: Your Turn.
    lines.append(new_menu_line('', 'separator'))
    lines.append(new_menu_line('Your turn:'))
    if your_turn and your_turn['ok']:
        if your_turn['prs'] > 0:
            lines.append(new_menu_line('  PRs to present: {}'.format(your_turn['prs']), 'session', 'present'))
        else:
            lines.append(new_menu_line('  PRs to present: 0'))
        if your_turn['proposals'] > 0:
            lines.append(new_menu_line('  To triage: {}'.format(your_turn['proposals']), 'session', 'triage'))
        else:
            lines.append(new_menu_line('  To triage: 0'))
        if your_turn['clean']:
            lines.append(new_menu_line('  ' + clean_project.CLEAN_PROJECT_LINE))
    else:
        lines.append(new_menu_line('  unknown'))
    blocked = get_blocked_count(your_turn, status_path)
    if blocked > 0:
        lines.append(new_menu_line('  Blocked tickets: {}'.format(blocked), 'session', 'present'))
    else:
        lines.append(new_menu_line('  Blocked tickets: 0'))

    # Last section, shared with the Quit that the icon adds (menu_model).
    lines.append(new_menu_line('', 'separator'))
    lines.append(new_menu_line('Disable project...', 'disable', project_dir,
                               'Remove the scheduled tasks and the logon entry of this project, and close this tray'))

    # Enriched hover tooltip: project on/off, top agent, Your turn summary, remaining agents.
    status_word = 'Runner On'
    if paused:
        status_word = 'Runner Off'
        if pause_text:
            status_word += ': {}'.format(pause_text)
    hover_lines = [limit_text('{}: {}'.format(project_name, status_word), 80)]
    attention = get_attention_count(your_turn, blocked)
    your_turn_summary = ''
    if attention > 0:
        hover_lines = [format_attention_text(your_turn, blocked)] + hover_lines
    elif your_turn and your_turn['ok']:
        your_turn_summary = 'Your turn: ' + (format_your_turn_text(your_turn['prs'], your_turn['proposals']) or 'none')
    agent_hover = []
    for agent in agents:
        state = _text(agent.get('state'))
        shown = state
        if _text(agent.get('queue_state')).lower() == 'next' and state.lower() != 'working':
            shown = 'next'
        hover_text = '{}: {}'.format(agent['role'], shown)
        if ps_compat.is_true(agent.get('last_run_at')):
            hover_text += ' - last run ' + format_age(_text(agent.get('last_run_at')), now)
        if agent.get('queue_reason') and state.lower() not in ('working', 'stopped'):
            hover_text += ' - ' + agent['queue_reason']
        if agent['role'] in trigger_texts:
            hover_text += ' - ' + trigger_texts[agent['role']]
        agent_hover.append(limit_text(hover_text, 60))
    if agent_hover:
        hover_lines.append(agent_hover[0])
    if your_turn_summary:
        hover_lines.append(limit_text(your_turn_summary, 60))
    if len(agent_hover) > 1:
        hover_lines += agent_hover[1:]

    return {
        'overall': overall,
        'project': project_name,
        'paused': paused,
        'hover_lines': hover_lines,
        'lines': lines,
        'agents': sort_agents_by_queue(entries, queue_by_role),
        'your_turn': your_turn,
        'attention': attention,
    }


def get_instance_lines(project_dir='.'):
    """--print: how a second tray is kept out. Looks for the mutex without taking it."""
    if not ON_WINDOWS:
        return ['One tray per project: the tray owns a D-Bus name (--print does not look for it)']
    lines = ['Mutex: {} (--print does not take it)'.format(tray_mutex.get_tray_mutex_name(project_dir))]
    if tray_mutex.test_tray_mutex(project_dir):
        lines.append('A tray runs for this project: a second start exits at once')
    else:
        lines.append('No tray runs for this project: a start runs one')
    return lines


COLORS = {'working': 'green', 'quiet': 'blue', 'paused': 'red', 'stopped': 'red', 'norun': 'blue'}
ACTIONS = {'url': 'url', 'log': 'file', 'label': 'none', 'register': 'register', 'disable': 'disable',
           'dashboard': 'dashboard', 'session': 'session', 'runner': 'runner', 'agent': 'agent', 'submenu': 'submenu',
           'separator': 'separator'}


def convert_to_tray_document(data):
    """The data of get_tray_data with the names of the JSON document: {project, paused,
    state, color, attention, tooltip, items, agents, yourTurn}."""
    def to_item(line):
        item = {'text': line['text'], 'enabled': line['kind'] not in ('label', 'separator'),
                'action': ACTIONS.get(line['kind']), 'target': line['target'],
                'tooltip': _text(line['tooltip']), 'icon': _text(line['icon'])}
        if 'children' in line:
            item['items'] = [to_item(child) for child in line['children']]
        return item

    items = [to_item(line) for line in data['lines']]
    agents = [{'role': agent['role'], 'state': agent['state'], 'activity': agent['activity'], 'since': agent['since'],
               'turns': agent['turns'], 'maxTurns': agent['max_turns'], 'queueState': agent['queue_state'],
               'queueReason': agent['queue_reason'], 'queueOrder': agent['queue_order']} for agent in data['agents']]
    your_turn = {'ok': False, 'prs': None, 'proposals': None}
    if data['your_turn'] and data['your_turn']['ok']:
        your_turn = {'ok': True, 'prs': ps_compat.to_int(data['your_turn']['prs']),
                     'proposals': ps_compat.to_int(data['your_turn']['proposals'])}
    return {
        'project': data['project'],
        'paused': bool(data['paused']),
        'state': data['overall'],
        'color': COLORS.get(data['overall']),
        'attention': ps_compat.to_int(data['attention']),
        'tooltip': list(data['hover_lines']),
        'items': items,
        'agents': agents,
        'yourTurn': your_turn,
    }


def convert_to_tray_json(data):
    """--json: the data of get_tray_data, with the names its readers know."""
    return dashboard_data.to_json(convert_to_tray_document(data), 5)


# ---------------------------------------------------------------- actions (no window code)

def get_dashboard_key(dir):
    """The key of a project's dashboard window: 16 hex digits."""
    full = os.path.abspath(dir)
    norm = ''.join(char.lower() if len(char.lower()) == 1 else char for char in full.rstrip('\\/'))
    return hashlib.sha256(norm.encode('utf-8')).hexdigest()[:16]


def start_process(argv, cwd=None, hidden=False):
    """Starts a program and does not wait for it (kit.run waits for the end of a command):
    a window, a terminal or a script that goes on alone."""
    options = {}
    if ON_WINDOWS:
        if hidden:
            options['creationflags'] = 0x08000000  # CREATE_NO_WINDOW
    else:
        options['start_new_session'] = True
    return subprocess.Popen(argv, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, **options)


def window_python():
    """The Python that runs a window: on Windows pythonw.exe, which has no console, when it
    is next to this Python."""
    if ON_WINDOWS:
        quiet = os.path.join(os.path.dirname(sys.executable), 'pythonw.exe')
        if os.path.isfile(quiet):
            return quiet
    return sys.executable


def dashboard_command(project_dir, *options):
    """The command that opens the dashboard window of a project (one window per project: a
    second start shows the first). With '--quit' as an option, the command that closes it."""
    folder = project_dir.rstrip('\\') if ON_WINDOWS and len(project_dir) > 3 else project_dir
    return [window_python(), os.path.join(kit.SCRIPTS_DIR, 'dashboard.py')] + list(options) + ['--project-dir', folder]


def start_dashboard(project_dir='.'):
    """Opens this project's dashboard window."""
    return start_process(dashboard_command(project_dir), hidden=True)


# The terminals looked for on Linux, each with the option that precedes the command.
TERMINAL_CANDIDATES = (
    ('x-terminal-emulator', ['-e']),
    ('gnome-terminal', ['--']),
    ('konsole', ['-e']),
    ('xfce4-terminal', ['-e']),
    ('kitty', []),
    ('alacritty', ['-e']),
    ('xterm', ['-e']),
)


def terminal_command(exe, arguments, project_dir):
    """The command that opens a new terminal in the project folder running [exe] +
    arguments, or None when no terminal is found. On Windows: Windows Terminal when it is
    installed, else a PowerShell window that stays open."""
    parts = [exe] + list(arguments)
    if not ON_WINDOWS:
        for name, flags in TERMINAL_CANDIDATES:
            terminal = shutil.which(name)
            if terminal:
                return [terminal] + list(flags) + parts
        return None
    command = '& ' + ' '.join("'" + part.replace("'", "''") + "'" for part in parts)
    # Windows PowerShell 5.1 is part of Windows: this system call needs nothing installed.
    terminal = shutil.which('wt.exe')
    if terminal:
        return [terminal, '-d', project_dir.rstrip('\\'), '--', 'powershell.exe', '-NoProfile', '-Command', command]
    return ['powershell.exe', '-NoProfile', '-NoExit', '-Command', command]


def log_command(path):
    """The command that shows a log file."""
    if ON_WINDOWS:
        return ['notepad.exe', path]
    return ['xdg-open', path]


def open_url(url):
    """Opens a web address in the user's browser."""
    if ON_WINDOWS:
        os.startfile(url)  # noqa: the shell's "open", as Start-Process does
        return None
    return start_process(['xdg-open', url])


def project_script_command(name, project_dir):
    """The command of a kit script that takes the project folder: 'register-runner' or
    'disable-project'."""
    return dashboard_data.kit_script_command(name, project_dir)


def invoke_data_action(action, skill='', number='', project_dir='.'):
    """Runs a dashboard_data action (pause, resume, run, interactive) and returns its
    outcome: {ok, message}, and the command for interactive."""
    try:
        resolved = dashboard_data.resolve_project_dir(project_dir.rstrip('\\') if ON_WINDOWS else project_dir)
    except Exception:
        return {'ok': False, 'message': 'The action failed.'}
    try:
        return dashboard_data.invoke_dashboard_action(action, resolved, skill, number)
    except (Exception, subprocess.TimeoutExpired) as error:
        return {'ok': False, 'message': str(error)}


def request_agent_run(project_dir, agent):
    """Asks for a run of one periodic agent with request_agent.py and waits for it: call it
    outside the thread that draws. Returns {ok, message}."""
    command = kit.script_command('request_agent', '--project-dir', project_dir, '--agent', agent)
    try:
        done = kit.run(command, timeout=REQUEST_TIMEOUT_SECONDS)
    except (OSError, subprocess.TimeoutExpired) as error:
        return {'ok': False, 'message': str(error)}
    return {'ok': done.code == 0, 'message': (done.out if done.code == 0 else done.err).strip()}


def start_session(target, project_dir='.'):
    """A new terminal in the project folder, running the CLI that dashboard_data resolved
    for the skill 'target'. Returns the outcome of the resolution: when its 'ok' is false,
    nothing started and 'message' is to show."""
    data = invoke_data_action('interactive', target, project_dir=project_dir)
    if not data.get('ok'):
        return data
    command = terminal_command(_text(data.get('exe')), [_text(part) for part in data.get('args') or []], project_dir)
    if not command:
        return {'ok': False, 'message': 'No supported terminal emulator on PATH.'}
    try:
        start_process(command, cwd=project_dir)
    except OSError as error:
        return {'ok': False, 'message': str(error)}
    return data


def get_menu_question(line):
    """The question to ask before the click on a 'register' or 'disable' line does
    anything, or '' for a line that needs none."""
    name = os.path.basename(_text(line.get('target')).rstrip('\\/' if ON_WINDOWS else '/'))
    if line.get('kind') == 'register':
        # The only click that changes something: it asks first, because a second runner
        # shares the Claude quota with the others.
        return ("Register a runner for '{}'?\n\nIt will work on this project's tickets and share your Claude quota "
                'with the runners of your other projects.').format(name)
    if line.get('kind') == 'disable':
        return ("Disable '{}'?\n\nThe project is disabled: all its scheduled runner tasks and its tray logon "
                'autostart entry are removed, and this tray closes and will not reopen next time. A running ticket '
                'finishes first. Nothing on GitHub and no tracked file of the repository changes.\n\nTo re-enable it '
                'later, run /tgma:onboard in the project folder, or reschedule the runner yourself with '
                'plugin/scripts/register_runner.py (and plugin/scripts/start_tray.py --at-logon for the tray).'
                ).format(name)
    return ''


def open_menu_target(line, project_dir='.', confirm=None):
    """Opens the target of a menu line, or runs its action (see the menu table in
    docs/tray.md). 'line' is one of get_tray_data()['lines']. 'confirm' is the question box
    of the window code: a function that takes the text of get_menu_question and returns
    True for Yes; without it a 'register' or 'disable' line does nothing. Returns
    {notice, refresh}: a message to show (or ''), and whether the tray is to read its data
    again. A project that was disabled adds 'quit': the tray is to close."""
    kind = _text(line.get('kind'))
    target = _text(line.get('target'))
    usage = kind
    if kind in ('session', 'runner', 'agent'):
        usage += ':' + target
    usage_lib.add_usage_event(project_dir, 'tray', usage)
    outcome = {'notice': '', 'refresh': False}
    if kind == 'dashboard':
        start_dashboard(project_dir)
    elif kind == 'session':
        data = start_session(target, project_dir)
        if not data.get('ok'):
            outcome['notice'] = _text(data.get('message'))
    elif kind == 'runner':
        data = invoke_data_action(target, project_dir=project_dir)
        if not data.get('ok'):
            outcome['notice'] = _text(data.get('message'))
        outcome['refresh'] = True
    elif kind == 'agent':
        data = request_agent_run(project_dir, target)
        if not data.get('ok'):
            outcome['notice'] = _text(data.get('message'))
        outcome['refresh'] = True
    elif kind == 'url':
        open_url(target)
    elif kind == 'log' and os.path.isfile(target):
        # The existence check keeps Notepad from offering to create a deleted log.
        start_process(log_command(target))
    elif kind in ('register', 'disable') and os.path.isdir(target):
        if confirm is not None and confirm(get_menu_question(line)):
            if kind == 'register':
                start_process(project_script_command('register-runner', target), hidden=True)
            else:
                # Waited for: the tray closes only when the project is disabled.
                done = kit.run(project_script_command('disable-project', target), timeout=DISABLE_TIMEOUT_SECONDS)
                if done.code == 0:
                    outcome['quit'] = True
                else:
                    outcome['notice'] = 'Could not disable the project: {}'.format(
                        done.err.strip() or 'exit code {}'.format(done.code))
    return outcome


# ---------------------------------------------------------------- icon (shared by both systems)

POLL_SECONDS = 5  # never read the data more often
MAX_AGE_SECONDS = 30  # read it at least this often, for the "x min ago" texts
QUIT_TIMEOUT_SECONDS = 10  # Quit never waits longer for the dashboard to close
DISABLE_TIMEOUT_SECONDS = 120  # the longest wait for disable_project.py
DISC_COLORS = {
    'green': (0x32, 0xCD, 0x32),
    'blue': (0x1E, 0x90, 0xFF),
    'red': (0xFF, 0x00, 0x00),
    'gray': (0x80, 0x80, 0x80),
}
ICON_SIZES = (16, 22, 24, 32, 48)
MENU_DOT_SIZE = 12
MENU_DOTS = ('green', 'red', 'gray')
# What the icon shows before the first reading.
LOADING = {'color': 'gray', 'tooltip': ['tgma', 'Loading...'], 'items': [], 'agents': []}
_OUTCOME = re.compile(r'(?:PR opened|iteration pushed|blocked|run failed|quota reached|runner error|unresolved conflicts)')
# The line kind of each action name of the JSON document.
KINDS = {action: kind for kind, action in ACTIONS.items()}
# 3x5 pixel digits and '+', one string of 15 cells per glyph (rows top to bottom).
GLYPHS = {
    '0': '111101101101111', '1': '010110010010111', '2': '111001111100111',
    '3': '111001111001111', '4': '101101111001001', '5': '111100111001111',
    '6': '111100111101111', '7': '111001001001001', '8': '111101111101111',
    '9': '111101111001111', '+': '000010111010000',
}


def badge_label(attention):
    """The badge text of a document's 'attention': nothing for 0 or no number, the number
    up to 9, then '9+'."""
    if not isinstance(attention, int) or isinstance(attention, bool):
        return ''
    return get_badge_label(attention)


def disc_pixmap(size, rgb, label=''):
    """A plain colored disc as ARGB32 bytes in network byte order, with an anti-aliased edge.
    With a label, the label is drawn in white across the disc, as large as the disc allows."""
    r, g, b = rgb
    data = bytearray()
    center = (size - 1) / 2.0
    radius = size / 2.0 - 1
    cells_w = 4 * len(label) - 1  # 3 cells per glyph, 1 cell gap
    # Largest cell whose text box (cells_w x 5 cells) still fits in the disc.
    cell = 2 * radius / math.hypot(cells_w, 5)
    left = center - cells_w * cell / 2.0
    top = center - 5 * cell / 2.0
    for y in range(size):
        for x in range(size):
            distance = math.hypot(x - center, y - center)
            alpha = max(0.0, min(1.0, radius - distance + 0.5))
            pr, pg, pb = r, g, b
            if label and _glyph_on(label, int(math.floor((x - left) / cell)), int(math.floor((y - top) / cell))):
                pr = pg = pb = 255
            data += bytes((int(alpha * 255), pr, pg, pb))
    return bytes(data)


def _glyph_on(label, col, row):
    """Whether glyph cell (col, row), counted from the text's top left corner, is set in label."""
    if col < 0 or row < 0 or row >= 5:
        return False
    index, within = divmod(col, 4)
    if index >= len(label) or within >= 3:
        return False
    return GLYPHS[label[index]][row * 3 + within] == '1'


_PIXMAPS = {}


def icon_pixmaps(color, label=''):
    """The icon of a colour and badge label as [(width, height, ARGB32 bytes)], one per size
    of ICON_SIZES. Drawn once."""
    key = (color if color in DISC_COLORS else 'gray', label)
    if key not in _PIXMAPS:
        _PIXMAPS[key] = [(size, size, disc_pixmap(size, DISC_COLORS[key[0]], label)) for size in ICON_SIZES]
    return _PIXMAPS[key]


def menu_dots():
    """The small discs that precede a menu line, by colour name: (size, ARGB32 bytes)."""
    if 'dots' not in _PIXMAPS:
        _PIXMAPS['dots'] = {name: (MENU_DOT_SIZE, disc_pixmap(MENU_DOT_SIZE, DISC_COLORS[name])) for name in MENU_DOTS}
    return _PIXMAPS['dots']


def menu_model(doc):
    """The menu of a document, as the backends draw it: one entry per item, then Quit, after
    a separator unless the last item is Disable project (they share a section). An entry is {text, enabled, separator, icon, tooltip, kind, target, quit}; its
    kind and target are those open_menu_target reads."""
    def to_entry(item):
        kind = KINDS.get(item.get('action'), 'label')
        entry = {'text': _text(item.get('text')), 'enabled': bool(item.get('enabled')) and kind != 'separator',
                 'separator': kind == 'separator', 'icon': _text(item.get('icon')),
                 'tooltip': _text(item.get('tooltip')), 'kind': kind, 'target': _text(item.get('target')),
                 'quit': False}
        if item.get('items'):
            entry['children'] = [to_entry(child) for child in item['items']]
        return entry

    entries = [to_entry(item) for item in doc.get('items') or []]
    if not entries or entries[-1]['kind'] != 'disable':
        entries.append({'text': '', 'enabled': False, 'separator': True, 'icon': '', 'tooltip': '', 'kind': 'separator',
                        'target': '', 'quit': False})
    entries.append({'text': 'Quit', 'enabled': True, 'separator': False, 'icon': '', 'tooltip': '', 'kind': 'quit',
                    'target': '', 'quit': True})
    return entries


def tray_view(doc, project_dir):
    """Everything a backend draws for a document: {id, title, color, badge, pixmaps, dots,
    tooltip (lines), hover (the lines as one text of at most TOOLTIP_MAX characters), menu}."""
    folder = os.path.basename(project_dir.rstrip('\\/'))
    color = doc.get('color') if doc.get('color') in DISC_COLORS else 'gray'
    label = badge_label(doc.get('attention'))
    tooltip = [_text(line) for line in doc.get('tooltip') or [doc.get('project') or 'tgma']]
    return {'id': 'tgma-' + folder, 'title': 'tgma - ' + folder, 'color': color, 'badge': label,
            'pixmaps': icon_pixmaps(color, label), 'dots': menu_dots(), 'tooltip': tooltip,
            'hover': get_hover_text(tooltip, TOOLTIP_MAX), 'menu': menu_model(doc)}


def ticket_of(agent):
    """The ticket number a working implementer is on, or None."""
    if not agent or agent.get('state') != 'working':
        return None
    match = _TICKET.search(_text(agent.get('activity')))
    return match.group(1) if match else None


def outcome_line(log_path, number):
    """The last line of runner.log that says how ticket #number ended, without the date."""
    try:
        with open(log_path, encoding='utf-8', errors='replace') as stream:
            lines = stream.readlines()[-300:]
    except OSError:
        return ''
    marker = 'Issue #{}: '.format(number)
    found = ''
    for line in lines:
        if marker in line:
            text = line[line.index(marker):].strip()
            if _OUTCOME.search(text) or not found:
                found = text
    return found


def valid_your_turn(your_turn):
    """Whether the 'yourTurn' of a document holds counts read from GitHub."""
    if not isinstance(your_turn, dict) or not your_turn.get('ok'):
        return False
    prs, proposals = your_turn.get('prs'), your_turn.get('proposals')
    return (isinstance(prs, int) and not isinstance(prs, bool)
            and isinstance(proposals, int) and not isinstance(proposals, bool))


def notifications(old, new, log_path=''):
    """The (summary, body, urgent) notifications for the change from document old to new: a
    ticket that starts or ends, a role that stops on an error, and more work waiting for the
    user. Nothing for the first document: only changes are notified."""
    if old is None or new is None:
        return []
    before = {agent['role']: agent for agent in old.get('agents') or []}
    after = {agent['role']: agent for agent in new.get('agents') or []}
    result = []
    # The main implementer, and implementer-<n> of each ticket lane.
    roles = sorted(role for role in set(before) | set(after) if role == 'implementer' or role.startswith('implementer-'))
    for role in roles:
        old_ticket = ticket_of(before.get(role))
        new_ticket = ticket_of(after.get(role))
        # A ticket whose runner died did not finish: only the "stopped" notification says so.
        agent = after.get(role) or {}
        died = agent.get('state') == 'stopped' and agent.get('activity') == 'runner not running'
        if old_ticket and old_ticket != new_ticket and not died:
            body = outcome_line(log_path, old_ticket) if log_path else ''
            result.append(('tgma: ticket #{} finished'.format(old_ticket), body, False))
        if new_ticket and new_ticket != old_ticket:
            result.append(('tgma: ticket #{} started'.format(new_ticket), _text(after[role].get('activity')), False))
    for role, agent in after.items():
        if agent.get('state') == 'stopped' and (before.get(role) or {}).get('state') != 'stopped':
            result.append(('tgma: {} stopped'.format(role), _text(agent.get('activity')), True))
    old_turn = old.get('yourTurn')
    new_turn = new.get('yourTurn')
    if valid_your_turn(old_turn) and valid_your_turn(new_turn):
        message = get_your_turn_notification(old_turn, new_turn)
        if message:
            result.append(('tgma: your turn', message, False))
    return result


RUNNER_ACTIONS = {
    'pause': 'creates .tgma/state/pause',
    'resume': 'deletes .tgma/state/pause',
    'run': "starts the runner's scheduled task or systemd service, or the runner itself when none is "
           'registered; refused when runnerPid is running',
}


def get_print_once_lines(doc):
    """--print-once: the colour, the hover lines and the menu of a document, with what a
    click does."""
    lines = []
    if doc.get('project'):
        lines.append('Project: {}'.format(doc.get('project')))
    lines.append('Icon: {}'.format(doc.get('color')))
    lines.append('Tooltip:')
    lines += ['  ' + _text(line) for line in doc.get('tooltip') or []]
    lines.append('Menu:')
    for entry in menu_model(doc):
        kind, text, target = entry['kind'], entry['text'], entry['target']
        if entry['quit']:
            lines.append('  Quit -> closes the tray')
        elif entry['separator']:
            lines.append('  ---')
        elif kind in ('url', 'log'):
            lines.append('  {} -> opens {}'.format(text, target))
        elif kind == 'register':
            lines.append('  {} -> asks for confirmation, then registers the runner of {}'.format(text, target))
        elif kind == 'disable':
            lines.append('  {} -> asks for confirmation, then disables {}'.format(text, target))
        elif kind == 'dashboard':
            lines.append('  {} -> opens the dashboard window (a left/middle click on the icon does too)'.format(text))
        elif kind == 'session':
            lines.append('  {} -> opens a terminal in the project folder running the interactiveCli for {}'.format(
                text, target))
        elif kind == 'runner':
            lines.append('  {} -> {}'.format(text, RUNNER_ACTIONS.get(target, target)))
        elif kind == 'submenu':
            lines += get_submenu_print_lines(text, entry.get('children') or [])
        else:
            lines.append('  {} (label)'.format(text))
    return lines


def get_submenu_print_lines(text, children):
    """--print and --print-once: a submenu line, then its lines indented under it."""
    lines = ['  {} -> opens a submenu'.format(text)]
    for child in children:
        if child['kind'] == 'agent':
            lines.append('    {} -> asks for a run of the {} (request_agent.py)'.format(child['text'], child['target']))
        else:
            lines.append('    {} (label)'.format(child['text']))
    return lines


def read_tray_document(project_dir, register=False):
    """The document the icon shows, as --json prints it (plain JSON values). The Your turn
    counts are read from GitHub when they are due, so this can be slow: never call it from
    the thread that draws."""
    if register:
        register_current_project(project_dir)
    return json.loads(convert_to_tray_json(get_tray_data(True, project_dir)))


def start_thread(function):
    """Runs a function in a thread of its own, which never keeps the program alive."""
    thread = threading.Thread(target=function, daemon=True)
    thread.start()
    return thread


def icon_backend():
    """The module that draws the icon on this system."""
    return tray_icon_windows if ON_WINDOWS else tray_icon_linux


class TrayController:
    """What the icon does, with no window code: when the data is read again, what is
    notified and what a click runs. A backend draws it and calls tick, activate and click
    from its own loop. Slow work (reading the data, an action) runs in a thread of its own
    and comes back through backend.post, so that nothing here blocks the loop.

    The backend offers: update(view), post(function), notify(summary, body, urgent),
    confirm(question, warning) (True, False, or None when it cannot ask), notice(text) and
    quit()."""

    def __init__(self, project_dir, backend, clock=time.monotonic, spawn=start_thread):
        self.project_dir = project_dir
        self.backend = backend
        self.clock = clock
        self.spawn = spawn
        self.runner_log = runner_log(project_dir)
        self.doc = dict(LOADING)
        self.previous = None  # the last document read, for notifications
        self.last_valid_your_turn = None
        self.last_refresh = None
        self.last_mtime = None
        self.refreshing = False
        self.again = False  # a refresh was asked while one was running
        self.registered = False  # whether this project was added to the registry

    def start(self):
        """Shows the icon as it is before any data, then reads the data."""
        self.backend.update(tray_view(self.doc, self.project_dir))
        self.refresh()

    def marker_times(self):
        """When status.json and the your-turn-stale marker of a present or triage action
        last changed: a change of either means new data."""
        times = []
        for path in (status_file(self.project_dir), os.path.join(kit.state_dir(self.project_dir), 'your-turn-stale')):
            try:
                times.append(os.stat(path).st_mtime)
            except OSError:
                times.append(None)
        return tuple(times)

    def tick(self):
        """Called every POLL_SECONDS: reads the data again when a marker file changed, or
        after MAX_AGE_SECONDS."""
        times = self.marker_times()
        due = self.last_refresh is None or self.clock() - self.last_refresh >= MAX_AGE_SECONDS
        if times != self.last_mtime or due:
            self.last_mtime = times
            self.refresh()

    def refresh(self):
        """Reads the data in a thread of its own; apply() then runs in the backend's loop."""
        if self.refreshing:
            self.again = True
            return
        self.refreshing = True
        self.last_refresh = self.clock()
        # The first reading also adds this project to ~/.tgma/projects.json.
        register = not self.registered
        self.registered = True

        def work():
            try:
                doc = read_tray_document(self.project_dir, register)
            except Exception as error:  # read again at the next tick
                print('The tray data could not be read: {}'.format(error), file=sys.stderr)
                doc = None
            self.backend.post(lambda: self.refreshed(doc))

        self.spawn(work)

    def refreshed(self, doc):
        self.refreshing = False
        if doc is not None:
            self.apply(doc)
        if self.again:
            self.again = False
            self.refresh()

    def apply(self, doc):
        """Notifies what changed since the last document, then shows the new one."""
        previous = self.previous
        if (previous is not None and not valid_your_turn(previous.get('yourTurn'))
                and self.last_valid_your_turn is not None):
            # GitHub was not reachable last time: compare with the last counts that were read.
            previous = dict(previous, yourTurn=self.last_valid_your_turn)
        for summary, body, urgent in notifications(previous, doc, self.runner_log):
            self.backend.notify(summary, body, urgent)
        self.previous = doc
        if valid_your_turn(doc.get('yourTurn')):
            self.last_valid_your_turn = doc['yourTurn']
        self.doc = doc
        self.backend.update(tray_view(doc, self.project_dir))

    def activate(self):
        """A left (or middle) click on the icon opens this project's dashboard."""
        try:
            start_dashboard(self.project_dir)
        except OSError as error:
            print('Could not open the dashboard: {}'.format(error), file=sys.stderr)

    def click(self, entry):
        """A click on a menu entry (one of menu_model)."""
        if not entry or entry.get('separator') or not entry.get('enabled'):
            return
        if entry.get('quit'):
            self.quit()
            return
        cannot_ask = []

        def confirm(question):
            answer = self.backend.confirm(question, entry.get('kind') == 'disable')
            if answer is None:
                script = 'register-runner' if entry.get('kind') == 'register' else 'disable-project'
                cannot_ask.append('No dialog tool to ask for confirmation (zenity or kdialog). Run: {}'.format(
                    ' '.join(project_script_command(script, entry.get('target')))))
            return bool(answer)

        def work():
            try:
                outcome = open_menu_target(entry, self.project_dir, confirm)
            except Exception as error:
                outcome = {'notice': str(error), 'refresh': False}
            if cannot_ask:
                outcome['notice'] = cannot_ask[0]
            self.backend.post(lambda: self.clicked(outcome))

        self.spawn(work)

    def clicked(self, outcome):
        if outcome.get('notice'):
            self.backend.notice(outcome['notice'])
        if outcome.get('refresh'):
            self.refresh()
        if outcome.get('quit'):
            self.quit()

    def quit(self):
        """Quit closes this project's dashboard too, then the icon."""
        def work():
            try:
                kit.run(dashboard_command(self.project_dir, '--quit'), timeout=QUIT_TIMEOUT_SECONDS)
            except Exception as error:  # the icon leaves all the same
                print('Could not close the dashboard: {}'.format(error), file=sys.stderr)
            self.backend.post(self.backend.quit)

        self.spawn(work)


def _say(text):
    print(text, flush=True)


def run_icon(project_dir):
    """Shows the icon of a project until Quit. Returns the exit code: 0, or 2 when this
    desktop cannot show a tray icon. The output is a log: one line says when the tray
    started, and one when and why it ended."""
    backend = icon_backend()
    try:
        icon = backend.open_icon(project_dir, lambda: register_current_project(project_dir), _say)
    except backend.TrayUnavailable as error:
        _say(str(error))
        return 2
    if icon is None:
        _say('The tray is already running for this project.')
        return 0

    def stamp():
        return time.strftime('%Y-%m-%d %H:%M:%S')

    _say('{} Tray started (pid {}).'.format(stamp(), os.getpid()))
    controller = TrayController(project_dir, icon)
    try:
        icon.run(controller, POLL_SECONDS)
    except BaseException as error:
        _say('{} Tray exited: {}: {}'.format(stamp(), type(error).__name__, error))
        raise
    _say('{} Tray exited: its main loop ended (quit, or SIGTERM).'.format(stamp()))
    return 0


def check_icon(project_dir):
    """--check: 0 if the tray of this project runs, 3 if it does not, 2 if this desktop
    cannot show it. Prints the reason, if any."""
    backend = icon_backend()
    try:
        code, message = backend.check(project_dir)
    except backend.TrayUnavailable as error:
        code, message = 2, str(error)
    if message:
        _say(message)
    return code


# ---------------------------------------------------------------- command

def get_print_lines(data, project_dir):
    """--print: the instance lines, the hover text, then each menu line with what a click
    does."""
    lines = ['Instance:']
    lines += ['  ' + line for line in get_instance_lines(project_dir)]
    lines.append('Hover:')
    lines += ['  ' + line for line in get_hover_text(data['hover_lines'], TOOLTIP_MAX).split('\n')]
    lines.append('Menu:')
    pause = pause_file(project_dir)
    for line in data['lines']:
        kind = line['kind']
        text = line['text']
        target = line['target']
        if kind == 'url':
            lines.append('  {} -> opens {}'.format(text, target))
        elif kind == 'log':
            lines.append('  {} -> opens {} {}'.format(text, target, 'in Notepad' if ON_WINDOWS else 'with xdg-open'))
        elif kind == 'dashboard':
            lines.append('  {} -> opens the dashboard window (a left click on the icon does too)'.format(text))
        elif kind == 'session':
            lines.append('  {} -> opens a terminal in {} running the interactiveCli for {}'.format(
                text, project_dir, target))
        elif kind == 'runner':
            if target == 'pause':
                lines.append('  {} -> creates {}'.format(text, pause))
            elif target == 'resume':
                lines.append('  {} -> deletes {}'.format(text, pause))
            else:
                lines.append("  {} -> starts the runner's scheduled task, or the runner itself when none is "
                             'registered; refused when runnerPid is running'.format(text))
        elif kind == 'register':
            lines.append('  {} -> asks for confirmation, then registers the runner of {}'.format(text, target))
        elif kind == 'disable':
            lines.append('  {} -> asks for confirmation, then disables {}'.format(text, target))
        elif kind == 'separator':
            lines.append('  ---')
        elif kind == 'submenu':
            lines += get_submenu_print_lines(text, line['children'])
        else:
            lines.append('  {} (label)'.format(text))
    lines.append('  Quit -> closes the tray')
    return lines


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description='The tgma tray icon of one project.')
    parser.add_argument('--project-dir')
    parser.add_argument('--print', action='store_true', dest='print_')
    parser.add_argument('--json', action='store_true')
    parser.add_argument('--register', action='store_true')
    parser.add_argument('--print-once', action='store_true')
    parser.add_argument('--check', action='store_true')
    parser.add_argument('--notifications', nargs=2, metavar=('OLD', 'NEW'))
    parser.add_argument('--runner-log', default='')
    options = parser.parse_args(argv)
    if options.notifications:
        old, new = (kit.read_json(path) for path in options.notifications)
        for summary, body, urgent in notifications(old, new, options.runner_log):
            print('{}{} | {}'.format('[urgent] ' if urgent else '', summary, body))
        return 0
    if not options.project_dir:
        parser.error('--project-dir is required')
    try:
        project_dir = ps_compat.resolve_path(options.project_dir)
    except Exception as error:
        print(str(error), file=sys.stderr)
        return 1
    if options.check:
        return check_icon(project_dir)
    if options.register:
        register_current_project(project_dir)
    if options.print_:
        for line in get_print_lines(get_tray_data(False, project_dir), project_dir):
            print(line)
        return 0
    if options.json:
        print(convert_to_tray_json(get_tray_data(True, project_dir)))
        return 0
    if options.print_once:
        for line in get_print_once_lines(read_tray_document(project_dir)):
            print(line)
        return 0
    # Before the icon reads the state: what a checkout kept under the kit's old folder.
    adopted = kit.adopt_old_state(project_dir)
    if adopted:
        print(adopted)
    return run_icon(project_dir)


if __name__ == '__main__':
    sys.exit(main())
