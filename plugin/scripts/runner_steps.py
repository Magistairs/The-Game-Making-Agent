"""The scheduler step and the steps the main loop runs around the tickets (lanes, quota wait, counters, review steps).

A lane (TICKET_LANES) is a dict with the keys 'id', 'name', 'kind' ('ticket' or
'maintenance') and 'process' (the subprocess.Popen of its run).
"""
import contextlib
import datetime
import os
import re
import subprocess
import sys
import time

import agent_counters
import backends
import block_triage
import clean_project
import cross_review
import designer_run
import final_review
import gardener_run
import gate
import gh_lib
import improver
import kit
import pause_runner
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
import runner_secrets
import runner_self_update
import runner_test_check
import runner_update
import scheduler
import security_review
import security_sweep
import sensitive_changes

# ---------------------------------------------------------------- scheduler

# The agents of the maintenance sweep that had their turn in this run, and the one that has
# it now (agent_counters.test_agent_trigger: due whatever its thresholds).
SWEEP_TRIED = []
SWEEP_AGENT = None


def _text(value):
    return ps_compat.to_text(value)


def _holds(values, wanted):
    """-contains of PowerShell on the output of a step: the case of a text is ignored."""
    for value in ps_compat.as_list(values):
        # The right side of -eq is converted to the type of the left one: a text is true for
        # $true on the left, and $true is 'True' or 1 for a text or a number on the left.
        if value is True:
            return True
        if wanted is True:
            if ps_compat.same_text(value, 'True') or (isinstance(value, (int, float)) and value is not False and value == 1):
                return True
        elif ps_compat.same_text(value, wanted):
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
        if not callable(getattr(playtester_run, 'invoke_playtester_step', None)):
            return None
        chain = runner_native.get_opt(runner_state.CONFIG, 'toolchain', {})
        enabled = bool((runner_native.get_opt(chain, 'headless', '') or '').strip())
        runner_status.write_skip_log('playtester-headless', '' if enabled else
                                     'Playtester skipped: toolchain.headless is unset.')
        if not enabled:
            return None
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
    """The agents the maintenance sweep can run: none with maintenanceSweep false. The designer
    needs design docs."""
    if runner_native.get_opt(runner_state.CONFIG, 'maintenanceSweep', True) is False:
        return []
    return [agent for agent in ps_compat.as_list(scheduler.SWEEP_ORDER)
            if test_periodic_agent_runner(agent) and (not ps_compat.same_text(agent, 'designer')
                                                      or (designer_run.test_design_docs_present() and not test_sweep_designer_open()))]


