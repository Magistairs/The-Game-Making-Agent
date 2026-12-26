"""Module of the runner: the log, file writes and status.json.

A worker slot (new_run_slot) is a dict with the keys 'id', 'role', 'log_tag', 'log_file',
'stats', 'log_path', 'progress', 'sac_since' and 'summary' ('started', 'crashed', 'done',
'blocked', 'reason'). The stats of a ticket are a dict with 'turns', 'cost' and 'backend'.
The keys of status.json are those of the PowerShell runner.
"""
import datetime
import os
import re
import time

import agent_counters
import backends
import block_triage
import kit
import pause_flag
import run_progress
import run_stats_lib
import runner_state

# The id of the main run's first worker slot. Its status entry is implementer and its log
# lines have no tag, as before slots existed.
MAIN_SLOT_ID = '1'
# What a maintenance lane's entry says while it runs an agent. The tray reads the name back.
LANE_ACTIVITY = 'Running the {}'
# How the entry of a role that stop_runner.py ended starts. The tray reads it back.
STOP_ACTIVITY = 'Runner stopped by '
# The worker slots of this run, keyed by id (new_run_slot).
RUN_SLOTS = {}

# status.json: whether the pause flag exists, and one entry per role, with its state (idle,
# working, paused, stopped) and one sentence saying what it does. While the flag exists, an
# idle role shows as paused. 'working' (the current ticket) and 'stopped' (an error) stay.
# Each run writes its own entries and keeps the others': a worker run (a slot or a lane) owns
# implementer-<id> (with its pid), a maintenance lane its agents' entries (with its pid) while
# it lives, the main run every other entry, runnerPid and triggers.
AGENT_STATUS = {}
# The last finished ticket of each role: ticket, outcome, turns, duration, cost.
AGENT_LAST_RUN = {}
# The scheduler's order, with each step's state and reason (see runner_scheduler).
SCHEDULER_QUEUE = []
PERIODIC_SINCE_TICKET = False
# The number of ticket lanes the main run starts (start_ticket_lanes); 0 until then. The
# status entries of the lanes above it are dropped.
LANE_LIMIT = 0
# Why a lane is free, by status entry ('implementer', 'implementer-2', 'maintenance-1'): the
# changes that the next write merges into laneReasons of status.json ('' removes a reason).
LANE_REASONS = {}

_LIVE_KEYS = ('ticket', 'turns', 'maxTurns', 'startedAt', 'lastTool', 'subagent', 'phase', 'backend', 'worktree')


def reset():
    """Back to the values of a module that was just imported. Tests get it through
    support.KitTest.runner_project()."""
    global RUN_SLOTS, AGENT_STATUS, AGENT_LAST_RUN, SCHEDULER_QUEUE, PERIODIC_SINCE_TICKET, LANE_LIMIT
    global LANE_REASONS
    LANE_REASONS = {}
    RUN_SLOTS = {}
    AGENT_STATUS = {}
    AGENT_LAST_RUN = {}
    SCHEDULER_QUEUE = []
    PERIODIC_SINCE_TICKET = False
    LANE_LIMIT = 0


def _opt(value, name, default=None):
    """The value of a key, or 'default' when 'value' is no JSON object, has no such key or
    holds null there (runner_native.get_opt, which this module cannot import)."""
    found = value.get(name) if isinstance(value, dict) else None
    return default if found is None else found


def _list(value):
    """PowerShell's @(): nothing gives an empty list, one item a list of one."""
    if value is None:
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def format_local_time(value=None):
    """A moment (now by default) as the PowerShell runner writes 'since' and 'updatedAt':
    local time with its offset and 7 decimals, '2026-05-04T11:00:00.0000000+02:00'.
    kit.parse_time reads it. Not the UTC form of kit.format_time: the PowerShell readers of
    status.json (session start, tray) take a time ending in Z for a local time."""
    return _round_trip((value or kit.utc_now()).astimezone())


def _round_trip(value):
    """An aware moment in the round-trip form of .NET ('o'): 7 decimals and the offset."""
    offset = value.strftime('%z')
    return '{}.{:06d}0{}:{}'.format(value.strftime('%Y-%m-%dT%H:%M:%S'), value.microsecond, offset[:3], offset[3:5])


