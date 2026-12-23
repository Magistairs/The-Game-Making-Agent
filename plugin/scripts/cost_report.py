"""Weekly cost report from .tgma/state/run-stats.jsonl (see docs/improver.md).

python3 cost_report.py <project folder> [--weeks N] [--json]

Per ISO week (newest first): runs, cost and tokens, one row per role, the expired prompt
caches of each role next to what the 5 minute cache lifetime saved it, the cost of each
delivered ticket (every role added up), the targets that were run three times or more with
why each run after the first started (from runner.log and the outcomes), the cost after the
second run per start reason, and the change in percent with the week before. Only runs (kind
"run") count.
"""
import kit

import argparse
import datetime
import json
import math
import os
import re
import statistics
import sys

import project_registry
import run_stats_lib

DEFAULT_WEEKS = 4
TOP_TICKETS = 5
REPEAT_RUNS = 3
TOKEN_KINDS = (('input', 'inputTokens'), ('output', 'outputTokens'),
               ('cacheRead', 'cacheReadTokens'), ('cacheCreation', 'cacheCreationTokens'))


# Why a run after the first of its role on a ticket started.
ITERATION = 'iteration request'
FINAL_REVIEW = 'final-review send-back'
CROSS_REVIEW = 'cross-review send-back'
SECURITY = 'security send-back'
CONFLICT = 'base conflict'
BASE_UPDATE = 'base update'
BLOCK = 'block'
FAILURE = 'failure'
RETRY = 'quota or gateway retry'
OTHER = 'other'

# The outcome of a run that alone explains the next one of its role.
_OUTCOME_REASONS = {'blocked': BLOCK, 'quota': RETRY, 'provider-error': RETRY, 'error': FAILURE, 'auth': FAILURE}
# The runner.log lines that say why a next run starts: the role of that run, the reason, the line.
# They name the issue, or the PR that _ISSUE_PR ties to it.
_START_LINES = [(role, reason, re.compile(pattern)) for role, reason, pattern in (
    ('implementer', FINAL_REVIEW, r'PR #(?P<pr>\d+): final review defects\.'),
    ('implementer', CROSS_REVIEW, r'PR #\d+ \(#(?P<issue>\d+)\): Claude cross-review changes-requested\.'),
    ('implementer', SECURITY, r'PR #(?P<pr>\d+): security review fix\.'),
    ('implementer', CONFLICT, r'PR #(?P<pr>\d+): merging origin/\S+ gives conflicts'),
    ('implementer', CONFLICT, r'PR #\d+: conflicts with the base branch, issue #(?P<issue>\d+) back to ready'),
    ('implementer', CONFLICT, r'Issue #(?P<issue>\d+): origin/\S+ is still to merge\.'),
    ('implementer', FAILURE, r'Issue #(?P<issue>\d+): .* failure on PR #\d+, back to ready'),
    ('implementer', FAILURE, r'Issue #(?P<issue>\d+): transient GitHub error'),
    ('implementer', BLOCK, r'Issue #(?P<issue>\d+): .* on PR #\d+.*, needs:human\.'),
    ('implementer', RETRY, r'Issue #(?P<issue>\d+): the quota of .* is exhausted\.'),
    ('implementer', RETRY, r'Issue #(?P<issue>\d+): stopped during the GitHub API rate limit wait'),
    ('final-review', RETRY, r'PR #(?P<pr>\d+): quota reached during the final review'),
    ('cross-review', RETRY, r'PR #(?P<pr>\d+): quota reached during the cross-review'),
    # A clean merge of the base branch pushed by the runner: only a review can follow it.
    ('review', BASE_UPDATE, r'PR #(?P<pr>\d+): merged origin/\S+ into \S+ and pushed\.'),
    # Logged by the run itself, when it merges the base branch before its agent starts.
    ('merge', CONFLICT, r'Issue #(?P<issue>\d+): merging origin/\S+ gave conflicts'))]
_ISSUE_PR = re.compile(r'Issue #(\d+): (?:PR opened: \S*/pull/|iteration delivered to PR #)(\d+)')
# The ledger rounds the times of a run to seconds, and the log cuts them.
_START_SLACK = datetime.timedelta(seconds=2)


