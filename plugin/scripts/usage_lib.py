"""Local usage log of the kit's surfaces: .tgma/state/usage.jsonl.

One line per event: {"time":"<UTC ISO>","surface":"dashboard|tray|skill","action":"..."}.
No content of issues, PRs or prompts, and nothing leaves the machine.
"""
import kit

import datetime
import json
import os
import re

USAGE_MAX_DAYS = 90
USAGE_MAX_LINES = 5000
USAGE_SURFACES = ['dashboard', 'tray', 'skill']


def get_usage_path(project_dir):
    return kit.project_path(project_dir, 'state', 'usage.jsonl')


def _lines(text):
    """The lines of a file as PowerShell's Get-Content gives them."""
    lines = re.split(r'\r\n|\n|\r', text or '')
    if lines and lines[-1] == '':
        lines.pop()
    return lines


def _text(value):
    """[string]$value: nothing gives ''."""
    if value is None:
        return ''
    return value if isinstance(value, str) else str(value)


def _event_time(line):
    """The time of one log line, or None when the line is not an event."""
    try:
        event = json.loads(line)
    except ValueError:
        return None
    if not isinstance(event, dict):
        return None
    return kit.parse_time(event.get('time'))


def add_usage_event(project_dir, surface, action, max_days=USAGE_MAX_DAYS,
                    max_lines=USAGE_MAX_LINES, now=None):
    """Appends one event, then keeps the last 'max_days' days and 'max_lines' lines. Never
    raises: a usage log must not break the surface it watches."""
    try:
        if not project_dir or not surface or not action:
            return
        now = (now or kit.utc_now()).astimezone(datetime.timezone.utc)
        path = get_usage_path(project_dir)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        event = {'time': kit.format_time(now.replace(microsecond=0)), 'surface': surface,
                 'action': action}
        line = kit.to_json(event, None)
        kept = []
        if os.path.isfile(path):
            kept = [row for row in _lines(kit.read_text(path, '')) if row]
        kept.append(line)
        limit = now - datetime.timedelta(days=max_days)
        dated = []
        for row in kept:
            time = _event_time(row)
            if time is not None and time >= limit:
                dated.append(row)
        kept = dated
        if len(kept) > max_lines:
            kept = kept[-max_lines:] if max_lines > 0 else []
        with open(path, 'w', encoding='utf-8', newline='') as handle:
            handle.write('\n'.join(kept) + '\n')
    except Exception:
        pass


def read_usage_events(project_dir, days, now=None):
    """The events of the last 'days' days, as dicts (time as an aware UTC datetime)."""
    path = get_usage_path(project_dir)
    if not os.path.isfile(path):
        return []
    now = (now or kit.utc_now()).astimezone(datetime.timezone.utc)
    limit = now - datetime.timedelta(days=days)
    events = []
    for line in _lines(kit.read_text(path, '')):
        if not line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        time = kit.parse_time(event.get('time'))
        if time is not None and time >= limit:
            events.append({'time': time, 'surface': _text(event.get('surface')),
                           'action': _text(event.get('action'))})
    return events


def get_usage_summary_lines(project_dir, days, now=None):
    """Markdown lines: per surface and action, the count and the last use. A surface without
    any use in the period is said so, only if the log's first event is at least as old as
    the period. With a younger log, each surface line says since when it is measured."""
    now = (now or kit.utc_now()).astimezone(datetime.timezone.utc)
    every = sorted(read_usage_events(project_dir, 36500, now), key=lambda event: event['time'])
    limit = now - datetime.timedelta(days=days)
    events = [event for event in every if event['time'] >= limit]
    since = ''
    if every and every[0]['time'] > limit:
        since = 'measured only since {}'.format(every[0]['time'].strftime('%Y-%m-%d'))
    if not every:
        unused = 'not measured yet'
    elif since:
        unused = since
    else:
        unused = 'no use in {} days'.format(days)
    lines = []
    for surface in USAGE_SURFACES:
        mine = [event for event in events if event['surface'].lower() == surface.lower()]
        if not mine:
            lines.append('- {}: {}'.format(surface, unused))
            continue
        lines.append('- {}: {} use(s) in {} days{}'.format(
            surface, len(mine), days, ', ' + since if since else ''))
        # Actions are grouped without their case, under the first spelling met.
        groups = {}
        for event in mine:
            groups.setdefault(event['action'].lower(), []).append(event)
        ordered = sorted(groups.values(), key=lambda group: (-len(group), group[0]['action'].lower()))
        for group in ordered:
            last = max(event['time'] for event in group).strftime('%Y-%m-%d')
            lines.append('  - {}: {}, last {}'.format(group[0]['action'], len(group), last))
    return lines


def format_kit_usage(project_dir):
    """The prompt part, starting with a line break, that gives the designer and the gardener the
    usage summary and what to do with it. Empty outside the kit's own repository: elsewhere they
    file no work on the kit."""
    if not kit.is_kit_repository(project_dir):
        return ''
    return ('\nUSAGE (kit surfaces, last 30 days):\n{}\n'
            'File no ticket that works on a surface (dashboard, tray, a skill) measured unused for 30 days '
            'without saying so in the ticket.').format('\n'.join(get_usage_summary_lines(project_dir, 30)))
