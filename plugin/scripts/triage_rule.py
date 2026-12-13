"""The rule of what waits for /tgma:triage, shared by the tray, the dashboard and
triage_brief.py. Issues are dicts with number, body and labels (each with a name)."""
import re

import kit  # noqa: F401  (every kit script imports it: the Python version check)


def get_issue_label_names(issue):
    return [str(label.get('name') or '') for label in issue.get('labels') or []]


def get_issue_body(issue):
    return str(issue.get('body') or '')


# The child line. Anyone can write an issue body: 9 ASCII digits at most (\d also matches
# non-ASCII digits), so the int() cast never fails.
PART_OF_LINE = r'^\s*Part of #([0-9]{1,9})\b'


def _part_of(issue):
    """The match of the child line in the body of the issue, or None. As PowerShell's
    -match, it ignores case."""
    return re.search(PART_OF_LINE, get_issue_body(issue), re.IGNORECASE)


def _contains(names, label):
    """PowerShell's -contains: the comparison ignores case."""
    return label.lower() in [name.lower() for name in names]


def _trusted_author(issue):
    """Whether the author association of the issue (author_association, REST, or
    authorAssociation: the first one present) is a trusted one."""
    association = ''
    for name in ('author_association', 'authorAssociation'):
        if name in issue:
            association = str(issue[name] if issue[name] is not None else '')
            break
    return association.upper() in ('OWNER', 'MEMBER', 'COLLABORATOR')


def get_parent_numbers(issues, trusted_only=False):
    """Numbers of the issues that have a child: some issue's body starts with "Part of #n".
    trusted_only counts only children of a trusted author: anyone can write "Part of #n.",
    which must not hide a ticket to split."""
    found = []
    for issue in issues:
        if trusted_only and not _trusted_author(issue):
            continue
        match = _part_of(issue)
        if match:
            found.append(int(match.group(1)))
    return found


def test_to_split(issue, parent_numbers):
    """An accepted ticket that is neither the tracker of children nor a child itself: it
    waits for the split."""
    if not _contains(get_issue_label_names(issue), 'status:accepted'):
        return False
    return not (int(issue.get('number') or 0) in parent_numbers or bool(_part_of(issue)))


def get_to_triage(issues):
    """The issues of the user's triage turn: proposed, discussed, untriaged (no status
    label), and accepted ones to split. scope:core never counts. Only a trusted author's child
    makes a ticket a tracker, so 'issues' need the author association."""
    parents = get_parent_numbers(issues, trusted_only=True)
    found = []
    for issue in issues:
        names = get_issue_label_names(issue)
        if _contains(names, 'scope:core'):
            continue
        if (_contains(names, 'status:proposed') or _contains(names, 'status:discuss')
                or not [name for name in names if name.lower().startswith('status:')]
                or test_to_split(issue, parents)):
            found.append(issue)
    return found
