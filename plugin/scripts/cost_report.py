"""Weekly cost report from .tgma/state/run-stats.jsonl (see docs/improver.md).

python3 cost_report.py <project folder> [--weeks N] [--json]

Per ISO week (newest first): runs, cost and tokens, one row per role, the cost of each
delivered ticket (every role added up), the targets that were run three times or more, and
the change in percent with the week before. Only runs (kind "run") count.
"""
import kit

import argparse
import datetime
import json
import math
import os
import statistics
import sys

import run_stats_lib

DEFAULT_WEEKS = 4
TOP_TICKETS = 5
REPEAT_RUNS = 3
TOKEN_KINDS = (('input', 'inputTokens'), ('output', 'outputTokens'),
               ('cacheRead', 'cacheReadTokens'), ('cacheCreation', 'cacheCreationTokens'))


def _number(value):
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def read_runs(path):
    """(runs, malformed): the run records of the file, each with its 'week' (year, week) and
    its 'at' time, and the number of lines that are no JSON object or have no valid time.
    A missing file has no run."""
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
    """Per role: the targets with three runs or more, and the cost of the runs after the second."""
    found = {}
    for role, items in _roles(runs).items():
        by_issue = {}
        for run in items:
            if run.get('issue') not in (None, ''):
                by_issue.setdefault(str(run['issue']), []).append(run)
        targets = 0
        extra = 0.0
        for group in by_issue.values():
            if len(group) >= REPEAT_RUNS:
                targets += 1
                group.sort(key=lambda run: run['at'])
                extra += _summary(group[2:])['cost']
        found[role] = {'targets': targets, 'cost': round(extra, 4)}
    return found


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
                          'costChange': _change(figures, before_roles.get(role), 'cost')})
        report.append({'week': '{}-W{:02d}'.format(*week), **total, 'costChange': _change(total, before, 'cost'),
                       'roles': roles, 'tickets': _tickets(items), 'repeats': _repeats(items)})
    return {'weeks': report}


def _percent(value, prefix=''):
    return '' if value is None else prefix + '{:+.1f}%'.format(value)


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
        lines += _ticket_lines(week, '  ', True)
        lines.append('')
    if malformed:
        lines.append('{} malformed line(s) skipped.'.format(malformed))
    return '\n'.join(lines).rstrip('\n')


def get_digest_lines(project_dir, weeks=DEFAULT_WEEKS):
    """The per-ticket and repeats figures of each week, as lines for the improver's digest."""
    runs, _ = read_runs(run_stats_lib.get_run_stats_path(project_dir))
    lines = []
    for week in build_report(runs, weeks)['weeks']:
        lines.append('- week {}'.format(week['week']))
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
