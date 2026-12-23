"""Event counters and cursors of the periodic agents.

Keeps <state>/counters.json: for each agent, its cursor (where its last run started) and
the number of events newer than that cursor. No Claude call, and nothing here starts an
agent. See docs/runner.md (Agent triggers).

Public functions:
- update_agent_counters: recounts the events newer than each cursor.
- test_agent_trigger: tells whether an agent is due.
- new_agent_cursor, then reset_agent_counters: taken at the start of an agent's run, and
  applied when it ends.
- log_agent_start: the line of runner.log that says why a run starts (get_start_reason).
- request_first_pass: the first pass of an onboarded project. As a command:

    python3 plugin/scripts/agent_counters.py --project-dir . --first-pass

The objects are dicts:
  counters state  {<agent>: {'cursor': {'gitSha', 'eventTime', 'transcriptTime', 'lastRunAt',
                  'failedRuns', 'parentTranscriptTime' (kit's improver)}, 'counters': {<counter>: count}}}, the keys of counters.json
  cursor          'git_sha', 'time' (an aware datetime)
  event           'id', 'time' (an aware UTC datetime)
  trigger         'agent', 'due', 'requested', 'missing', 'missing_by', 'overdue',
                  'last_run_at', 'counters', 'health_drift'
  health drift    'ratio_drifted', 'budget_exceeded', 'ratio_growth_percent', 'ratio_threshold'

Times are aware datetimes. In counters.json they are ISO 8601 UTC text.
"""
import argparse
import datetime
import json
import math
import os
import sys

import gh_cache
import health_metrics
import kit
import memory_dirs
import ps_compat
import request_agent
import run_stats_lib
import runner_native
import runner_state
import runner_status
import runner_steps
import sensitive_changes
import watched_sessions

COUNTER_NAMES = ['mergedPrs', 'userSessions', 'refusals', 'blockedTickets']

# 'setbacks' is a threshold only: refusals plus blocked tickets.
THRESHOLD_KEYS = COUNTER_NAMES + ['setbacks']

# Runs in a row that delivered nothing before the runner stops keeping the agent's window
# (register_agent_failure): the improver skips it, a run without its report asks the human.
MAX_FAILED_RUNS = 3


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
    'release': ['release', 'live'],
}

# The agents of the first pass (request_first_pass). The maintenance lanes run them one at a
# time (runner_steps).
FIRST_PASS_AGENTS = ['gardener', 'designer']

# Old names of agents, still read from the config (with a warning, see test_trigger_config).
LEGACY_TRIGGER_NAMES = {'auditor': 'playtester'}

# Keys of triggers.gardener for its health drift, not event thresholds (0 disables): the percent
# growth of the test/code ratio since its last run, and the absolute test duration.
RATIO_GROWTH_DEFAULT = TRIGGER_DEFAULTS['gardener'].pop('ratioGrowthPercent')
TEST_BUDGET_DEFAULT = TRIGGER_DEFAULTS['gardener'].pop('testBudgetSeconds')


def _number(value):
    """[double]$value: nothing is 0, a text is read as a number."""
    if value is None or value == '':
        return 0.0
    return float(value)


def test_agent_active_in_phase(agent=''):
    """False in a phase where the agent does not run, and for a security agent that the project
    turned off: it is then never due, not even on request."""
    if agent == 'security':
        return sensitive_changes.test_security_agent(runner_state.PROJECT_DIR)
    if agent not in PHASE_AGENTS:
        return True
    phase = ps_compat.to_text(runner_native.get_opt(runner_state.CONFIG, 'phase', 'production'))
    return (phase or 'production').lower() in PHASE_AGENTS[agent]


def get_trigger_keys(agent=''):
    """The event thresholds an agent has: its defaults, and mergedPrs, which the plan
    presets set."""
    return ps_compat.unique(['mergedPrs'] + list(TRIGGER_DEFAULTS.get(agent, {})))


def get_tracked_agents():
    """The agents with defaults, then those that only the config names."""
    names = list(TRIGGER_DEFAULTS)
    triggers = runner_native.get_opt(runner_state.CONFIG, 'triggers', None)
    if isinstance(triggers, dict):
        # The user types these names, and counters.json cannot hold two that differ only in case.
        taken = {name.lower() for name in names} | set(LEGACY_TRIGGER_NAMES)
        names += [name for name in triggers if name.lower() not in taken]
    return names


