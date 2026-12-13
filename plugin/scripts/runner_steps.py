"""The scheduler step and the steps the main loop runs around the tickets (lanes, quota wait, counters, review steps).

A lane (TICKET_LANES) is a dict with the keys 'id', 'name', 'kind' ('ticket' or
'maintenance') and 'process' (the subprocess.Popen of its run).
"""
import datetime
import os
import re
import subprocess
import sys
import time

import agent_counters
import backends
import clean_project
import cross_review
import designer_run
import gardener_run
import gate
import improver
import kit
import playtester_run
import ps_compat
import runner
import runner_environment
import runner_merge
import runner_native
import runner_queue
import runner_quota_sleep
import runner_state
import runner_status
import runner_sweep
import runner_test_check
import runner_update
import scheduler
import security_review
import security_sweep

# ---------------------------------------------------------------- scheduler

# The agents of the maintenance sweep that had their turn in this run, and the one that has
# it now (agent_counters.test_agent_trigger: due whatever its thresholds).
SWEEP_TRIED = []
SWEEP_AGENT = None


def _text(value):
    return ps_compat.to_text(value)


def _same(value, other):
    """-eq of PowerShell between two texts: the case is ignored."""
    return isinstance(value, str) and ps_compat.equals_ignore_case(value, other)


def _holds(values, wanted):
    """-contains of PowerShell on the output of a step: the case of a text is ignored."""
    for value in ps_compat.as_list(values):
        # The right side of -eq is converted to the type of the left one: a text is true for
        # $true on the left, and $true is 'True' or 1 for a text or a number on the left.
        if value is True:
            return True
        if wanted is True:
            if _same(value, 'True') or (isinstance(value, (int, float)) and value is not False and value == 1):
                return True
        elif _same(value, wanted):
            return True
    return False


def _periodic_runner(agent):
    name = _text(agent).lower()
    if name == 'designer':
        return getattr(designer_run, 'invoke_designer_step', None)
    if name == 'gardener':
        return getattr(gardener_run, 'invoke_gardener_step', None)
    if name == 'security':
        return getattr(security_sweep, 'invoke_security_sweep_step', None)
    if name == 'playtester':
        return getattr(playtester_run, 'invoke_playtester_step', None)
    if name == 'improver':
        return getattr(improver, 'invoke_improver_step', None)
    return None


def test_periodic_agent_runner(agent=''):
    return callable(_periodic_runner(agent))


def invoke_periodic_agent(agent=''):
    name = _text(agent).lower()
    if name == 'designer':
        return _holds(designer_run.invoke_designer_step('sync'), True)
    if name == 'gardener':
        return _holds(gardener_run.invoke_gardener_step(), True)
    if name == 'security':
        return _holds(security_sweep.invoke_security_sweep_step(), True)
    if name == 'playtester':
        result = playtester_run.invoke_playtester_step()
        return _holds(result, True) or _holds(result, 'ran')
    if name == 'improver':
        result = improver.invoke_improver_step()
        return _holds(result, True) or _holds(result, 'done') or _holds(result, 'blocked') or _holds(result, 'error')
    return False


def test_sweep_designer_open():
    """The designer's last sync is still open (or unreadable): it cannot be swept, so the
    sweep does not wait for it, but the project is not clean either."""
    return bool(test_periodic_agent_runner('designer') and designer_run.test_design_docs_present() and designer_run.test_designer_open())


def get_sweepable_agents():
    """The agents the maintenance sweep can run. The designer needs design docs."""
    return [agent for agent in ps_compat.as_list(scheduler.SWEEP_ORDER)
            if test_periodic_agent_runner(agent) and (not _same(agent, 'designer')
                                                      or (designer_run.test_design_docs_present() and not test_sweep_designer_open()))]


def _in_list(values, wanted):
    return any(_same(value, wanted) for value in ps_compat.as_list(values))