def new_run_slot(id=''):
    """The state of one worker slot: its status entry ('role'), log file and tag, end-of-run
    summary ('summary', read by the end toast), the stats of its last ticket ('stats'), the
    live progress of its running agent ('progress') and the start of its ticket run, from
    which Smart App Control blocks are reported ('sac_since'). The main run's first slot is
    MAIN_SLOT_ID; ticket lane <n> (the runner's lane option) has the id <n>."""
    id = str(id)
    role = 'implementer'
    tag = ''
    if id != MAIN_SLOT_ID:
        role = 'implementer-{}'.format(id)
        tag = '[{}] '.format(id)
    new = {
        'id': id, 'role': role, 'log_tag': tag, 'log_file': runner_state.RUNNER_LOG, 'stats': None,
        'log_path': '', 'progress': None, 'sac_since': None,
        'summary': {'started': False, 'crashed': False, 'done': 0, 'blocked': 0, 'reason': 'interrupted'},
    }
    RUN_SLOTS[id] = new
    return new


def get_slot_id(name=''):
    """The slot id of an implementer status entry: implementer is the main slot,
    implementer-<id> any other. None for the entry of another role."""
    name = str(name or '')
    if name.lower() == 'implementer':
        return MAIN_SLOT_ID
    if test_slot_status_entry(name):
        return name[len('implementer-'):]
    return None


def write_log(message=''):
    slot = runner_state.SLOT
    file = slot['log_file'] if slot else runner_state.RUNNER_LOG
    tag = slot['log_tag'] if slot else ''
    line = '{} {}{}'.format(kit.utc_now().astimezone().strftime('%Y-%m-%d %H:%M:%S'), tag, message)
    # A second start or a slot of this project may be appending its line at the same moment: retry.
    attempt = 1
    while True:
        try:
            with open(file, 'a', encoding='utf-8', newline='') as stream:
                stream.write(line + os.linesep)
            break
        except OSError:
            if attempt >= 20:
                raise
            time.sleep(0.05)
        attempt += 1
    print(line, flush=True)


def _skips_path():
    return os.path.join(runner_state.STATE_DIR, 'skips.json')


def read_skip_logs():
    """The last skip, wait or summary line per key. Each poll is a new process, so they are
    kept in .tgma/state/skips.json, shared by every run and lane."""
    doc = kit.read_json(_skips_path())
    if not isinstance(doc, dict):
        return {}
    return {name: '' if value is None else str(value) for name, value in doc.items()}


def clear_skip_logs(prefix='', keep=None):
    """Forgets the '<prefix>-<n>' keys whose number is not in 'keep': the ticket or PR left
    its list."""
    keep = [_int(number) for number in _list(keep)]
    for key in list(read_skip_logs()):
        match = re.search('^' + prefix + r'-(\d+)$', key, re.IGNORECASE)
        if match and int(match.group(1)) not in keep:
            write_skip_log(key, '')


def write_skip_log(key='', message=''):
    """Logs a skip, wait or summary line only when it differs from the last one of its key.
    An empty message forgets the key."""
    last = read_skip_logs()
    if last.get(key, '') == message:
        return
    if message:
        write_log(message)
        last[key] = message
    else:
        last.pop(key, None)
    # No lock: if lanes write it at once, the worst case is lines logged again.
    try:
        write_utf8_file(_skips_path(), kit.to_json(last, None))
    except OSError:
        pass


def write_utf8_file(path='', text=''):
    """Writes a UTF-8 file without a byte order mark, with the line ends of 'text'."""
    with open(path, 'w', encoding='utf-8', newline='') as stream:
        stream.write(text)