def get_trigger_config(agent=''):
    """triggers.<agent> of the config. An old key (triggers.auditor) answers for its new
    agent (playtester) unless the config also has the new key."""
    triggers = runner_native.get_opt(runner_state.CONFIG, 'triggers', None)
    custom = runner_native.get_opt(triggers, agent, None)
    if not ps_compat.is_true(custom):
        for old, new in LEGACY_TRIGGER_NAMES.items():
            if new == agent:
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
    result = dict(TRIGGER_DEFAULTS.get(agent, {}))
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
        if agent.lower() in LEGACY_TRIGGER_NAMES:
            runner_status.write_log('Warning: triggers.{} is the old name of triggers.{}. Rename it; it is still read for now.'.format(
                agent, LEGACY_TRIGGER_NAMES[agent.lower()]))
        if not isinstance(value, dict):
            continue
        agent_keys = get_trigger_keys(agent)
        if agent == 'designer':
            agent_keys = agent_keys + QUEUE_KEYS
        elif agent == 'gardener':
            agent_keys = agent_keys + list(get_gardener_health_thresholds())
        for key, item in value.items():
            if key not in agent_keys:
                runner_status.write_log('Warning: unknown key triggers.{}.{} ignored. Known keys: {}.'.format(
                    agent, key, ', '.join(agent_keys)))
            elif item is not None and not test_threshold_value(item):
                runner_status.write_log("Warning: triggers.{}.{} '{}' is not a number of 0 or more. Using the default.".format(
                    agent, key, item))


def convert_to_utc_time(value=None):
    """An aware UTC datetime, or None if the value is not a date. A text without a zone
    counts as UTC. Reads ISO 8601, and the month/day/year text that older versions wrote."""
    if isinstance(value, datetime.datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=datetime.timezone.utc)
        return value.astimezone(datetime.timezone.utc)
    text = ps_compat.trim(ps_compat.to_text(value))
    if not text:
        return None
    try:
        old = datetime.datetime.strptime(text, '%m/%d/%Y %H:%M:%S')
    except ValueError:
        return kit.parse_time(text + 'Z') or kit.parse_time(text)
    return old.replace(tzinfo=datetime.timezone.utc)


# The name that other scripts call for a time of this module.
format_utc_time = kit.format_time


def _time_text(value):
    """A time of counters.json as ISO 8601 UTC. A value that is no date is kept."""
    time = convert_to_utc_time(value)
    return kit.format_time(time) if time else value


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
                'eventTime': _time_text(runner_native.get_opt(cursor, 'eventTime', '')),
                'transcriptTime': _time_text(runner_native.get_opt(cursor, 'transcriptTime', '')),
                'lastRunAt': _time_text(runner_native.get_opt(cursor, 'lastRunAt', None)),
                'failedRuns': ps_compat.to_int(runner_native.get_opt(cursor, 'failedRuns', 0)),
            },
            'counters': {},
        }
        parent_time = runner_native.get_opt(cursor, 'parentTranscriptTime', None)
        if parent_time:
            entry['cursor']['parentTranscriptTime'] = _time_text(parent_time)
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


def get_agent_request_time(agent=''):
    """When the agent was last requested, or None: no request, or one without a readable time."""
    try:
        agents = ps_compat.parse_json(ps_compat.read_all_text(get_agent_requests_path()))['agents']
        times = [convert_to_utc_time(value) for name, value in agents.items() if name.lower() == str(agent).lower()]
    except Exception:
        return None
    return times[0] if times else None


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
    agents = {name: doc['agents'][name] for name in remaining}
    runner_status.write_utf8_file(path, kit.to_json({'agents': agents}))


def request_first_pass():
    """Makes the gardener and the designer (sync) due once, with no cursor commit: their run
    looks at the whole project, not at what changed since a commit. Without the empty SHA,
    the first count of the runner would set the cursor to the current head."""
    state = read_agent_counters()
    for agent in FIRST_PASS_AGENTS:
        if agent not in state:
            state[agent] = new_agent_entry({'git_sha': '', 'time': kit.utc_now()}, None)
        state[agent]['cursor']['gitSha'] = ''
    save_agent_counters(state)
    for agent in FIRST_PASS_AGENTS:
        request_agent.request_agent(runner_state.PROJECT_DIR, agent)


def save_agent_counters(state=None):
    """Written to a temporary file first, so that a killed runner cannot leave half a file.
    One temporary file per process: the main run and a maintenance lane may save at once."""
    path = get_counters_path()
    temp = '{}.{}.tmp'.format(path, os.getpid())
    runner_status.write_utf8_file(temp, kit.to_json({'agents': state}))
    os.replace(temp, path)


