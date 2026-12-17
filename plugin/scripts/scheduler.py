"""The runner's scheduler: what starts next.

get_scheduler_plan is a pure function: it takes a state (counts and flags, no GitHub call)
and returns the steps in their fixed order, each with a state and a reason, and the step
that starts next. It is evaluated again after each step. See docs/runner.md (Scheduler).

Order:
  1. merge             merge step and auto merge lane (script, no Claude)
  2. security          security review of PRs in review that lack a verdict
  3. iteration         PRs the human sent back (status:ready with an open PR)
  4. bug               unblocking bug tickets
  5. designer-propose  designer in propose mode, when the ready queue is low
     designer-ux       designer in UX mode, when captures are newer than its last UX run
  6. periodic          at most ONE due periodic agent: the most overdue first
  7. ticket            one fresh ready ticket

A periodic agent that already ran since the last ticket waits while a ready ticket can
start, so two due agents never run back to back.

When the backlog is truly empty, a maintenance sweep (get_sweep_state) makes the agents
with unseen commits due in the order of SWEEP_ORDER, and holds designer-propose and designer-ux.

The objects are dicts:
  state           the keys of new_scheduler_state()
  periodic entry  'agent', 'due', 'overdue', 'reason', 'requested'
  step entry      'step', 'agent', 'state', 'reason'
  plan            'next' (None when nothing has work), 'next_agent', 'next_sweep', 'steps'
  sweep state     'agents' (a list of {'agent', 'unseen'}) and 'unchecked'
"""
import re

import kit  # noqa: F401
import agent_counters
import ps_compat
import runner_native
import runner_state
import runner_status

# The tie order of periodic agents that are equally overdue.
PERIODIC_ORDER = ['designer', 'improver', 'playtester', 'gardener', 'security']

# The maintenance sweep: its agents in order, the designer last so that the design docs
# describe what the others left. Each with the markers of the issues it files.
SWEEP_ORDER = ['playtester', 'security', 'gardener', 'designer']
SWEEP_MARKERS = {
    'playtester': ['<!-- tgma:playtester -->'],
    'security': ['<!-- tgma:security-sweep -->'],
    'gardener': ['<!-- tgma:gardener -->'],
    'designer': ['<!-- tgma:designer -->', '<!-- tgma:designer-sync -->'],
}

# Singular and plural words of each counter of triggers.<agent>.missingBy.
TRIGGER_EVENT_NOUNS = {
    'mergedPrs': ['PR', 'PRs'],
    'userSessions': ['session', 'sessions'],
    'refusals': ['refusal', 'refusals'],
    'blockedTickets': ['blocked ticket', 'blocked tickets'],
    'setbacks': ['setback', 'setbacks'],
}

# The step and the agent that get_scheduler_plan picked, while it runs. Outside it: None
# and '' (before the first plan, PLAN_AGENT is None too).
PLAN_NEXT = None
PLAN_AGENT = None


def _number_text(value):
    """A number as PowerShell writes it in a text: 2.0 is '2', 1.5 is '1.5'."""
    if isinstance(value, float):
        if value == int(value) and abs(value) < 1e15:
            return str(int(value))
        return repr(value)
    return ps_compat.to_text(value)


def _lookup(table, name):
    """The key of a table as a PowerShell hashtable finds it (the case is ignored), or
    None."""
    lowered = str(name).lower()
    for key in table:
        if key.lower() == lowered:
            return key
    return None


def get_periodic_rank(agent=''):
    """Position of an agent in the tie order; unknown agents come after, by name."""
    if agent in PERIODIC_ORDER:
        return PERIODIC_ORDER.index(agent)
    return 1000


