"""Event counters and cursors of the periodic agents.

Keeps <state>/counters.json: for each agent, its cursor (where its last run started) and
the number of events newer than that cursor. No Claude call, and nothing here starts an
agent. See docs/runner.md (Agent triggers).

Public functions:
- update_agent_counters: recounts the events newer than each cursor.
- test_agent_trigger: tells whether an agent is due.
- new_agent_cursor, then reset_agent_counters: taken at the start of an agent's run, and
  applied when it ends.
- request_first_pass: the first pass of an onboarded project. As a command:

    python3 plugin/scripts/agent_counters.py --project-dir . --first-pass

The objects are dicts:
  counters state  {<agent>: {'cursor': {'gitSha', 'eventTime', 'transcriptTime', 'lastRunAt',
                  'failedRuns'}, 'counters': {<counter>: count}}}, the keys of counters.json
  cursor          'git_sha', 'time' (an aware datetime)
  event           'id', 'time' (an aware UTC datetime)
  trigger         'agent', 'due', 'requested', 'missing', 'missing_by', 'overdue',
                  'last_run_at', 'counters', 'health_drift'
  health drift    'drifted', 'ratio_drifted', 'duration_drifted', 'budget_exceeded',
                  'ratio_growth_percent', 'duration_growth_percent', 'ratio_threshold',
                  'duration_threshold'

Times are aware datetimes. In counters.json they are text, written as the PowerShell
runner writes them (see _cursor_text and _date_text), since both read the same file.
"""
import argparse
import datetime
import fnmatch
import json
import math
import os
import re
import sys

import kit
import ps_compat
import request_agent
import runner_environment
import runner_native
import runner_state
import runner_status
import runner_steps

COUNTER_NAMES = ['mergedPrs', 'userSessions', 'refusals', 'blockedTickets']

# 'setbacks' is a threshold only: refusals plus blocked tickets.
THRESHOLD_NAMES = COUNTER_NAMES + ['setbacks']


def _read_trigger_defaults():
    return json.loads(ps_compat.read_all_text(os.path.join(kit.PLUGIN_ROOT, 'config', 'trigger-defaults.json')))


# An agent is due as soon as one of its event thresholds is reached: there is no wall-clock
# gate. .tgma/config.json overrides these, key by key (triggers.<agent>).
# The defaults are the one source in plugin/config/trigger-defaults.json (docs/runner.md,
# Agent triggers, shows them; a test keeps both equal). For the designer they are the sync
# mode ones; propose mode reads the queue instead (see QUEUE_KEYS and the designer run).
TRIGGER_DEFAULTS_DOC = _read_trigger_defaults()
TRIGGER_DEFAULTS = {agent: dict(thresholds) for agent, thresholds in TRIGGER_DEFAULTS_DOC.items()}

# Keys of triggers.designer for propose mode: not event thresholds, so test_agent_trigger
# ignores them. Their defaults are in the designer run.
QUEUE_KEYS = ['readyBelow', 'proposedBelow', 'mergedPrsBetweenProposals']

# Phases (config key phase, missing = production) in which each agent is active; see
# docs/runner.md (Agents by phase). An agent not listed here is active in every phase.
PHASE_AGENTS = {
    'playtester': ['prototype', 'production', 'expansion', 'release', 'live'],
    'gardener': ['production', 'expansion', 'release', 'live'],
    'marketing': ['production', 'release', 'live'],
    'release': ['release', 'live'],
}

# The agents of the first pass (request_first_pass). The maintenance lanes run them one at a
# time (runner_steps).
FIRST_PASS_AGENTS = ['gardener', 'designer']

# Old names of agents, still read from the config (with a warning, see test_trigger_config).
LEGACY_TRIGGER_NAMES = {'auditor': 'playtester'}

# The gardener's health drift: percent growth since its last run that triggers it early.
# Constants, the backstop of the test budget (docs/vision.md, Test budget).
RATIO_GROWTH_PERCENT = 20
DURATION_GROWTH_PERCENT = 50
# Key of triggers.gardener for the absolute test duration (0 disables).
TEST_BUDGET_DEFAULT = TRIGGER_DEFAULTS['gardener'].pop('testBudgetSeconds')


def _key(table, name):
    """The key of a table as a PowerShell table finds it (the case is ignored), or None."""
    if name in table:
        return name
    lowered = str(name).lower()
    for key in table:
        if key.lower() == lowered:
            return key
    return None


