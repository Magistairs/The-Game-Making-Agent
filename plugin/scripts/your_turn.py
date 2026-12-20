"""What waits for the human in one project: the one computation behind the tray's Your turn
section.

    python3 your_turn.py [--project-dir <dir>] [--json]

Prints one line per kind of item that waits, or with --json the list itself. Each entry is
{kind, skill, numbers}: the kind, the skill that handles it and its issue or PR numbers. A
'blocked' entry adds 'titles', in the order of its numbers. A kind without any item is left
out. The kinds, in the order of the list:

  review     PRs to review (auto_lane_filter.get_prs_to_present)
  prototype  open type:prototype epics, status:accepted, whose children are all closed
  triage     the issues of triage_rule.get_to_triage, without those of the other kinds
  decide     the status:discuss ones among them
  tech       open status:accepted issues with a "Needs tech guidance" line
  phase      the epic of the current milestone, once closed by the milestone gate
  blocked    status:blocked issues with needs:human, and the owner tickets (status:accepted with
             needs:human, runner_queue.test_owner_ticket) without an open dependency

Exit code 1, with the reason on stderr, when GitHub cannot be read: an empty list always
means that nothing waits.

--project-dir: root of the project.
--json: print the list as JSON.
"""
import kit

import argparse
import json
import re
import sys

import auto_lane_filter
import clean_project
import dashboard_data
import design_docs
import gh_lib
import ps_compat
import runner_queue
import triage_rule
import trust

# Kind -> the skill that handles it, in the order of the list.
SKILLS = {'review': 'pr-review', 'prototype': 'pr-review', 'triage': 'triage', 'decide': 'decide', 'tech': 'tech',
          'phase': 'phase', 'blocked': 'present'}
PR_FIELDS = 'number,headRefName,headRefOid,baseRefName,labels,body,closingIssuesReferences,isCrossRepository,url'
GATE_PASSED = 'Milestone gate: passed'  # the start of the comment of gate.format_gate_round

_ISSUE_NUMBER = re.compile(r'(?:#|/issues/)([0-9]{1,9})\b')


def _number(item):
    return ps_compat.to_int(item.get('number'))


def _labels(issue):
    return [name.lower() for name in triage_rule.get_issue_label_names(issue)]


def get_finished_prototypes(project_dir, issues):
    """The numbers of the open, accepted prototype epics that have children, all closed."""
    with_open_child = triage_rule.get_parent_numbers(issues, trusted_only=True)
    found = []
    for issue in issues:
        number = _number(issue)
        labels = _labels(issue)
        if 'type:prototype' not in labels or 'status:accepted' not in labels or number in with_open_child:
            continue
        closed = gh_lib.read_list(['issue', 'list', '--state', 'closed', '--limit', kit.GH_LIST_LIMIT, '--search',
                                   '"Part of #{}" in:body'.format(number), '--json', 'number,body'], cwd=project_dir)
        if any(triage_rule.get_parent_number(child.get('body')) == number for child in closed):
            found.append(number)
    return found


def _plain_name(text):
    return ' '.join(str(text or '').split()).strip(' .*_`').casefold()


def _milestone_epic(project_dir, issues, milestone):
    """The number of the closed epic that the 'Current milestone:' line names, by its number
    or by its exact title, or None (it is still open, or no issue has this title)."""
    named = _ISSUE_NUMBER.search(milestone)
    if named:
        number = int(named.group(1))
        return None if number in [_number(issue) for issue in issues] else number
    name = _plain_name(milestone)
    if not name or name in [_plain_name(issue.get('title')) for issue in issues]:
        return None
    closed = gh_lib.read_list(['issue', 'list', '--state', 'closed', '--limit', kit.GH_LIST_LIMIT, '--search',
                               '"{}" in:title'.format(name.replace('"', ' ')), '--json', 'number,title'], cwd=project_dir)
    return max((_number(issue) for issue in closed if _plain_name(issue.get('title')) == name), default=None)


def get_passed_milestone(project_dir, issues):
    """The number of the current milestone's epic when it is closed and passed its gate, else
    None. None too when the human already chose what follows ('to be proposed')."""
    milestones = design_docs.read_milestones(project_dir)
    if not milestones or [value for value in milestones if value.lower().startswith('to be proposed')]:
        return None
    number = _milestone_epic(project_dir, issues, milestones[0])
    if number is None:
        return None
    try:
        lines = gh_lib.gh_lines(['api', '--paginate', 'repos/{{owner}}/{{repo}}/issues/{}/comments'.format(number),
                                 '--jq', '.[] | {body, author_association}'], cwd=project_dir)
    except kit.CommandError as error:
        if 'HTTP 404' in str(error):  # the design doc names an issue that does not exist
            return None
        raise
    for comment in (json.loads(line) for line in lines if line.strip()):
        if trust.test_trusted_association(comment) and str(comment.get('body') or '').startswith(GATE_PASSED):
            return number
    return None


