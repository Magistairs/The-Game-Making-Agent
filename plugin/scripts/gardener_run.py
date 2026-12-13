"""Module of the runner: starts the tgma:gardener agent on health drift or every 20 merged
PRs (see docs/runner.md, Gardener).

    agent_counters.test_agent_trigger('gardener') is due (20 merged PRs by default, or
    ratio/duration growth in .tgma/state/health.jsonl above triggers.gardener thresholds);
    the agent runs read-only in a detached worktree on the base branch and files up to 3
    type:chore cleanup tickets, then the runner resets the counters and cursor of the agent
    (invoke_read_only_agent_step, in read_only_agent.py).
"""
import os

import ps_compat
import read_only_agent
import runner_state
import usage_lib


def _number(value):
    """A number as PowerShell writes it in a text: 30 for 30.0."""
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() and abs(value) < 1e15 else repr(value).upper()
    return ps_compat.to_text(value)


def format_gardener_reason(trigger=None):
    parts = []
    drift = None
    if trigger and trigger.get('health_drift') is not None:
        drift = trigger['health_drift']
    if drift:
        if drift['ratio_drifted']:
            parts.append('ratio grew {}% > {}%'.format(_number(drift['ratio_growth_percent']), _number(drift['ratio_threshold'])))
        if drift['duration_drifted']:
            parts.append('test duration grew {}% > {}%'.format(_number(drift['duration_growth_percent']), _number(drift['duration_threshold'])))
    if trigger.get('requested') and not parts and trigger.get('missing') != 0:
        parts.append('requested')
    if trigger.get('missing') == 0 or not parts:
        parts.append('{} merged PR(s)'.format(_number(trigger['counters']['mergedPrs'])))
    return ', '.join(parts)


def new_gardener_prompt(cursor_sha='', reason=''):
    c = 'none'
    if cursor_sha:
        c = cursor_sha
    health_file = os.path.join(runner_state.STATE_DIR, 'health.jsonl')
    usage = '\n'.join(usage_lib.get_usage_summary_lines(runner_state.PROJECT_DIR, 30))
    return ('CURSOR: {}\n'
            'REASON: {}\n'
            'MAIN_CHECKOUT: {}\n'
            'HEALTH_FILE: {}\n'
            'USAGE (kit surfaces, last 30 days):\n'
            '{}').format(c, reason, runner_state.PROJECT_DIR, health_file, usage)


def invoke_gardener_step():
    """Called by the scheduler (invoke_scheduler_step). Returns True when a gardener session
    ran, False otherwise. Never raises."""
    return read_only_agent.invoke_read_only_agent_step(
        'gardener', 'Tidying the project', format_gardener_reason, new_gardener_prompt, install=True)