def _contains(names, name):
    """names -contains name: the case is ignored."""
    lowered = str(name).lower()
    return any(str(item).lower() == lowered for item in names)


def _number_text(value):
    """A JSON value inside a text, as PowerShell writes it: 2.0 is '2'."""
    if isinstance(value, float) and not isinstance(value, bool):
        if value == int(value) and abs(value) < 1e15:
            return str(int(value))
        return repr(value)
    return ps_compat.to_text(value)


def _number(value):
    """[double]$value: nothing is 0, a text is read as a number."""
    if value is None or value == '':
        return 0.0
    return float(value)


def _round2(value):
    """[Math]::Round(value, 2): the value times 100, rounded to the nearest even."""
    return round(value * 100) / 100


def test_agent_active_in_phase(agent=''):
    known = _key(PHASE_AGENTS, agent)
    if known is None:
        return True
    phase = ps_compat.to_text(runner_native.get_opt(runner_state.CONFIG, 'phase', 'production'))
    if not phase:
        phase = 'production'
    return _contains(PHASE_AGENTS[known], phase)


def get_trigger_keys(agent=''):
    """The event thresholds an agent has: its defaults, and mergedPrs, which the plan
    presets set."""
    keys = ['mergedPrs']
    known = _key(TRIGGER_DEFAULTS, agent)
    if known is not None:
        keys += list(TRIGGER_DEFAULTS[known])
    return ps_compat.unique(keys)


def get_tracked_agents():
    """The agents with defaults, then those that only the config names."""
    names = list(TRIGGER_DEFAULTS)
    triggers = runner_native.get_opt(runner_state.CONFIG, 'triggers', None)
    if isinstance(triggers, dict):
        for name in triggers:
            if _key(LEGACY_TRIGGER_NAMES, name) is not None:
                continue
            if not _contains(names, name):
                names.append(name)
    return names


def get_trigger_config(agent=''):
    """triggers.<agent> of the config. An old key (triggers.auditor) answers for its new
    agent (playtester) unless the config also has the new key."""
    triggers = runner_native.get_opt(runner_state.CONFIG, 'triggers', None)
    custom = runner_native.get_opt(triggers, agent, None)
    if not ps_compat.is_true(custom):
        for old, new in LEGACY_TRIGGER_NAMES.items():
            if new.lower() == str(agent).lower():
                custom = runner_native.get_opt(triggers, old, None)
    return custom