def _number(value):
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def _read_start_events(path):
    """({(role, issue): [(time, reason)]}, time of the first line) of runner.log."""
    events = {}
    first = None
    issues = {}
    if not os.path.isfile(path):
        return events, first
    for line in run_stats_lib.read_shared_text(path).splitlines():
        parsed = project_registry.RUNNER_LOG_LINE.match(line)
        if not parsed:
            continue
        first = first or kit.parse_time(parsed.group(1))
        message = parsed.group(3)
        opened = _ISSUE_PR.match(message)
        if opened:
            issues[opened.group(2)] = opened.group(1)
        for role, reason, pattern in _START_LINES:
            match = pattern.match(message)
            if match:
                names = match.groupdict()
                issue = names.get('issue') or issues.get(names.get('pr'))
                events.setdefault((role, issue), []).append((kit.parse_time(parsed.group(1)), reason))
                break
    return events, first


def _last_reason(events, after, until):
    return next((reason for time, reason in reversed(events) if after < time <= until), None)


def _set_start_reasons(runs, log_path):
    """Sets 'startReason' of each run of a ticket after the first of its role, from what ended
    the run before it (its outcome) or sent the ticket back since (runner.log). A review that
    follows a new implementer run has the reason of that run, else that of a base branch merge
    the runner pushed."""
    events, first = _read_start_events(log_path)
    groups = {}
    for run in sorted(runs, key=lambda run: run['at']):
        if run.get('issue') not in (None, ''):
            run['start'] = run['at'] - datetime.timedelta(seconds=_number(run.get('durationSeconds')))
            groups.setdefault((str(run.get('role') or ''), str(run['issue'])), []).append(run)
    # The implementer first: the reviews take its reasons.
    for (role, issue), group in sorted(groups.items(), key=lambda pair: pair[0][0] != 'implementer'):
        found = events.get((role, issue), [])
        for before, run in zip(group, group[1:]):
            start = run['start'] + _START_SLACK
            outcome = before.get('outcome')
            # A line logged during the run before (a security fix, a tool quota) comes after its outcome.
            reason = (_last_reason(found, before['at'], start) or _OUTCOME_REASONS.get(outcome)
                      or _last_reason(found, before['start'] + _START_SLACK, start))
            if not reason and role != 'implementer':
                causes = [cause for cause in groups.get(('implementer', issue), [])
                          if before['start'] < cause['start'] <= start]
                reason = (causes[-1].get('startReason') if causes
                          else _last_reason(events.get(('review', issue), []), before['start'] + _START_SLACK, start))
            elif not reason and outcome == 'escalated':
                # Back to ready by the runner: a turn limit, a denied tool, a resume that failed.
                reason = FAILURE
            elif not reason:
                reason = _last_reason(events.get(('merge', issue), []), run['start'] - _START_SLACK, run['at'])
                # The human's request is on GitHub only: it is what is left when the log is complete.
                if not reason and outcome == 'done' and first and first <= before['at']:
                    reason = ITERATION
            run['startReason'] = reason or OTHER


def read_runs(path):
    """(runs, malformed): the run records of the file, each with its 'week' (year, week), its
    'at' time and its 'startReason' (_set_start_reasons, from the runner.log next to the file),
    and the number of lines that are no JSON object or have no valid time. A missing file has
    no run."""
    runs = []
    malformed = 0
    if not os.path.isfile(path):
        return runs, malformed
    for line in run_stats_lib.read_shared_text(path).splitlines():
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except ValueError:
            record = None
        at = kit.parse_time(record.get('time')) if isinstance(record, dict) else None
        if at is None:
            malformed += 1
            continue
        if record.get('kind') == 'run':
            record['at'] = at
            record['week'] = tuple(at.isocalendar())[:2]
            runs.append(record)
    _set_start_reasons(runs, os.path.join(os.path.dirname(path), 'runner.log'))
    return runs, malformed


def _previous_week(week):
    monday = datetime.date.fromisocalendar(week[0], week[1], 1) - datetime.timedelta(days=7)
    return tuple(monday.isocalendar())[:2]


def _percentile(values, share):
    """Nearest rank."""
    ordered = sorted(values)
    return ordered[max(math.ceil(share * len(ordered)), 1) - 1] if ordered else 0.0


def _count_tokens(runs):
    return {name: int(sum(_number(run.get(key)) for run in runs)) for name, key in TOKEN_KINDS}


def _summary(runs):
    # A free run reports a list price that nobody pays (see backends.test_nominal_cost).
    cost = sum(0.0 if run.get('free') is True else _number(run.get('costUsd')) for run in runs)
    return {'runs': len(runs), 'cost': round(cost, 4), 'tokens': _count_tokens(runs)}