def new_scheduler_state():
    """A fresh scheduler state with nothing to do. Callers (and the tests) set the keys
    they need."""
    return {
        'merge_pending': False,          # PRs wait for the merge step or the auto lane
        'security_pending': 0,           # PRs in review without their security verdict
        'iterations': 0,                 # status:ready issues with an open PR
        'bug_tickets': 0,                # unblocking bug tickets
        'propose_due': False,            # designer propose mode
        'propose_reason': '',
        'ux_due': False,                 # designer UX mode: captures newer than the last UX run
        'ux_reason': '',
        'periodic': [],                  # periodic entries (new_periodic_entry)
        'ready_tickets': 0,              # fresh tickets that can start
        'periodic_since_ticket': False,  # a periodic agent ran since the last ticket
        'sweep': None,                   # truly empty backlog: the sweep state (get_sweep_state)
        'sweep_tried': [],               # sweep agents that had their turn in this run
    }


def new_periodic_entry(agent='', due=False, overdue=0, reason='', requested=False):
    """The entry of one periodic agent. 'overdue' is the counter over its threshold (the
    highest of them): 1 means the threshold is just reached."""
    return {'agent': agent, 'due': bool(due), 'overdue': float(overdue or 0), 'reason': reason, 'requested': bool(requested)}


def new_step_entry(step='', state='', reason='', agent=''):
    return {'step': step, 'agent': agent, 'state': state, 'reason': reason}