def write_atomic_file(path='', text=''):
    """Writes a temp file next to the target, then moves it over the target
    (kit.write_text_atomic), so that a reader finds the old content or the new one, never a
    part of it. On Windows a reader that holds the target open can delay the move: if it
    still fails after 2 seconds, the old content stays. A failure is logged, not raised."""
    attempts = 20 if os.name == 'nt' else 1
    attempt = 1
    while True:
        try:
            kit.write_text_atomic(path, text)
            return
        except OSError as error:
            failure = error
        if attempt >= attempts:
            break
        time.sleep(0.1)
        attempt += 1
    reason = str(failure)
    if os.name == 'nt' and getattr(failure, 'winerror', None):
        reason = 'Windows error {}'.format(failure.winerror)
    write_log('Warning: could not replace {} ({}).'.format(path, reason))


def test_paused():
    """True while the pause flag exists. A disabled project (see disable_project.py) stops
    the runner the same way."""
    disabled = kit.disabled_markers(os.path.dirname(runner_state.PAUSE_FILE))
    if runner_state.DRAIN_ACCEPT and not disabled:
        flag = pause_flag.get_pause_flag(runner_state.PAUSE_FILE)
        return not flag or flag['reason'] != 'drained'
    return bool(pause_flag.test_pause_flag(runner_state.PAUSE_FILE) or disabled)


def test_draining():
    """True while the drain flag exists: finish what is in flight, start nothing new."""
    return pause_flag.get_drain_flag(runner_state.DRAIN_FILE)


def test_slot_status_entry(name=''):
    """True for the status entry of a ticket lane (the runner's lane option)."""
    return str(name or '').lower().startswith('implementer-')


def new_status_doc(previous=None):
    """The status document: the entries of this run, over those of 'previous' (the parsed
    file, or None) that it does not own. The main run drops its own entries of an earlier
    run."""
    worker_run = runner_state.WORKER_RUN
    paused = test_paused()
    agents = {}
    kept = _opt(previous, 'agents')
    if isinstance(kept, dict):
        for name, value in kept.items():
            # The main run keeps the entries of a live worker run (with its pid), such as the
            # agents of a maintenance lane, over its own of the same name.
            live = (not worker_run) and kit.process_alive(_int(_opt(value, 'pid', 0)))
            if name in AGENT_STATUS and not live:
                continue
            # The entry of a lane above the parallelism the main run started: nobody runs it.
            slot_id = get_slot_id(name)
            if not worker_run and LANE_LIMIT and slot_id and _int(slot_id) > LANE_LIMIT:
                continue
            if not worker_run and not test_slot_status_entry(name) and not live:
                continue
            agents[name] = value
    for name, entry in AGENT_STATUS.items():
        if name in agents:
            continue
        if paused and entry.get('state') == 'idle':
            entry = {'state': 'paused', 'activity': entry.get('activity'), 'since': entry.get('since')}
        copy = dict(entry)
        if worker_run:
            copy['pid'] = os.getpid()
        if name in AGENT_LAST_RUN:
            copy['lastRun'] = AGENT_LAST_RUN[name]
        agents[name] = copy
    runner_pid = os.getpid()
    triggers = None
    queue = list(SCHEDULER_QUEUE or [])
    needs_human = list(block_triage.NEEDS_HUMAN or [])
    # The backends the quota reserve keeps new sessions off (backends.test_quota_reserve).
    quota_reserve = [gate['line'] for gate in (backends.QUOTA_RESERVE_GATED or {}).values()]
    if worker_run:
        runner_pid = _opt(previous, 'runnerPid')
        triggers = _opt(previous, 'triggers')
        queue = _list(_opt(previous, 'queue'))
        needs_human = _list(_opt(previous, 'needsHuman'))
        quota_reserve = _list(_opt(previous, 'quotaReserve'))
    else:
        triggers = agent_counters.get_trigger_status()
    # Every worker slot of every run, with the name of its entry in agents.
    slots = []
    for name in sorted(agents, key=str.lower):
        id = get_slot_id(name)
        if id:
            slots.append({'id': id, 'agent': name})
    # A paused runner has no other reason than the pause.
    lane_reasons = {}
    if not paused:
        kept = _opt(previous, 'laneReasons')
        lane_reasons = dict(kept) if isinstance(kept, dict) else {}
        lane_reasons.update(LANE_REASONS)
        lane_reasons = {lane: reason for lane, reason in lane_reasons.items() if reason}
    return {
        'updatedAt': format_local_time(), 'runnerPid': runner_pid, 'paused': paused, 'agents': agents,
        'slots': slots, 'triggers': triggers, 'queue': queue, 'needsHuman': needs_human,
        'quotaReserve': quota_reserve, 'laneReasons': lane_reasons,
    }