def test_threshold_value(value=None):
    """True for a number of 0 or more. A text that holds a number is not one."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    if isinstance(value, int) and not -2 ** 63 <= value < 2 ** 63:
        return False
    return value >= 0


def get_trigger_thresholds(agent=''):
    result = {}
    known = _key(TRIGGER_DEFAULTS, agent)
    if known is not None:
        result.update(TRIGGER_DEFAULTS[known])
    custom = get_trigger_config(agent)
    if ps_compat.is_true(custom):
        for name in get_trigger_keys(agent):
            value = runner_native.get_opt(custom, name, None)
            if test_threshold_value(value):
                result[name] = value
    return result


def test_trigger_config():
    """Only warns: a key or value that cannot be used leaves the default in place."""
    triggers = runner_native.get_opt(runner_state.CONFIG, 'triggers', None)
    if not isinstance(triggers, dict):
        return
    for agent, value in triggers.items():
        old = _key(LEGACY_TRIGGER_NAMES, agent)
        if old is not None:
            runner_status.write_log('Warning: triggers.{} is the old name of triggers.{}. Rename it; it is still read for now.'.format(
                agent, LEGACY_TRIGGER_NAMES[old]))
        if not isinstance(value, dict):
            continue
        agent_keys = get_trigger_keys(agent)
        if agent.lower() == 'designer':
            agent_keys = agent_keys + QUEUE_KEYS
        elif agent.lower() == 'gardener':
            agent_keys = agent_keys + ['testBudgetSeconds']
        for key, item in value.items():
            if not _contains(agent_keys, key):
                runner_status.write_log('Warning: unknown key triggers.{}.{} ignored. Known keys: {}.'.format(
                    agent, key, ', '.join(agent_keys)))
            elif item is not None and not test_threshold_value(item):
                runner_status.write_log("Warning: triggers.{}.{} '{}' is not a number of 0 or more. Using the default.".format(
                    agent, key, _number_text(item)))


# The form PowerShell's ConvertFrom-Json takes for a date, and the one of a date written
# as a text by PowerShell ([string] of a date: month/day/year, whole seconds).
_ISO_DATE = re.compile(r'^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(\.\d+)?(Z|[+-]\d{2}(?::?\d{2})?)?$')
_TEXT_DATE = re.compile(r'^(\d{1,2})/(\d{1,2})/(\d{4}) (\d{1,2}):(\d{2}):(\d{2})$')


def _json_date(text):
    """What PowerShell's ConvertFrom-Json makes of a text that holds an ISO date: the
    moment and its kind, 'utc' (ends with Z), 'local' (has an offset: the local time of
    that moment) or 'none' (no zone: the time as written). None for any other text."""
    if not isinstance(text, str) or not _ISO_DATE.match(text):
        return None
    zone = _ISO_DATE.match(text).group(8)
    moment = kit.parse_time(text if zone else text + 'Z')
    if moment is None:
        return None
    if zone and zone != 'Z':
        return moment.astimezone(), 'local'
    return moment, ('utc' if zone else 'none')


def _cursor_text(value):
    """[string]$value for a time of counters.json: PowerShell reads an ISO date of the file
    as a date, whose text is month/day/year with whole seconds and no zone."""
    found = _json_date(value)
    if found:
        return found[0].strftime('%m/%d/%Y %H:%M:%S')
    return ps_compat.to_text(value)


def _date_text(value):
    """A time of a JSON file as PowerShell writes it back after reading it: an ISO date
    loses the zeros that end its fraction. Any other value is kept."""
    found = _json_date(value)
    if not found:
        return value
    moment, kind = found
    text = moment.strftime('%Y-%m-%dT%H:%M:%S')
    if moment.microsecond:
        text += '.{:06d}'.format(moment.microsecond).rstrip('0')
    if kind == 'utc':
        return text + 'Z'
    if kind == 'local':
        offset = moment.strftime('%z')
        return '{}{}:{}'.format(text, offset[:3], offset[3:5])
    return text


def convert_to_utc_time(value=None):
    """An aware UTC datetime, or None if the value is not a date. A text without a zone
    counts as UTC. Reads ISO 8601 and the month/day/year text of _cursor_text."""
    if isinstance(value, datetime.datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=datetime.timezone.utc)
        return value.astimezone(datetime.timezone.utc)
    text = ps_compat.trim(ps_compat.to_text(value))
    if not text:
        return None
    match = _TEXT_DATE.match(text)
    if match:
        month, day, year, hour, minute, second = (int(part) for part in match.groups())
        try:
            return datetime.datetime(year, month, day, hour, minute, second, tzinfo=datetime.timezone.utc)
        except ValueError:
            return None
    return kit.parse_time(text + 'Z') or kit.parse_time(text)


def format_utc_time(time=None):
    """The round-trip form of .NET ('o') in UTC: 7 decimals and a Z."""
    time = time.astimezone(datetime.timezone.utc)
    return '{}.{:06d}0Z'.format(time.strftime('%Y-%m-%dT%H:%M:%S'), time.microsecond)


# ---------------------------------------------------------------- state file

def get_counters_path():
    return os.path.join(runner_state.STATE_DIR, 'counters.json')


def read_agent_counters():
    """The content of counters.json as a table of agents. Empty if there is no file.
    Raises if the file cannot be read."""
    state = {}
    path = get_counters_path()
    if not os.path.isfile(path):
        return state
    doc = ps_compat.parse_json(ps_compat.read_all_text(path))
    agents = runner_native.get_opt(doc, 'agents', None)
    if not isinstance(agents, dict):
        raise kit.KitError('counters.json has no "agents" object.')
    for name, value in agents.items():
        cursor = runner_native.get_opt(value, 'cursor', None)
        counters = runner_native.get_opt(value, 'counters', None)
        entry = {
            'cursor': {
                'gitSha': ps_compat.to_text(runner_native.get_opt(cursor, 'gitSha', '')),
                'eventTime': _cursor_text(runner_native.get_opt(cursor, 'eventTime', '')),
                'transcriptTime': _cursor_text(runner_native.get_opt(cursor, 'transcriptTime', '')),
                'lastRunAt': _date_text(runner_native.get_opt(cursor, 'lastRunAt', None)),
                'failedRuns': ps_compat.to_int(runner_native.get_opt(cursor, 'failedRuns', 0)),
            },
            'counters': {},
        }
        for counter in COUNTER_NAMES:
            entry['counters'][counter] = ps_compat.to_int(runner_native.get_opt(counters, counter, 0))
        state[name] = entry
    return state


# ---------------------------------------------------------------- requests

def get_agent_requests_path():
    """<state>/agent-requests.json, written by plugin/scripts/request_agent.py:
    {"agents": {"<agent>": "<time>"}}. A requested agent is due whatever its thresholds.
    The file is no cursor: it never touches counters.json."""
    return os.path.join(runner_state.STATE_DIR, 'agent-requests.json')


def get_agent_requests():
    """The names of the requested agents. Empty if there is no file or it cannot be read."""
    path = get_agent_requests_path()
    if not os.path.isfile(path):
        return []
    try:
        doc = ps_compat.parse_json(ps_compat.read_all_text(path))
        agents = runner_native.get_opt(doc, 'agents', None)
        return list(agents) if isinstance(agents, dict) else []
    except Exception:
        return []


def clear_agent_request(agent=''):
    """Called when a run ends in any way but a quota stop or incomplete inputs
    (reset_agent_counters, register_agent_failure): those keep the request, so that the
    next step retries."""
    names = get_agent_requests()
    remaining = [name for name in names if name.lower() != str(agent).lower()]
    path = get_agent_requests_path()
    if len(remaining) == len(names):
        return
    if not remaining:
        os.remove(path)
        return
    doc = ps_compat.parse_json(ps_compat.read_all_text(path))
    agents = {name: _date_text(doc['agents'][name]) for name in remaining}
    runner_status.write_utf8_file(path, kit.to_json({'agents': agents}).replace('\n', os.linesep))


def request_first_pass():
    """Makes the gardener and the designer (sync) due once, with no cursor commit: their run
    looks at the whole project, not at what changed since a commit. Without the empty SHA,
    the first count of the runner would set the cursor to the current head."""
    state = read_agent_counters()
    for agent in FIRST_PASS_AGENTS:
        known = _key(state, agent)
        if known is None:
            known = agent
            state[known] = new_agent_entry({'git_sha': '', 'time': kit.utc_now()}, None)
        state[known]['cursor']['gitSha'] = ''
    save_agent_counters(state)
    for agent in FIRST_PASS_AGENTS:
        request_agent.request_agent(runner_state.PROJECT_DIR, agent)


def save_agent_counters(state=None):
    """Written to a temporary file first, so that a killed runner cannot leave half a file.
    One temporary file per process: the main run and a maintenance lane may save at once."""
    path = get_counters_path()
    temp = '{}.{}.tmp'.format(path, os.getpid())
    runner_status.write_utf8_file(temp, kit.to_json({'agents': state}).replace('\n', os.linesep))
    os.replace(temp, path)


def new_agent_entry(cursor=None, last_run_at=None):
    """A new entry for an agent: counters at zero, counting from the given cursor."""
    entry = {
        'cursor': {
            'gitSha': cursor['git_sha'],
            'eventTime': format_utc_time(cursor['time']),
            'transcriptTime': format_utc_time(cursor['time']),
            'lastRunAt': last_run_at,
        },
        'counters': {},
    }
    for name in COUNTER_NAMES:
        entry['counters'][name] = 0
    return entry


def new_agent_cursor():
    """Where an agent run starts: the head of the base branch on GitHub, and the time.
    Take it before the agent reads anything, so that events during the run are counted for
    the next."""
    base = runner_native.get_opt(runner_state.CONFIG, 'baseBranch', 'main')
    runner_native.invoke_git(['fetch', '--quiet', 'origin', base], allow_fail=True)
    res = runner_native.invoke_git(['rev-parse', '--verify', '--quiet', 'origin/{}'.format(base)], allow_fail=True)
    sha = ''
    if res.code == 0:
        sha = ps_compat.trim(res.out or '')
    return {'git_sha': sha, 'time': kit.utc_now()}


def reset_agent_counters(agent='', cursor=None):
    """Call when an agent's run ends: its counters go back to zero and its cursor moves to
    where the run started ('cursor', from new_agent_cursor; now if left out)."""
    if not _contains(get_tracked_agents(), agent):
        raise kit.KitError("Unknown agent '{}'.".format(agent))
    if not cursor:
        cursor = new_agent_cursor()
    state = read_agent_counters()
    state[_key(state, agent) or agent] = new_agent_entry(cursor, format_utc_time(kit.utc_now()))
    save_agent_counters(state)
    clear_agent_request(agent)


def set_agent_transcript_time(agent='', time=None):
    """Moves back the transcript cursor of an agent whose run did not read every session
    of its window."""
    state = read_agent_counters()
    known = _key(state, agent)
    if known is None:
        return
    state[known]['cursor']['transcriptTime'] = format_utc_time(time)
    save_agent_counters(state)


def register_agent_failure(agent=''):
    """Call when an agent's run delivered nothing because it was blocked or failed: the
    cursor and the counters stay, so that a later run examines the same window. Returns how
    many such runs in a row there are now; reset_agent_counters starts the count again."""
    if not _contains(get_tracked_agents(), agent):
        raise kit.KitError("Unknown agent '{}'.".format(agent))
    state = read_agent_counters()
    known = _key(state, agent)
    if known is None:
        known = agent
        state[known] = new_agent_entry(new_agent_cursor(), None)
    cursor = state[known]['cursor']
    cursor['failedRuns'] = ps_compat.to_int(cursor.get('failedRuns')) + 1
    cursor['lastRunAt'] = format_utc_time(kit.utc_now())
    save_agent_counters(state)
    clear_agent_request(agent)
    return cursor['failedRuns']


def test_agent_failed_this_start(agent=''):
    """True when such a run happened since this runner start: the main run sets
    TGMA_RUNNER_STARTED, and its lanes inherit it."""
    started = convert_to_utc_time(kit.getenv('RUNNER_STARTED'))
    if not started:
        return False
    state = read_agent_counters()
    known = _key(state, agent)
    if known is None or ps_compat.to_int(state[known]['cursor'].get('failedRuns')) <= 0:
        return False
    last = convert_to_utc_time(state[known]['cursor'].get('lastRunAt'))
    return last is not None and last >= started


# ---------------------------------------------------------------- events
# Each reader returns the events that may be newer than 'since', as dicts with 'id' and
# 'time'.

def new_counter_event(id=None, time=None):
    """The event, or None when its time is not a date."""
    utc = convert_to_utc_time(time)
    if utc:
        return {'id': id, 'time': utc}
    return None


def format_search_time(time=None):
    return time.astimezone(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _events(pairs):
    return [event for event in (new_counter_event(id, time) for id, time in pairs) if event]


def get_merged_pr_events(since=None):
    base = runner_native.get_opt(runner_state.CONFIG, 'baseBranch', 'main')
    prs = ps_compat.as_list(runner_native.invoke_gh_json([
        'pr', 'list', '--state', 'merged', '--base', base, '--search', 'merged:>={}'.format(format_search_time(since)),
        '--limit', '200', '--json', 'number,mergedAt']))
    return _events((runner_native.get_opt(pr, 'number', None), runner_native.get_opt(pr, 'mergedAt', None)) for pr in prs if pr)


def get_refusal_events(since=None):
    """Refusals are issues closed as not planned. The search qualifier, not the stateReason
    JSON field, finds them: older gh versions, such as the one Ubuntu ships, lack that
    field."""
    issues = ps_compat.as_list(runner_native.invoke_gh_json([
        'issue', 'list', '--state', 'closed', '--search', 'closed:>={} reason:not-planned'.format(format_search_time(since)),
        '--limit', '200', '--json', 'number,closedAt']))
    return _events((runner_native.get_opt(issue, 'number', None), runner_native.get_opt(issue, 'closedAt', None))
                   for issue in issues if issue)


def get_blocked_events(since=None):
    """Each time status:blocked was added to an issue. The repository's issue events come
    newest first, so reading stops at the first page that reaches 'since' (10 pages at
    most)."""
    # No double quotes: Windows PowerShell 5.1 would mangle them.
    filter = '[.[] | {event, createdAt: .created_at, label: .label.name, number: .issue.number}]'
    events = []
    for page in range(1, 11):
        items = [item for item in ps_compat.as_list(runner_native.invoke_gh_json([
            'api', '-X', 'GET', 'repos/{owner}/{repo}/issues/events', '-f', 'per_page=100', '-f', 'page={}'.format(page),
            '--jq', filter])) if item]
        for item in items:
            if (ps_compat.to_text(runner_native.get_opt(item, 'event', None)).lower() == 'labeled'
                    and ps_compat.to_text(runner_native.get_opt(item, 'label', None)).lower() == 'status:blocked'):
                events += _events([(runner_native.get_opt(item, 'number', None), runner_native.get_opt(item, 'createdAt', None))])
        if len(items) < 100:
            break
        oldest = convert_to_utc_time(runner_native.get_opt(items[-1], 'createdAt', None))
        if oldest and oldest <= since:
            break
    return events


def test_project_session_key(name='', project_key=''):
    """True for the transcript folder of this project, or of one of its worktrees, except
    the runner's worktrees."""
    if runner_environment.test_runner_worktree_key(name):
        return False
    lowered = str(name).lower()
    key = str(project_key).lower()
    return (lowered == key or fnmatch.fnmatchcase(lowered, key + '-worktrees-*')
            or fnmatch.fnmatchcase(lowered, key + '--claude-worktrees-*'))