def _in_list(values, wanted):
    return ps_compat.has_text(ps_compat.as_list(values), wanted)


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
    ux = designer_run.test_ux_trigger()
    state['ux_due'] = bool(ux['due'])
    state['ux_reason'] = _text(ux['reason'])
    if state['ux_due'] and (not designer_run.test_design_docs_present() or designer_run.test_designer_open()):
        # The run would stop before starting and stay due: it must not hold back the others.
        state['ux_due'] = False
        state['ux_reason'] = 'waits for design docs or the open sync issue'
    periodic = []
    on_lane = get_maintenance_lane_count() > 0
    for entry in ps_compat.as_list(scheduler.get_periodic_states()):
        if on_lane and entry['due'] and _in_list(MAINTENANCE_AGENTS, entry['agent']):
            entry = scheduler.new_periodic_entry(entry['agent'], False, entry['overdue'], 'due: runs on a maintenance lane')
        elif not test_periodic_agent_runner(entry['agent']) and entry['due']:
            entry = scheduler.new_periodic_entry(entry['agent'], False, entry['overdue'], 'due, but has no runner yet')
        elif (entry['requested'] and ps_compat.same_text(entry['agent'], 'designer')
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
    Never raises. Nothing in a drain: each of these agents creates work."""
    global SWEEP_TRIED, SWEEP_AGENT
    if runner_status.test_draining():
        return None
    if next:
        # Between two tickets too: load optional balance modules only when the step runs.
        import balance_loop
        balance_loop.invoke_balance_step()
    try:
        plan = get_runner_scheduler_plan(next)
        runner_status.SCHEDULER_QUEUE = scheduler.get_scheduler_queue(plan)
        runner_status.write_status_file()
        if runner_state.DRY_RUN:
            return None
        # No turn is spent: the agent is still due at the next pass.
        if plan['next'] in ('designer-propose', 'designer-ux', 'periodic') and not runner_native.test_gh_answers():
            return None
        swept = None
        if plan['next'] in ('designer-propose', 'designer-ux'):
            mode = 'ux' if ps_compat.same_text(plan['next'], 'designer-ux') else 'propose'
            # A maintenance lane may be running the designer: one designer at a time.
            if not runner_queue.new_issue_claim('agent-designer'):
                runner_status.write_log('Designer {} mode waits: the designer runs on a maintenance lane.'.format(mode))
                return None
            try:
                designer_run.invoke_designer_step(mode)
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
                if invoke_periodic_agent(swept):
                    clear_maintenance_cooldown(swept)
            finally:
                SWEEP_AGENT = None
                runner_queue.remove_issue_claim('agent-{}'.format(swept))
        elif ps_compat.same_text(plan['next'], 'periodic') and test_periodic_agent_runner(plan['next_agent']):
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
    for lane in [lane for lane in list(TICKET_LANES) if ps_compat.same_text(lane['kind'], 'maintenance')]:
        if not _wait_for_exit(lane['process'], LANE_WAIT_HOURS * 3600):
            return
    # A milestone whose children are all closed: one round of the gate, before the other agents.
    gate.invoke_gate_step()
    # The balance criteria of the milestone, whatever its open children: never waits for the gate.
    import balance_loop
    balance_loop.invoke_balance_step()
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

def _config_text(name):
    """[string] of a number of the config: 2.0 in the file reads as 2."""
    value = runner_native.get_opt(runner_state.CONFIG, name, 1)
    if isinstance(value, float) and value == int(value) and abs(value) < 1e15:
        return str(int(value))
    return _text(value)


def get_lane_count():
    """parallelism of the config: how many ticket lanes run at once, 1 when it is not a
    whole number of 1 or more, and at most MAX_LANE_COUNT."""
    value = _config_text('parallelism')
    count = kit.parse_int32(value)
    if count is not None and count >= 1:
        if count <= MAX_LANE_COUNT:
            return count
        runner_status.write_log('Warning: parallelism {} is more than {}. Using {}.'.format(count, MAX_LANE_COUNT, MAX_LANE_COUNT))
        return MAX_LANE_COUNT
    runner_status.write_log("Warning: parallelism '{}' is not a whole number of 1 or more. Using 1.".format(value))
    return 1


# Why a lane is free (laneReasons of status.json), where several steps stop for the same cause.
REASON_WINDOW = 'outside the time window'
REASON_DRAIN = 'drain: no new work'
REASON_USER = 'you are using Claude'
REASON_GITHUB = 'GitHub does not answer'


def set_free_lane_reasons(reason, kinds=('ticket', 'maintenance')):
    """Gives every lane of these kinds that has no live process the same reason (the next
    write of the status file saves it). The main run is ticket lane 1: it calls this only
    while it runs no ticket itself, or for the maintenance lanes. A worker run only speaks
    for its own lane."""
    if runner_state.WORKER_RUN:
        runner_status.set_lane_reason(reason)
        return
    busy = [(lane['kind'], lane['id']) for lane in TICKET_LANES if lane['process'].poll() is None]
    if 'ticket' in kinds:
        for lane in range(1, get_lane_count() + 1):
            if ('ticket', lane) not in busy:
                runner_status.set_lane_reason(reason, 'implementer' if lane == 1 else 'implementer-{}'.format(lane))
    if 'maintenance' in kinds:
        for lane in range(1, get_maintenance_lane_count() + 1):
            if ('maintenance', lane) not in busy:
                runner_status.set_lane_reason(reason, 'maintenance-{}'.format(lane))


def get_backend_reason():
    """Why no backend is free now: your own activity, else the quota."""
    if backends.test_any_backend_free(ignore_user=True):
        return REASON_USER
    return runner_quota_sleep.format_quota_reason(backends.get_backend_wait())


def start_lane_process(arguments=None):
    """Starts one lane: the same Python runs 'arguments' (runner.py with its lane option),
    with no window. Its own log lines go to runner.log with its tag. Returns the process.
    The arguments are passed as a list: no quoting is needed. TGMA_MAIN_SCRIPTS tells the
    lane which scripts this run started on, so that both hand over together (runner.run)."""
    options = {}
    if os.name == 'nt':
        options['creationflags'] = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    return subprocess.Popen([sys.executable] + [str(argument) for argument in (arguments or [])], cwd=runner_state.PROJECT_DIR,
                            env=dict(runner_secrets.runner_env(), TGMA_MAIN_SCRIPTS=runner.get_start_scripts_digest()), **options)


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
    """Starts lanes 2 to parallelism. Each picks merge, final-review and implementation work
    and claims the issue, so no ticket runs twice. A lane that cannot start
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
            runner_status.set_lane_reason('could not start, see the runner log', 'implementer-{}'.format(lane))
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
    and a lane can take an unclaimed ticket, security review, cross-review or final review now. Else the free ticket lanes get the
    reason of this check."""
    if runner_state.MAX_TICKETS > 0 or runner_state.RESTART_RUNNER or runner_status.test_paused():
        return False
    if not runner_environment.test_in_window():
        set_free_lane_reasons(REASON_WINDOW, ['ticket'])
        return False
    if runner_state.START_SCRIPTS_HASH and runner.get_scripts_hash() != runner_state.START_SCRIPTS_HASH:
        return False
    # What this run once found exhausted may have reset since: the saved resets still count.
    backends.EXHAUSTED_BACKENDS.clear()
    if not backends.test_any_backend_free():
        set_free_lane_reasons(get_backend_reason(), ['ticket'])
        return False
    if (runner_queue.get_next_issue(read_only=True, route=True) or final_review.test_final_review_ready()
            or security_review.test_security_review_ready() or cross_review.test_cross_review_ready()):
        return True
    set_free_lane_reasons(runner_queue.get_idle_reason(), ['ticket'])
    refresh_idle_implementer(runner_queue.get_no_ticket_summary())
    return False


def test_other_implementer_working():
    """An idle worker remains available while another live ticket lane is working. It can
    pick a newly delivered PR without waiting for the main runner to finish its ticket."""
    doc = kit.read_json(runner_state.STATUS_FILE) or {}
    get_opt = runner_native.get_opt
    agents = get_opt(doc, 'agents', {})
    if not isinstance(agents, dict):
        return False
    for role, entry in agents.items():
        if runner_status.get_slot_id(role) is None or role == runner_state.SLOT['role']:
            continue
        if get_opt(entry, 'state', '') == 'working' and kit.process_alive(get_opt(entry, 'pid', get_opt(doc, 'runnerPid', 0))):
            return True
    return False


def refresh_idle_implementer(activity):
    """The main run's own implementer entry, while it waits for the other lanes: its
    'Waiting on #N' line was written at its last pick and would stay after #N is closed.
    Only an idle entry with another text is rewritten."""
    if runner_state.WORKER_RUN:
        return
    entry = runner_status.AGENT_STATUS.get('implementer')
    if not isinstance(entry, dict) or entry.get('state') != 'idle' or entry.get('activity') == activity:
        return
    runner_status.set_agent_status('implementer', 'idle', activity)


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
    the accepted, auto lane and conflicting PRs are updated. Not when paused or outside the time window. The lanes go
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
    invoke_lane_merge_step(judged)


@contextlib.contextmanager
def claim_merge_work():
    """A nonblocking project-wide OS lock. A killed merge worker releases it automatically."""
    if runner_state.DRY_RUN:
        yield True
        return
    try:
        descriptor = runner.open_run_lock(os.path.join(runner_state.STATE_DIR, 'merge.lock'))
    except runner.LockHeld:
        yield False
        return
    try:
        yield True
    finally:
        os.close(descriptor)


def test_conflict_iteration_next():
    """True if the next ticket a lane would pick resolves a conflict of its open PR with the
    base: that comes before any review. Reads the queue only when a conflict is pending."""
    if not runner_update.get_conflict_attempts():
        return False
    try:
        next = runner_queue.get_next_issue(read_only=True, route=True)
    except Exception:
        return False
    if not next:
        return False
    number = runner_native.get_opt(next.get('issue') or {}, 'number', 0)
    return str(runner_native._int(number)) in runner_update.get_conflict_attempts()


def invoke_lane_merge_step(judged=None, accepted=True, automatic=True):
    """Any free implementer can run the merge train, including its health check and PR updates.
    One project-wide claim serializes all runner merges and base updates. A busy merge claim
    leaves this lane free to review or implement something else."""
    if runner_status.test_paused() or not runner_environment.test_in_window():
        return 0
    with claim_merge_work() as claimed:
        if not claimed or (runner_state.WORKER_RUN and not test_merge_work_ready()):
            return 0
        if judged is None:
            judged = []
            try:
                judged = runner_update.get_unclaimed_review_prs()
            except Exception as error:
                runner_status.write_log('Warning: could not list the PRs in review: {}'.format(error))
        return _invoke_lane_merge_step(judged, accepted, automatic)


def _invoke_lane_merge_step(judged, accepted=True, automatic=True):
    # Every merge comes before the update, which moves the heads the verdicts are for.
    # The counters, not a return value: they keep the merges of a step that then fails.
    runner_merge.MERGED = runner_merge.AUTO_MERGED = 0
    steps = []
    if accepted:
        steps.append(runner_merge.invoke_merge_step)
    if automatic:
        steps.append(runner_merge.invoke_auto_merge_step)
    for merge in steps:
        try:
            result = merge()
            if merge is runner_merge.invoke_merge_step:
                runner_merge.MERGED = max(runner_merge.MERGED, result or 0)
        except Exception as error:
            runner_status.write_log("Warning: merge of the lanes' PRs failed: {}".format(error))
    if runner_merge.MERGED + runner_merge.AUTO_MERGED > 0:
        runner_merge.invoke_health_step()
        try:
            runner_update.invoke_update_step(judged)
        except Exception as error:
            runner_status.write_log('Warning: could not update the PRs in review: {}'.format(error))
    return runner_merge.MERGED + runner_merge.AUTO_MERGED


def test_merge_work_ready():
    """A free worker can help if a PR has passed the checks and is ready to merge.
    The merge steps repeat their full gates under the merge and issue claims."""
    get_opt = runner_native.get_opt
    try:
        prs = ps_compat.as_list(runner_native.invoke_gh_json(
            ['pr', 'list', '--state', 'open', '--limit', kit.GH_LIST_LIMIT, '--json',
             'number,headRefName,headRefOid,baseRefName,isDraft,isCrossRepository,labels,statusCheckRollup']))
        for pr in prs:
            number = runner_merge.get_issue_number_from_branch(get_opt(pr, 'headRefName', ''))
            labels = ps_compat.label_names(pr)
            if (get_opt(pr, 'isDraft', False) or get_opt(pr, 'isCrossRepository', False)
                    or cross_review.CROSS_REVIEW_LABEL in labels or runner_queue.test_issue_claimed(number, quiet=True)
                    or gh_lib.checks_state(runner_test_check.split_assets_pending(
                        get_opt(pr, 'statusCheckRollup', []), get_opt(pr, 'headRefOid', ''))[0]) != 'green'
                    or runner_test_check.test_merge_stopped(number, get_opt(pr, 'baseRefName', ''))):
                continue
            if 'merge:when-green' in labels:
                return True
            final = final_review.read_final_verdict(number) if number else None
            if (get_opt(final, 'verdict', '') == 'approve' and get_opt(final, 'head', '') == get_opt(pr, 'headRefOid', '')
                    and not runner_merge.get_auto_merge_blocker(pr, number)['blocker']):
                return True
    except Exception as error:
        runner_status.write_log('Warning: could not check for a ready merge: {}'.format(error))
    return False


def invoke_lane_update_step():
    """The self update at a check of the lane wait. Changed scripts, whoever changed them,
    then hand over: the lanes see them too and stop after their ticket, and a fresh runner
    starts. Not while paused or outside the time window, nor after a crash (its notification
    would be lost), nor with --max-tickets (the tickets left are not known here): the next
    start then runs on the new scripts."""
    runner_self_update.update_between_passes()
    if (runner_state.RESTART_RUNNER or runner_state.MAX_TICKETS > 0 or runner_state.SLOT['summary']['crashed']
            or runner_status.test_paused() or not runner_environment.test_in_window()):
        return
    if runner.test_scripts_changed():
        runner.start_hand_over()


def wait_ticket_lanes():
    """Waits until every lane has stopped. Each stops between two tickets (or agents) on the
    same signals as the main run: the pause flag, the time window, the quota, your own
    activity, changed scripts, no ticket (or due agent) left. Every LANE_CHECK_MINUTES, the
    lanes' PRs are reviewed and the ready ones merged (invoke_lane_check_step), the main
    checkout is updated (invoke_lane_update_step), and a stopped ticket lane is started again
    if test_lane_restart_allowed. A lane that exited on an error (its exit code) waits for its
    backoff, and is restarted at most LANE_RESTART_LIMIT times.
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
                if not ps_compat.same_text(lane['kind'], 'ticket'):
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
            # After the merges above, and before the restarts: no lane starts on old scripts.
            invoke_lane_update_step()

        # One time for both tests below: a backoff that ends between them is not lost.
        now = kit.utc_now()
        due = [lane for lane in lanes if states[id(lane)]['restart_at'] and states[id(lane)]['restart_at'] <= now]
        allowed = retry = False
        if due:
            try:
                allowed = test_lane_restart_allowed()
                if not allowed:
                    runner_status.write_status_file()
            except Exception as error:
                runner_status.write_log('Warning: could not check for a ticket lane to restart: {}'.format(error))
                # Not an answer: try again at the next check.
                retry = True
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

        while (not runner_state.RESTART_RUNNER and kit.utc_now() < deadline
               and final_review.invoke_final_step(max_reviews=1) == 'worked'):
            invoke_lane_merge_step()

        # No lane runs: go on only while one still waits for its time to restart (none does in
        # a hand-over).
        if any(not state['exited'] for state in states.values()):
            continue
        if runner_state.RESTART_RUNNER:
            break
        if not retry and not any(state['restart_at'] and state['restart_at'] > now for state in states.values()):
            break
        _sleep(max(0, (check - kit.utc_now()).total_seconds()))
    for lane in lanes:
        if not states[id(lane)]['exited']:
            runner_status.write_log('Warning: {} (process {}) still runs after {} hours: the main run stops waiting for it.'.format(
                lane['name'], lane['process'].pid, ps_compat.number_text(LANE_WAIT_HOURS)))
    TICKET_LANES = []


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
        final_review.invoke_final_step()
        invoke_lane_merge_step(accepted=False)
    except Exception as error:
        runner_status.write_log("Warning: review of the lanes' PRs failed: {}".format(error))


# ---------------------------------------------------------------- maintenance lanes

# The counter-triggered agents a maintenance lane runs. The security sweep, security
# review and cross-review catch-up stay with the main run.
MAINTENANCE_AGENTS = ['improver', 'gardener', 'designer', 'playtester']

# Set once the warning about maintenanceLanes is logged, so it is not repeated.
MAINTENANCE_LANES_WARNED = False


def get_maintenance_lane_count():
    """maintenanceLanes of the config: how many maintenance lanes run beside the ticket
    lanes, 1 when it is not a whole number of 0 or more, and at most one per maintenance
    agent. 0 keeps the agents in the main run, between tickets."""
    global MAINTENANCE_LANES_WARNED
    value = _config_text('maintenanceLanes')
    count = kit.parse_int32(value)
    if count is not None and count >= 0:
        return min(count, len(MAINTENANCE_AGENTS))
    if not MAINTENANCE_LANES_WARNED:
        MAINTENANCE_LANES_WARNED = True
        runner_status.write_log("Warning: maintenanceLanes '{}' is not a whole number of 0 or more. Using 1.".format(value))
    return 1


# How long a maintenance agent still due after a run with no session waits for its next run.
MAINTENANCE_COOLDOWN_MINUTES = 30

# The end of each cool-down the main run has logged, by agent: one line per cool-down.
COOLDOWN_LOGGED = {}


def _cooldown_path(agent):
    """One file per agent: two lanes never write the same one."""
    return os.path.join(runner_state.STATE_DIR, 'cooldown-{}.json'.format(agent))


def _event_counts(agent):
    return (agent_counters.read_agent_counters().get(agent) or {}).get('counters') or {}


def set_maintenance_cooldown(agent, counts):
    """Records a run with no session, with the event counts the agent had before it."""
    path = _cooldown_path(agent)
    temp = '{}.{}.tmp'.format(path, os.getpid())
    record = {'time': agent_counters.format_utc_time(kit.utc_now()), 'counters': counts}
    runner_status.write_utf8_file(temp, kit.to_json(record))
    os.replace(temp, path)


def clear_maintenance_cooldown(agent):
    """A failure only warns: it must not end the sweep or a lane."""
    try:
        if os.path.isfile(_cooldown_path(agent)):
            os.remove(_cooldown_path(agent))
    except OSError as error:
        runner_status.write_log('Warning: could not clear the cool-down of the {}: {}'.format(agent, error))


def get_maintenance_cooldown_end(agent):
    """When the cool-down of an agent ends, or None when it has none: no run recorded, the
    delay is over, or new events or an on-demand request arrived for the agent since that run."""
    try:
        record = ps_compat.parse_json(ps_compat.read_all_text(_cooldown_path(agent)))
        since = agent_counters.convert_to_utc_time(record['time'])
        until = since + datetime.timedelta(minutes=MAINTENANCE_COOLDOWN_MINUTES)
        recorded = dict(record['counters'])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    requested = agent_counters.get_agent_request_time(agent)
    if kit.utc_now() >= until or (requested and requested > since):
        return None
    if any(count > recorded.get(name, 0) for name, count in _event_counts(agent).items()):
        return None
    return until


def get_due_maintenance_agents():
    """The due maintenance agents that have a runner and no cool-down, most overdue first
    (the overdue ratio of agent_counters.py), ties by the scheduler's fixed order. The main
    run logs each cool-down once."""
    due = []
    for entry in ps_compat.as_list(scheduler.get_periodic_states()):
        agent = entry['agent']
        if not (entry['due'] and _in_list(MAINTENANCE_AGENTS, agent) and test_periodic_agent_runner(agent)):
            continue
        until = get_maintenance_cooldown_end(agent)
        if not until:
            due.append(entry)
        elif not runner_state.WORKER_RUN and COOLDOWN_LOGGED.get(agent) != until:
            COOLDOWN_LOGGED[agent] = until
            runner_status.write_log('{} is still due after a run with no session: it waits until {}.'.format(
                agent.capitalize(), until.astimezone().strftime('%H:%M')))
    due.sort(key=lambda entry: (-float(entry['overdue'] or 0), scheduler.get_periodic_rank(entry['agent']), ps_compat.sort_key(_text(entry['agent']))))
    return [entry['agent'] for entry in due]


def get_maintenance_idle_reason():
    """Why a maintenance lane is free: the next periodic agent and when it is due (the end of
    its cool-down, else the events it still misses), or that none is due."""
    cooling, missing = [], []
    for entry in ps_compat.as_list(scheduler.get_periodic_states()):
        agent = entry['agent']
        if not (_in_list(MAINTENANCE_AGENTS, agent) and test_periodic_agent_runner(agent)):
            continue
        until = get_maintenance_cooldown_end(agent) if entry['due'] else None
        if until:
            cooling.append((until, agent))
        elif not entry['due'] and entry['reason'].endswith(' missing') and agent_counters.test_agent_active_in_phase(agent):
            missing.append(entry)
    if cooling:
        until, agent = min(cooling)
        return '{} at {}'.format(agent, until.astimezone().strftime('%H:%M'))
    if missing:
        closest = max(missing, key=lambda entry: float(entry['overdue'] or 0))
        return '{}: {}'.format(closest['agent'], closest['reason'])
    return 'no periodic agent due'


def start_maintenance_lanes():
    """The main run, after each count of the agents' events: starts maintenance lanes, up to
    maintenanceLanes and one per due agent. A lane runs the due agents one after the other
    and stops when none is left, so a running lane is never started twice. Not when paused,
    draining or outside the time window. The lanes left free get their reason. A failure only
    warns."""
    global TICKET_LANES
    try:
        most = get_maintenance_lane_count()
        if most == 0 or runner_status.test_paused():
            return
        if runner_status.test_draining():
            set_free_lane_reasons(REASON_DRAIN, ['maintenance'])
            return
        if not runner_environment.test_in_window():
            set_free_lane_reasons(REASON_WINDOW, ['maintenance'])
            return
        due = get_due_maintenance_agents()
        running = [lane for lane in list(TICKET_LANES) if ps_compat.same_text(lane['kind'], 'maintenance') and lane['process'].poll() is None]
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
                # The process this one replaces has exited: its entry would be waited for as one more lane.
                TICKET_LANES = [other for other in list(TICKET_LANES)
                                if other['id'] != lane or not ps_compat.same_text(other['kind'], 'maintenance')] + [entry]
                running.append(entry)
                runner_status.write_log('Maintenance lane {} started (process {}) for {}.'.format(lane, process.pid, ', '.join(due)))
            except Exception as error:
                runner_status.write_log('Warning: could not start maintenance lane {}: {}'.format(lane, error))
                set_free_lane_reasons('could not start, see the runner log', ['maintenance'])
                return
            lane += 1
        set_free_lane_reasons(get_maintenance_idle_reason(), ['maintenance'])
    except Exception as error:
        runner_status.write_log('Warning: could not start the maintenance lanes: {}'.format(error))


def invoke_maintenance_lane():
    """The loop of a maintenance lane (runner.py --maintenance): the most overdue due agent
    that no other run holds (claim agent-<role>), then the next, one at a time, each at most
    once. Stops on the pause flag, changed scripts, the end of the time window, the quota or
    its reserve, your own activity, when GitHub does not answer, or when no due agent is left."""
    slot = runner_state.SLOT
    ran = []
    while True:
        if runner_status.test_paused():
            runner_status.set_paused_status()
            slot['summary']['reason'] = 'paused'
            return
        if runner_status.test_draining():
            runner_status.set_lane_reason(REASON_DRAIN)
            runner_status.set_agent_status(slot['role'], 'idle', 'Drain: no new work')
            runner_status.write_log('Drain: the maintenance lane stops.')
            slot['summary']['reason'] = 'draining'
            return
        if runner.test_scripts_changed():
            runner.start_hand_over()
            return
        gh_waits = runner_native.GH_WAITS
        if not runner_environment.test_in_window():
            runner_status.set_lane_reason(REASON_WINDOW)
            runner_status.set_agent_status(slot['role'], 'paused', 'Time window ended')
            runner_status.write_log('Time window ended.')
            slot['summary']['reason'] = 'time window ended'
            return
        if not backends.test_any_backend_free():
            if backends.test_any_backend_free(ignore_user=True):
                set_user_active_stop()
                return
            runner_status.set_lane_reason(get_backend_reason())
            runner_status.set_agent_status(slot['role'], 'paused', 'No model backend is free: quota reached or kept in reserve')
            runner_status.write_log('No model backend is free (quota or quota reserve): the maintenance lane stops.')
            slot['summary']['reason'] = 'quota reached'
            return
        due = get_due_maintenance_agents()
        # No agent session without the GitHub quota to record its result. After a wait for the
        # GitHub limit, the checks above are old: check again.
        runner_native.wait_gh_quota()
        answers = all(_in_list(ran, candidate) for candidate in due) or runner_native.test_gh_answers()
        if runner_native.GH_WAITS != gh_waits:
            continue
        if not answers:
            # No cool-down: the main run starts the lane again at its next pass.
            runner_status.set_lane_reason(REASON_GITHUB)
            runner_status.set_agent_status(slot['role'], 'idle', 'GitHub does not answer: waiting for the next pass')
            slot['summary']['reason'] = REASON_GITHUB
            return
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
            runner_status.set_lane_reason(get_maintenance_idle_reason())
            runner_status.set_agent_status(slot['role'], 'idle', 'No periodic agent due')
            runner_status.write_log('No periodic agent left to run: the maintenance lane stops.')
            slot['summary']['reason'] = 'no agent due'
            return
        ran.append(agent)
        runner_status.set_agent_status(slot['role'], 'working', runner_status.LANE_ACTIVITY.format(agent))
        runner_status.write_log('Maintenance lane: running the {}.'.format(agent))
        counts, session = {}, False
        try:
            # Read before the run: events that arrive during it end the cool-down.
            counts = _event_counts(agent)
            session = invoke_periodic_agent(agent)
        except Exception as error:
            runner_status.write_log('Warning: the {} failed on the maintenance lane: {}'.format(agent, error))
        finally:
            try:
                if session:
                    clear_maintenance_cooldown(agent)
                elif not runner_state.DRY_RUN:
                    set_maintenance_cooldown(agent, counts)
            except Exception as error:
                runner_status.write_log('Warning: could not save the cool-down of the {}: {}'.format(agent, error))
            runner_queue.remove_issue_claim('agent-{}'.format(agent))
            if first_pass:
                runner_queue.remove_issue_claim('agent-first-pass')


# ---------------------------------------------------------------- drain

# The blockers of the auto merge lane that end without the human (get_auto_merge_blocker).
_PASSING_BLOCKERS = ('checks are pending', 'head moved')


def _test_runner_acts_on_review(pr, number, labels):
    """True if the runner can still act, without the human, on the PR of an in-review issue."""
    get_opt = runner_native.get_opt
    pr_labels = [name.lower() for name in ps_compat.label_names(pr)]
    if block_triage.NEEDS_HUMAN_LABEL.lower() in labels + pr_labels:
        return False
    if cross_review.CROSS_REVIEW_LABEL in pr_labels:
        return True
    if (not security_review.test_security_verdict(number, get_opt(pr, 'number'), _text(get_opt(pr, 'headRefOid')))
            and sensitive_changes.test_security_agent(runner_state.PROJECT_DIR)):
        return True
    if final_review.test_final_review_owed(number, pr):
        return True
    if get_opt(pr, 'isDraft', False) or runner_test_check.test_merge_stopped(number, _text(get_opt(pr, 'baseRefName'))):
        return False
    try:
        blocker = runner_merge.get_auto_merge_blocker(pr, number)['blocker']
    except Exception as error:
        # Unknown, maybe a passing GitHub error: the drain stays on and a later start checks
        # again, since a paused runner would never retry.
        runner_status.write_log('Warning: PR #{}: could not check the auto lane: {}'.format(get_opt(pr, 'number'), error))
        return True
    return not blocker or blocker in _PASSING_BLOCKERS


def get_drain_state():
    """What a drain still waits for, read from GitHub and the claims: 'busy' (what the runner
    can still act on), 'prs' (the PRs that wait for the human) and 'blocked' (the blocked
    issues)."""
    get_opt = runner_native.get_opt
    prs = ps_compat.as_list(runner_native.invoke_gh_json([
        'pr', 'list', '--state', 'open', '--limit', kit.GH_LIST_LIMIT, '--json',
        'number,headRefName,headRefOid,baseRefName,isDraft,isCrossRepository,labels,statusCheckRollup']))
    issues = ps_compat.as_list(runner_native.invoke_gh_json(
        ['issue', 'list', '--state', 'open', '--limit', kit.GH_LIST_LIMIT, '--json', 'number,labels']))
    labels_of = {ps_compat.to_int(get_opt(issue, 'number')): [name.lower() for name in ps_compat.label_names(issue)]
                 for issue in issues if issue}
    busy = []
    waiting = []
    ready = []
    # A ticket another run still works on, with or without a PR yet.
    claims = os.listdir(runner_state.CLAIMS_DIR) if os.path.isdir(runner_state.CLAIMS_DIR) else []
    for name in claims:
        match = re.match(r'^issue-(\d+)$', name)
        if match and runner_queue.test_issue_claimed(int(match.group(1))):
            busy.append('issue #{}'.format(match.group(1)))
    # A test still owed to a head (get_untested_pr): a later start runs it.
    owed = set()
    if runner_test_check.get_pr_test_command():
        base = get_opt(runner_state.CONFIG, 'baseBranch', 'main')
        owed = {pr['number'] for pr in runner_test_check.get_untested_pr(base, owed_only=True)}
    for pr in prs:
        if not pr:
            continue
        pr_number = get_opt(pr, 'number')
        shown = 'PR #{}'.format(pr_number)
        number = runner_merge.get_issue_number_from_branch(get_opt(pr, 'headRefName'))
        # A red base merges nothing, and its fix does not start in a drain: the PR waits.
        stopped = runner_test_check.test_merge_stopped(number, _text(get_opt(pr, 'baseRefName')))
        if pr_number in owed or (
                'merge:when-green' in [name.lower() for name in ps_compat.label_names(pr)] and not stopped):
            busy.append(shown)
            continue
        labels = None
        if number > 0 and not get_opt(pr, 'isCrossRepository', False):
            labels = labels_of.get(number)
        if labels is None:
            waiting.append(pr_number)
        elif 'status:in-progress' in labels:
            busy.append(shown)
        elif 'status:ready' in labels and runner_queue.get_tool_hold(number, read_only=True):
            # The pick skips it until the quota resets: a paused runner would never retry.
            busy.append(shown)
        elif 'status:ready' in labels:
            ready.append(pr_number)
        elif 'status:in-review' in labels and _test_runner_acts_on_review(pr, number, labels):
            busy.append(shown)
        elif 'status:blocked' not in labels:
            waiting.append(pr_number)
    # The pick of a drain holds only the iterations of open PRs.
    if ready:
        if runner_queue.get_next_issue(read_only=True):
            busy.extend('PR #{}'.format(number) for number in ready)
        else:
            waiting.extend(ready)
    blocked = sorted(number for number, labels in labels_of.items() if 'status:blocked' in labels)
    return {'busy': busy, 'prs': sorted(waiting), 'blocked': blocked}


def invoke_drain_step():
    """The end of the main run in a drain: with nothing left in flight, deletes the drain flag
    and pauses the runner as the human does (indefinitely). A failure only warns, and the drain
    goes on."""
    if not runner_status.test_draining() or runner_status.test_paused():
        return
    if runner_state.DRY_RUN:
        runner_status.write_log('Dry run: drain is on, no new work starts.')
        return
    try:
        # A ticket whose test failed in this run goes back to ready now, not at the next start.
        if not runner_test_check.invoke_test_failure_step():
            runner_status.write_log('Drain: a failed tgma/test could not be handled, the drain goes on.')
            return
        state = get_drain_state()
        if state['busy']:
            runner_status.write_log('Drain: still in flight: {}.'.format(', '.join(state['busy'])))
            return
        # The pause first: a run killed here stays stopped.
        pause_runner.pause_runner(runner_state.PROJECT_DIR, 'human', 'drained')
        os.remove(runner_state.DRAIN_FILE)
        waits = []
        if state['prs']:
            waits.append('PRs to verdict or confirm: {}'.format(', '.join('#{}'.format(n) for n in state['prs'])))
        if state['blocked']:
            waits.append('blocked issues: {}'.format(', '.join('#{}'.format(n) for n in state['blocked'])))
        runner_status.write_log('Drained: runner paused. Waiting for you: {}.'.format('; '.join(waits) or 'nothing'))
        runner_status.write_status_file()
    except Exception as error:
        runner_status.write_log('Warning: could not check whether the drain is done: {}'.format(error))


# ---------------------------------------------------------------- main loop steps

def set_user_active_stop():
    slot = runner_state.SLOT
    runner_status.set_lane_reason(REASON_USER)
    runner_status.set_agent_status(slot['role'], 'paused', 'You are using Claude: paused to save your quota')
    runner_status.write_log('User is active in Claude; pausing to protect their quota.')
    slot['summary']['reason'] = REASON_USER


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
            runner_status.set_lane_reason(runner_quota_sleep.format_quota_reason())
            runner_status.set_agent_status(slot['role'], 'paused', 'Claude quota reached: waiting for the reset')
            runner_status.write_log('Could not read the reset time{}. Stopping until the quota resets.'.format(backends.get_wait_note()))
        else:
            runner_status.set_lane_reason('no free backend for the ready tickets')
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
        runner_status.write_log('The quota resets more than 5 hours from now{}. Stopping; resumes at {}.'.format(
            backends.get_wait_note(), at))
        return False
    if runner_state.MAX_TICKETS > 0 and count >= runner_state.MAX_TICKETS:
        runner_status.write_log('Reached -MaxTickets {}. Stopping; the quota resets before {}.'.format(runner_state.MAX_TICKETS, at))
        slot['summary']['reason'] = 'ticket limit reached'
        return False
    runner_status.write_log('Waiting for the quota reset until {}{}.'.format(at, backends.get_wait_note()))
    # Now too, not only at the end: a PC put to sleep during the wait must wake.
    runner_quota_sleep.update_wake_to_run()
    # Watch the Claude reset only if one is saved now: another backend's wait is not ours to end.
    watch = bool(os.path.exists(runner_state.QUOTA_FILE) and runner_quota_sleep.test_claude_quota_pending())
    # A lane that waits must not hold back a hand-over: its loop stops on the changed scripts.
    if runner_quota_sleep.wait_until(resume, watch, runner_state.WORKER_RUN):
        runner_status.write_log('The Claude quota wait was cleared early: resuming.')
    backends.EXHAUSTED_BACKENDS.clear()
    # The flag ended the wait, or appeared as it ended.
    if runner_status.test_paused():
        runner_status.set_paused_status()
        slot['summary']['reason'] = 'paused'
        return False
    # Scheduled starts were skipped during the wait, so merge what was accepted. Not
    # outside the time window, like at start. Any free worker can take the merge lock.
    if runner_environment.test_in_window():
        invoke_lane_merge_step(automatic=False)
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
    """The steps of the main run before any ticket. Returns False when the run stops.
    Only the merges, base updates and health check take the project-wide merge claim: when a
    lane holds it, they are skipped (and logged), and the review, tracker and check steps still
    run."""
    merged = 0
    # A merge leaves the PRs in review behind the base branch. The auto lane goes first: it
    # checks the final review verdict against each PR's head, which the update moves. A failure
    # only warns.
    with claim_merge_work() as claimed:
        if claimed:
            merged = runner_merge.invoke_merge_step() or 0
            # The open prototype branches follow the base branch, which a merge just moved.
            try:
                runner_update.invoke_prototype_update_step()
            except Exception as error:
                runner_status.write_log('Warning: could not update the prototype branches: {}'.format(error))
        else:
            runner_status.write_log('Merge claim held by another lane: its merges and PR updates are skipped in this pass.')

    # Before any new ticket, and before the auto lane: the PRs in review that still lack
    # their security verdict.
    if ps_compat.same_text(security_review.invoke_security_step(), 'quota') and not backends.test_any_backend_free(ignore_user=True):
        invoke_counter_step()
        reset = backends.get_backend_wait()
        # No other lane started yet.
        set_free_lane_reasons(runner_quota_sleep.format_quota_reason(reset + _minutes(1) if reset else None))
        if reset and reset > kit.utc_now():
            runner_quota_sleep.set_quota_status(reset + _minutes(1))
        else:
            runner_status.set_agent_status(runner_state.SLOT['role'], 'paused', 'Claude quota reached: waiting for the reset')
        runner_status.write_log('Quota reached during the security step{}. Stopping until the quota resets.'.format(
            backends.get_wait_note()))
        return False
    # Before the auto lane too: an approval removes the label that keeps a PR out of it.
    cross_review.invoke_cross_review_step()

    runner_merge.AUTO_MERGED = 0
    with claim_merge_work() as claimed:
        if claimed:
            try:
                runner_merge.invoke_auto_merge_step()
            except Exception as error:
                runner_status.write_log('Warning: auto merge step failed: {}'.format(error))
            if merged > 0 or runner_merge.AUTO_MERGED > 0:
                runner_merge.invoke_health_step()
        else:
            runner_status.write_log('Merge claim held by another lane: the auto lane and health check are skipped in this pass.')
    # Whatever closed the children (a merge step or the present skill).
    try:
        runner_merge.invoke_tracker_step()
    except Exception as error:
        runner_status.write_log('Warning: tracker step failed: {}'.format(error))
    # After the steps that merge and close: what they finished goes in the same run.
    runner_sweep.invoke_sweep_step()
    # Also when the base branch moved outside the merge step (the present skill, a direct push).
    # And when a conflict became due on a base commit already handled.
    update_due = False
    try:
        base = runner_native.get_opt(runner_state.CONFIG, 'baseBranch', 'main')
        update_due = runner_update.test_base_branch_moved(base) or runner_update.test_conflict_owed(base)
    except Exception as error:
        runner_status.write_log('Warning: could not check the base branch: {}'.format(error))
    if merged > 0 or runner_merge.AUTO_MERGED > 0 or update_due:
        with claim_merge_work() as claimed:
            if claimed:
                try:
                    runner_update.invoke_update_step()
                except Exception as error:
                    runner_status.write_log('Warning: could not update the PRs in review: {}'.format(error))
            else:
                runner_status.write_log('Merge claim held by another lane: it updates the PRs in review after its merges.')
    # Last: the update above can give a PR a new head and its tgma/test status.
    runner_test_check.invoke_test_failure_step()
    # The PRs no ticket lane tests (phase, prototype, design, by hand), so that a merge never
    # stops the self update.
    try:
        runner_test_check.invoke_pr_check_step()
    except Exception as error:
        runner_status.write_log('Warning: PR check step failed: {}'.format(error))
    return True