def get_scheduler_plan(state=None):
    """The steps in their order, each with a state and a reason, and the one that starts
    next.

    States of a step: 'next' (starts now), 'queued' (has work, later in the order),
    'waiting' (has work, held back, the reason says why), 'idle' (nothing to do) and
    'unknown' (the caller gave no count for it)."""
    global PLAN_NEXT, PLAN_AGENT
    steps = []
    PLAN_NEXT = None
    PLAN_AGENT = ''

    def take(step, reason, agent):
        # Marks the first step with work as next, the others with work as queued.
        global PLAN_NEXT, PLAN_AGENT
        if PLAN_NEXT is None:
            PLAN_NEXT = step
            PLAN_AGENT = agent
            return new_step_entry(step, 'next', reason, agent)
        return new_step_entry(step, 'queued', reason, agent)

    if state.get('merge_pending'):
        steps.append(take('merge', 'PRs wait for the merge step or the auto lane', ''))
    else:
        steps.append(new_step_entry('merge', 'idle', 'no PR to merge'))

    security = state.get('security_pending')
    if security is not None and security > 0:
        steps.append(take('security', '{} PR(s) lack a security verdict'.format(_number_text(security)), ''))
    else:
        steps.append(new_step_entry('security', 'idle', 'no PR lacks a security verdict'))

    # None: the caller has no source for it yet. 'unknown' is not 'idle'.
    iterations = state.get('iterations')
    if iterations is None:
        steps.append(new_step_entry('iteration', 'unknown', 'not evaluated by the runner yet'))
    elif iterations > 0:
        steps.append(take('iteration', '{} PR(s) sent back'.format(_number_text(iterations)), ''))
    else:
        steps.append(new_step_entry('iteration', 'idle', 'no PR sent back'))

    bugs = state.get('bug_tickets')
    if bugs is None:
        steps.append(new_step_entry('bug', 'unknown', 'not evaluated by the runner yet'))
    elif bugs > 0:
        steps.append(take('bug', '{} unblocking bug ticket(s)'.format(_number_text(bugs)), ''))
    else:
        steps.append(new_step_entry('bug', 'idle', 'no unblocking bug ticket'))

    sweep = {}
    if state.get('sweep'):
        for entry in ps_compat.as_list(state['sweep'].get('agents')):
            key = _lookup(sweep, entry['agent']) or entry['agent']
            sweep[key] = 'maintenance sweep: {} commit(s) not seen'.format(_number_text(entry['unseen']))

    def swept(agent):
        return _lookup(sweep, agent) is not None

    if sweep:
        steps.append(new_step_entry('designer-propose', 'idle', 'waits for the maintenance sweep'))
    elif state.get('propose_due'):
        steps.append(take('designer-propose', 'the ready queue is below its threshold', ''))
    else:
        reason = ps_compat.to_text(state.get('propose_reason'))
        if not reason:
            reason = 'the ready queue is not below its threshold'
        steps.append(new_step_entry('designer-propose', 'idle', reason))

    # UX mode follows propose mode and ignores the ready queue: new captures decide.
    if sweep:
        steps.append(new_step_entry('designer-ux', 'idle', 'waits for the maintenance sweep'))
    elif state.get('ux_due'):
        steps.append(take('designer-ux', 'captures are newer than the last UX run', ''))
    else:
        steps.append(new_step_entry('designer-ux', 'idle', ps_compat.to_text(state.get('ux_reason')) or 'no new captures'))

    # One periodic agent: the sweep's in its order, else the most overdue due one, ties by
    # the fixed order.
    periodic = [entry for entry in ps_compat.as_list(state.get('periodic')) if entry and not swept(entry['agent'])]
    due = [new_periodic_entry(agent, True, 0, sweep[_lookup(sweep, agent)]) for agent in SWEEP_ORDER if swept(agent)]
    due += sorted([entry for entry in periodic if entry['due']], key=lambda entry: (
        not entry.get('requested'), -float(entry.get('overdue') or 0), get_periodic_rank(entry['agent']),
        ps_compat.sort_key(entry['agent'])))
    others = sorted([entry for entry in periodic if not entry['due']], key=lambda entry: (
        get_periodic_rank(entry['agent']), ps_compat.sort_key(entry['agent'])))
    ready = state.get('ready_tickets')
    held = bool(state.get('periodic_since_ticket') and ready is not None and ready > 0)
    tried = [str(agent).lower() for agent in ps_compat.as_list(state.get('sweep_tried'))]
    chosen = True
    for entry in due:
        agent = entry['agent']
        if swept(agent) and agent.lower() in tried:
            steps.append(new_step_entry('periodic', 'waiting', entry['reason'], agent))
        elif held and not entry.get('requested'):
            steps.append(new_step_entry(
                'periodic', 'waiting', 'a periodic agent already ran since the last ticket: a ticket goes first', agent))
        elif chosen:
            chosen = False
            # [Math]::Round(value, 2): the value times 100, rounded to the nearest even.
            rounded = round(float(entry.get('overdue') or 0) * 100) / 100
            reason = 'due, most overdue ({} of its threshold)'.format(_number_text(rounded))
            if swept(agent) or entry.get('requested'):
                reason = entry['reason']
            steps.append(take('periodic', reason, agent))
        else:
            reason = 'due, but one periodic agent runs at a time: after the more overdue one'
            if swept(agent):
                reason = entry['reason']
            steps.append(new_step_entry('periodic', 'waiting', reason, agent))
    for entry in others:
        reason = ps_compat.to_text(entry.get('reason'))
        if not reason:
            reason = 'not due'
        steps.append(new_step_entry('periodic', 'idle', reason, entry['agent']))

    if ready is not None and ready > 0:
        steps.append(take('ticket', '{} ready ticket(s)'.format(_number_text(ready)), ''))
    else:
        steps.append(new_step_entry('ticket', 'idle', 'no ready ticket can start'))

    result = {
        'next': PLAN_NEXT, 'next_agent': PLAN_AGENT,
        'next_sweep': PLAN_NEXT == 'periodic' and swept(PLAN_AGENT), 'steps': steps,
    }
    PLAN_NEXT = None
    PLAN_AGENT = ''
    return result


def get_scheduler_queue(plan=None):
    """The "queue" of status.json: the steps in their order, each with its state and
    reason ('order', 'step', 'state', 'reason', and 'agent' when the step has one)."""
    queue = []
    for order, step in enumerate(plan['steps'], 1):
        entry = {'order': order, 'step': step['step'], 'state': step['state'], 'reason': step['reason']}
        if step['agent']:
            entry['agent'] = step['agent']
        queue.append(entry)
    return queue


def get_periodic_states():
    """The periodic part of a state from the real counters (agent_counters.test_agent_trigger),
    with no Claude call. 'overdue' is the highest counter / threshold. The designer propose
    mode is not here."""
    result = []
    for agent in agent_counters.get_tracked_agents():
        trigger = agent_counters.test_agent_trigger(agent)
        result.append(new_periodic_entry(agent, trigger['due'], float(trigger['overdue'] or 0),
                                         format_periodic_reason(trigger), bool(trigger['requested'])))
    return result