def get_runner_scheduler_plan(next=None):
    """Evaluates the scheduler (scheduler.py) before a fresh ticket. Agents whose runner is
    not loaded yet show in the queue with their counters, never due. 'next' is the ticket
    that would start, or None: then the maintenance sweep is evaluated too, and the clean
    project marker updated."""
    state = scheduler.new_scheduler_state()
    # Steps 1 and 2 ran at the start and run again after each ticket: nothing is left for
    # them here. Steps 3 and 4 have no source yet: unknown, not idle.
    state['iterations'] = None
    state['bug_tickets'] = None
    if next:
        state['ready_tickets'] = 1
    state['periodic_since_ticket'] = bool(runner_status.PERIODIC_SINCE_TICKET)
    propose = designer_run.test_propose_trigger(designer_run.get_designer_queue())
    state['propose_due'] = bool(propose['due'])
    state['propose_reason'] = _text(propose['reason'])
    periodic = []
    on_lane = get_maintenance_lane_count() > 0
    for entry in ps_compat.as_list(scheduler.get_periodic_states()):
        if on_lane and entry['due'] and _in_list(MAINTENANCE_AGENTS, entry['agent']):
            entry = scheduler.new_periodic_entry(entry['agent'], False, entry['overdue'], 'due: runs on a maintenance lane')
        elif not test_periodic_agent_runner(entry['agent']) and entry['due']:
            entry = scheduler.new_periodic_entry(entry['agent'], False, entry['overdue'], 'due, but has no runner yet')
        elif (entry['requested'] and _same(entry['agent'], 'designer')
              and (not designer_run.test_design_docs_present() or designer_run.test_designer_open())):
            # A request stays until a run ends, and ranks first: it must not hold back the others.
            entry = scheduler.new_periodic_entry(entry['agent'], False, entry['overdue'],
                                                 'requested, but waits for design docs or the open sync issue')
        periodic.append(entry)
    state['periodic'] = periodic
    if not next:
        state['sweep'] = scheduler.get_sweep_state(get_sweepable_agents())
    state['sweep_tried'] = list(SWEEP_TRIED or [])
    if not runner_state.DRY_RUN:
        sweep = state.get('sweep')
        clean = (sweep is not None and len(ps_compat.as_list(sweep.get('agents'))) == 0 and not sweep.get('unchecked')
                 and not test_sweep_designer_open())
        clean_project.set_clean_project(runner_state.PROJECT_DIR, bool(clean))
    return scheduler.get_scheduler_plan(state)


def invoke_scheduler_step(next=None):
    """Runs the next periodic agent (or designer propose mode) if it is next. 'next' is None
    at the end of the queue (idle): the plan then has no ticket, and the due periodic or
    propose agent gets its turn. Refreshes the queue of status.json before and after.
    Returns the agent of the maintenance sweep that had its turn, run or not, or nothing.
    Never raises."""
    global SWEEP_TRIED, SWEEP_AGENT
    try:
        plan = get_runner_scheduler_plan(next)
        runner_status.SCHEDULER_QUEUE = scheduler.get_scheduler_queue(plan)
        runner_status.write_status_file()
        if runner_state.DRY_RUN:
            return None
        swept = None
        if _same(plan['next'], 'designer-propose'):
            # A maintenance lane may be running the designer: one designer at a time.
            if not runner_queue.new_issue_claim('agent-designer'):
                runner_status.write_log('Designer propose mode waits: the designer runs on a maintenance lane.')
                return None
            try:
                designer_run.invoke_designer_step('propose')
            finally:
                runner_queue.remove_issue_claim('agent-designer')
        elif plan['next_sweep']:
            swept = plan['next_agent']
            # One turn per run: an agent that cannot run does not stop the others.
            SWEEP_TRIED = list(SWEEP_TRIED or []) + [swept]
            if not runner_queue.new_issue_claim('agent-{}'.format(swept)):
                return swept
            # agent_counters.test_agent_trigger: due whatever its thresholds.
            SWEEP_AGENT = swept
            try:
                invoke_periodic_agent(swept)
            finally:
                SWEEP_AGENT = None
                runner_queue.remove_issue_claim('agent-{}'.format(swept))
        elif _same(plan['next'], 'periodic') and test_periodic_agent_runner(plan['next_agent']):
            # The periodic flag is set only when a session really ran: a no-op or quota stop
            # does not hold the next periodic agent back.
            if invoke_periodic_agent(plan['next_agent']):
                runner_status.PERIODIC_SINCE_TICKET = True
        else:
            return None
        # A failed refresh must not end the sweep: its other agents still get their turn.
        try:
            runner_status.SCHEDULER_QUEUE = scheduler.get_scheduler_queue(get_runner_scheduler_plan(next))
            runner_status.write_status_file()
        except Exception as error:
            runner_status.write_log('Warning: could not refresh the scheduler queue: {}'.format(error))
        return swept or None
    except Exception as error:
        runner_status.write_log('Warning: scheduler step failed: {}'.format(error))
    return None


