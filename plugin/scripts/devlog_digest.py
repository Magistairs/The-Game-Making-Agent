"""Factual Markdown digest of a period's work, to edit into a devlog post. No model call.

Writes docs/marketing/devlog/weekly-<until-date>.md and prints its path. It lists the PRs
merged in the period grouped by type label (title, number, link), counts (PRs merged,
tickets opened and closed, auto-merged vs presented, refused), the captures in
.tgma/state/captures/ modified in the period (relative image links) and a Highlights
section left as a TODO for the human.

GitHub is read through `gh` only. Auto-merged vs presented is an ESTIMATE from labels (gh
does not say who merged by which lane): the label merge:auto or merge:present wins, else
type:bug, type:chore, type:workflow, type:tweak and type:feature are auto (the default
lanes) and everything else is presented. It ignores autoMerge config and sensitive paths,
which can send a PR to the present lane.
A refused ticket is a closed issue whose reason is "not planned". A capture counts when
its file modification time is in the period (a checkout or copy resets it).

    python3 devlog_digest.py [--since <date>] [--until <date>] [--project-dir <dir>]

--since: first day of the period (default: until minus 7 days).
--until: last day of the period, included (default: today).
--project-dir: the project root (default: the current folder).
"""
import argparse
import datetime
import os
import re
import sys

import gh_lib
import kit

_CAPTURES = ('.png', '.jpg', '.jpeg', '.gif', '.webp')
# The types in the auto lane by default (runner_merge.get_merge_lane).
_AUTO_TYPES = ('type:bug', 'type:chore', 'type:workflow', 'type:tweak', 'type:feature')


def _day(value):
    """The day of a date, a datetime or an ISO text such as 2026-12-08."""
    if isinstance(value, str):
        value = datetime.datetime.fromisoformat(value.strip())
    if isinstance(value, datetime.datetime):
        if value.tzinfo is not None:
            value = value.astimezone().replace(tzinfo=None)
        return value.date()
    return value


def _hidden(entry):
    """Get-ChildItem without -Force leaves hidden files and folders out."""
    if os.name == 'nt':
        return bool(getattr(entry.stat(), 'st_file_attributes', 0) & 2)
    return entry.name.startswith('.')


def _files(folder):
    """Every file under 'folder' that is not hidden, with its full path."""
    found = []
    for entry in os.scandir(folder):
        if _hidden(entry):
            continue
        if entry.is_dir():
            found.extend(_files(entry.path))
        elif entry.is_file():
            found.append(entry.path)
    return found


def get_labels(item):
    return [str(label.get('name') or '') for label in item.get('labels') or []]


def devlog_digest(since=None, until=None, project_dir=None):
    """Writes the digest and returns its path."""
    project_dir = project_dir or os.getcwd()
    until = _day(until) if until else datetime.date.today()
    since = _day(since) if since else until - datetime.timedelta(days=7)
    since_text = since.strftime('%Y-%m-%d')
    until_text = until.strftime('%Y-%m-%d')
    range = '{}..{}'.format(since_text, until_text)

    # gh_json gives None when gh prints nothing.
    merged = gh_lib.gh_json(['pr', 'list', '--state', 'merged', '--search', 'merged:' + range, '--json',
                             'number,title,url,labels', '--limit', kit.GH_LIST_LIMIT], cwd=project_dir) or []
    opened = gh_lib.gh_json(['issue', 'list', '--state', 'all', '--search', 'created:' + range, '--json', 'number',
                             '--limit', kit.GH_LIST_LIMIT], cwd=project_dir) or []
    closed = gh_lib.gh_json(['issue', 'list', '--state', 'closed', '--search', 'closed:' + range, '--json',
                             'number,stateReason', '--limit', kit.GH_LIST_LIMIT], cwd=project_dir) or []

    auto = 0
    presented = 0
    # The groups by type label, whose case does not count: the first spelling seen names it.
    groups = {}
    names = {}
    for pr in merged:
        labels = [label.lower() for label in get_labels(pr)]
        types = sorted([label for label in get_labels(pr) if label.lower().startswith('type:')], key=str.lower)
        key = types[0] if types else 'no type'
        key = names.setdefault(key.lower(), key)
        groups.setdefault(key, []).append(pr)
        if 'merge:present' in labels:
            is_auto = False
        elif 'merge:auto' in labels:
            is_auto = True
        else:
            is_auto = any(name.lower() in _AUTO_TYPES for name in types)
        if is_auto:
            auto += 1
        else:
            presented += 1
    refused = len([issue for issue in closed if str(issue.get('stateReason') or '').lower() == 'not_planned'])

    out_dir = os.path.join(project_dir, 'docs/marketing/devlog')
    out_file = os.path.join(out_dir, 'weekly-{}.md'.format(until_text))

    lines = []
    lines.append('# Weekly digest, {} to {}'.format(since_text, until_text))
    lines.append('')
    lines.append('## Highlights')
    lines.append('')
    lines.append('TODO: the human picks what is worth telling.')
    lines.append('')
    lines.append('## Counts')
    lines.append('')
    lines.append('- PRs merged: {}'.format(len(merged)))
    lines.append('- Tickets opened: {}'.format(len(opened)))
    lines.append('- Tickets closed: {}'.format(len(closed)))
    lines.append('- Auto-merged (estimated from labels): {}'.format(auto))
    lines.append('- Presented (estimated from labels): {}'.format(presented))
    lines.append('- Refused: {}'.format(refused))
    lines.append('')
    lines.append('## Merged PRs')
    for key in sorted(groups, key=str.lower):
        lines.append('')
        lines.append('### ' + key)
        lines.append('')
        for pr in sorted(groups[key], key=lambda pr: int(pr['number'])):
            # The title is free text: one line, capped, markdown characters escaped.
            title = re.sub(r'\s+', ' ', str(pr.get('title') or '')).strip()
            if len(title) > 120:
                title = title[:120] + '...'
            title = re.sub(r'([\\`*_{}\[\]<>()#+!|~&])', r'\\\1', title)
            lines.append('- {} ([#{}]({}))'.format(title, pr['number'], pr.get('url') or ''))
    if not merged:
        lines.append('')
        lines.append('None.')

    lines.append('')
    lines.append('## Captures')
    lines.append('')
    cap_dir = kit.project_path(project_dir, 'state', 'captures')
    caps = []
    if os.path.isdir(cap_dir):
        first = datetime.datetime.combine(since, datetime.time())
        after = datetime.datetime.combine(until + datetime.timedelta(days=1), datetime.time())
        caps = sorted([path for path in _files(os.path.abspath(cap_dir))
                       if path.lower().endswith(_CAPTURES)
                       and first <= datetime.datetime.fromtimestamp(os.path.getmtime(path)) < after], key=str.lower)
    if not caps:
        lines.append('None.')
    for cap in caps:
        rel = os.path.relpath(cap, out_dir).replace('\\', '/')
        lines.append('![{}]({})'.format(os.path.basename(cap), rel))

    kit.write_text_atomic(out_file, '\n'.join(lines) + '\n')
    return out_file


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description="Factual Markdown digest of a period's work, to edit into a devlog post.")
    parser.add_argument('--since')
    parser.add_argument('--until')
    parser.add_argument('--project-dir')
    options = parser.parse_args(argv)
    try:
        print(devlog_digest(options.since, options.until, options.project_dir))
    except (kit.KitError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