def _cache(runs):
    """The caches that expired in these runs, what rewriting them cost and what the 5 minute
    lifetime saved against 1 hour. None when no run has the figures (older records)."""
    measured = [run for run in runs if run.get('expiredCaches') is not None]
    if not measured:
        return None
    paid = [run for run in measured if run.get('free') is not True]
    return {'expired': int(sum(_number(run['expiredCaches']) for run in measured)),
            'expiredCost': round(sum(_number(run.get('expiredCacheCostUsd')) for run in paid), 4),
            'saved': round(sum(_number(run.get('cacheSavingUsd')) for run in paid), 4)}


def _change(current, before, key):
    """Percent difference with the week before, None when that week has no run."""
    if not before or not before['runs'] or not before[key]:
        return None
    return round((current[key] - before[key]) / before[key] * 100, 1)


def _roles(runs):
    found = {}
    for run in runs:
        found.setdefault(str(run.get('role') or ''), []).append(run)
    return found


def _tickets(runs):
    found = {}
    for run in runs:
        if run.get('issue') not in (None, ''):
            found.setdefault(str(run['issue']), []).append(run)
    tickets = []
    for issue, items in found.items():
        by_role = {role: len(group) for role, group in sorted(_roles(items).items())}
        tickets.append({'issue': issue, 'runs': len(items), 'cost': round(_summary(items)['cost'], 4), 'roles': by_role})
    tickets.sort(key=lambda ticket: (-ticket['cost'], int(ticket['issue']) if ticket['issue'].isdigit() else 0, ticket['issue']))
    costs = [ticket['cost'] for ticket in tickets]
    return {'count': len(tickets), 'medianCost': round(statistics.median(costs), 4) if costs else 0.0,
            'p90Cost': _percentile(costs, 0.9), 'costliest': tickets[:TOP_TICKETS]}


def _repeats(runs):
    """(per role: the targets with three runs or more, the cost of the runs after the second and
    each ticket with the start reasons of its runs after the first; that cost per start reason)."""
    found = {}
    by_reason = {}
    for role, items in _roles(runs).items():
        by_issue = {}
        for run in items:
            if run.get('issue') not in (None, ''):
                by_issue.setdefault(str(run['issue']), []).append(run)
        tickets = []
        for issue, group in by_issue.items():
            if len(group) >= REPEAT_RUNS:
                group.sort(key=lambda run: run['at'])
                tickets.append({'issue': issue, 'runs': len(group), 'cost': _summary(group[2:])['cost'],
                                'startReasons': [run['startReason'] for run in group[1:]]})
                for run in group[2:]:
                    by_reason.setdefault(run['startReason'], []).append(run)
        tickets.sort(key=lambda ticket: (-ticket['runs'], -ticket['cost'], ticket['issue']))
        found[role] = {'targets': len(tickets), 'cost': round(sum(ticket['cost'] for ticket in tickets), 4),
                       'tickets': tickets}
    costs = {reason: _summary(items)['cost'] for reason, items in by_reason.items()}
    return found, dict(sorted(costs.items(), key=lambda pair: (-pair[1], pair[0])))


def build_report(runs, weeks=DEFAULT_WEEKS):
    """The figures of the last 'weeks' ISO weeks, ending with the week of the newest run."""
    shown = []
    if runs:
        week = max(run['week'] for run in runs)
        for _ in range(max(weeks, 1)):
            shown.append(week)
            week = _previous_week(week)
        before_shown = week
    by_week = {}
    for run in runs:
        by_week.setdefault(run['week'], []).append(run)
    report = []
    for index, week in enumerate(shown):
        items = by_week.get(week, [])
        before_week = shown[index + 1] if index + 1 < len(shown) else before_shown
        before_items = by_week.get(before_week, [])
        total = _summary(items)
        before = _summary(before_items)
        before_roles = {role: _summary(group) for role, group in _roles(before_items).items()}
        roles = []
        for role, group in sorted(_roles(items).items(), key=lambda pair: (-_summary(pair[1])['cost'], pair[0])):
            figures = _summary(group)
            turns = [_number(run.get('turns')) for run in group if run.get('turns') is not None]
            roles.append({'role': role, 'runs': figures['runs'], 'cost': figures['cost'],
                          'share': round(figures['cost'] / total['cost'] * 100, 1) if total['cost'] else 0.0,
                          'medianTurns': statistics.median(turns) if turns else None,
                          'costChange': _change(figures, before_roles.get(role), 'cost'), 'cache': _cache(group)})
        repeats, repeat_costs = _repeats(items)
        report.append({'week': '{}-W{:02d}'.format(*week), **total, 'costChange': _change(total, before, 'cost'),
                       'roles': roles, 'tickets': _tickets(items), 'repeats': repeats, 'repeatCosts': repeat_costs})
    return {'weeks': report}