def invoke_queue_end_steps():
    """The end of the queue: the maintenance sweep gives its agents their turn one after the
    other, then the step that is due as usual. Waits for the maintenance lanes first: one
    agent at a time."""
    global SWEEP_TRIED
    for lane in [lane for lane in list(TICKET_LANES) if _same(lane['kind'], 'maintenance')]:
        if not _wait_for_exit(lane['process'], LANE_WAIT_HOURS * 3600):
            return
    # A milestone whose children are all closed: one round of the gate, before the other agents.
    gate.invoke_gate_step()
    SWEEP_TRIED = []
    while invoke_scheduler_step(None):
        pass
    # That loop ends after one agent outside the sweep: the rest of a first pass runs too.
    for _ in agent_counters.FIRST_PASS_AGENTS:
        if not any(_in_list(agent_counters.FIRST_PASS_AGENTS, agent) for agent in agent_counters.get_agent_requests()):
            break
        invoke_scheduler_step(None)


# ---------------------------------------------------------------- ticket lanes

# The lanes the main run started, each with its id, name, kind and process: ticket lanes
# (runner.py --lane; the main run is ticket lane 1) and maintenance lanes (--maintenance).
TICKET_LANES = []

# The most ticket lanes a run starts: the maximum of parallelism in settings-schema.json.
MAX_LANE_COUNT = 10

# How long the main run waits for its lanes to stop before it releases the lock anyway.
LANE_WAIT_HOURS = 6

_WHOLE_NUMBER = re.compile(r'^[+-]?[0-9]+$')


def _config_text(name):
    """[string] of a number of the config: 2.0 in the file reads as 2."""
    value = runner_native.get_opt(runner_state.CONFIG, name, 1)
    if isinstance(value, float) and value == int(value) and abs(value) < 1e15:
        return str(int(value))
    return _text(value)


def _parse_int(text):
    """[int]::TryParse: a whole number of 32 bits, with spaces around it or a sign before it,
    or None."""
    text = ps_compat.trim(text)
    if not _WHOLE_NUMBER.match(text):
        return None
    number = int(text)
    return number if -2147483648 <= number <= 2147483647 else None


def get_lane_count():
    """parallelism of the config: how many ticket lanes run at once, 1 when it is not a
    whole number of 1 or more, and at most MAX_LANE_COUNT."""
    value = _config_text('parallelism')
    count = _parse_int(value)
    if count is not None and count >= 1:
        if count <= MAX_LANE_COUNT:
            return count
        runner_status.write_log('Warning: parallelism {} is more than {}. Using {}.'.format(count, MAX_LANE_COUNT, MAX_LANE_COUNT))
        return MAX_LANE_COUNT
    runner_status.write_log("Warning: parallelism '{}' is not a whole number of 1 or more. Using 1.".format(value))
    return 1


def start_lane_process(arguments=None):
    """Starts one lane: the same Python runs 'arguments' (runner.py with its lane option),
    with no window. Its own log lines go to runner.log with its tag. Returns the process.
    The arguments are passed as a list: no quoting is needed."""
    options = {}
    if os.name == 'nt':
        options['creationflags'] = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    return subprocess.Popen([sys.executable] + [str(argument) for argument in (arguments or [])], cwd=runner_state.PROJECT_DIR, **options)


def get_lane_arguments(kind=None):
    """The arguments of a lane process: runner.py of this project with 'kind' (--lane <n> or
    --maintenance <n>) and the run's --ignore-user-activity."""
    arguments = [os.path.join(runner_state.SCRIPTS_DIR, 'runner.py'), '--project-dir', runner_state.PROJECT_DIR] + list(kind or [])
    if runner_state.IGNORE_USER_ACTIVITY:
        arguments.append('--ignore-user-activity')
    return arguments


def start_ticket_lane_process(lane=0):
    """Starts the process of ticket lane 'lane' and returns it."""
    arguments = get_lane_arguments(['--lane', str(lane)])
    if runner_state.MAX_TICKETS > 0:
        arguments += ['--max-tickets', str(runner_state.MAX_TICKETS)]
    return start_lane_process(arguments)


def start_ticket_lanes():
    """Starts lanes 2 to parallelism. Each picks tickets in the usual order and claims each
    one (runner_queue.request_issue_claim), so no ticket runs twice. A lane that cannot start
    only warns."""
    global TICKET_LANES
    count = get_lane_count()
    runner_status.LANE_LIMIT = count
    runner_status.write_status_file()
    for lane in range(2, count + 1):
        if runner_state.DRY_RUN:
            runner_status.write_log('Dry run: would start ticket lane {}.'.format(lane))
            continue
        try:
            process = start_ticket_lane_process(lane)
            TICKET_LANES = list(TICKET_LANES) + [{'id': lane, 'name': 'ticket lane {}'.format(lane), 'kind': 'ticket', 'process': process}]
            runner_status.write_log('Ticket lane {} started (process {}).'.format(lane, process.pid))
        except Exception as error:
            runner_status.write_log('Warning: could not start ticket lane {}: {}'.format(lane, error))