def new_agent_entry(cursor=None, last_run_at=None):
    """A new entry for an agent: counters at zero, counting from the given cursor."""
    entry = {
        'cursor': {
            'gitSha': cursor['git_sha'],
            'eventTime': kit.format_time(cursor['time']),
            'transcriptTime': kit.format_time(cursor['time']),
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
    if agent not in get_tracked_agents():
        raise kit.KitError("Unknown agent '{}'.".format(agent))
    if not cursor:
        cursor = new_agent_cursor()
    state = read_agent_counters()
    state[agent] = new_agent_entry(cursor, kit.format_time())
    save_agent_counters(state)
    clear_agent_request(agent)


def set_agent_transcript_time(agent='', time=None, key='transcriptTime'):
    """Moves back the transcript cursor of an agent whose run did not read every session
    of its window. 'key' names the cursor: 'parentTranscriptTime' is the one of the parent
    folders (improver of the kit's repository)."""
    state = read_agent_counters()
    if agent not in state:
        return
    state[agent]['cursor'][key] = kit.format_time(time)
    save_agent_counters(state)


def register_agent_failure(agent=''):
    """Call when an agent's run delivered nothing because it was blocked or failed: the
    cursor and the counters stay, so that a later run examines the same window. Returns how
    many such runs in a row there are now; reset_agent_counters starts the count again."""
    if agent not in get_tracked_agents():
        raise kit.KitError("Unknown agent '{}'.".format(agent))
    state = read_agent_counters()
    if agent not in state:
        state[agent] = new_agent_entry(new_agent_cursor(), None)
    cursor = state[agent]['cursor']
    cursor['failedRuns'] = ps_compat.to_int(cursor.get('failedRuns')) + 1
    cursor['lastRunAt'] = kit.format_time()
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
    if agent not in state or ps_compat.to_int(state[agent]['cursor'].get('failedRuns')) <= 0:
        return False
    last = convert_to_utc_time(state[agent]['cursor'].get('lastRunAt'))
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
        '--limit', kit.GH_LIST_LIMIT, '--json', 'number,mergedAt']))
    return _events((runner_native.get_opt(pr, 'number', None), runner_native.get_opt(pr, 'mergedAt', None)) for pr in prs if pr)


def get_refusal_events(since=None):
    """Refusals are issues closed as not planned. The search qualifier, not the stateReason
    JSON field, finds them: older gh versions, such as the one Ubuntu ships, lack that
    field."""
    issues = ps_compat.as_list(runner_native.invoke_gh_json([
        'issue', 'list', '--state', 'closed', '--search', 'closed:>={} reason:not-planned'.format(format_search_time(since)),
        '--limit', kit.GH_LIST_LIMIT, '--json', 'number,closedAt']))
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


def _session_events(folder, since):
    """The interactive sessions of a transcript folder. Only the files changed since 'since'
    are opened. Subagent transcripts are in subfolders, so they are not listed."""
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return []
    events = []
    for name in names:
        file = os.path.join(folder, name)
        if not name.lower().endswith('.jsonl') or name.lower().startswith('agent-') or name.startswith('.'):
            continue
        try:
            if (os.path.isfile(file)
                    and datetime.datetime.fromtimestamp(os.path.getmtime(file), datetime.timezone.utc) > since):
                events += _events([(file, run_stats_lib.get_interactive_session_start(file))])
        except Exception:
            continue
    return events


def get_user_session_events(since=None):
    projects = os.path.join(memory_dirs.get_claude_home(), 'projects')
    return [event for folder in memory_dirs.get_user_session_folders(runner_state.PROJECT_DIR, projects)
            for event in _session_events(folder, since)]


def get_watched_session_events(since=None):
    """The interactive sessions of the watched projects (watched_sessions.py) that count
    for this project, started after 'since' and after their entry's startDate. They count
    for the improver only."""
    projects = os.path.join(memory_dirs.get_claude_home(), 'projects')
    entries = watched_sessions.get_watched_folders(runner_state.PROJECT_DIR, projects)
    plugins = watched_sessions.plugin_filter(runner_state.PROJECT_DIR) if entries else []
    events = []
    for entry in entries:
        after = since
        start = convert_to_utc_time(entry['start']) if entry['start'] else None
        if start and start > after:
            after = start
        for folder in entry['folders']:
            events += [event for event in _session_events(folder, after)
                       if watched_sessions.session_counts(event['id'], runner_state.PROJECT_DIR, plugins)]
    return events


def get_parent_session_events(since=None):
    """The interactive sessions of the parent folders of the registered projects, started after
    'since', for the one project whose improver reads them (watched_sessions.py)."""
    if not watched_sessions.reads_parent_folders(runner_state.PROJECT_DIR):
        return []
    projects = os.path.join(memory_dirs.get_claude_home(), 'projects')
    return [event for folder in watched_sessions.get_parent_folders(runner_state.PROJECT_DIR, projects)
            for event in _session_events(folder, since) if event['time'] > since]