_TIMESTAMP_FIELD = re.compile(r'"timestamp":"([^"\\]+)"', re.IGNORECASE)
_ENTRYPOINT_FIELD = re.compile(r'"entrypoint":"([^"\\]+)"', re.IGNORECASE)


def get_interactive_session_start(path=''):
    """Start time of a transcript, from its first lines. None for a session started by
    'claude -p' or the Agent SDK (entrypoint sdk-*), or without any timestamp."""
    start = None
    entrypoint = None
    # Claude may be writing the file.
    with open(path, 'r', encoding='utf-8-sig', errors='replace') as reader:
        index = 0
        while index < 50 and not (start and entrypoint):
            line = reader.readline()
            if line == '':
                break
            # Quotes inside a message are escaped, so only real fields match.
            if not start:
                match = _TIMESTAMP_FIELD.search(line)
                if match:
                    start = match.group(1)
            if not entrypoint:
                match = _ENTRYPOINT_FIELD.search(line)
                if match:
                    entrypoint = match.group(1)
            index += 1
    if entrypoint and entrypoint.lower().startswith('sdk-'):
        return None
    return start


def get_user_session_events(since=None):
    """Only the files changed since 'since' are opened. Subagent transcripts are in
    subfolders, so they are not listed."""
    user_home = os.environ.get('USERPROFILE') if os.name == 'nt' else os.environ.get('HOME')
    projects = os.path.join(user_home, '.claude/projects')
    if not os.path.exists(projects):
        return []
    # Claude Code's folder name for a project: every non-alphanumeric character becomes '-'.
    key = re.sub('[^A-Za-z0-9]', '-', runner_state.PROJECT_DIR)
    events = []
    for folder in sorted(os.listdir(projects)):
        full = os.path.join(projects, folder)
        if not os.path.isdir(full) or not test_project_session_key(folder, key):
            continue
        try:
            names = sorted(os.listdir(full))
        except OSError:
            continue
        for name in names:
            file = os.path.join(full, name)
            if not fnmatch.fnmatchcase(name.lower() if os.name == 'nt' else name, '*.jsonl') or name.lower().startswith('agent-'):
                continue
            if os.name != 'nt' and name.startswith('.'):
                continue  # A dot file is hidden: the PowerShell listing leaves it out.
            try:
                if not os.path.isfile(file):
                    continue
                changed = datetime.datetime.fromtimestamp(os.path.getmtime(file), datetime.timezone.utc)
            except OSError:
                continue
            if not changed > since:
                continue
            try:
                start = get_interactive_session_start(file)
            except Exception:
                continue
            if start:
                events += _events([(file, start)])
    return events