def get_commit_ticket_body(sha=''):
    """The body of the ticket whose tgma PR brought a commit, or '' (no such PR)."""
    refs = runner_native.invoke_gh_json(['api', 'repos/{owner}/{repo}/commits/' + sha + '/pulls', '--jq', '[.[].head.ref]'])
    for ref in ps_compat.as_list(refs):
        number = kit.ticket_branch_number(ps_compat.to_text(ref))
        if number:
            issue = runner_native.invoke_gh_json(['issue', 'view', str(number), '--json', 'body'])
            return ps_compat.to_text(runner_native.get_opt(issue, 'body', None))
    return ''


def get_sweep_state(agents=None):
    """The maintenance sweep state: None unless the backlog is truly empty (no status:ready
    and no status:in-progress issue). Else 'agents': those of 'agents', in the sweep order,
    with commits on the base branch since their cursor that are not all from their own
    tickets, each as {'agent', 'unseen'}. 'unchecked': git or gh failed for an agent, so it
    is left out and may have unseen commits."""
    wanted = [str(agent).lower() for agent in ps_compat.as_list(agents)]
    for label in ('status:ready', 'status:in-progress'):
        found = runner_native.invoke_gh_json(['issue', 'list', '--state', 'open', '--label', label, '--limit', kit.GH_EXISTS_LIMIT, '--json', 'number'])
        if [item for item in ps_compat.as_list(found) if item]:
            return None
    base = runner_native.get_opt(runner_state.CONFIG, 'baseBranch', 'main')
    runner_native.invoke_git(['fetch', '--quiet', 'origin', base], allow_fail=True)
    counters = agent_counters.read_agent_counters()
    bodies = {}
    due = []
    unchecked = False
    for agent in SWEEP_ORDER:
        if agent not in wanted or not agent_counters.test_agent_active_in_phase(agent):
            continue
        entry = counters.get(agent)
        sha = ps_compat.to_text(runner_native.get_opt(runner_native.get_opt(entry, 'cursor', None), 'gitSha', None))
        if not sha:
            continue
        try:
            listed = runner_native.invoke_git(['rev-list', '--first-parent', '{}..origin/{}'.format(sha, base)])
            commits = [line for line in re.split(r'\r?\n', listed.out or '') if line]
            for commit in commits:
                if commit not in bodies:
                    bodies[commit] = get_commit_ticket_body(commit)
                if not [marker for marker in SWEEP_MARKERS[agent] if kit.has_marker(bodies[commit], marker)]:
                    due.append({'agent': agent, 'unseen': len(commits)})
                    break
        except Exception as error:
            runner_status.write_log('Warning: maintenance sweep, could not check the {}: {}'.format(agent, error))
            unchecked = True
    return {'agents': due, 'unchecked': unchecked}


def format_missing_events(missing_by=None):
    """The events still missing, from 'missing_by' (a dict, or the object read back from
    status.json): '6 PRs', '5 sessions or 3 setbacks'. Counters at 0 are left out; '' if
    none."""
    if missing_by is None:
        return ''
    parts = []
    for key, value in missing_by.items():
        name = str(key)
        count = ps_compat.to_int(value)
        if count <= 0:
            continue
        nouns = [name, name]
        known = _lookup(TRIGGER_EVENT_NOUNS, name)
        if known is not None:
            nouns = TRIGGER_EVENT_NOUNS[known]
        noun = nouns[0] if count == 1 else nouns[1]
        parts.append('{} {}'.format(count, noun))
    return ' or '.join(parts)


def format_periodic_reason(trigger=None):
    """Why a periodic agent is not due (or due), with the concrete events of 'missing_by'."""
    missing = trigger.get('missing')
    if trigger.get('requested') and trigger.get('due'):
        return 'requested by the human'
    if trigger.get('due') and (missing is None or missing > 0):
        return 'health drift'
    if missing is None:
        return 'no event threshold set'
    if missing > 0:
        return '{} missing'.format(format_missing_events(trigger.get('missing_by')))
    return 'not due'