# While it waits for the lanes: how often the main run looks for a ticket lane to restart,
# how many times it restarts a lane that exited on an error, and the delay before the first of
# those restarts, doubled for each next one.
LANE_CHECK_MINUTES = 5
LANE_RESTART_LIMIT = 3
LANE_BACKOFF_MINUTES = 5


def test_lane_restart_allowed():
    """True when a stopped ticket lane would have work: the run is not stopping (the ticket
    limit, the pause flag, the time window, changed scripts, the quota or your own activity)
    and a backend can take an unclaimed ready ticket now."""
    if runner_state.MAX_TICKETS > 0 or runner_state.RESTART_RUNNER or runner_status.test_paused() or not runner_environment.test_in_window():
        return False
    if runner_state.START_SCRIPTS_HASH and runner.get_scripts_hash() != runner_state.START_SCRIPTS_HASH:
        return False
    # What this run once found exhausted may have reset since: the saved resets still count.
    backends.EXHAUSTED_BACKENDS.clear()
    if not backends.test_any_backend_free():
        return False
    return bool(runner_queue.get_next_issue(read_only=True, route=True))


def _sleep(seconds):
    time.sleep(seconds)


def _wait_for_exit(process, seconds):
    """Process.WaitForExit with a time limit: false if the process still runs after it."""
    try:
        process.wait(timeout=max(0, seconds))
    except subprocess.TimeoutExpired:
        return False
    return True


def _minutes(count):
    return datetime.timedelta(minutes=count)


def invoke_lane_check_step():
    """A check of the lane wait: the lanes' PRs get the security review and the cross-review,
    then the ready PRs are merged (both merge steps skip a claimed issue) and, after a merge,
    the PRs in review are updated. Not when paused or outside the time window. The lanes go
    on meanwhile."""
    if runner_status.test_paused() or not runner_environment.test_in_window():
        return
    # As for a restart: an exhausted backend may have reset since.
    backends.EXHAUSTED_BACKENDS.clear()
    # Only these may be updated after a merge: a PR delivered later has not been reviewed and
    # merged yet, and a new head would keep it out of the auto lane.
    judged = []
    try:
        judged = runner_update.get_unclaimed_review_prs()
    except Exception as error:
        runner_status.write_log('Warning: could not list the PRs in review: {}'.format(error))
    try:
        security_review.invoke_security_step()
        cross_review.invoke_cross_review_step()
    except Exception as error:
        runner_status.write_log("Warning: review of the lanes' PRs failed: {}".format(error))
    # Every merge comes before the update, which moves the heads the verdicts are for.
    # The counters, not a return value: they keep the merges of a step that then fails.
    runner_merge.MERGED = runner_merge.AUTO_MERGED = 0
    for merge in (runner_merge.invoke_merge_step, runner_merge.invoke_auto_merge_step):
        try:
            merge()
        except Exception as error:
            runner_status.write_log("Warning: merge of the lanes' PRs failed: {}".format(error))
    if runner_merge.MERGED + runner_merge.AUTO_MERGED > 0:
        runner_merge.invoke_health_step()
        runner_update.invoke_update_step(judged)