# ---------------------------------------------------------------- counters and triggers

def _unique_count(ids):
    """The number of values of Sort-Object -Unique: the case of a text is ignored."""
    return len(set(value.lower() if isinstance(value, str) else value for value in ids))


def update_agent_counters():
    """Recounts, for each agent, the events newer than its cursor. A source that cannot be
    read keeps its previous counts. An agent seen for the first time counts from now."""
    try:
        state = read_agent_counters()
    except Exception as error:
        path = get_counters_path()
        runner_status.write_log(
            'Warning: could not read counters.json, starting again (old file: counters.json.bad): {}'.format(error))
        os.replace(path, path + '.bad')
        state = {}
    # The name of an agent finds its entry whatever its case, as in a PowerShell table.
    agents = []
    now = None
    for agent in get_tracked_agents():
        known = _key(state, agent)
        if known is None or not (convert_to_utc_time(state[known]['cursor']['eventTime'])
                                 and convert_to_utc_time(state[known]['cursor']['transcriptTime'])):
            if not now:
                now = new_agent_cursor()
            known = agent if known is None else known
            state[known] = new_agent_entry(now, None)
        agents.append(known)

    sources = [
        ('mergedPrs', 'eventTime', lambda since: get_merged_pr_events(since)),
        ('refusals', 'eventTime', lambda since: get_refusal_events(since)),
        ('blockedTickets', 'eventTime', lambda since: get_blocked_events(since)),
        ('userSessions', 'transcriptTime', lambda since: get_user_session_events(since)),
    ]
    for counter, cursor, reader in sources:
        since = min(convert_to_utc_time(state[agent]['cursor'][cursor]) for agent in agents)
        try:
            events = [event for event in ps_compat.as_list(reader(since)) if event]
        except Exception as error:
            runner_status.write_log('Warning: could not count {}: {}'.format(counter, error))
            continue
        for agent in agents:
            start = convert_to_utc_time(state[agent]['cursor'][cursor])
            state[agent]['counters'][counter] = _unique_count(event['id'] for event in events if event['time'] > start)
    # A maintenance lane may have reset an agent during the count: its new entry wins.
    try:
        fresh = read_agent_counters()
        for agent in fresh:
            known = _key(state, agent)
            if known is not None and (_cursor_text(fresh[agent]['cursor']['lastRunAt']).lower()
                                      != _cursor_text(state[known]['cursor']['lastRunAt']).lower()):
                state[known] = fresh[agent]
    except Exception:
        pass
    save_agent_counters(state)


