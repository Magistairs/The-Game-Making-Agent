"""The tgma tray icon: what the tgma agents of one project are doing, as an icon in the
notification area with a hover text, a menu and desktop notifications. The same program on
Windows, Linux and macOS.

Everything the icon shows and does is decided here, with no window code: the data of one
project (get_tray_data), the menu and what a click does (open_menu_target), when the data is
read again, what is notified, the colours and the pixels of the icon. Three small backends
draw it: tray_icon_windows.py (the notification area, with ctypes), tray_icon_linux.py
(a StatusNotifierItem over D-Bus, with Gio) and tray_icon_macos.py (the menu bar, with
ctypes). The tray takes no decision: it shows, opens and notifies.

The menu's runner line has four states: Working (an implementer or maintenance agent runs,
whatever the schedule), Idle, Off (only when the pause flag is set) and Blocked (enabled but
unable to work: not scheduled, health stuck or no model backend available). Stopped
lanes add " - N error(s)" and turn the line red; otherwise it is green, blue, grey or orange
as in that order.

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
                 or gray), tooltip (lines), items (text, enabled, action: url, file, play,
                 register, disable, dashboard, session, runner or none, target) and agents
                 (role, state, activity, since).
  --register     First add this project to the per-user registry (~/.tgma/projects.json),
                 when it is a tgma project, so that existing projects get listed.
  --notifications OLD NEW
                 Print the notifications between two --json documents (files), and exit.
                 --runner-log names the runner.log that says how a ticket ended.
  --claude-config-dir DIR
                 Sets CLAUDE_CONFIG_DIR for the tray and what it starts (the logon entry has no
                 environment of its own).

A 'since' time is the ISO text of status.json.
"""
import kit

import argparse
import datetime
import hashlib
import json
import math
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time

import check_tgma_plugin
import clean_project
import dashboard_data
import design_docs
import pause_flag
import play_base
import project_registry
import ps_compat
import request_agent
import runner_health
import runner_status
import scheduler
import tray_icon_linux
import tray_icon_macos
import tray_icon_windows
import tray_mutex
import usage_lib
import your_turn

ON_WINDOWS = os.name == 'nt'
# Each refresh makes two gh list calls per project, about 120 an hour, against the 5,000 an
# hour of an authenticated user. An open PR left to the auto lane, an open prototype without
# open children and a closed milestone add a few calls of their own.
YOUR_TURN_REFRESH_SECONDS = 60
AGENTS_DIR = os.path.join(kit.PLUGIN_ROOT, 'agents')
# Longest tooltip Windows shows, and the limit of the public NotifyIcon.Text.
TOOLTIP_MAX = 127
REQUEST_TIMEOUT_SECONDS = 30  # request_agent.py only writes a file
PUBLIC_TOOLTIP_MAX = 63
# Width of the runner lines of the menu, in characters, their indent included: the systems
# size a menu to its longest line, so the tray sets the limit (about 420 pixels).
RUNNER_LINE_MAX = 64
# A working implementer lane is wider, so that the ticket's title can be recognised.
BUSY_LANE_LINE_MAX = 88
MENU_INDENT = '  '
# Why the Your turn count is unknown, as its menu line says it (docs/tray.md).
CAUSE_NO_GH = 'gh not installed'
CAUSE_NO_LOGIN = 'gh not logged in'
CAUSE_UNREACHABLE = 'GitHub not reachable'
CAUSE_NOT_READ = 'not read yet'  # no cache: nothing was read, so it is never stored
YOUR_TURN_CAUSES = (CAUSE_NO_GH, CAUSE_NO_LOGIN, CAUSE_UNREACHABLE)
# The most lanes the runner starts (parallelism, maintenanceLanes), as runner_steps clamps them.
MAX_TICKET_LANES = 10
MAX_MAINTENANCE_LANES = 4


def status_file(project_dir):
    return kit.project_path(project_dir, 'state', 'status.json')


def runner_log(project_dir):
    return kit.project_path(project_dir, 'state', 'runner.log')


def pause_file(project_dir):
    return kit.project_path(project_dir, 'state', 'pause')


def drain_file(project_dir):
    return kit.project_path(project_dir, 'state', 'drain')


def quit_marker(project_dir):
    """The file the settings window writes once disable_project.py succeeded: the tray quits
    when it sees it. disabled.json cannot serve: the script writes it before its last steps."""
    return kit.project_path(project_dir, 'state', 'tray-quit')


def your_turn_cache(project_dir):
    return kit.project_path(project_dir, 'state', 'your-turn.json')


def _get(data, name):
    """$data.name."""
    return ps_compat.get_property(data, name)


def _text(value):
    """[string]$value."""
    return dashboard_data.to_text(value)


_WHITE_SPACE = re.compile(r'\s+')
_TICKET = re.compile(r'#(\d+)')
# An activity that names its ticket and title; a lane line keeps only those two.
_TITLED_TICKET = re.compile(r'(?:Issue|Preparing|Implementing) (#\d+)(?: on \S+(?: \([^)]*\))?)?: (.*)', re.DOTALL)


# ---------------------------------------------------------------- data (no window code here)

def limit_text(text, max, keep=0):
    """Puts the text on one line and shortens it to 'max' characters with '...', between two
    words when the text that fits holds more than one, unless that leaves fewer than 'keep'
    characters."""
    text = ps_compat.trim(_WHITE_SPACE.sub(' ', _text(text)))
    if dashboard_data.utf16_length(text) <= max:
        return text
    cut = dashboard_data.utf16_cut(text, max - 3)
    if text[len(cut)] != ' ' and ' ' in cut and cut.rindex(' ') >= keep:
        cut = cut[:cut.rindex(' ')]
    return cut.rstrip() + '...'


def read_status_document(path):
    """The content of status.json, or None if the file is missing or invalid."""
    try:
        if not os.path.isfile(path):
            return None
        doc = ps_compat.parse_json(ps_compat.read_all_text(path))
        if not isinstance(_get(doc, 'agents'), dict):
            return None
        return doc
    except Exception:
        return None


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
        if not kit.process_alive(_text(owner)):
            gone.append(name)
    return gone


def read_agent_status(path):
    """The roles listed in status.json: a list of {role, state, activity, since, turns,
    max_turns, pid}, empty if the file is missing or invalid. A 'working' role whose process is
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
                        'turns': _get(value, 'turns'), 'max_turns': _get(value, 'maxTurns'), 'pid': _get(value, 'pid'),
                        'started_at': _get(value, 'startedAt'), 'worktree': _get(value, 'worktree')})
    return entries


def get_worktree_git_dir(worktree, project_dir):
    """The git folder the '.git' file of a worktree names, only if it is under the project's
    '.git/worktrees/', else None. A running agent can write that file, and git runs the
    commands of the config it leads to. The value is checked as text before anything resolves
    it: on Windows, resolving a UNC path contacts its host with the user's credentials."""
    pointer = os.path.join(worktree, '.git')
    try:
        if os.path.islink(pointer) or not os.path.isfile(pointer):
            return None
        with open(pointer, encoding='utf-8') as handle:
            key, _, value = handle.read(4096).partition(':')
        worktrees = os.path.join(project_dir, '.git', 'worktrees')
        allowed = os.path.normcase(os.path.realpath(worktrees))
        named = os.path.abspath(os.path.join(worktree, value.strip()))
        # Git may write the parent resolved or as the project is reached.
        if key != 'gitdir' or os.path.normcase(os.path.dirname(named)) not in (
                allowed, os.path.normcase(os.path.abspath(worktrees))):
            return None
        git_dir = os.path.realpath(named)
    except (OSError, ValueError):
        return None
    if os.path.normcase(os.path.dirname(git_dir)) != allowed:
        return None
    return git_dir


