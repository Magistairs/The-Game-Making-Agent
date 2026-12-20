"""Imported by the runner, present_action.py and present_brief.py: the log of the merged PRs,
state/merged.jsonl, one JSON object per line: {pr, title, type, human, files, at}.

'human' is true for a PR the human accepted (present_action.py merged it, or the runner merged
it on that accept), false for one the runner merged alone in the auto lane: only this record
tells them apart, never a label. 'type' is the first type:* label of its ticket, '' without one.
'files' are the sensitive files that only autoMerge.sensitive let through. The present overview
lists the merges since the human last saw that list (present_brief.py).
"""
import json
import os

import kit

FILE = 'merged.jsonl'


def _path(project_dir):
    return kit.project_path(project_dir, 'state', FILE)


def record(project_dir, pr, human, title='', labels=(), files=()):
    """Appends one merge. Returns '' or the error: a failure only warns."""
    types = [str(label).lower() for label in labels if str(label).lower().startswith('type:')]
    entry = {'pr': int(pr), 'title': str(title or ''), 'type': types[0] if types else '', 'human': bool(human),
             'files': [str(name) for name in files], 'at': kit.format_time()}
    path = _path(project_dir)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'a', encoding='utf-8') as stream:
            stream.write(kit.to_json(entry, None) + '\n')
    except OSError as error:
        return str(error)
    return ''


def read(project_dir, since, until):
    """The merges recorded after 'since' and up to 'until' (aware datetimes), oldest first, each
    with its parsed time in 'at'. A line that is not such an entry is skipped."""
    found = []
    for line in (kit.read_text(_path(project_dir)) or '').split('\n'):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        at = kit.parse_time(entry.get('at')) if isinstance(entry, dict) else None
        if at and since < at <= until:
            found.append(dict(entry, at=at))
    return sorted(found, key=lambda entry: entry['at'])