def get_gardener_health_thresholds():
    """'ratioGrowthPercent', 'durationGrowthPercent' and 'testBudgetSeconds' (the key of
    triggers.gardener that overrides it)."""
    result = {'ratioGrowthPercent': RATIO_GROWTH_PERCENT, 'durationGrowthPercent': DURATION_GROWTH_PERCENT,
              'testBudgetSeconds': TEST_BUDGET_DEFAULT}
    triggers = runner_native.get_opt(runner_state.CONFIG, 'triggers', None)
    value = runner_native.get_opt(runner_native.get_opt(triggers, 'gardener', None), 'testBudgetSeconds', None)
    if test_threshold_value(value):
        result['testBudgetSeconds'] = value
    return result


def get_gardener_health_drift(last_run_time=None):
    """Checks .tgma/state/health.jsonl for ratio or test-duration growth since the gardener's
    last run. None when there is not enough history or no record newer than
    'last_run_time'."""
    health_file = os.path.join(runner_state.STATE_DIR, 'health.jsonl')
    if not os.path.isfile(health_file):
        return None
    records = []
    for row in ps_compat.output_lines(ps_compat.read_all_text(health_file)):
        if not ps_compat.trim(row):
            continue
        try:
            records.append(ps_compat.parse_json(row))
        except ValueError:
            pass
    if len(records) < 2:
        return None
    latest = records[-1]
    if last_run_time is not None:
        latest_time = convert_to_utc_time(runner_native.get_opt(latest, 'time', ''))
        if not latest_time or latest_time <= last_run_time:
            return None
        baseline = None
        for record in records[:-1]:
            at = convert_to_utc_time(runner_native.get_opt(record, 'time', ''))
            if at and at <= last_run_time:
                baseline = record
        if not baseline:
            baseline = records[0]
    else:
        baseline = records[0]
    limits = get_gardener_health_thresholds()
    old_ratio = _number(runner_native.get_opt(baseline, 'ratio', 0))
    new_ratio = _number(runner_native.get_opt(latest, 'ratio', 0))
    ratio_pct = None
    if old_ratio > 0:
        ratio_pct = _round2(((new_ratio - old_ratio) / old_ratio) * 100)
    old_seconds = runner_native.get_opt(baseline, 'testSeconds', None)
    new_seconds = runner_native.get_opt(latest, 'testSeconds', None)
    dur_pct = None
    if old_seconds is not None and new_seconds is not None and _number(old_seconds) > 0:
        dur_pct = _round2(((_number(new_seconds) - _number(old_seconds)) / _number(old_seconds)) * 100)
    ratio_drifted = ratio_pct is not None and ratio_pct > float(limits['ratioGrowthPercent'])
    dur_drifted = dur_pct is not None and dur_pct > float(limits['durationGrowthPercent'])
    # Over budget: the latest record (already newer than the last run) is above the absolute limit.
    budget_exceeded = bool(limits['testBudgetSeconds'] > 0 and new_seconds is not None
                           and _number(new_seconds) > float(limits['testBudgetSeconds']))
    return {
        'drifted': ratio_drifted or dur_drifted or budget_exceeded,
        'ratio_drifted': ratio_drifted,
        'duration_drifted': dur_drifted,
        'budget_exceeded': budget_exceeded,
        'ratio_growth_percent': ratio_pct,
        'duration_growth_percent': dur_pct,
        'ratio_threshold': limits['ratioGrowthPercent'],
        'duration_threshold': limits['durationGrowthPercent'],
    }


