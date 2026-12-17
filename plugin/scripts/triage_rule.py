"""The rules of what waits for /tgma:triage (shared by the tray, the dashboard and triage_brief.py)
and of a complete designer proposal (triage_brief.py and designer_run.py). Issues are dicts with number, body and labels (each with a name)."""
import re

import kit  # noqa: F401  (every kit script imports it: the Python version check)


def get_issue_label_names(issue):
    return [str(label.get('name') or '') for label in issue.get('labels') or []]


def get_issue_body(issue):
    return str(issue.get('body') or '')


# The child line, among the leading lines of a body: only blank and 'Depends on' lines may
# precede it, so a quote further down never makes a child. Anyone can write an issue body:
# 9 ASCII digits at most (\d also matches non-ASCII digits), so the int() cast never fails.
_PART_OF_LINE = re.compile(r'\A(?:\s*Depends on [^\s#]*#[^\n]*\n)*\s*Part of #([0-9]{1,9})\b', re.IGNORECASE)
_CROSS_DEPENDS_ON = re.compile(r'^\s*Depends on ([a-z0-9][a-z0-9-]*/[\w.-]+#[0-9]{1,9})(?![0-9])',
                               re.IGNORECASE | re.MULTILINE | re.ASCII)


def get_cross_dependencies(body):
    """The issues or PRs of other repositories that the 'Depends on owner/repo#n' lines of a
    body name, each once, as 'owner/repo#n'. gh_lib.read_issue_state tells their state."""
    return list(dict.fromkeys(_CROSS_DEPENDS_ON.findall(str(body or ''))))


def format_dependency(dependency):
    """'#n' for a number of this repository; 'owner/repo#n' stays as it is."""
    text = str(dependency)
    return text if '#' in text else '#' + text


def get_parent_number(body):
    """The number of the parent that an issue body names ("Part of #n"), or None. The one
    rule of what makes a child."""
    match = _PART_OF_LINE.search(str(body or ''))
    return int(match.group(1)) if match else None


PROPOSAL_FIELDS = ('Why', 'Pillar or tension', 'Core loop', 'Interactions', 'Risks', 'Validation in play')
_PLACEHOLDER = re.compile(r'^(TBD|\.{3}|…|None|N/A)?\.?$', re.IGNORECASE)


def missing_proposal_fields(body):
    """The fields of a designer proposal that are absent, empty or a placeholder. [] for a
    milestone proposal: an epic with exit criteria instead of those fields."""
    if re.search(r'(?mi)^##\s+Exit criteria\s*$', body):
        return []
    sections = [re.search(r'(?msi)^##\s+' + re.escape(name) + r'[ \t]*\r?\n(.*?)(?=^##\s|\Z)', body) for name in PROPOSAL_FIELDS]
    return [name for name, match in zip(PROPOSAL_FIELDS, sections) if not match or _PLACEHOLDER.search(match.group(1).strip())]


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
    """Numbers of the issues that have a child (get_parent_number). trusted_only counts only
    children of a trusted author: anyone can write "Part of #n.", which must not hide a
    ticket to split."""
    found = []
    for issue in issues:
        if trusted_only and not _trusted_author(issue):
            continue
        parent = get_parent_number(get_issue_body(issue))
        if parent is not None:
            found.append(parent)
    return found


def test_to_split(issue, parent_numbers):
    """An accepted ticket that is neither the tracker of children nor a child itself: it
    waits for the split. One with needs:human (a milestone to play, gate.py) is presented
    instead."""
    names = get_issue_label_names(issue)
    if not _contains(names, 'status:accepted') or _contains(names, 'needs:human'):
        return False
    return not (int(issue.get('number') or 0) in parent_numbers
                or get_parent_number(get_issue_body(issue)) is not None)


SESSION_LABEL = 'needs:session'
# What the triage skill writes in a ticket it leaves to the human or an interactive session.
_SESSION_MARKER = re.compile(r'\(human|\(Opus inline|Opus session', re.IGNORECASE)
TECH_GUIDANCE_LINE =re.compile(r'^\W*Needs tech guidance\b', re.IGNORECASE | re.MULTILINE)
_WAITS_FOR_LINE = re.compile(r'^[ \t]*Waits for:[ \t]*(\S[^\r\n]*)', re.IGNORECASE | re.MULTILINE)


def test_left_accepted(issue):
    """Whether an accepted ticket waits for something else than the split: the human, an
    interactive session or /tgma:tech."""
    body = get_issue_body(issue)
    return bool(_contains(get_issue_label_names(issue), SESSION_LABEL)
                or _SESSION_MARKER.search('{}\n{}'.format(issue.get('title') or '', body))
                or TECH_GUIDANCE_LINE.search(body))


def get_session_tickets(issues):
    """The accepted tickets labelled needs:session: dicts with number, title and waitsFor (the
    text of their 'Waits for:' line, '' without one)."""
    found = []
    for issue in issues:
        names = get_issue_label_names(issue)
        if _contains(names, 'status:accepted') and _contains(names, SESSION_LABEL):
            line = _WAITS_FOR_LINE.search(get_issue_body(issue))
            found.append({'number': int(issue.get('number') or 0), 'title': str(issue.get('title') or ''),
                          'waitsFor': line.group(1).strip() if line else ''})
    return found


_BLOCK_BUG_LINE = re.compile(r'^\s*Depends on #([0-9]{1,9})[^\r\n]*tgma:block-bug', re.IGNORECASE | re.MULTILINE)


def get_block_bugs(issue, open_numbers):
    """The open bugs the runner linked to an issue ('Depends on #n ... tgma:block-bug'): it goes
    on by itself when they close. None for an issue known to be of an untrusted author."""
    if ('author_association' in issue or 'authorAssociation' in issue) and not _trusted_author(issue):
        return []
    bugs = [int(number) for number in _BLOCK_BUG_LINE.findall(get_issue_body(issue))]
    return [bug for bug in dict.fromkeys(bugs) if bug != issue.get('number') and bug in open_numbers]


def get_to_triage(issues):
    """The issues of the user's triage turn: proposed, discussed, untriaged (no status
    label), and accepted ones to split (not those left for a session or for tech guidance,
    test_left_accepted). scope:core never counts. Only a trusted author's child
    makes a ticket a tracker, so 'issues' need the author association."""
    parents = get_parent_numbers(issues, trusted_only=True)
    found = []
    for issue in issues:
        names = get_issue_label_names(issue)
        if _contains(names, 'scope:core'):
            continue
        if (_contains(names, 'status:proposed') or _contains(names, 'status:discuss')
                or not [name for name in names if name.lower().startswith('status:')]
                or (test_to_split(issue, parents) and not test_left_accepted(issue))):
            found.append(issue)
    return found
