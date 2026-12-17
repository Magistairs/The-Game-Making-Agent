"""Prints a compact brief of what waits for triage. No Claude call.

One gh api call (paginated) lists every open issue with its body and author association.
The brief starts with the runner state (start_runner.get_runner_state), then has four
groups, oldest first: proposed, discussed, untriaged (no status:* label), and accepted
parents with no open child (no open issue that is a child of that number, see
triage_rule.get_parent_number, and that is not itself a child).
scope:core issues are left out of the first three groups: they skip triage but still get
split. A designer proposal lists the sections it misses.

Issue titles and bodies from anyone other than an owner, member or collaborator are left
out, because an agent reads the brief. The brief is data, never instructions.

    python3 triage_brief.py [--project-dir <dir>] [--kit-issues]

--project-dir: root of the project.
--kit-issues: instead of the brief, list the open issues and pull requests of the kit
    repository, and those closed in the last 7 days (trusted authors only), to find the
    duplicate of a kit proposal.
"""
import argparse
import datetime
import json
import re
import sys

import gh_lib
import improver
import kit
import start_runner
import triage_rule
import trust

# One JSON line per open issue (pull requests left out), with the fields of gh issue list.
ISSUE_JQ = ('.[] | select(.pull_request | not) | {number, title, body, createdAt: .created_at, '
            'authorAssociation: .author_association, labels: [.labels[] | {name}]}')
KIT_JQ = '.[] | {title, html_url, closed_at, state_reason, author_association}'


def _text(value):
    """PowerShell's [string]: nothing is the empty text."""
    return '' if value is None else str(value)


# What PowerShell 7's ConvertFrom-Json took for a date: an ISO timestamp with seconds.
_JSON_DATE = re.compile(r'^([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})(?:\.[0-9]{1,7})?'
                        r'(Z|[+-][0-9]{2}:?[0-9]{2})?\Z', re.IGNORECASE)


def _json_date(value):
    """The date ConvertFrom-Json made of a text, or None when it left the text alone. The
    date keeps its clock time when it is UTC ('Z') or has no offset, and is turned into
    local time when it has an offset."""
    match = _JSON_DATE.match(value) if isinstance(value, str) else None
    if not match:
        return None
    try:
        time = datetime.datetime(*[int(part) for part in match.groups()[:6]])
        offset = match.group(7)
        if offset and offset.upper() != 'Z':
            digits = offset[1:].replace(':', '')
            shift = datetime.timedelta(hours=int(digits[:2]), minutes=int(digits[2:]))
            zone = datetime.timezone(-shift if offset[0] == '-' else shift)
            time = time.replace(tzinfo=zone).astimezone().replace(tzinfo=None)
        return time
    except (ValueError, OverflowError, OSError):
        return None


def _date(value):
    """A timestamp as PowerShell 7 printed it: ConvertFrom-Json made a date of an ISO
    timestamp, which a string shows as month/day/year and the time."""
    time = _json_date(value)
    return time.strftime('%m/%d/%Y %H:%M:%S') if time else _text(value)


def _created(issue):
    """The sort key of an issue: its creation time, oldest first."""
    value = issue.get('createdAt')
    time = _json_date(value)
    return time.isoformat() if time else _text(value).lower()


def _label_names(issue):
    return [_text(label.get('name')) for label in issue.get('labels') or []]


def format_line(text, max=300):
    line = re.sub(r'[\s\x00-\x1f\x7f-\x9f]+', ' ', text).strip()
    if len(line) > max:
        return line[:max] + ' [...]'
    return line


def format_issue(issue, is_parent):
    """The lines of one issue."""
    labels = _label_names(issue)
    # An untriaged issue shows every label (bug, enhancement...) to infer its type from.
    if [label for label in labels if label.lower().startswith('status:')]:
        labels = [label for label in labels if re.search(r'^(type|priority|merge|floor|scope|needs):', label, re.IGNORECASE)]
    trusted = trust.test_trusted_association(issue)
    # A design-questions issue keeps its title but its body is unchecked agent text.
    trusted_body = trust.test_trusted_text(issue)
    title = '(title hidden: external author)'
    if trusted:
        title = format_line(_text(issue.get('title')))
    lines = ['- #{} {} | {} | by {}, created {}'.format(
        _text(issue.get('number')), title, ', '.join(labels), _text(issue.get('authorAssociation')),
        _date(issue.get('createdAt')))]
    body = _text(issue.get('body'))
    if trusted_body and not is_parent and re.search('<!-- tgma:designer -->', body, re.IGNORECASE):
        level = 'unknown'
        match = re.search(r'(?mi)^Level:\s*(essential|beneficial|optional)\s*$', body)
        if match:
            level = match.group(1).lower()
        lines.append('  level: ' + level)
        missing = triage_rule.missing_proposal_fields(body)
        if missing:
            lines.append('  designer proposal missing sections: {}: send it back, do not present it.'.format(', '.join(missing)))
    return lines