def get_watched_pr_events(since=None):
    """The merged PRs of the watched projects that match 'watchedPrPaths'
    (watched_sessions.get_watched_prs). They count for the improver only. The id names the
    repository, so that it never equals a PR number of this project."""
    prs, errors = watched_sessions.get_watched_prs(runner_state.PROJECT_DIR, since)
    for error in errors:
        runner_status.write_log('Warning: {}'.format(error))
    return _events(('{}#{}'.format(pr['repo'], pr['number']), pr['time']) for pr in prs)


# ---------------------------------------------------------------- counters and triggers

def _unique_count(ids):
    """The number of values of Sort-Object -Unique: the case of a text is ignored."""
    return len(set(value.lower() if isinstance(value, str) else value for value in ids))


@gh_cache.cached_reads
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
    agents = get_tracked_agents()
    # counters.json cannot hold two names that differ only in case: a renamed agent keeps its entry.
    names = {agent.lower(): agent for agent in agents}
    state = {names.get(name.lower(), name): entry for name, entry in state.items()}
    now = None
    for agent in agents:
        if agent not in state or not (convert_to_utc_time(state[agent]['cursor']['eventTime'])
                                      and convert_to_utc_time(state[agent]['cursor']['transcriptTime'])):
            if not now:
                now = new_agent_cursor()
            state[agent] = new_agent_entry(now, None)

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
        watched = []
        parents = []
        watched_reader = {'userSessions': get_watched_session_events, 'mergedPrs': get_watched_pr_events}.get(counter)
        if watched_reader and 'improver' in agents:
            try:
                watched = [event for event in ps_compat.as_list(watched_reader(
                    convert_to_utc_time(state['improver']['cursor'][cursor]))) if event]
                if counter == 'userSessions':
                    # These have a cursor of their own.
                    parents = get_parent_session_events(convert_to_utc_time(
                        state['improver']['cursor'].get('parentTranscriptTime') or state['improver']['cursor'][cursor]))
            except Exception as error:
                runner_status.write_log('Warning: could not count the {} of the watched projects: {}'.format(counter, error))
        for agent in agents:
            start = convert_to_utc_time(state[agent]['cursor'][cursor])
            mine = events + watched if agent == 'improver' else events
            ids = [event['id'] for event in mine if event['time'] > start]
            if agent == 'improver':
                ids += [event['id'] for event in parents]
            state[agent]['counters'][counter] = _unique_count(ids)
    if not now:
        # test_base_examined compares the cursors with this branch.
        base = runner_native.get_opt(runner_state.CONFIG, 'baseBranch', 'main')
        runner_native.invoke_git(['fetch', '--quiet', 'origin', base], allow_fail=True)
    # A maintenance lane may have reset an agent during the count: its new entry wins.
    try:
        fresh = read_agent_counters()
        for agent in fresh:
            if agent in state and fresh[agent]['cursor']['lastRunAt'] != state[agent]['cursor']['lastRunAt']:
                state[agent] = fresh[agent]
    except Exception:
        pass
    save_agent_counters(state)


def get_gardener_health_thresholds():
    """'ratioGrowthPercent' and 'testBudgetSeconds', which triggers.gardener overrides."""
    result = {'ratioGrowthPercent': RATIO_GROWTH_DEFAULT, 'testBudgetSeconds': TEST_BUDGET_DEFAULT}
    triggers = runner_native.get_opt(runner_state.CONFIG, 'triggers', None)
    for name in result:
        value = runner_native.get_opt(runner_native.get_opt(triggers, 'gardener', None), name, None)
        if test_threshold_value(value):
            result[name] = value
    return result