def wait_ticket_lanes():
    """Waits until every lane has stopped. Each stops between two tickets (or agents) on the
    same signals as the main run: the pause flag, the time window, the quota, your own
    activity, no ticket (or due agent) left. Every LANE_CHECK_MINUTES, the lanes' PRs are
    reviewed and the ready ones merged (invoke_lane_check_step), and a
    stopped ticket lane is started again if test_lane_restart_allowed. A lane that exited on
    an error (its exit code) waits for its backoff, and is restarted at most
    LANE_RESTART_LIMIT times.
    After LANE_WAIT_HOURS in all, it stops waiting and logs the lanes still running: the main
    run then releases its lock. Such a lane goes on, and its own lock keeps it single."""
    global TICKET_LANES
    deadline = kit.utc_now() + datetime.timedelta(hours=LANE_WAIT_HOURS)
    # restart_at is set only for a stopped ticket lane that may start again.
    lanes = list(TICKET_LANES)
    states = {}
    for lane in lanes:
        states[id(lane)] = {'exited': False, 'announced': False, 'failed': False, 'errors': 0, 'started_at': None, 'restart_at': None}
    while True:
        check = kit.utc_now() + _minutes(LANE_CHECK_MINUTES)
        if check > deadline:
            check = deadline
        for lane in lanes:
            state = states[id(lane)]
            if state['exited']:
                continue
            try:
                if not state['announced'] and lane['process'].poll() is None:
                    runner_status.write_log('Waiting for {} to stop.'.format(lane['name']))
                    state['announced'] = True
                if not _wait_for_exit(lane['process'], (check - kit.utc_now()).total_seconds()):
                    continue
                state['exited'] = True
                runner_status.write_log('{} stopped.'.format(lane['name']))
                if not _same(lane['kind'], 'ticket'):
                    continue
                state['failed'] = lane['process'].returncode != 0
                if not state['failed']:
                    # Not more than one start per check, even for a lane that stops at once.
                    state['restart_at'] = kit.utc_now()
                    if state['started_at']:
                        state['restart_at'] = state['started_at'] + _minutes(LANE_CHECK_MINUTES)
                elif state['errors'] < LANE_RESTART_LIMIT:
                    state['restart_at'] = kit.utc_now() + _minutes(LANE_BACKOFF_MINUTES * 2 ** state['errors'])
                else:
                    runner_status.write_log('Warning: {} exited on an error after {} restarts: not restarted again in this run.'.format(
                        lane['name'], LANE_RESTART_LIMIT))
            except Exception as error:
                state['exited'] = True
                runner_status.write_log('Warning: could not wait for {}: {}'.format(lane['name'], error))
        if kit.utc_now() >= deadline:
            break

        # Before the restarts: a fix verdict puts its ticket back to ready for them.
        if any(not state['exited'] or state['restart_at'] for state in states.values()):
            try:
                invoke_lane_check_step()
            except Exception as error:
                runner_status.write_log("Warning: check of the lanes' PRs failed: {}".format(error))

        # One time for both tests below: a backoff that ends between them is not lost.
        now = kit.utc_now()
        due = [lane for lane in lanes if states[id(lane)]['restart_at'] and states[id(lane)]['restart_at'] <= now]
        allowed = False
        if due:
            try:
                allowed = test_lane_restart_allowed()
            except Exception as error:
                runner_status.write_log('Warning: could not check for a ticket lane to restart: {}'.format(error))
                # Not an answer: try again at the next check.
                for lane in due:
                    states[id(lane)]['restart_at'] = kit.utc_now() + _minutes(LANE_CHECK_MINUTES)
        if allowed:
            for lane in due:
                state = states[id(lane)]
                try:
                    lane['process'] = start_ticket_lane_process(lane['id'])
                    runner_status.write_log('Ticket lane {} restarted (process {}).'.format(lane['id'], lane['process'].pid))
                    if state['failed']:
                        state['errors'] += 1
                    state['exited'] = False
                    state['announced'] = True
                    state['started_at'] = kit.utc_now()
                    state['restart_at'] = None
                except Exception as error:
                    runner_status.write_log('Warning: could not restart {}: {}'.format(lane['name'], error))

        # No lane runs: go on only while one still waits for its time to restart.
        if any(not state['exited'] for state in states.values()):
            continue
        if not any(state['restart_at'] and state['restart_at'] > now for state in states.values()):
            break
        _sleep(max(0, (check - kit.utc_now()).total_seconds()))
    for lane in lanes:
        if not states[id(lane)]['exited']:
            runner_status.write_log('Warning: {} (process {}) still runs after {} hours: the main run stops waiting for it.'.format(
                lane['name'], lane['process'].pid, _number(LANE_WAIT_HOURS)))
    TICKET_LANES = []


def _number(value):
    """A number as PowerShell writes it in a text: no '.0' for a whole one."""
    return str(int(value)) if isinstance(value, float) and value == int(value) else str(value)


def invoke_lanes_end_step():
    """The end of the main run after lanes: their last PRs get the security review, the
    cross-review and the auto merge. Not when paused or outside the time window: a stopped
    runner starts no session and merges nothing, and the next start does them."""
    if runner_status.test_paused() or not runner_environment.test_in_window():
        runner_status.write_log("Paused or outside the time window: the review of the lanes' PRs waits for the next start.")
        return
    try:
        security_review.invoke_security_step()
        cross_review.invoke_cross_review_step()
        runner_merge.AUTO_MERGED = 0
        runner_merge.invoke_auto_merge_step()
        if runner_merge.AUTO_MERGED > 0:
            runner_merge.invoke_health_step()
    except Exception as error:
        runner_status.write_log("Warning: review of the lanes' PRs failed: {}".format(error))