def get_worktree_change(worktree, project_dir):
    """When the worktree of a running agent last changed (ISO text): the newest file time of
    its git index and of its tracked and new files (ignored ones left out). None when
    unknown."""
    git_dir = get_worktree_git_dir(worktree, project_dir)
    if not git_dir:
        return None
    # Only names are listed: comparing contents would run the config's filters. The git folder
    # is passed, so '.git' is not read again. No optional locks: the tray must never hold the
    # index of a working agent.
    git = ['git', '--no-optional-locks', '-c', 'core.fsmonitor=false', '--git-dir=' + git_dir,
           '--work-tree=' + worktree]
    try:
        files = kit.run(git + ['ls-files', '-z', '--cached', '--others', '--exclude-standard'], cwd=worktree,
                        timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if files.code:
        return None
    times = []
    for name in [os.path.join(git_dir, 'index')] + files.out.split('\0'):
        if not name:
            continue
        path = os.path.join(worktree, name)
        # A deleted file changed its folder.
        for found in (path, os.path.dirname(path)):
            try:
                times.append(os.lstat(found).st_mtime)
                break
            except OSError:
                pass
    if not times:
        return None
    return datetime.datetime.fromtimestamp(max(times), datetime.timezone.utc).isoformat()


def format_live_run(agent, now, project_dir):
    """The end of the line of a working agent without a turn count (agy): its elapsed time and
    the time since its worktree last changed."""
    elapsed = format_age(_text(agent.get('started_at')), now).replace(' ago', '').replace('just now', '<1 min')
    changed = get_worktree_change(_text(agent.get('worktree')), project_dir)
    return ' ({}, changed {})'.format(elapsed, format_age(changed, now) if changed else 'unknown')


def format_age(since, now, ongoing=False):
    """'ongoing' words the age of work still running as a duration, not as a past moment."""
    date = kit.parse_time(since)
    if date is None:
        return 'unknown time'
    age = (now - date).total_seconds()
    if age < 60:
        return 'just started' if ongoing else 'just now'
    if age < 3600:
        amount, unit = age / 60, 'min'
    elif age < 86400:
        amount, unit = age / 3600, 'h'
    else:
        amount, unit = age / 86400, 'd'
    return ('for {} {}' if ongoing else '{} {} ago').format(int(math.floor(amount)), unit)


def get_overall_state(agents, paused=False):
    """'stopped', 'working', 'paused', 'quiet' (idle/on) or 'norun'.
    Agent pauses leave the runner idle while the pause flag is absent."""
    states = [_text(agent.get('state')).lower() for agent in agents or []]
    if 'stopped' in states:
        return 'stopped'
    if 'working' in states:
        return 'working'
    if paused:
        return 'paused'
    if not agents:
        return 'norun'
    return 'quiet'


RUNNER_STATE_COLORS = {'Working': 'green', 'Idle': 'blue', 'Blocked': 'orange', 'Off': 'gray'}


NO_BACKEND_TEXT = 'no model backend is available'


def has_no_backend(agents):
    """True when a lane is paused because no model backend is available."""
    return any(_text(agent.get('state')).lower() == 'paused'
               and NO_BACKEND_TEXT in _text(agent.get('activity')).lower() for agent in agents or [])


def get_runner_state(agents, paused, overall, unscheduled):
    """(label, colour, error count) of the menu's runner line. 'Working' when an agent works
    (stopped lanes are ignored), else 'Off' when paused, 'Blocked' when the runner cannot work
    (not scheduled, stuck, no model backend), else 'Idle'. Errors turn it red."""
    states = [_text(agent.get('state')).lower() for agent in agents or []]
    if 'working' in states:
        label = 'Working'
    elif paused:
        label = 'Off'
    elif unscheduled or overall == 'stuck' or has_no_backend(agents):
        label = 'Blocked'
    else:
        label = 'Idle'
    errors = states.count('stopped')
    return label, 'red' if errors else RUNNER_STATE_COLORS[label], errors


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
        doc = ps_compat.parse_json(ps_compat.read_all_text(path))
        for name, value in _get(doc, 'agents').items():
            at = _get(_get(value, 'cursor'), 'lastRunAt')
            if kit.parse_time(at):
                times[name] = at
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


# What each level lets the designer propose.
AMBITION_TOOLTIPS = {
    'essential': 'The designer proposes only what the current milestone needs',
    'beneficial': 'The designer also proposes features that clearly improve the core loop',
    'optional': 'The designer also proposes nice-to-haves and experiments',
}


def read_milestone(project_dir):
    """The current milestone: the `Current milestone:` line of the design docs ('to be
    proposed' when the phase skill wrote the marker), or 'none' when no doc has the line."""
    milestones = design_docs.read_milestones(project_dir)
    if not milestones:
        return 'none'
    return 'to be proposed' if milestones[0].lower().startswith('to be proposed') else milestones[0]


def read_latest_release(project_dir):
    """The latest version tag of the project, or 'none'."""
    try:
        # versionsort.suffix: a final tag sorts above its release candidates (v1.0.0 over v1.0.0-rc.1).
        done = kit.run(['git', '-c', 'versionsort.suffix=-', 'tag', '--list', 'v[0-9]*', '--sort=-version:refname'],
                       cwd=project_dir, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return 'none'
    tags = done.out.split() if done.code == 0 else []
    return tags[0] if tags else 'none'


def new_state_line(name, value, action, skill, tooltip):
    """'<name>: <value> (click to <action>)', which opens a session for 'skill'. A long value is
    cut to fit the menu, never the action."""
    start, end = name + ': ', ' (click to {})'.format(action)
    return new_menu_line(start + limit_text(value, RUNNER_LINE_MAX - len(start) - len(end)) + end, 'session', skill, tooltip)


def get_runner_controls(paused, draining):
    """Runner actions at the start of the details menu."""
    toggle = (new_menu_line('Resume Runner', 'runner', 'resume', 'Delete the pause flag: the runner works again', 'red')
              if paused else
              new_menu_line('Pause after current work', 'runner', 'pause', 'Create the pause flag: the running ticket ends, then nothing new starts'))
    drain = (new_menu_line('Stop draining', 'runner', 'stop-draining', 'Delete the drain flag: the runner takes new work again',
                           'red')
             if draining else
             new_menu_line('Finish PRs, then pause', 'runner', 'drain',
                           'Create the drain flag: no new ticket; open PRs are still merged, reviewed and iterated, then the runner pauses'))
    return [toggle, drain]


def get_project_submenu_lines(project_dir, repo_url):
    """Project information and actions under the project summary."""
    config = kit.read_config(project_dir)
    phase = _text(config.get('phase')).strip() or 'production'
    ambition = _text(config.get('ambition')).strip() or 'essential'
    lines = [
        new_menu_line('Disable project...', 'disable', project_dir,
                      'Remove the scheduled tasks and the logon entry of this project, and close this tray'),
        new_menu_line('Settings...', 'dashboard', project_dir, 'Open the settings window of this project'),
    ]
    if repo_url:
        lines.append(new_menu_line('Open GitHub repo', 'url', repo_url,
                                   'Open the repository of this project in the browser'))
    return lines + [
        new_state_line('Phase', phase, 'change', 'phase', 'Open a session with /tgma:phase to review or change the phase'),
        new_state_line('Release', read_latest_release(project_dir), 'prepare a release', 'release',
                       'Open a session with /tgma:release to prepare a release'),
        new_state_line('Milestone', read_milestone(project_dir), 'change', 'phase',
                       'Open a session with /tgma:phase to review or change the milestone'),
        new_state_line('Designer ambition', ambition, 'change', 'ambition',
                       AMBITION_TOOLTIPS.get(ambition, AMBITION_TOOLTIPS['essential']) +
                       '. Click to discuss a change in a session that opens a PR'),
    ]


def get_resume_lines(project_dir):
    """The line that continues the last interactive Claude session of the project folder, or
    no line when none can be resumed."""
    if not invoke_data_action('interactive', dashboard_data.RESUME_SESSION, project_dir=project_dir)['ok']:
        return []
    return [new_menu_line('Resume last Claude session', 'session', dashboard_data.RESUME_SESSION,
                          'Open a terminal that continues the last Claude session you had in the project folder')]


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
    if project_info.get('active') and project_info.get('every'):
        return 'next run: within {} minutes'.format(project_info['every'])
    return 'next run: none planned'


def new_menu_line(text, kind='label', target='', tooltip='', icon=''):
    """One menu line. 'kind' is 'url', 'log', 'dashboard', 'session' ('target' is the skill,
    'skill:number' ('unblock' takes several numbers, with commas), or dashboard_data.RESUME_SESSION), 'runner', 'register',
    'disable', 'play' (play_base.py, 'target' is 'start' or 'stop'), 'agent' (asks for a run of the agent 'target'), 'submenu' (its lines are in
    'children'), 'separator', 'quit' (added by menu_model and --print), or 'label' (no click). 'icon' names the color of its dot
    ('green', 'red') or is empty."""
    return {'text': text, 'kind': kind, 'target': target, 'tooltip': tooltip, 'icon': icon}


def get_play_lines(project_dir):
    """The Play line, a label while the game starts, then the Stop line while the game starts
    or runs. No line when the project has no play command and no game runs."""
    texts = play_base.TEXTS
    running = play_base.get_running(project_dir)
    if not running:
        if not play_base.get_launch(project_dir)[0]:
            return []
        return [new_menu_line(texts['play'], 'play', 'start', texts['play_tip'])]
    if running.get('Starting'):
        line = new_menu_line(texts['starting'], tooltip=texts['busy'])
    else:
        line = new_menu_line(texts['running'], 'play', 'start', texts['running_tip'])
    return [line, new_menu_line(texts['stop'], 'play', 'stop', texts['stop_tip'])]


def get_run_agent_lines(agents, requested, trigger_texts, repo_url, log, now):
    """The periodic agents, with their own status and trigger progress in a maintenance submenu."""
    by_role = {agent['role'].lower(): agent for agent in agents}
    lines = []
    for name in scheduler.PERIODIC_ORDER:
        agent = by_role.get(name)
        if agent and agent['state'].lower() in ('working', 'stopped'):
            line = get_agent_menu_line(agent, repo_url, log, now)
        elif name in requested:
            line = new_menu_line('{} - requested'.format(name),
                                 tooltip='The runner will run the {} at its next step'.format(name))
        else:
            line = new_menu_line(name, 'agent', name, 'Ask the runner to run the {} at its next step'.format(name))
        trigger = trigger_texts.get(name)
        if trigger:
            line['text'] += ' - ' + trigger
            line['tooltip'] += ' - ' + trigger
        lines.append(line)
    return lines


def get_lanes(project_dir):
    """Every lane the config gives, maintenance lanes first: (its entry in status.json, its
    name in the menu, whether it is a maintenance lane)."""
    try:
        config = dashboard_data.read_project_config(project_dir)
    except Exception:
        config = None

    def count(key, least, most):
        number = kit.parse_int32(_text(_get(config, key)))
        return 1 if number is None or number < least else min(number, most)

    lanes = [('maintenance-{}'.format(n), 'maintenance' if n == 1 else 'maintenance-{}'.format(n), True)
             for n in range(1, count('maintenanceLanes', 0, MAX_MAINTENANCE_LANES) + 1)]
    # The main run is ticket lane 1: its entry is plain 'implementer'.
    lanes += [('implementer' if n == 1 else 'implementer-{}'.format(n), 'implementer-{}'.format(n), False)
              for n in range(1, count('parallelism', 1, MAX_TICKET_LANES) + 1)]
    return lanes


def get_free_lane_line(document, role, name, paused, next_run):
    """The line of a lane that runs nothing: 'implementer-1: idle (no ready ticket)' with the
    reason the runner wrote for it (laneReasons of status.json), cut to fit the menu, its
    tooltip in full. Without a reason the next run, and only 'paused' while the runner is Off."""
    reason = _get(_get(document, 'laneReasons'), role)
    if paused or not isinstance(reason, str) or not reason.strip():
        return new_menu_line('{}: {}'.format(name, 'paused' if paused else 'idle - ' + next_run),
                             tooltip='Nothing runs on this lane')
    start = '{}: idle ('.format(name)
    room = RUNNER_LINE_MAX - len(MENU_INDENT) - len(start) - 1
    return new_menu_line(start + limit_text(reason, room) + ')', tooltip='{} - {}'.format(reason.strip(), next_run))


def new_log_line(text, log, tooltip=''):
    """A line that opens the runner log, or a label with the 'reason' why it cannot when
    there is no log."""
    if os.path.isfile(log):
        return new_menu_line(text, 'log', log, tooltip)
    return dict(new_menu_line(text, 'label', '', tooltip), reason='No runner log yet')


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
                'started_at': agent.get('started_at'), 'worktree': agent.get('worktree'),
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


_LANE_ROLE = re.compile(r'maintenance-\d+', re.IGNORECASE)


def get_lane_echoes(document, agents):
    """The maintenance-<n> roles of status.json whose line only repeats the one of the agent
    they run, mapped to that agent's role: it is 'working' or 'stopped' in 'agents'. The agent
    is read from the document, as a lane whose runner is gone loses its activity in 'agents'."""
    active = {_text(agent['role']).lower(): agent['role'] for agent in agents
              if _text(agent.get('state')).lower() in ('working', 'stopped')}
    echoes = {}
    for name, value in (_get(document, 'agents') or {}).items():
        runs = re.fullmatch(runner_status.LANE_ACTIVITY.format(r'(\S+)'), _text(_get(value, 'activity')))
        if _LANE_ROLE.fullmatch(name) and dashboard_data.equals(_get(value, 'state'), 'working') \
                and runs and runs.group(1).lower() in active:
            echoes[name] = active[runs.group(1).lower()]
    return echoes


def get_agent_menu_line(agent, repo_url, log, now, busy_lane=False, project_dir=None):
    """'busy_lane' marks the line of a working implementer lane: its ticket is written as
    '#<n> <title>', within BUSY_LANE_LINE_MAX. 'project_dir' is needed for an agent with a
    worktree, which only the runner lines have."""
    state = _text(agent.get('state'))
    q_state = _text(agent.get('queue_state'))
    q_reason = _text(agent.get('queue_reason'))
    if q_state and state.lower() not in ('working', 'stopped'):
        text = '{}: {} - {}'.format(agent['role'], q_state, limit_text(q_reason, 100))
        if ps_compat.is_true(agent.get('last_run_at')):
            text += ' (last run {})'.format(format_age(_text(agent.get('last_run_at')), now))
        text = limit_text(text, 200)
        if q_state.lower() in ('next', 'queued'):
            return new_log_line(text, log, q_reason)
        return new_menu_line(text, 'label', '', q_reason)
    text = '{}: {}'.format(agent['role'], state)
    activity = _text(agent.get('activity'))
    if state.lower() != 'never run':
        # A running agent shows its turns, as turns/maxTurns, and how long it has been at it.
        working = state.lower() == 'working'
        turns = ''
        if agent.get('turns') is not None and agent.get('max_turns') is not None and working:
            turns = ' [{}/{} turns]'.format(_text(agent.get('turns')), _text(agent.get('max_turns')))
        # A long activity gives way, so that the turns and the age stay on the menu line.
        if agent.get('worktree') and working:
            end = format_live_run(agent, now, project_dir)
        else:
            end = '{} ({})'.format(turns, format_age(agent.get('since'), now, working))
        line_max = BUSY_LANE_LINE_MAX if busy_lane else RUNNER_LINE_MAX
        room = max(line_max - len(MENU_INDENT) - len(text + ' - ' + end), 12)
        titled = _TITLED_TICKET.fullmatch(activity) if busy_lane else None
        label = '{} {}'.format(*titled.groups()) if titled else activity
        # A ticket's title keeps its first 20 characters, even when a word is then cut.
        keep = len(titled.group(1)) + 1 + 20 if titled else 0
        short = limit_text(label, room, keep)
        number = _TICKET.search(label)
        if number and number.group(0) not in short:
            # The ticket number stays: the words before it give way.
            short = limit_text(label[number.start():], room)
        text = '{} - {}{}'.format(text, short, end)
    tip = activity
    if q_reason:
        tip = q_reason
    ticket = _TICKET.search(activity)
    if ticket:
        if repo_url:
            return new_menu_line(text, 'url', '{}/issues/{}'.format(repo_url, ticket.group(1)), tip)
        return dict(new_menu_line(text, 'label', '', tip), reason='No origin remote')
    return new_log_line(text, log, tip)


def register_current_project(project_dir='.'):
    """Adds this project to the registry when it is a tgma project. Never fails the tray."""
    try:
        if os.path.isfile(kit.config_path(project_dir)):
            project_registry.add_tgma_project(project_dir)
    except Exception as error:
        print('WARNING: {}'.format(error), file=sys.stderr)


def read_your_turn_cache(path):
    """The cached list of .tgma/state/your-turn.json: {ok, items (your_turn.get_items), clean,
    sessions (triage_rule.get_session_tickets), fetched_at}, or None if missing, invalid or of
    an older version of the kit."""
    try:
        if not os.path.isfile(path):
            return None
        doc = ps_compat.parse_json(ps_compat.read_all_text(path))
        if not isinstance(doc, dict) or 'ok' not in doc or 'items' not in doc:
            return None
        ok = ps_compat.is_true(doc['ok'])
        if ok and not your_turn.valid_items(doc['items']):
            return None
        sessions = [{'number': ps_compat.to_int(_get(item, 'number')), 'title': _text(_get(item, 'title')),
                     'waitsFor': _text(_get(item, 'waitsFor'))}
                    for item in dashboard_data.as_array(_get(doc, 'sessionTickets')) if isinstance(item, dict)]
        turn = {'ok': ok, 'items': doc['items'] if ok else None, 'clean': ok and ps_compat.is_true(_get(doc, 'clean')),
                'sessions': sessions, 'fetched_at': kit.parse_time(_get(doc, 'fetchedAt'))}
        if not ok:
            cause = _get(doc, 'cause')
            turn['cause'] = cause if cause in YOUR_TURN_CAUSES else CAUSE_UNREACHABLE
        return turn
    except Exception:
        return None


def get_your_turn_cause(error):
    """The cause of YOUR_TURN_CAUSES for a failed your_turn.read_your_turn, never its text."""
    result = error.result if isinstance(error, kit.CommandError) else None
    if result is None or result.argv[0] != 'gh':
        return CAUSE_UNREACHABLE
    if result.code == kit.NOT_FOUND:
        return CAUSE_NO_GH
    # gh exits with 4 when it needs a login.
    if result.code == 4 or re.search(r'HTTP 401|gh auth login|not logged in', result.err, re.IGNORECASE):
        return CAUSE_NO_LOGIN
    return CAUSE_UNREACHABLE


def write_your_turn_cache(path, ok, items, clean, sessions, now, cause=''):
    """Writes the Your turn cache without BOM; filesystem failures never crash the tray."""
    try:
        dir = os.path.dirname(path)
        if dir and not os.path.isdir(dir):
            os.makedirs(dir, exist_ok=True)
        doc = {
            'ok': bool(ok),
            'items': items,
            'clean': bool(clean),
            'sessionTickets': sessions,
            'fetchedAt': kit.format_time(now),
        }
        if cause:
            doc['cause'] = cause
        payload = kit.to_json(doc, None)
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


def update_your_turn_cache_if_due(dir, path, now):
    cached = read_your_turn_cache(path)
    if test_your_turn_cache_fresh(cached, now) and not test_your_turn_stale(cached, path):
        return cached
    try:
        turn = dict(your_turn.read_your_turn(dir), ok=True, fetched_at=now)
    except Exception as error:
        turn = {'ok': False, 'items': None, 'clean': False, 'sessions': [], 'fetched_at': now,
                'cause': get_your_turn_cause(error)}
    write_your_turn_cache(path, turn['ok'], turn['items'], turn['clean'], turn['sessions'], now, turn.get('cause', ''))
    return turn


def get_attention_count(turn):
    """How many items wait for the human, all kinds together. 0 when GitHub was not read,
    never a guess."""
    return (your_turn.count_items(turn['items']) + len(turn.get('sessions') or [])) if turn and turn.get('ok') else 0


# The menu line of each kind of item of your_turn.get_items, with a count first.
TURN_LINES = {'review': ('PR to review', 'PRs to review'), 'prototype': ('prototype to try', 'prototypes to try'),
              'triage': ('to triage', 'to triage'), 'decide': ('to decide', 'to decide'),
              'tech': ('tech guidance item', 'tech guidance items'),
              'phase': ('milestone done: choose the next phase', 'milestones done: choose the next phase'),
              'blocked': ('blocked ticket', 'blocked tickets')}


def get_your_turn_lines(turn):
    """The counted Your Turn summary and each kind of waiting work in the main menu."""
    if not turn or not turn['ok']:
        cause = turn.get('cause', CAUSE_UNREACHABLE) if turn else CAUSE_NOT_READ
        return [new_menu_line('Items waiting for you: unknown - ' + cause)]
    total = get_attention_count(turn)
    summary = '{} item{} waiting for you'.format(total, '' if total == 1 else 's')
    lines = [new_menu_line(summary)]
    if not total:
        if turn['clean']:
            lines.append(new_menu_line(clean_project.CLEAN_PROJECT_LINE, 'session', 'phase'))
        return lines
    lines[0] = new_menu_line(summary + ':', 'session', 'present', 'Open the full presentation of the project')
    for item in turn['items']:
        count = len(item['numbers'])
        # The decide skill needs to know that these issues wait for technical guidance.
        target = 'tech' if item['kind'] == 'tech' else item['skill']
        line = new_menu_line(MENU_INDENT + '{} {}'.format(count, TURN_LINES[item['kind']][count != 1]), 'session', target)
        if item['kind'] == 'blocked':
            line.update(target='unblock:' + ','.join(str(number) for number in item['numbers']),
                        tooltip='Open one interactive session to unblock them one after the other')
        lines.append(line)
    lines += get_session_lines(turn.get('sessions') or [])
    return lines


# The runner and Your turn lines of the hover text.
HOVER_TEXTS = {
    'on': 'Runner On', 'off': 'Runner Off', 'unscheduled': 'Runner not scheduled', 'working': 'working', 'quiet': 'idle', 'paused': 'paused',
    'stopped': 'error', 'norun': 'not run yet', 'turn': 'Your turn: {}', 'none': 'none', 'unknown': 'unknown',
    'kinds': {'review': ('PR', 'PRs'), 'prototype': ('prototype', 'prototypes'), 'triage': ('to triage', 'to triage'),
              'decide': ('to decide', 'to decide'), 'tech': ('tech guidance', 'tech guidance'),
              'phase': ('milestone done', 'milestones done'), 'blocked': ('blocked', 'blocked')},
    'stuck': 'stuck', 'draining': 'draining',
}


HEALTH_SECONDS = 60  # runner_health lists the processes at most this often
_HEALTH = {}


def get_runner_health(project_dir, project_info, now):
    """runner_health.get_health of the project, read at most every HEALTH_SECONDS, with the
    schedule of 'project_info'. None when it cannot be read."""
    cached = _HEALTH.get(project_dir)
    if cached and (now - cached[0]).total_seconds() < HEALTH_SECONDS:
        return cached[1]
    try:
        info = project_info or {}
        health = runner_health.get_health(project_dir, schedule={
            'registered': info.get('registered'), 'active': info.get('active'), 'next': info.get('next'),
            'every': info.get('every')}, now=now)
    except Exception:
        health = None
    _HEALTH[project_dir] = (now, health)
    return health


def schedule_problem(project_info):
    """The reason a known project's runner cannot start on its own, or an empty string."""
    if not project_info or not project_info.get('exists') or not project_info.get('schedule_readable', True):
        return ''
    if project_info.get('registered') is False:
        return 'No runner schedule is registered.'
    if project_info.get('active') is False:
        return 'The registered runner schedule is inactive.'
    return ''


def format_runner_line(project_name, paused, pause_text, overall, draining=False, unscheduled=False):
    """'<project>: Runner On - idle'. A pause says its own state, and a drain says 'draining'."""
    word = HOVER_TEXTS['unscheduled' if unscheduled else 'on']
    if paused:
        word = HOVER_TEXTS['off'] + (': ' + pause_text if pause_text else '')
    if not (paused and overall == 'paused'):  # every agent can be paused without the pause flag (quota wait)
        word += ' - ' + HOVER_TEXTS[overall]
    if draining:
        word += ' - ' + HOVER_TEXTS['draining']
    return '{}: {}'.format(project_name, word)


def format_turn_line(turn):
    """'Your turn: 4 (2 PRs, 1 to triage, 1 blocked)'."""
    if not turn or not turn.get('ok'):
        return HOVER_TEXTS['turn'].format(HOVER_TEXTS['unknown'])
    total = get_attention_count(turn)
    if not total:
        return HOVER_TEXTS['turn'].format(HOVER_TEXTS['none'])
    parts = ['{} {}'.format(len(item['numbers']), HOVER_TEXTS['kinds'][item['kind']][len(item['numbers']) != 1])
             for item in turn['items']]
    sessions = len(turn.get('sessions') or [])
    if sessions:
        parts.append('{} interactive session{}'.format(sessions, '' if sessions == 1 else 's'))
    return HOVER_TEXTS['turn'].format('{} ({})'.format(total, ', '.join(parts)))


def get_session_lines(sessions):
    """The counted interactive-session tickets, as a submenu of actionable issue numbers."""
    if not sessions:
        return []
    parent = new_menu_line(MENU_INDENT + '{} to do in an interactive session'.format(len(sessions)), 'submenu')
    parent['children'] = []
    for ticket in sessions:
        text = '#{} {}: {}'.format(ticket['number'], limit_text(ticket['title'], 24), ticket['waitsFor'])
        parent['children'].append(new_menu_line(limit_text(text, RUNNER_LINE_MAX), 'session',
                                               'session-ticket:{}'.format(ticket['number']),
                                               '{} - waits for: {}'.format(ticket['title'], ticket['waitsFor'])))
    return [parent]


def get_your_turn_notification(previous, current):
    """A notification message when the total increased between two valid readings, else None."""
    if get_attention_count(current) <= get_attention_count(previous):
        return None
    return format_turn_line(current)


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
    queue_by_role = dashboard_data.get_queue_by_role(doc)
    last_runs = read_last_run_times(os.path.join(os.path.dirname(status_path), 'counters.json'))
    agents = sort_agents_by_queue(get_agent_list(read_agent_names(AGENTS_DIR), entries, last_runs), queue_by_role)
    echoes = get_lane_echoes(doc, agents)
    repo_url = dashboard_data.get_web_url(project_dir)
    now = kit.utc_now()
    flag = pause_flag.get_pause_flag(pause_file(project_dir))
    paused = bool(flag)
    draining = pause_flag.get_drain_flag(drain_file(project_dir))
    pause_text = pause_flag.format_pause_text(flag)
    overall = get_overall_state(entries, paused)
    project_info = None
    try:
        project_info = project_registry.get_project_info(project_dir)
    except Exception:
        pass
    health = get_runner_health(project_dir, project_info, now)
    if health and health.get('verdict') == 'stuck':
        overall = 'stuck'
    if refresh_your_turn and repo_url:
        turn = update_your_turn_cache_if_due(project_dir, cache, now)
    else:
        turn = read_your_turn_cache(cache)
    trigger_texts = read_trigger_texts(doc)

    # Section 1: the project submenu, Play, a plain session and the last one, if any.
    lines = []
    problem = schedule_problem(project_info)
    project_tip = 'Project summary: disable, settings, repository, phase, release, milestone, designer ambition'
    project_line = new_menu_line('{} (See Summary)'.format(project_name), 'submenu', '', project_tip)
    project_line['children'] = get_project_submenu_lines(project_dir, repo_url)
    lines.append(project_line)
    if problem:
        lines.append(new_menu_line('Register runner for {}...'.format(project_name), 'register', project_dir,
                                   'Register the scheduled runner for this project'))
    lines += get_play_lines(project_dir)
    lines.append(new_menu_line('Chat with Claude', 'session', '',
                               'Open a terminal with a plain Claude session in the project folder'))
    lines += get_resume_lines(project_dir)

    # Section 2: the runner controls and the lane status lines in the main menu.
    lines.append(new_menu_line('', 'separator'))
    runner_state, runner_color, errors = get_runner_state(entries, paused, overall, bool(problem))
    runner_label = runner_state + (' - {} error{}'.format(errors, '' if errors == 1 else 's') if errors else '')
    runner_tip = format_runner_line(project_name, paused, pause_text, overall, draining, unscheduled=bool(problem))
    if problem:
        runner_tip += ' - {} Click Register runner for {}... to fix it.'.format(problem, project_name)
    backend_note = next((_text(agent.get('activity')) for agent in entries if has_no_backend([agent])), '')
    blocked_reason = ''
    if runner_state == 'Blocked':
        if problem:
            blocked_reason = problem
        elif health and health.get('verdict') == 'stuck':
            blocked_reason = runner_health.format_reason(health)
            runner_tip += ' - ' + blocked_reason
        else:
            blocked_reason = backend_note
            if backend_note:
                runner_tip += ' - ' + backend_note
    runner_line = new_menu_line('Runner: {}'.format(runner_label), 'submenu', '', runner_tip, runner_color)
    details = runner_line['children'] = get_runner_controls(paused, draining)
    if blocked_reason:
        details.append(new_menu_line(MENU_INDENT + limit_text(blocked_reason, RUNNER_LINE_MAX - len(MENU_INDENT))))
    lines.append(runner_line)
    active = {agent['role']: agent for agent in agents if _text(agent.get('state')).lower() in ('working', 'stopped')}
    next_run = format_next_run_text(project_info)
    lanes = get_lanes(project_dir)
    has_maintenance = any(maintenance for _role, _name, maintenance in lanes)
    # The main runner owns merges, cross-reviews and final reviews as well as the first implementer slot.
    for role in ('merge', 'reviewer'):
        agent = active.pop(role, None)
        if agent and (agent['state'].lower() == 'working' or 'implementer' not in active):
            active['implementer'] = agent
    maintenance_agents = get_run_agent_lines(agents, request_agent.get_requested_agents(project_dir), trigger_texts,
                                             repo_url, log, now) if has_maintenance else []
    maintenance_lines = []

    def add_runner_line(line, role, line_max=RUNNER_LINE_MAX):
        line['text'] = limit_text(line['text'], line_max - len(MENU_INDENT))
        lines.append(line)
        for note in (line.get('reason'), trigger_texts.get(role) if role else None):
            if not note:
                continue
            joined = '{} - {}'.format(lines[-1]['text'], note)
            if len(joined) <= line_max - len(MENU_INDENT):
                lines[-1]['text'] = joined
            else:
                lines.append(new_menu_line(MENU_INDENT + note))

    for role, name, maintenance in lanes:
        agent = active.pop(role, None)
        if maintenance:
            ran = active.pop(echoes.get(role), None)
            activity = (ran or agent or {}).get('activity', '')
            match = re.fullmatch(runner_status.LANE_ACTIVITY.format(r'(\S+)'), _text(activity))
            # A lane can have its heartbeat but no separate active agent yet.
            agent_name = 'Idle'
            if agent and agent['state'].lower() == 'working':
                agent_name = ran['role'] if ran else match.group(1) if match else 'Working'
            line = new_menu_line('{}: {}'.format(name.capitalize(), agent_name), 'submenu',
                                 tooltip=_text(activity) or 'Nothing runs on this lane')
            line['children'] = maintenance_agents
            maintenance_lines.append(line)
            continue
        if agent:
            busy = agent['state'].lower() == 'working'
            add_runner_line(get_agent_menu_line(dict(agent, role=name), repo_url, log, now, busy, project_dir),
                            agent['role'], BUSY_LANE_LINE_MAX if busy else RUNNER_LINE_MAX)
        else:
            add_runner_line(get_free_lane_line(doc, role, name, paused, next_run), None)
    for agent in active.values():
        if not has_maintenance or agent['role'] not in scheduler.PERIODIC_ORDER:
            add_runner_line(get_agent_menu_line(agent, repo_url, log, now, project_dir=project_dir), agent['role'])
    lines.extend(maintenance_lines)

    # Section 3: Your Turn. The icon then adds Quit (menu_model).
    lines.append(new_menu_line('', 'separator'))
    lines += get_your_turn_lines(turn)

    # Hover tooltip: the runner state and the Your turn counts (what waits first), then the
    # agents.
    attention = get_attention_count(turn)
    runner_line = format_runner_line(project_name, paused, pause_text, overall, draining, unscheduled=bool(problem))
    if overall == 'stuck':
        runner_line += ': ' + runner_health.format_reason(health)
    hover_lines = [limit_text(runner_line, 80),
                   format_turn_line(turn)]
    if attention > 0:
        hover_lines.reverse()
    agent_hover = []
    for agent in agents:
        if agent['role'] in echoes:
            continue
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
    hover_lines += agent_hover

    return {
        'overall': overall,
        'project': project_name,
        'paused': paused,
        'hover_lines': hover_lines,
        'lines': lines,
        'agents': sort_agents_by_queue(entries, queue_by_role),
        'your_turn': turn,
        'attention': attention,
    }


def get_instance_lines(project_dir='.'):
    """--print: how a second tray is kept out. Looks for the mutex without taking it."""
    if kit.on_mac():
        return ['One tray per project: the tray locks {} (--print does not take it)'.format(
            tray_icon_macos.lock_path(project_dir))]
    if not ON_WINDOWS:
        return ['One tray per project: the tray owns a D-Bus name (--print does not look for it)']
    lines = ['Mutex: {} (--print does not take it)'.format(tray_mutex.get_tray_mutex_name(project_dir))]
    if tray_mutex.test_tray_mutex(project_dir):
        lines.append('A tray runs for this project: a second start exits at once')
    else:
        lines.append('No tray runs for this project: a start runs one')
    return lines


COLORS = {'working': 'green', 'quiet': 'blue', 'paused': 'red', 'stopped': 'red', 'norun': 'blue', 'stuck': 'orange'}
ACTIONS = {'url': 'url', 'log': 'file', 'label': 'none', 'register': 'register', 'disable': 'disable',
           'dashboard': 'dashboard', 'session': 'session', 'runner': 'runner', 'agent': 'agent', 'submenu': 'submenu',
           'play': 'play', 'separator': 'separator'}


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
    turn = data['your_turn'] or {'ok': False, 'items': None}
    return {
        'project': data['project'],
        'paused': bool(data['paused']),
        'state': data['overall'],
        'color': COLORS.get(data['overall']),
        'attention': ps_compat.to_int(data['attention']),
        'tooltip': list(data['hover_lines']),
        'items': items,
        'agents': agents,
        'yourTurn': {'ok': turn['ok'], 'items': turn['items'], 'sessions': turn.get('sessions') or []},
    }


def convert_to_tray_json(data):
    """--json: the data of get_tray_data, with the names its readers know."""
    return kit.to_json(convert_to_tray_document(data), None)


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
    ('xfce4-terminal', ['-x']),  # -e takes one command string, -x the rest of argv
    ('kitty', []),
    ('alacritty', ['-e']),
    ('xterm', ['-e']),
)


def terminal_command(exe, arguments, project_dir, claude_config_dir=None):
    """The command that opens a new terminal in the project folder running [exe] +
    arguments, or None when no terminal is found. On Windows: Windows Terminal when it is
    installed, else a PowerShell window that stays open. On macOS: the application that opens
    .command files, Terminal unless the user chose another. 'claude_config_dir' is set inside the
    terminal: one that is already open would not read the environment of this command."""
    parts = [exe] + list(arguments)
    if not ON_WINDOWS:
        if claude_config_dir:
            parts = ['env', 'CLAUDE_CONFIG_DIR=' + claude_config_dir] + parts
        if kit.on_mac():
            return ['open', write_terminal_script(parts, project_dir)]
        for name, flags in TERMINAL_CANDIDATES:
            terminal = shutil.which(name)
            if terminal:
                return [terminal] + list(flags) + parts
        return None
    command = '& ' + ' '.join("'" + part.replace("'", "''") + "'" for part in parts)
    if claude_config_dir:
        command = "$env:CLAUDE_CONFIG_DIR = '{}'; {}".format(claude_config_dir.replace("'", "''"), command)
    # Windows PowerShell 5.1 is part of Windows: this system call needs nothing installed.
    terminal = shutil.which('wt.exe')
    if terminal:
        command = command.replace(';', '\\;')  # a bare ; starts another command of Windows Terminal
        return [terminal, '-d', project_dir.rstrip('\\'), '--', 'powershell.exe', '-NoProfile', '-Command', command]
    return ['powershell.exe', '-NoProfile', '-NoExit', '-Command', command]


def write_terminal_script(parts, project_dir):
    """macOS: a script that runs a command in the project folder, and removes itself first.
    Driving Terminal with AppleScript would need a permission of the user."""
    handle, path = tempfile.mkstemp(prefix='tgma-', suffix='.command')
    with os.fdopen(handle, 'w', encoding='utf-8') as stream:
        stream.write('#!/bin/sh\nrm -f "$0"\ncd {} || exit 1\nexec {}\n'.format(
            shlex.quote(project_dir), ' '.join(shlex.quote(part) for part in parts)))
    os.chmod(path, 0o700)
    return path


def log_command(path):
    """The command that shows a log file."""
    if ON_WINDOWS:
        return ['notepad.exe', path]
    return ['open', '-t', path] if kit.on_mac() else ['xdg-open', path]


def open_url(url):
    """Opens a web address in the user's browser."""
    if ON_WINDOWS:
        os.startfile(url)  # noqa: the shell's "open", as Start-Process does
        return None
    return start_process(['open' if kit.on_mac() else 'xdg-open', url])


def project_script_command(name, project_dir):
    """The command of a kit script that takes the project folder: 'register-runner' or
    'disable-project'."""
    return dashboard_data.kit_script_command(name, project_dir)


def invoke_data_action(action, skill='', number='', project_dir='.'):
    """Runs a dashboard_data action (pause, resume, drain, stop-draining, interactive) and
    returns its outcome: {ok, message}, and the command for interactive."""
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


def play_game(project_dir, target):
    """Runs play_base.py for a Play ('start') or Stop line, waits for it, then opens the URL
    it prints. Returns the message of a failure, or '': a start ended by Stop prints none."""
    options = ['--stop'] if target == 'stop' else []
    done = kit.run(kit.script_command('play_base', '--project-dir', project_dir, *options))
    if done.code != 0:
        return done.err.strip()
    if done.text:
        open_url(done.text)
    return ''


def start_session(target, project_dir='.'):
    """A new terminal in the project folder, running the CLI that dashboard_data resolved
    for the skill 'target' ('skill:number' for one item), claude under the profile recorded for
    the project. Returns the outcome of the resolution: when its 'ok' is false, nothing started
    and 'message' is to show."""
    skill, _, number = target.partition(':')
    data = invoke_data_action('interactive', skill, number, project_dir=project_dir)
    if not data.get('ok'):
        return data
    profile = project_registry.get_project_profile(project_dir) if data.get('cli') == 'claude' else None
    command = terminal_command(_text(data.get('exe')), [_text(part) for part in data.get('args') or []], project_dir,
                               profile)
    if not command:
        return {'ok': False, 'message': 'No supported terminal emulator on PATH.'}
    try:
        start_process(command, cwd=project_dir)
    except OSError as error:
        return {'ok': False, 'message': str(error)}
    return data


def count_runs(project_dir):
    """How many runs of this project's runner are in progress (main run and lanes)."""
    import stop_runner  # only now: it loads the whole runner
    return len(stop_runner.get_passes(kit.state_dir(project_dir)))


def stop_command(project_dir):
    """The command by which Quit stops this project's runner at once and leaves it paused."""
    return kit.script_command('stop_runner', '--project-dir', project_dir, '--by', QUIT_OWNER)


def get_quit_question(project_dir, runs):
    """The question of Quit while 'runs' runs are in progress."""
    return ("Quit '{}'?\n\n{} in progress will be stopped at once, and {} unpushed work is lost.").format(
        os.path.basename(project_dir.rstrip('\\/' if ON_WINDOWS else '/')),
        '1 run' if runs == 1 else '{} runs'.format(runs), 'its' if runs == 1 else 'their')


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
    of the window code: a function that takes the text of get_menu_question (or
    get_quit_question) and returns True for Yes; without it a 'register' or 'disable' line
    does nothing, nor does 'quit' during a run. Returns {notice, refresh}: a message to show
    (or ''), and whether the tray is to read its data again. A project that was disabled, or
    whose runner Quit stopped, adds 'quit': the tray is to close."""
    kind = _text(line.get('kind'))
    target = _text(line.get('target'))
    usage = kind
    if kind in ('session', 'runner', 'agent', 'play'):
        usage += ':' + target.partition(':')[0]  # the skill, without the number of its item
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
    elif kind == 'play':
        outcome['notice'] = play_game(project_dir, target)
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
    elif kind == 'quit':
        runs = count_runs(project_dir)
        if not runs or (confirm is not None and confirm(get_quit_question(project_dir, runs))):
            done = kit.run(stop_command(project_dir), timeout=STOP_TIMEOUT_SECONDS)
            if done.code == 0:
                outcome['quit'] = True
            else:
                # The tray stays: a run may still be alive.
                outcome['notice'] = 'Could not stop the runner: {}'.format(
                    done.err.strip() or done.out.strip() or 'exit code {}'.format(done.code))
                outcome['refresh'] = True
    return outcome


# ---------------------------------------------------------------- icon (shared by every system)

POLL_SECONDS = 5  # never read the data more often
MAX_AGE_SECONDS = 30  # read it at least this often, for the "x min ago" texts
QUIT_TIMEOUT_SECONDS = 10  # Quit never waits longer for the dashboard to close
DISABLE_TIMEOUT_SECONDS = 120  # the longest wait for disable_project.py
STOP_TIMEOUT_SECONDS = 300  # for stop_runner.py: killed midway, it would leave runs suspended
QUIT_OWNER = 'tray-quit'  # the owner ('by') of the pause that Quit leaves
QUIT_TIP = ('Stops everything of this project at once: runner, settings window and tray. It all comes back at the '
            'next login or Claude session. To stop for good: Disable project...')
DISC_COLORS = {
    'green': (0x32, 0xCD, 0x32),
    'blue': (0x1E, 0x90, 0xFF),
    'red': (0xFF, 0x00, 0x00),
    'orange': (0xFF, 0x8C, 0x00),
    'gray': (0x80, 0x80, 0x80),
}
ICON_SIZES = (16, 22, 24, 32, 48)
MENU_DOT_SIZE = 12
MENU_DOTS = ('green', 'blue', 'orange', 'red', 'gray')
# What the icon shows before the first reading.
LOADING = {'color': 'gray', 'tooltip': ['tgma', 'Loading...'], 'items': [], 'agents': []}
_OUTCOME = re.compile(r'(?:PR opened|iteration pushed|blocked|run failed|quota reached|provider error on|runner error'
                      r'|unresolved conflicts)')
# The line kind of each action name of the JSON document.
KINDS = {action: kind for kind, action in ACTIONS.items()}
# The badge digits and '+' as round-capped strokes: each glyph is a tuple of polylines through
# (x, y) points, x from 0 to 2 and y from 0 to 4 (top to bottom).
GLYPHS = {
    '0': (((.6, 0), (1.4, 0), (2, .7), (2, 3.3), (1.4, 4), (.6, 4), (0, 3.3), (0, .7), (.6, 0)),),
    '1': (((.3, .9), (1.1, 0), (1.1, 4)), ((.3, 4), (1.9, 4))),
    '2': (((0, .7), (.6, 0), (1.4, 0), (2, .7), (2, 1.3), (0, 4), (2, 4)),),
    '3': (((0, .5), (.6, 0), (1.4, 0), (2, .6), (2, 1.4), (1.4, 2), (.8, 2)),
          ((1.4, 2), (2, 2.6), (2, 3.4), (1.4, 4), (.6, 4), (0, 3.5))),
    '4': (((1.5, 4), (1.5, 0), (0, 2.8), (2, 2.8)),),
    '5': (((1.9, 0), (.1, 0), (0, 1.8), (1.3, 1.8), (2, 2.5), (2, 3.3), (1.3, 4), (.6, 4), (0, 3.5)),),
    '6': (((1.8, .3), (1.3, 0), (.8, 0), (0, 1.2), (0, 3.3), (.6, 4), (1.4, 4), (2, 3.3), (2, 2.7), (1.4, 2),
           (.6, 2), (0, 2.6)),),
    '7': (((0, 0), (2, 0), (.7, 4)),),
    '8': (((.6, 0), (1.4, 0), (2, .6), (2, 1.4), (1.4, 2), (.6, 2), (0, 1.4), (0, .6), (.6, 0)),
          ((.6, 2), (0, 2.6), (0, 3.4), (.6, 4), (1.4, 4), (2, 3.4), (2, 2.6), (1.4, 2))),
    '9': (((.2, 3.7), (.7, 4), (1.2, 4), (2, 2.8), (2, .7), (1.4, 0), (.6, 0), (0, .7), (0, 1.3), (.6, 2),
           (1.4, 2), (2, 1.4)),),
    '+': (((1, 1), (1, 3)), ((0, 2), (2, 2))),
}
# The badge text box, as a share of the largest one that fits in the disc.
TEXT_SCALE = 0.75
# The 9 of a '9+' badge: pixels shorter than a single 9 and pixels to the left, at 22 px.
NINE_PLUS_SHRINK = 2
NINE_PLUS_SHIFT = 2


def badge_label(attention):
    """The badge text of a document's 'attention': nothing for 0 or no number, the number
    up to 9, then '9+'."""
    if not isinstance(attention, int) or isinstance(attention, bool) or attention <= 0:
        return ''
    return '9+' if attention > 9 else str(attention)


def disc_pixmap(size, rgb, label=''):
    """A plain colored disc as ARGB32 bytes in network byte order, with an anti-aliased edge.
    With a label, the label is drawn in white in the middle of the disc, with anti-aliased
    edges."""
    data = bytearray()
    center = (size - 1) / 2.0
    radius = size / 2.0 - 1
    strokes = _label_strokes(label, center, radius, size)
    for y in range(size):
        for x in range(size):
            distance = math.hypot(x - center, y - center)
            alpha = max(0.0, min(1.0, radius - distance + 0.5))
            white = 0.0
            if strokes:
                white = max(0.0, min(1.0, max(half - _segment_distance(x, y, *segment) for segment, half in strokes) + 0.5))
            data.append(int(alpha * 255))
            data += bytes(int(round(channel + (255 - channel) * white)) for channel in rgb)
    return bytes(data)


def _glyph_segments(char, left, top, cell):
    """The strokes of one glyph whose point (0, 0) falls at (left, top), in pixels."""
    return [(left + x1 * cell, top + y1 * cell, left + x2 * cell, top + y2 * cell)
            for line in GLYPHS[char] for (x1, y1), (x2, y2) in zip(line, line[1:])]


def _label_strokes(label, center, radius, size):
    """The strokes of a badge label as [(segment, half its width)], in pixels. One glyph is centred;
    '9+' keeps the 9 near that size, NINE_PLUS_SHRINK pixels shorter and NINE_PLUS_SHIFT
    pixels to the left (at 22 px, scaled with the icon), with a small + in the gap between
    the 9 and the disc edge, touching neither."""
    if not label:
        return []
    cells_w = 4 * len(label) - 1  # 3 cells per glyph, 1 cell gap
    if label == '9+':
        cells_w = 3
    # The text box is cells_w x 5 cells; its diagonal is TEXT_SCALE of the disc's diameter.
    cell = TEXT_SCALE * 2 * radius / math.hypot(cells_w, 5)
    half = max(0.45 * cell, 0.75)  # half the stroke width; never too thin to read at 16 px
    if label == '9+':
        unit = size / 22.0
        cell -= NINE_PLUS_SHRINK * unit / 4  # the glyph is 4 cells tall
        left = center - cell - NINE_PLUS_SHIFT * unit
        segments = _glyph_segments('9', left, center - 2 * cell, cell)
        nine_right = left + 2 * cell + half
        margin = max(1.5 * unit, 1.5)  # free pixels on each side of the +
        plus_half = max(0.6 * half, 0.6)
        reach = (center + radius - nine_right - 2 * margin) / 2.0  # half the room for the +
        arm = max(min(reach - plus_half, 0.8 * cell), plus_half)
        middle = nine_right + margin + reach
        plus = [(middle - arm, center, middle + arm, center), (middle, center - arm, middle, center + arm)]
        return [(segment, half) for segment in segments] + [(segment, plus_half) for segment in plus]
    # Where point (0, 0) of the first glyph falls: half a cell inside the box, for the stroke.
    left = center - (cells_w - 1) * cell / 2.0
    segments = []
    for index, char in enumerate(label):
        segments += _glyph_segments(char, left + 4 * index * cell, center - 2 * cell, cell)
    return [(segment, half) for segment in segments]


def _segment_distance(x, y, x1, y1, x2, y2):
    """The distance from point (x, y) to the segment from (x1, y1) to (x2, y2)."""
    dx, dy = x2 - x1, y2 - y1
    along = max(0.0, min(1.0, ((x - x1) * dx + (y - y1) * dy) / (dx * dx + dy * dy)))
    return math.hypot(x - x1 - along * dx, y - y1 - along * dy)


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
    """The menu of a document, as the backends draw it: one entry per item, then a separator
    and Quit. An entry is {text, enabled, separator, icon, tooltip, kind, target, quit}; its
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
    entries.append({'text': '', 'enabled': False, 'separator': True, 'icon': '', 'tooltip': '', 'kind': 'separator',
                    'target': '', 'quit': False})
    entries.append({'text': 'Quit', 'enabled': True, 'separator': False, 'icon': '', 'tooltip': QUIT_TIP, 'kind': 'quit',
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
    activity = _text(agent.get('activity'))
    if activity.startswith(('Final review of ', 'Merging ', 'Generating the assets of ', 'Merge: ')):
        return None
    match = _TICKET.search(activity)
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


def valid_your_turn(turn):
    """Whether the 'yourTurn' of a document holds a list read from GitHub."""
    return (isinstance(turn, dict) and bool(turn.get('ok')) and your_turn.valid_items(turn.get('items'))
            and isinstance(turn.get('sessions', []), list))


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
        # Nor did one that stop_runner.py ended, and that is no error: nothing is notified.
        agent = after.get(role) or {}
        activity = _text(agent.get('activity'))
        died = agent.get('state') == 'stopped' and activity == 'runner not running'
        ended = agent.get('state') == 'paused' and activity.startswith(runner_status.STOP_ACTIVITY)
        if old_ticket and old_ticket != new_ticket and not died and not ended:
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
    'pause': 'creates {pause}',
    'resume': 'deletes {pause}',
    'drain': 'creates {drain}',
    'stop-draining': 'deletes {drain}',
}


def describe_menu_line(line, pause_path, folder):
    """--print and --print-once: a menu line with what a click does, then the lines of its
    submenu. 'pause_path' and 'folder' are how the pause flag and the project folder are
    named."""
    kind, text, target = line['kind'], line['text'], line['target']
    if kind == 'separator':
        return ['  ---']
    if kind == 'submenu':
        return get_submenu_print_lines(text, line.get('children') or [], pause_path, folder)
    if kind == 'quit':
        action = 'stops the runner at once (asks first during a run), then closes the settings window and the tray'
    elif kind in ('url', 'log'):
        action = 'opens {}'.format(target)
    elif kind == 'register':
        action = 'asks for confirmation, then registers the runner of {}'.format(target)
    elif kind == 'disable':
        action = 'asks for confirmation, then disables {}'.format(target)
    elif kind == 'dashboard':
        action = 'opens the settings window (a left/middle click on the icon does too)'
    elif kind == 'play':
        action = ('stops the game' if target == 'stop' else
                  'starts the latest base branch and opens its URL (play_base.py)')
    elif kind == 'session':
        action = 'opens a terminal in {} running the interactiveCli {}'.format(folder, session_words(target))
    elif kind == 'runner':
        action = RUNNER_ACTIONS.get(target, target).format(
            pause=pause_path, drain=os.path.join(os.path.dirname(pause_path), 'drain'))
    else:
        return ['  {} (label)'.format(text)]
    return ['  {} -> {}'.format(text, action)]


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
        lines += describe_menu_line(entry, '.tgma/state/pause', 'the project folder')
    return lines


def session_words(target):
    """What a session line runs, for --print and --print-once."""
    if target == dashboard_data.RESUME_SESSION:
        return 'on its last interactive session'
    return 'for ' + target.replace(':', ' ') if target else 'with no skill'


def get_submenu_print_lines(text, children, pause_path='.tgma/state/pause', folder='the project folder'):
    """A submenu line and its recursively indented entries."""
    lines = ['  {} -> opens a submenu'.format(text.strip())]
    for child in children:
        if child['kind'] == 'agent':
            lines.append('    {} -> asks for a run of the {} (request_agent.py)'.format(child['text'], child['target']))
        else:
            lines += ['  ' + line for line in describe_menu_line(child, pause_path, folder)]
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
    if kit.on_mac():
        return tray_icon_macos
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
        self.quitting = False
        self.registered = False  # whether this project was added to the registry

    def start(self):
        """Lifts the pause of an earlier Quit, shows the icon as it is before any data, says
        when the project's Claude profile lacks tgma, then reads the data."""
        try:
            pause_flag.lift_pause_flag(pause_file(self.project_dir), QUIT_OWNER)
        except OSError as error:
            print('Could not lift the pause of Quit: {}'.format(error), file=sys.stderr)
        try:
            os.remove(quit_marker(self.project_dir))  # one left by a window while no tray ran
        except OSError:
            pass
        self.backend.update(tray_view(self.doc, self.project_dir))
        self.warn_profile()
        self.refresh()

    def warn_profile(self):
        try:
            warning = check_tgma_plugin.get_profile_warning(self.project_dir)
        except Exception as error:  # the icon is shown all the same
            print('Could not check the Claude profile: {}'.format(error), file=sys.stderr)
            return
        if warning:
            _say(warning)
            self.backend.notify('tgma: plugin missing', warning, False)

    def marker_times(self):
        """When status.json, the your-turn-stale marker of a present or triage action and the
        state of the game started by Play last changed: a change of one means new data."""
        times = []
        for path in (status_file(self.project_dir), os.path.join(kit.state_dir(self.project_dir), 'your-turn-stale'),
                     play_base.state_file(self.project_dir)):
            try:
                times.append(os.stat(path).st_mtime)
            except OSError:
                times.append(None)
        return tuple(times)

    def tick(self):
        """Called every POLL_SECONDS: reads the data again when a marker file changed, or
        after MAX_AGE_SECONDS. A project disabled from the settings window's bar, which wrote
        the quit marker once the script succeeded, closes the tray as its own Disable
        project... line does."""
        if os.path.exists(quit_marker(self.project_dir)):
            self.quit()
            return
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
        """A left (or middle) click on the icon opens this project's settings window."""
        try:
            start_dashboard(self.project_dir)
        except OSError as error:
            print('Could not open the settings window: {}'.format(error), file=sys.stderr)

    def click(self, entry):
        """A click on a menu entry (one of menu_model)."""
        if not entry or entry.get('separator') or not entry.get('enabled'):
            return
        cannot_ask = []

        def confirm(question):
            answer = self.backend.confirm(question, entry.get('kind') in ('disable', 'quit'))
            if answer is None:
                if entry.get('kind') == 'quit':
                    command = stop_command(self.project_dir)
                else:
                    script = 'register-runner' if entry.get('kind') == 'register' else 'disable-project'
                    command = project_script_command(script, entry.get('target'))
                cannot_ask.append('No dialog tool to ask for confirmation (zenity or kdialog). Run: {}'.format(
                    ' '.join(command)))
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
        """Closes this project's settings window, then the icon. The runner is not touched: the
        Quit line stops it before (open_menu_target), a disabled project ends its ticket first."""
        if self.quitting:
            return
        self.quitting = True

        def work():
            try:
                kit.run(dashboard_command(self.project_dir, '--quit'), timeout=QUIT_TIMEOUT_SECONDS)
            except Exception as error:  # the icon leaves all the same
                print('Could not close the settings window: {}'.format(error), file=sys.stderr)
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
    for line in data['lines'] + [new_menu_line('', 'separator'), new_menu_line('Quit', 'quit')]:
        lines += describe_menu_line(line, pause, project_dir)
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
    parser.add_argument('--claude-config-dir')
    options = parser.parse_args(argv)
    if options.claude_config_dir:
        os.environ['CLAUDE_CONFIG_DIR'] = options.claude_config_dir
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
    return run_icon(project_dir)


if __name__ == '__main__':
    sys.exit(main())