def get_gardener_health_drift(last_run_time=None):
    """Checks .tgma/state/health.jsonl for ratio growth since the gardener's last run, and
    for a test duration over the budget. None when there is not enough history or no record newer than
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
        ratio_pct = round(((new_ratio - old_ratio) / old_ratio) * 100, 2)
    # A duration of another command than the current toolchain.test is stale.
    new_seconds = (runner_native.get_opt(latest, 'testSeconds', None)
                   if health_metrics.measures_suite(latest, 'testCommand', runner_state.CONFIG) else None)
    ratio_drifted = bool(limits['ratioGrowthPercent'] > 0 and ratio_pct is not None
                         and ratio_pct > float(limits['ratioGrowthPercent']))
    # Over budget: the latest record (already newer than the last run) is above the absolute limit.
    budget_exceeded = bool(limits['testBudgetSeconds'] > 0 and new_seconds is not None
                           and _number(new_seconds) > float(limits['testBudgetSeconds']))
    return {
        'ratio_drifted': ratio_drifted,
        'budget_exceeded': budget_exceeded,
        'ratio_growth_percent': ratio_pct,
        'ratio_threshold': limits['ratioGrowthPercent'],
    }


def test_base_examined(entry=None):
    """True when the agent's last run ended and examined the current commit of the base branch,
    as last fetched. Before the first run the cursor is only where the count began, and a kept
    window (failedRuns) was not examined."""
    cursor = runner_native.get_opt(entry, 'cursor', None) or {}
    if not cursor.get('gitSha') or not cursor.get('lastRunAt') or cursor.get('failedRuns'):
        return False
    base = runner_native.get_opt(runner_state.CONFIG, 'baseBranch', 'main')
    head = runner_native.invoke_git(['rev-parse', '--verify', '--quiet', 'origin/{}'.format(base)], allow_fail=True)
    return head.code == 0 and ps_compat.trim(head.out or '') == cursor['gitSha']


def test_agent_swept(agent=''):
    """True while the agent has its turn of the maintenance sweep (runner_steps.SWEEP_AGENT)."""
    return runner_steps.SWEEP_AGENT is not None and str(runner_steps.SWEEP_AGENT).lower() == str(agent).lower()


def get_start_reason(trigger=None):
    """Why test_agent_trigger says that an agent is due, for log_agent_start."""
    if trigger.get('requested'):
        return 'requested by the human'
    reached = [name for name, missing in (trigger.get('missing_by') or {}).items() if missing == 0]
    if reached:
        return 'threshold {}'.format(' and '.join(reached))
    if test_agent_swept(trigger.get('agent')):
        return 'maintenance sweep'
    return 'health drift'


def log_agent_start(agent='', reason='', since=None):
    """The one line of runner.log per maintenance run, which improver_inputs.py counts. The pull
    requests are those merged since 'since', else since the agent's cursor; '?' when they cannot
    be read."""
    try:
        since = since or convert_to_utc_time(read_agent_counters()[agent]['cursor']['eventTime'])
        merged = len([event for event in get_merged_pr_events(since) if event['time'] > since])
    except Exception:
        merged = '?'
    runner_status.write_log('Maintenance run: {}, reason: {}, {} PR(s) merged since its last run.'.format(agent, reason, merged))


def test_agent_trigger(agent=''):
    """Compares the counters with the thresholds. 'missing' is the number of events still
    needed to reach the closest threshold ('missing_by' gives each one); it is None if no
    event threshold is set, and the agent is then never due. A reason that depends only on the
    code starts no agent on a commit it has examined."""
    if agent not in get_tracked_agents():
        raise kit.KitError("Unknown agent '{}'.".format(agent))
    entry = read_agent_counters().get(agent)
    counters = {}
    for name in COUNTER_NAMES:
        counters[name] = entry['counters'][name] if entry else 0
    thresholds = get_trigger_thresholds(agent)
    missing_by = {}
    overdue = 0.0
    for name in THRESHOLD_KEYS:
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

    last_run_at = entry['cursor']['lastRunAt'] if entry else None
    last = convert_to_utc_time(last_run_at)
    drift = None
    if agent == 'gardener':
        drift = get_gardener_health_drift(last)
    event_due = missing is not None and missing == 0
    # health.jsonl gets a line after each merge, and a suite over its budget stays over it until
    # the tickets of the last run are merged: it only halves the merged PRs to wait for.
    drift_due = bool(drift and (drift['ratio_drifted'] or (
        drift['budget_exceeded'] and counters['mergedPrs'] >= thresholds['mergedPrs'] / 2)))
    # The user types the name of a request (request_agent.py): its case is ignored.
    requested = agent.lower() in [name.lower() for name in get_agent_requests()]
    if drift and drift['ratio_threshold'] > 0:
        if drift['ratio_growth_percent'] is not None and drift['ratio_growth_percent'] > 0:
            overdue = max(overdue, float(drift['ratio_growth_percent']) / float(drift['ratio_threshold']))
    # The maintenance sweep needs no threshold.
    code_due = test_agent_swept(agent) or event_due or drift_due
    # The improver reads sessions, logs and other repositories, not only the code.
    if code_due and not requested and agent != 'improver':
        code_due = not test_base_examined(entry)
    return {
        'agent': agent,
        'due': bool(test_agent_active_in_phase(agent) and not test_agent_failed_this_start(agent)
                    and (requested or code_due)),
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