# ---------------------------------------------------------------- maintenance lanes

# The counter-triggered agents a maintenance lane runs. The security sweep, the security
# review, the cross-review and the merge step stay with the main run.
MAINTENANCE_AGENTS = ['improver', 'gardener', 'designer', 'playtester']

# Set once the warning about maintenanceLanes is logged, so it is not repeated.
MAINTENANCE_LANES_WARNED = False


def get_maintenance_lane_count():
    """maintenanceLanes of the config: how many maintenance lanes run beside the ticket
    lanes, 1 when it is not a whole number of 0 or more, and at most one per maintenance
    agent. 0 keeps the agents in the main run, between tickets."""
    global MAINTENANCE_LANES_WARNED
    value = _config_text('maintenanceLanes')
    count = _parse_int(value)
    if count is not None and count >= 0:
        return min(count, len(MAINTENANCE_AGENTS))
    if not MAINTENANCE_LANES_WARNED:
        MAINTENANCE_LANES_WARNED = True
        runner_status.write_log("Warning: maintenanceLanes '{}' is not a whole number of 0 or more. Using 1.".format(value))
    return 1


def get_due_maintenance_agents():
    """The due maintenance agents that have a runner, most overdue first (the overdue ratio
    of agent_counters.py), ties by the scheduler's fixed order."""
    due = [entry for entry in ps_compat.as_list(scheduler.get_periodic_states())
           if entry['due'] and _in_list(MAINTENANCE_AGENTS, entry['agent']) and test_periodic_agent_runner(entry['agent'])]
    due.sort(key=lambda entry: (-float(entry['overdue'] or 0), scheduler.get_periodic_rank(entry['agent']), ps_compat.sort_key(_text(entry['agent']))))
    return [entry['agent'] for entry in due]


def start_maintenance_lanes():
    """The main run, after each count of the agents' events: starts maintenance lanes, up to
    maintenanceLanes and one per due agent. A lane runs the due agents one after the other
    and stops when none is left, so a running lane is never started twice. Not when paused or
    outside the time window. A failure only warns."""
    global TICKET_LANES
    try:
        most = get_maintenance_lane_count()
        if most == 0 or runner_status.test_paused() or not runner_environment.test_in_window():
            return
        due = get_due_maintenance_agents()
        running = [lane for lane in list(TICKET_LANES) if _same(lane['kind'], 'maintenance') and lane['process'].poll() is None]
        want = min(most, len(due))
        lane = 1
        while lane <= most and len(running) < want:
            if any(entry['id'] == lane for entry in running):
                lane += 1
                continue
            if runner_state.DRY_RUN:
                runner_status.write_log('Dry run: would start maintenance lane {} for {}.'.format(lane, ', '.join(due)))
                return
            try:
                process = start_lane_process(get_lane_arguments(['--maintenance', str(lane)]))
                entry = {'id': lane, 'name': 'maintenance lane {}'.format(lane), 'kind': 'maintenance', 'process': process}
                TICKET_LANES = list(TICKET_LANES) + [entry]
                running.append(entry)
                runner_status.write_log('Maintenance lane {} started (process {}) for {}.'.format(lane, process.pid, ', '.join(due)))
            except Exception as error:
                runner_status.write_log('Warning: could not start maintenance lane {}: {}'.format(lane, error))
                return
            lane += 1
    except Exception as error:
        runner_status.write_log('Warning: could not start the maintenance lanes: {}'.format(error))