def _percent(value, prefix=''):
    return '' if value is None else prefix + '{:+.1f}%'.format(value)


def _cache_lines(week, indent):
    """One line for all the roles, to keep the improver's digest short."""
    roles = ['{} {} expired, ${:.2f} to rewrite, ${:.2f} saved'.format(
        role['role'] or '-', role['cache']['expired'], role['cache']['expiredCost'], role['cache']['saved'])
        for role in week['roles'] if role['cache']]
    return [indent + '5 minute prompt cache, by role: ' + '; '.join(roles)] if roles else []


def _ticket_lines(week, indent, show_empty):
    """The per-ticket and repeats lines of a week; the digest leaves out roles with no repeat."""
    tickets = week['tickets']
    lines = [indent + 'tickets: {}, median ${:.2f}, p90 ${:.2f}'.format(
        tickets['count'], tickets['medianCost'], tickets['p90Cost'])]
    for ticket in tickets['costliest']:
        lines.append(indent + '  #{}: {} runs, ${:.2f} ({})'.format(ticket['issue'], ticket['runs'], ticket['cost'], ', '.join(
            '{} {}'.format(role, count) for role, count in ticket['roles'].items())))
    for role, repeat in sorted(week['repeats'].items()):
        if show_empty or repeat['targets']:
            lines.append(indent + 'repeats, role {}: {} target(s) with {}+ runs, ${:.2f} after the second'.format(
                role or '-', repeat['targets'], REPEAT_RUNS, repeat['cost']))
        for ticket in repeat['tickets'][:TOP_TICKETS]:
            lines.append(indent + '  #{}: {} runs, ${:.2f} after the second; runs after the first started by: {}'.format(
                ticket['issue'], ticket['runs'], ticket['cost'], ', '.join(ticket['startReasons'])))
        if len(repeat['tickets']) > TOP_TICKETS:
            lines.append(indent + '  {} more ticket(s) with fewer runs'.format(len(repeat['tickets']) - TOP_TICKETS))
    if week['repeatCosts']:
        lines.append(indent + 'cost after the second run, by start reason: ' + ', '.join(
            '{} ${:.2f}'.format(reason, cost) for reason, cost in week['repeatCosts'].items()))
    return lines


def format_text(report, malformed=0):
    lines = []
    for week in report['weeks']:
        tokens = ', '.join('{} {}'.format(name, count) for name, count in week['tokens'].items())
        lines += ['Week {}: {} runs, cost ${:.2f}{}, tokens: {}'.format(
            week['week'], week['runs'], week['cost'], _percent(week['costChange'], ' '), tokens)]
        for role in week['roles']:
            median = '' if role['medianTurns'] is None else role['medianTurns']
            lines.append('  role {}: {} runs, cost ${:.2f} ({:.1f}%){}, median turns {}'.format(
                role['role'] or '-', role['runs'], role['cost'], role['share'], _percent(role['costChange'], ' '), median))
        lines += _cache_lines(week, '  ')
        lines += _ticket_lines(week, '  ', True)
        lines.append('')
    if malformed:
        lines.append('{} malformed line(s) skipped.'.format(malformed))
    return '\n'.join(lines).rstrip('\n')


def get_digest_lines(project_dir, weeks=DEFAULT_WEEKS):
    """The cache, per-ticket and repeats figures of each week, as lines for the improver's digest."""
    runs, _ = read_runs(run_stats_lib.get_run_stats_path(project_dir))
    lines = []
    for week in build_report(runs, weeks)['weeks']:
        lines.append('- week {}'.format(week['week']))
        lines += _cache_lines(week, '  - ')
        lines += _ticket_lines(week, '  - ', False)
    return lines


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description='Weekly cost and token report of the headless runs.')
    parser.add_argument('project_dir')
    parser.add_argument('--weeks', type=int, default=DEFAULT_WEEKS)
    parser.add_argument('--json', action='store_true')
    options = parser.parse_args(argv)
    runs, malformed = read_runs(run_stats_lib.get_run_stats_path(options.project_dir))
    if not runs and not malformed:
        print('{"weeks": [], "malformed": 0}' if options.json else 'No run statistics.')
        return 0
    report = build_report(runs, options.weeks)
    if options.json:
        report['malformed'] = malformed
        print(kit.to_json(report))
    else:
        print(format_text(report, malformed))
    return 0


if __name__ == '__main__':
    sys.exit(main())