def test_agent_trigger(agent=''):
    """Compares the counters with the thresholds. 'missing' is the number of events still
    needed to reach the closest threshold ('missing_by' gives each one); it is None if no
    event threshold is set, and the agent is then never due."""
    if not _contains(get_tracked_agents(), agent):
        raise kit.KitError("Unknown agent '{}'.".format(agent))
    state = read_agent_counters()
    known = _key(state, agent)
    counters = {}
    for name in COUNTER_NAMES:
        counters[name] = state[known]['counters'][name] if known is not None else 0
    thresholds = get_trigger_thresholds(agent)
    missing_by = {}
    overdue = 0.0
    for name in THRESHOLD_NAMES:
        if name not in thresholds or thresholds[name] <= 0:
            continue
        if name == 'setbacks':
            count = counters['refusals'] + counters['blockedTickets']
        else:
            count = counters[name]
        missing_by[name] = int(max(0, math.ceil(thresholds[name] - count)))
        overdue = max(overdue, float(count) / float(thresholds[name]))
    missing = None
    if missing_by:
        missing = min(missing_by.values())

    last_run_at = None
    if known is not None:
        last_run_at = state[known]['cursor']['lastRunAt']
    last = convert_to_utc_time(last_run_at)
    drift = None
    if str(agent).lower() == 'gardener':
        drift = get_gardener_health_drift(last)
    event_due = missing is not None and missing == 0
    drift_due = bool(drift is not None and drift['drifted'])
    requested = _contains(get_agent_requests(), agent)
    if drift:
        if drift['ratio_growth_percent'] is not None and drift['ratio_growth_percent'] > 0:
            overdue = max(overdue, float(drift['ratio_growth_percent']) / float(drift['ratio_threshold']))
        if drift['duration_growth_percent'] is not None and drift['duration_growth_percent'] > 0:
            overdue = max(overdue, float(drift['duration_growth_percent']) / float(drift['duration_threshold']))
    # The maintenance sweep (runner_steps.SWEEP_AGENT) needs no threshold.
    swept = runner_steps.SWEEP_AGENT is not None and str(runner_steps.SWEEP_AGENT).lower() == str(agent).lower()
    return {
        'agent': agent,
        'due': bool(test_agent_active_in_phase(agent) and not test_agent_failed_this_start(agent)
                    and (swept or requested or event_due or drift_due)),
        # Asked for with plugin/scripts/request_agent.py: due whatever the thresholds say.
        'requested': requested,
        'missing': missing,
        'missing_by': missing_by,
        # The highest counter / threshold: how overdue the agent is (1 = just reached).
        'overdue': overdue,
        'last_run_at': last_run_at,
        'counters': counters,
        'health_drift': drift,
    }


def get_trigger_status():
    """The "triggers" part of status.json: for each agent 'counters', 'missing',
    'missingBy', 'due' and 'lastRunAt'. Empty before the first count, or if the state
    cannot be read: writing the status must never fail because of it."""
    result = {}
    try:
        if not os.path.isfile(get_counters_path()):
            return result
        for agent in get_tracked_agents():
            trigger = test_agent_trigger(agent)
            result[agent] = {
                'counters': trigger['counters'],
                'missing': trigger['missing'],
                'missingBy': trigger['missing_by'],
                'due': trigger['due'],
                'lastRunAt': trigger['last_run_at'],
            }
    except Exception:
        return {}
    return result


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description='Counters of the periodic agents.')
    parser.add_argument('--project-dir', required=True)
    parser.add_argument('--first-pass', action='store_true', required=True,
                        help='make the gardener and the designer (sync) due once, on the whole project')
    arguments = parser.parse_args(argv)
    runner_state.configure(arguments.project_dir)
    try:
        request_first_pass()
    except (kit.KitError, OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    print('Requested the first pass: the {} run at the next scheduler steps of the runner.'.format(
        ' and the '.join(FIRST_PASS_AGENTS)))
    return 0


if __name__ == '__main__':
    sys.exit(main())