def invoke_maintenance_lane():
    """The loop of a maintenance lane (runner.py --maintenance): the most overdue due agent
    that no other run holds (claim agent-<role>), then the next, one at a time, each at most
    once. Stops on the pause flag, the end of the time window, the quota or its reserve, your
    own activity, or when no due agent is left."""
    slot = runner_state.SLOT
    ran = []
    while True:
        if runner_status.test_paused():
            runner_status.set_paused_status()
            slot['summary']['reason'] = 'paused'
            return
        gh_waits = runner_native.GH_WAITS
        if not runner_environment.test_in_window():
            runner_status.set_agent_status(slot['role'], 'paused', 'Time window ended')
            runner_status.write_log('Time window ended.')
            slot['summary']['reason'] = 'time window ended'
            return
        if not backends.test_any_backend_free():
            if backends.test_any_backend_free(ignore_user=True):
                set_user_active_stop()
                return
            runner_status.set_agent_status(slot['role'], 'paused', 'No model backend is free: quota reached or kept in reserve')
            runner_status.write_log('No model backend is free (quota or quota reserve): the maintenance lane stops.')
            slot['summary']['reason'] = 'quota reached'
            return
        due = get_due_maintenance_agents()
        # No agent session without the GitHub quota to record its result. After a wait for the
        # GitHub limit, the checks above are old: check again.
        runner_native.wait_gh_quota()
        if runner_native.GH_WAITS != gh_waits:
            continue
        agent = None
        first_pass = False
        for candidate in due:
            if _in_list(ran, candidate):
                continue
            # The agents of a first pass run one at a time, whatever the number of lanes.
            first_pass = (_in_list(agent_counters.FIRST_PASS_AGENTS, candidate)
                          and _in_list(agent_counters.get_agent_requests(), candidate))
            if first_pass and not runner_queue.new_issue_claim('agent-first-pass'):
                continue
            if runner_queue.new_issue_claim('agent-{}'.format(candidate)):
                agent = candidate
                break
            if first_pass:
                runner_queue.remove_issue_claim('agent-first-pass')
        if not agent:
            runner_status.set_agent_status(slot['role'], 'idle', 'No periodic agent due')
            runner_status.write_log('No periodic agent left to run: the maintenance lane stops.')
            slot['summary']['reason'] = 'no agent due'
            return
        ran.append(agent)
        runner_status.set_agent_status(slot['role'], 'working', 'Running the {}'.format(agent))
        runner_status.write_log('Maintenance lane: running the {}.'.format(agent))
        try:
            invoke_periodic_agent(agent)
        except Exception as error:
            runner_status.write_log('Warning: the {} failed on the maintenance lane: {}'.format(agent, error))
        finally:
            runner_queue.remove_issue_claim('agent-{}'.format(agent))
            if first_pass:
                runner_queue.remove_issue_claim('agent-first-pass')


# ---------------------------------------------------------------- main loop steps

def set_user_active_stop():
    slot = runner_state.SLOT
    runner_status.set_agent_status(slot['role'], 'paused', 'You are using Claude: paused to save your quota')
    runner_status.write_log('User is active in Claude; pausing to protect their quota.')
    slot['summary']['reason'] = 'you are using Claude'


def invoke_backend_wait(count=0):
    """No backend can take the next task: waits for the earliest known reset
    (backends.get_backend_wait), at most 5 hours away. 'count' is the number of tickets run
    so far. Returns True when the run goes on after the wait, False when it stops, with the
    reason of the slot's summary set."""
    slot = runner_state.SLOT
    # The pause flag wins over the quota: a paused runner does not wait.
    if runner_status.test_paused():
        runner_status.set_paused_status()
        slot['summary']['reason'] = 'paused'
        return False
    reset = backends.get_backend_wait()
    if not reset:
        if len(backends.EXHAUSTED_BACKENDS) > 0:
            runner_status.set_agent_status(slot['role'], 'paused', 'Claude quota reached: waiting for the reset')
            runner_status.write_log('Could not read the reset time. Stopping until the quota resets.')
        else:
            runner_status.set_agent_status(slot['role'], 'paused', 'No model backend free at the floor of the ready tickets')
            runner_status.write_log('No backend at the floor of the ready tickets is free, and none waits for a known reset.')
        return False
    resume = reset + _minutes(1)
    # A reset just past is accepted: if it is still refused, do not retry at once.
    if resume <= kit.utc_now():
        resume = kit.utc_now() + _minutes(2)
    at = resume.astimezone().strftime('%Y-%m-%d %H:%M')
    runner_quota_sleep.set_quota_status(resume)
    if (reset - kit.utc_now()).total_seconds() > 5 * 3600:
        runner_status.write_log('The quota resets more than 5 hours from now. Stopping; resumes at {}.'.format(at))
        return False
    if runner_state.MAX_TICKETS > 0 and count >= runner_state.MAX_TICKETS:
        runner_status.write_log('Reached -MaxTickets {}. Stopping; the quota resets before {}.'.format(runner_state.MAX_TICKETS, at))
        slot['summary']['reason'] = 'ticket limit reached'
        return False
    runner_status.write_log('Waiting for the quota reset until {}.'.format(at))
    # Now too, not only at the end: a PC put to sleep during the wait must wake.
    runner_quota_sleep.update_wake_to_run()
    # Watch the Claude reset only if one is saved now: another backend's wait is not ours to end.
    watch = bool(os.path.exists(runner_state.QUOTA_FILE) and runner_quota_sleep.test_claude_quota_pending())
    if runner_quota_sleep.wait_until(resume, watch):
        runner_status.write_log('The Claude quota wait was cleared early: resuming.')
    backends.EXHAUSTED_BACKENDS.clear()
    # The flag ended the wait, or appeared as it ended.
    if runner_status.test_paused():
        runner_status.set_paused_status()
        slot['summary']['reason'] = 'paused'
        return False
    # Scheduled starts were skipped during the wait, so merge what was accepted. Not
    # outside the time window, like at start. A worker run does not merge.
    if not runner_state.WORKER_RUN and runner_environment.test_in_window():
        if (runner_merge.invoke_merge_step() or 0) > 0:
            runner_merge.invoke_health_step()
            try:
                runner_update.invoke_update_step()
            except Exception as error:
                runner_status.write_log('Warning: could not update the PRs in review: {}'.format(error))
    # The quota text no longer holds: the lane looks for a ticket again.
    runner_status.set_agent_status(slot['role'], 'idle', 'Looking for a ticket')
    slot['summary']['reason'] = 'interrupted'
    return True


