"""Imported by everything that links an open PR to its issue: the your-turn counts, the
dashboard, the runner's pick, present_brief.py and present_action.py."""
import re

import kit  # noqa: F401  (every kit script imports it: the Python version check)


def get_body_issue_numbers(pr):
    """The issues that the `Closes #N` words of a PR body name."""
    return [int(number) for number in re.findall(
        r'(?i)\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s*:?\s+#([0-9]{1,9})\b',
        str(pr.get('body') or ''))]


def get_pr_issue_numbers(pr):
    """The candidate issue numbers of a PR: on a tgma/issue-<n> branch, n alone (as for the
    runner); else closingIssuesReferences, else `Closes #N` in its body. The body is
    untrusted text: the caller checks the issue's status before it uses a number. 'pr'
    needs `url` to keep references."""
    number = kit.ticket_branch_number(pr.get('headRefName'))
    if number:
        return [number]
    # A reference to another repository's issue is not a local number.
    repo = re.sub(r'/pull/[0-9]+$', '', str(pr.get('url') or ''))
    numbers = []
    for reference in pr.get('closingIssuesReferences') or []:
        if not reference:
            continue
        url = reference.get('url')
        if not url or re.sub(r'/issues/[0-9]+$', '', str(url)).lower() == repo.lower():
            numbers.append(int(reference.get('number') or 0))
    return numbers or get_body_issue_numbers(pr)