def _open_lock(path):
    """Opens a lock file for this process alone, as the PowerShell runner does with a file
    share of None, or raises OSError while another process holds it. Closing the returned
    descriptor frees it."""
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o666)
    try:
        if os.name == 'nt':
            # PowerShell cannot open the file while this handle exists, and this open fails
            # while PowerShell holds it. The byte lock keeps another Python run out.
            import msvcrt
            msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
        else:
            # .NET holds a file opened with a share of None under flock.
            import fcntl
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def write_status_file():
    """Reads, merges and writes under status.json.lock, so that the main run and the slots
    keep each other's entries. If the lock stays taken for 2 seconds, the write is skipped
    (and logged)."""
    status_file = runner_state.STATUS_FILE
    lock = None
    for _attempt in range(40):
        try:
            lock = _open_lock(status_file + '.lock')
            break
        except OSError:
            time.sleep(0.05)
    # Never write status.json without the lock: a lost entry is better than a torn merge.
    if lock is None:
        write_log('Warning: status.json.lock is held, status write skipped.')
        return
    try:
        previous = kit.read_json(status_file) if os.path.exists(status_file) else None
        write_atomic_file(status_file, kit.to_json(new_status_doc(previous)))
        # Written once: a later write must not undo what a lane's own process says since.
        LANE_REASONS.clear()
    finally:
        os.close(lock)


def set_lane_reason(reason='', lane=None):
    """Why a lane (by default the one of this run) is free, for the tray. The next write of
    the status file saves it."""
    LANE_REASONS[runner_state.SLOT['role'] if lane is None else lane] = reason


def set_agent_status(role='', state='', activity='', transient=False):
    """'transient' marks a 'stopped' entry whose error a later start clears (quota or rate
    limit, see invoke_in_progress_recovery_step in runner_queue). A lane that works or
    stopped on an error is not free: its reason goes."""
    if state in ('working', 'stopped'):
        LANE_REASONS[role] = ''
    AGENT_STATUS[role] = {'state': state, 'activity': activity, 'since': format_local_time()}
    if transient:
        AGENT_STATUS[role]['transient'] = True
    write_status_file()


def get_merge_status_role():
    """The merge step runs on the implementer slot that acquired the merge lock."""
    return (runner_state.SLOT or {}).get('role', 'merge')


def set_merge_status(state, activity):
    set_agent_status(get_merge_status_role(), state, activity)


def set_agent_progress(role='', progress=None, force=False):
    """The live progress of the running agent: ticket, turns, maxTurns, startedAt, lastTool,
    subagent, phase and worktree (an agy run only, which has no turns), merged into its entry.
    Written at most every 5 seconds, unless forced. The next set_agent_status drops these
    fields."""
    now = kit.utc_now()
    if not force and (now - progress['last_write']).total_seconds() < 5:
        return
    progress['last_write'] = now
    entry = AGENT_STATUS.get(role)
    if not entry:
        return
    subagent = None
    subagents = progress.get('subagents')
    if subagents:
        subagent = list(subagents.values())[-1]
    entry['ticket'] = progress.get('ticket')
    entry['turns'] = progress.get('turns')
    entry['maxTurns'] = progress.get('max_turns')
    # Local time with its offset, as the PowerShell runner wrote it: the readers of status.json
    # take a time ending in Z for a local time.
    started = kit.parse_time(progress.get('started_at'))
    entry['startedAt'] = format_local_time(started) if started else progress.get('started_at')
    entry['lastTool'] = progress.get('last_tool')
    entry['subagent'] = subagent
    entry['phase'] = progress.get('phase')
    entry['backend'] = progress.get('backend')
    entry['worktree'] = progress.get('worktree')
    write_status_file()