def invoke_counter_step():
    """A failure only warns: the counters must never stop the work. The main run only."""
    if runner_state.WORKER_RUN:
        return
    try:
        agent_counters.update_agent_counters()
        if not runner_state.DRY_RUN:
            return
        for agent in ps_compat.as_list(agent_counters.get_tracked_agents()):
            trigger = agent_counters.test_agent_trigger(agent)
            counts = ', '.join('{}={}'.format(name, _text(value)) for name, value in trigger['counters'].items())
            runner_status.write_log('Dry run: {} due={}, missing={} ({}).'.format(agent, _text(trigger['due']), _text(trigger['missing']), counts))
    except Exception as error:
        runner_status.write_log('Warning: could not update the agent counters: {}'.format(error))


def invoke_review_steps():
    """The steps of the main run before any ticket. Returns False when the run stops."""
    # A merge leaves the PRs in review behind the base branch. The auto lane goes first: it
    # checks the reviewer verdict against each PR's head, which the update moves. A failure
    # only warns.
    merged = runner_merge.invoke_merge_step() or 0
    # The open prototype branches follow the base branch, which a merge just moved.
    try:
        runner_update.invoke_prototype_update_step()
    except Exception as error:
        runner_status.write_log('Warning: could not update the prototype branches: {}'.format(error))

    # Before any new ticket, and before the auto lane: the PRs in review that still lack
    # their security verdict.
    if _same(security_review.invoke_security_step(), 'quota') and not backends.test_any_backend_free(ignore_user=True):
        invoke_counter_step()
        reset = backends.get_backend_wait()
        if reset and reset > kit.utc_now():
            runner_quota_sleep.set_quota_status(reset + _minutes(1))
        else:
            runner_status.set_agent_status(runner_state.SLOT['role'], 'paused', 'Claude quota reached: waiting for the reset')
        runner_status.write_log('Quota reached during the security step. Stopping until the quota resets.')
        return False
    # Before the auto lane too: an approval removes the label that keeps a PR out of it.
    cross_review.invoke_cross_review_step()

    runner_merge.AUTO_MERGED = 0
    try:
        runner_merge.invoke_auto_merge_step()
    except Exception as error:
        runner_status.write_log('Warning: auto merge step failed: {}'.format(error))
    if merged > 0 or runner_merge.AUTO_MERGED > 0:
        runner_merge.invoke_health_step()
    # Whatever closed the children (a merge step or the present skill).
    try:
        runner_merge.invoke_tracker_step()
    except Exception as error:
        runner_status.write_log('Warning: tracker step failed: {}'.format(error))
    # After the steps that merge and close: what they finished goes in the same run.
    runner_sweep.invoke_sweep_step()
    # Also when the base branch moved outside the merge step (the present skill, a direct push).
    base_moved = False
    try:
        base_moved = runner_update.test_base_branch_moved(runner_native.get_opt(runner_state.CONFIG, 'baseBranch', 'main'))
    except Exception as error:
        runner_status.write_log('Warning: could not check the base branch: {}'.format(error))
    if merged > 0 or runner_merge.AUTO_MERGED > 0 or base_moved:
        try:
            runner_update.invoke_update_step()
        except Exception as error:
            runner_status.write_log('Warning: could not update the PRs in review: {}'.format(error))
    # Last: the update above can give a PR a new head and its tgma/test status.
    runner_test_check.invoke_test_failure_step()
    # The PRs no ticket lane tests (phase, prototype, design, by hand), so that a merge never
    # stops the self update.
    try:
        runner_test_check.invoke_pr_check_step()
    except Exception as error:
        runner_status.write_log('Warning: PR check step failed: {}'.format(error))
    return True
