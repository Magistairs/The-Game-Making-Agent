"""Module of the runner: starts the tgma:gardener agent on health drift or every 20 merged
PRs (see docs/runner.md, Gardener).

    agent_counters.test_agent_trigger('gardener') is due (20 merged PRs by default, or
    ratio growth in .tgma/state/health.jsonl above triggers.gardener thresholds);
    the agent runs read-only in a detached worktree on the base branch and files up to 3
    type:chore cleanup tickets, then the runner resets the counters and cursor of the agent
    (invoke_read_only_agent_step, in read_only_agent.py).
"""
import json
import os
import re

import branch_cleanup
import ps_compat
import read_only_agent
import runner_native
import runner_state
import runner_status
import trust
import usage_lib

# The referenced issues whose state the brief gives: one REST call each.
MAX_REFERENCED_ISSUES = 30
# An issue reference in a doc: #<n> not inside a word, a path or an HTML entity.
_REFERENCE = '(^|[^&/A-Za-z0-9_])#[0-9]+'


def format_gardener_reason(trigger=None):
    parts = []
    drift = None
    if trigger and trigger.get('health_drift') is not None:
        drift = trigger['health_drift']
    if drift:
        if drift['ratio_drifted']:
            parts.append('ratio grew {}% > {}%'.format(
                ps_compat.number_text(drift['ratio_growth_percent']), ps_compat.number_text(drift['ratio_threshold'])))
    if trigger.get('requested') and not parts and trigger.get('missing') != 0:
        parts.append('requested')
    if trigger.get('missing') == 0 or not parts:
        parts.append('{} merged PR(s)'.format(ps_compat.number_text(trigger['counters']['mergedPrs'])))
    return ', '.join(parts)


def _gh_object(endpoint):
    """The JSON object of a REST endpoint, 'missing' when GitHub answers 404 or 410, None on
    any other failure."""
    res = runner_native.invoke_gh(['api', endpoint], allow_fail=True)
    if res.code != 0:
        return 'missing' if re.search(r'HTTP 404|HTTP 410|Not Found', '{} {}'.format(res.err, res.out)) else None
    return json.loads(res.out) if res.out.strip() else None


def get_referenced_numbers():
    """The #<n> referenced in the tracked docs (*.md) of the project, highest first, capped
    at MAX_REFERENCED_ISSUES."""
    res = runner_native.invoke_git(['grep', '-ohE', _REFERENCE, '--', '*.md'], allow_fail=True)
    numbers = {int(number) for number in re.findall(r'#(\d+)', res.out or '')}
    return sorted(numbers, reverse=True)[:MAX_REFERENCED_ISSUES]


def _issue_line(number):
    issue = _gh_object('repos/{{owner}}/{{repo}}/issues/{}'.format(number))
    if issue == 'missing':
        return '- #{}: missing'.format(number)
    if not isinstance(issue, dict):
        return '- #{}: unknown (lookup failed)'.format(number)
    if not trust.test_trusted_association(issue):
        return None
    kind = 'pull request, ' if issue.get('pull_request') else ''
    if str(issue.get('state', '')).lower() != 'closed':
        return '- #{}: {}open'.format(number, kind)
    return '- #{}: {}closed, stateReason {}, closed {}'.format(
        number, kind, issue.get('state_reason') or 'none', issue.get('closed_at') or 'unknown')


def get_reference_lines():
    """The brief section on the issues the docs reference and on the latest release: the
    gardener may not run `gh issue view` nor `gh release`. Never raises."""
    lines = ['REFERENCED ISSUES (#<n> in the tracked docs, the {} highest, trusted authors only; '
             'not listed: unknown, do not look it up):'.format(MAX_REFERENCED_ISSUES)]
    try:
        lines += [line for line in (_issue_line(number) for number in get_referenced_numbers()) if line]
    except Exception as error:
        lines.append('- unknown (lookup failed: {})'.format(error))
    try:
        release = _gh_object('repos/{owner}/{repo}/releases/latest')
        if release == 'missing':
            lines.append('LATEST RELEASE: none')
        elif isinstance(release, dict):
            lines.append('LATEST RELEASE: {} published {}'.format(release.get('tag_name'), release.get('published_at')))
        else:
            lines.append('LATEST RELEASE: unknown (lookup failed)')
    except Exception as error:
        lines.append('LATEST RELEASE: unknown (lookup failed: {})'.format(error))
    return lines


def new_gardener_prompt(cursor_sha='', reason=''):
    c = 'none'
    if cursor_sha:
        c = cursor_sha
    health_file = os.path.join(runner_state.STATE_DIR, 'health.jsonl')
    # Listed here: the gardener's own attempts were refused by the command guard. Local branches
    # only: remote-tracking refs may be stale, and the gardener reads the live heads itself.
    branches = runner_native.invoke_git(['for-each-ref', '--format=%(refname:short) %(objectname)', 'refs/heads']).out
    worktrees = runner_native.invoke_git(['worktree', 'list']).out
    return ('CURSOR: {}\n'
            'REASON: {}\n'
            'MAIN_CHECKOUT: {}\n'
            'HEALTH_FILE: {}{}\n'
            'The local branches and the worktrees are listed below: do not list them again (no git branch, git worktree, '
            'git -C or plain git for-each-ref; `git for-each-ref --merged <baseBranch> refs/heads`, to find the merged '
            'branches, stays allowed). For the remote branches run exactly `git ls-remote --heads origin`.\n'
            'BRANCHES (local, with their tip):\n'
            '{}\n'
            'WORKTREES:\n'
            '{}\n'
            '{}').format(c, reason, runner_state.PROJECT_DIR, health_file, usage_lib.format_kit_usage(runner_state.PROJECT_DIR),
                         branches, worktrees, '\n'.join(get_reference_lines()))


def invoke_gardener_step():
    """Called by the scheduler (invoke_scheduler_step). Returns True when a gardener session
    ran, False otherwise. The branch leftovers it reports are queued for the sweep's targeted
    cleanup (branch_cleanup.py), which checks each one again. Never raises."""
    ran = read_only_agent.invoke_read_only_agent_step(
        'gardener', 'Tidying the project', format_gardener_reason, new_gardener_prompt, install=True)
    report = read_only_agent.READ_ONLY_AGENT_REPORT
    if ran and report:
        try:
            count = branch_cleanup.record_leftovers(runner_state.PROJECT_DIR, report)
            if count:
                runner_status.write_log('Gardener: {} leftover branch(es) queued for cleanup.'.format(count))
        except Exception as error:
            runner_status.write_log('Warning: could not queue the gardener\'s branch leftovers: {}'.format(error))
    return ran