def send_run_progress_line(line=''):
    """Feeds one line of Claude's stream to the progress of the implementer of the slot
    (runner_state.SLOT['progress'])."""
    slot = runner_state.SLOT
    progress = slot['progress']
    run_progress.update_run_progress(progress, line)
    # Known as soon as possible: a run that dies has no result event.
    slot['stats'] = {'turns': progress.get('turns'), 'cost': None, 'backend': progress.get('backend')}
    set_agent_progress(slot['role'], progress)


def set_agent_last_run(role='', ticket=0, outcome='', stats=None, seconds=0, log_path='', verdict=''):
    """Ends the run of a role: the live fields go, and the lastRun stays until the next run
    ends. 'verdict' only goes to the stats ledger."""
    turns = None
    cost = None
    backend = None
    if stats:
        turns = stats.get('turns')
        cost = stats.get('cost')
        backend = stats.get('backend')
    AGENT_LAST_RUN[role] = {
        'ticket': _int(ticket), 'outcome': outcome, 'turns': turns, 'durationSeconds': int(round(seconds or 0)),
        # The end is in UTC with its offset, as the PowerShell runner writes it.
        'costUsd': cost, 'backend': backend, 'endedAt': _round_trip(kit.utc_now().astimezone(datetime.timezone.utc)),
        'logPath': log_path,
    }
    entry = AGENT_STATUS.get(role)
    if entry:
        for key in _LIVE_KEYS:
            entry.pop(key, None)
    if not backend:
        backend = backends.LAST_RUN_BACKEND
    add_run_ledger_entry(role, _int(ticket), outcome, seconds, log_path, backend, verdict=verdict)
    write_status_file()


def add_run_ledger_entry(role, ticket, outcome, seconds, log_path, backend, log_name='', effort=None, verdict=''):
    """Appends the run that just ended to the stats ledger (run-stats.jsonl). The run log
    gives the tokens and cost; a run without one (quota stop, crash) is still counted. 'effort':
    the effort of a run whose role has no settings (the reviews). 'verdict' is what a review run
    concluded, empty for none: only the records of the review roles have it. Never raises."""
    try:
        log_file = os.path.join(runner_state.PROJECT_DIR, log_path) if log_path else ''
        log_name = log_name or os.path.splitext(os.path.basename(log_path or ''))[0]
        if not log_name:
            log_name = '{}-{}'.format(kit.utc_now().astimezone().strftime('%Y%m%d-%H%M%S'), role)
        roles = _opt(runner_state.CONFIG, 'roles')
        role_name = re.sub(r'(?i)^maintenance-\d+$', 'maintenance', re.sub(r'(?i)^implementer-\d+$', 'implementer', role))
        settings = (run_stats_lib.get_sweep_role(roles) if log_name.endswith('-security-sweep')
                    else _opt(roles, role_name))
        if effort is None:
            effort = _opt(settings, 'effort', '')
        meta = {
            'id': log_name, 'time': kit.utc_now().astimezone(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
            'project': run_stats_lib.get_project_name(runner_state.PROJECT_DIR), 'role': role_name,
            'issue': ticket if ticket else None, 'backend': '' if backend is None else str(backend),
            'effort': effort if isinstance(effort, str) else str(effort), 'outcome': outcome,
            'durationSeconds': int(round(seconds or 0)),
        }
        if role_name in ('cross-review', 'final-review', 'security'):
            meta['verdict'] = verdict or ''
        run_stats_lib.set_run_stat(runner_state.PROJECT_DIR, run_stats_lib.new_run_stat_record(
            log_file, meta, kit.project_path(runner_state.PROJECT_DIR, 'state')))
    except Exception:
        pass


def set_paused_status():
    roles = ['merge', 'security', 'designer', 'improver'] + [slot['role'] for slot in RUN_SLOTS.values()]
    if runner_state.WORKER_RUN:
        roles = [runner_state.SLOT['role']]
    for role in roles:
        set_agent_status(role, 'paused', 'Pause flag set: delete .tgma/state/pause to resume')
    text = pause_flag.format_pause_text(pause_flag.get_pause_flag(runner_state.PAUSE_FILE))
    if text:
        text = ' ({})'.format(text)
    write_log('Paused: .tgma/state/pause exists{}. Delete it to resume.'.format(text))