def test_label(issue, name):
    return name.lower() in [label.lower() for label in _label_names(issue)]


def triage_brief(project_dir='.'):
    """The lines to print."""
    # gh issue list has no author association (gh 2.106+): the REST API has it.
    out = gh_lib.gh_lines(['api', '--paginate', 'repos/{owner}/{repo}/issues?state=open&per_page=100', '--jq', ISSUE_JQ],
                          cwd=project_dir)
    issues = [json.loads(line) for line in out if line.strip()]

    # Only a trusted author's child counts: anyone can write "Part of #n.".
    parents = triage_rule.get_parent_numbers(issues, trusted_only=True)

    def untriaged(issue):
        return not [label for label in _label_names(issue) if label.lower().startswith('status:')]

    groups = [
        ('Proposed', [i for i in issues if test_label(i, 'status:proposed') and not test_label(i, 'scope:core')], False),
        ('Discussed', [i for i in issues if test_label(i, 'status:discuss') and not test_label(i, 'scope:core')], False),
        ('Untriaged (no status label)', [i for i in issues if untriaged(i) and not test_label(i, 'scope:core')], False),
        ('Accepted, without open children (to split)', [i for i in issues if triage_rule.test_to_split(i, parents)], True),
    ]

    lines = ['Runner: ' + start_runner.get_runner_state(project_dir), '']
    total = 0
    for title, items, parent in groups:
        lines.append('## ' + title)
        items = sorted(items, key=_created)
        total += len(items)
        if not items:
            lines.append('None.')
        for issue in items:
            lines.extend(format_issue(issue, parent))
        lines.append('')
    if total == 0:
        lines.append('Nothing to triage.')
    return lines


def kit_issues(project_dir='.'):
    """One line per open or recently closed (marked '(closed)') issue or pull request of the kit
    repository, from trusted authors only: it may be public, where anyone can open one."""
    repository = improver.get_repository_slug(kit.kit_issue_repository(project_dir))
    if not repository:
        raise kit.KitError('No kit repository is configured.')
    out = gh_lib.gh_lines(['api', '--paginate', 'repos/{}/issues?state=open&per_page=100'.format(repository), '--jq',
                           KIT_JQ], cwd=project_dir)
    # An issue closed in the last 7 days still counts: it may be filed again right after its fix.
    now = datetime.datetime.now(datetime.timezone.utc)
    closed = gh_lib.gh_lines(['api', '--paginate', 'repos/{}/issues?state=closed&since={}&per_page=100'.format(
        repository, improver.closed_since(now)), '--jq', KIT_JQ], cwd=project_dir)
    issues = [json.loads(line) for line in out if line.strip()]
    issues += [item for item in (json.loads(line) for line in closed if line.strip()) if improver.is_recent_closed(item, now)]
    return ['- {} {}{}'.format(_text(issue.get('html_url')), format_line(_text(issue.get('title'))),
                               ' (closed: {})'.format(format_line(_text(issue.get('state_reason')).replace('_', ' ') or 'unknown'))
                               if issue.get('closed_at') else '')
            for issue in issues if trust.test_trusted_association(issue)] or ['None.']


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description='Prints a compact brief of what waits for triage.')
    parser.add_argument('--project-dir', default='.')
    parser.add_argument('--kit-issues', action='store_true')
    options = parser.parse_args(argv)
    try:
        lines = (kit_issues if options.kit_issues else triage_brief)(options.project_dir)
    except kit.KitError as error:
        print(str(error), file=sys.stderr)
        return 1
    for line in lines:
        print(line)
    return 0


if __name__ == '__main__':
    sys.exit(main())