def get_ready_owner_tickets(project_dir, issues, pulls):
    """The numbers of the owner tickets whose dependencies are all closed."""
    open_numbers = [_number(item) for item in issues + pulls]
    return [_number(issue) for issue in issues if runner_queue.test_owner_ticket(issue)
            and not runner_queue.get_owner_ticket_waits(
                issue, open_numbers, lambda reference: gh_lib.read_issue_state(reference, project_dir))]


def get_items(project_dir, issues, pulls):
    """The list of this module's docstring, from the open issues (dashboard_data.get_open_issues)
    and the open PRs (PR_FIELDS)."""
    prototypes = get_finished_prototypes(project_dir, issues)
    tech = [_number(issue) for issue in issues if 'status:accepted' in _labels(issue)
            and triage_rule.TECH_GUIDANCE_LINE.search(triage_rule.get_issue_body(issue))]
    # A finished prototype, or a ticket that waits for guidance, has no split to wait for: one item each.
    to_triage = [issue for issue in triage_rule.get_to_triage(issues) if _number(issue) not in prototypes + tech]
    milestone = get_passed_milestone(project_dir, issues)
    # One item each here too: a prototype to try or a ticket that waits for guidance keeps its own kind.
    owner = [number for number in get_ready_owner_tickets(project_dir, issues, pulls) if number not in prototypes + tech]
    blocked = sorted((issue for issue in issues if {'status:blocked', 'needs:human'} <= set(_labels(issue))
                      or _number(issue) in owner), key=_number)
    numbers = {
        'review': [_number(pr) for pr in auto_lane_filter.get_prs_to_present(project_dir, pulls, issues)],
        'prototype': prototypes,
        'triage': [_number(issue) for issue in to_triage if 'status:discuss' not in _labels(issue)],
        'decide': [_number(issue) for issue in to_triage if 'status:discuss' in _labels(issue)],
        'tech': tech,
        'phase': [] if milestone is None else [milestone],
        'blocked': [_number(issue) for issue in blocked],
    }
    items = [{'kind': kind, 'skill': skill, 'numbers': numbers[kind]} for kind, skill in SKILLS.items() if numbers[kind]]
    if blocked:
        items[-1]['titles'] = [' '.join(str(issue.get('title') or '').split()) for issue in blocked]
    return items


def count_items(items):
    """How many items wait, all kinds together."""
    return sum(len(item['numbers']) for item in items)


def valid_items(items):
    """Whether a value read from a file is a list that get_items gives."""
    return isinstance(items, list) and all(
        isinstance(item, dict) and item.get('kind') in list(SKILLS) and item.get('skill') == SKILLS[item['kind']]
        and isinstance(item.get('numbers'), list) and all(type(number) is int for number in item['numbers'])
        and (item['kind'] != 'blocked' or isinstance(item.get('titles'), list))
        for item in items)


def read_your_turn(project_dir='.'):
    """{items, clean, sessions} read from GitHub. 'clean': nothing waits and the project is clean
    (clean_project). 'sessions': the tickets of triage_rule.get_session_tickets, which are in no
    item. Raises when GitHub cannot be read."""
    issues = dashboard_data.get_open_issues(project_dir)
    pulls = gh_lib.read_list(['pr', 'list', '--state', 'open', '--limit', kit.GH_LIST_LIMIT, '--json', PR_FIELDS],
                             cwd=project_dir)
    items = get_items(project_dir, issues, pulls)
    listed = [number for item in items if item['kind'] == 'blocked' for number in item['numbers']]
    sessions = [ticket for ticket in triage_rule.get_session_tickets(issues) if ticket['number'] not in listed]
    return {'items': items, 'sessions': sessions, 'clean': not items and not sessions and clean_project.test_clean_project(
        project_dir, [triage_rule.get_issue_label_names(issue) for issue in issues])}


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description='What waits for the human in one project.')
    parser.add_argument('--project-dir', default='.')
    parser.add_argument('--json', action='store_true')
    options = parser.parse_args(argv)
    try:
        items = read_your_turn(ps_compat.resolve_path(options.project_dir))['items']
    except Exception as error:
        print(str(error), file=sys.stderr)
        return 1
    if options.json:
        print(json.dumps(items, ensure_ascii=False))
        return 0
    for item in items:
        print('{}: {} -> /tgma:{}'.format(item['kind'], ', '.join('#{}'.format(n) for n in item['numbers']), item['skill']))
    if not items:
        print('Nothing waits for you.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
