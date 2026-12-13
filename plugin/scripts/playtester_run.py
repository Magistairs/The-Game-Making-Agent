"""Module of the runner: starts the tgma:playtester agent every 10 merged PRs (see
docs/runner.md, Playtester).

    agent_counters.test_agent_trigger('playtester') is due (10 merged PRs by default,
    triggers.playtester);
    the agent builds, tests and plays the product read-only in a detached worktree on the
    base branch, with toolchain.install run first, and only files type:bug issues, then the
    runner resets the counters and cursor of the agent (invoke_read_only_agent_step, in
    read_only_agent.py).
"""
import ps_compat
import read_only_agent


def format_playtester_reason(trigger=None):
    return '{} merged PR(s)'.format(ps_compat.to_text(trigger['counters']['mergedPrs']))


def new_playtester_prompt(cursor_sha='', reason=''):
    c = 'none'
    if cursor_sha:
        c = cursor_sha
    return 'CURSOR: {}\nREASON: {}'.format(c, reason)


def invoke_playtester_step():
    """Called by the scheduler (invoke_scheduler_step). Returns True when a playtester session
    ran, False otherwise. Never raises."""
    return read_only_agent.invoke_read_only_agent_step(
        'playtester', 'Playtesting the product', format_playtester_reason, new_playtester_prompt, install=True)
