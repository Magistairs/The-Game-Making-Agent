"""Imported by the your-turn counts (session_start.py, tray.py, runner_notifications.py),
present_brief.py and dashboard_data.py: the PRs to present (get_prs_to_present), which
leaves out the open PRs the runner handles alone, so that nobody presents them.

A tgma/issue-<n> PR is left to the runner when its issue is in the auto lane
(runner_merge.get_merge_lane), has no needs:human or status:blocked label, the PR changes
no path kept out of the auto lane, and the last "PR #n: not merged automatically: <reason>"
line of runner.log, if any, is a reason the runner lifts by itself (AUTO_LANE_RUNNER_REASONS).
A conflict with the base branch logs no such line and a failed tgma/test is such a reason: the
runner sends the issue back to ready itself and ends in needs:human past its limits.
Any failure makes the PR count as presented (never hide a PR on doubt).
"""
import os
import re

import kit
import pr_issue
import ps_compat
import runner_merge
import sensitive_changes

# The reasons of runner_merge.get_auto_merge_blocker that the runner lifts by itself, in lower
# case. Any other reason needs the human: a new one is presented until it is listed here.
AUTO_LANE_RUNNER_REASONS = (
    'waiting for the claude cross-review',
    # Stale: only an issue in review reaches the lane here.
    'its issue is not status:in-review',
    # The security step reviews the head again.
    'no security verdict',
    'the security verdict cannot be read',
    'security verdict is for an older head',
    'the security verdict is for another pr',
    # The runner tests the head, or sends a failed one back.
    'no tgma/test status',
    'checks are pending',
    'checks are failed',
    'head moved',
)

_LOGGED_REASON = re.compile(ps_compat.regex(r'PR #(\d+): not merged automatically: (.+?)\.?\s*$'), re.IGNORECASE)


def get_auto_lane_logged_reasons(project_dir):
    """The last logged "not merged automatically" reason of each PR number."""
    reasons = {}
    path = kit.project_path(project_dir, 'state', 'runner.log')
    if not os.path.isfile(path):
        return reasons
    text = ps_compat.read_all_text(path)
    for line in re.split('\r?\n', text):
        match = _LOGGED_REASON.search(line)
        if match:
            reasons[ps_compat.to_int(match.group(1))] = match.group(2)
    return reasons


def get_auto_lane_handled_prs(project_dir, prs, issue_labels):
    """The numbers of the PRs (dicts with number, headRefName and baseRefName) that the
    runner handles alone. 'issue_labels' maps an issue number to its label names. The lane
    rules come from the autoMerge key of the project's .tgma/config.json."""
    handled = []
    reasons = None

    def gh(arguments):
        # runner_merge.test_trusted_label with a plain gh call in the project, outside the runner.
        res = kit.run(['gh'] + list(arguments), cwd=project_dir)
        if res.code == kit.NOT_FOUND:
            raise kit.KitError(res.err)
        return kit.Result(res.argv, res.code, '\n'.join(ps_compat.output_lines(res.out) + ps_compat.output_lines(res.err)), res.err)
    try:
        text = ps_compat.read_all_text(kit.config_path(project_dir))
        # Get-Content -Raw gave nothing for an empty file, which ConvertFrom-Json refused.
        if text == '':
            return []
        auto_merge = ps_compat.get_member(ps_compat.parse_json(text), 'autoMerge')
    except Exception:
        return []
    for pr in ps_compat.as_list(prs):
        try:
            number = kit.ticket_branch_number(ps_compat.to_text(ps_compat.get_member(pr, 'headRefName')))
            if not number:
                continue
            # @($IssueLabels[$number]): an issue that is not in the map has one empty label.
            known = issue_labels.get(number)
            labels = [''] if known is None else [ps_compat.to_text(label) for label in ps_compat.as_list(known)]
            lowered = [label.lower() for label in labels]
            if not labels or 'needs:human' in lowered or 'status:blocked' in lowered:
                continue
            overrides = [label for label in labels if label.lower() in ('merge:auto', 'merge:present')
                         and runner_merge.test_trusted_label(number, label, gh)]
            in_prototype = ps_compat.to_text(ps_compat.get_member(pr, 'baseRefName')).lower().startswith('proto/')
            if str(runner_merge.get_merge_lane(labels, overrides, auto_merge, in_prototype)['lane']).lower() != 'auto':
                continue
            if reasons is None:
                reasons = get_auto_lane_logged_reasons(project_dir)
            pr_number = ps_compat.to_int(ps_compat.get_member(pr, 'number'))
            if pr_number in reasons and reasons[pr_number].lower() not in AUTO_LANE_RUNNER_REASONS:
                continue
            changes = sensitive_changes.get_sensitive_changes(pr=pr_number, project_dir=project_dir, auto_merge=True)
            if [path for path in ps_compat.as_list(changes.get('Files')) + ps_compat.as_list(changes.get('DeletedTests')) if path]:
                continue
            handled.append(pr_number)
        except Exception:
            continue
    return handled


def get_prs_to_present(project_dir, prs, issues):
    """The PRs to present, as the present skill: not from a fork, without merge:when-green, a
    phase/* branch or a PR linked to an issue that is status:in-review
    (pr_issue.get_pr_issue_numbers), minus the PRs the runner handles alone. 'prs' need
    number, headRefName, baseRefName, labels, isCrossRepository and what
    get_pr_issue_numbers reads; 'issues' need number and labels (dicts with a name)."""
    issue_labels = {}
    for issue in ps_compat.as_list(issues):
        number = ps_compat.get_member(issue, 'number')
        if number is not None:
            issue_labels[ps_compat.to_int(number)] = _label_names(issue)

    def candidate(pr):
        if (ps_compat.is_true(ps_compat.get_member(pr, 'isCrossRepository'))
                or 'merge:when-green' in [name.lower() for name in _label_names(pr)]):
            return False
        if ps_compat.to_text(ps_compat.get_member(pr, 'headRefName')).lower().startswith('phase/'):
            return True
        return bool([number for number in pr_issue.get_pr_issue_numbers(pr)
                     if 'status:in-review' in [name.lower() for name in issue_labels.get(number, [])]])

    candidates = [pr for pr in ps_compat.as_list(prs) if pr is not None and candidate(pr)]
    handled = get_auto_lane_handled_prs(project_dir, candidates, issue_labels)
    return [pr for pr in candidates if ps_compat.to_int(ps_compat.get_member(pr, 'number')) not in handled]


def _label_names(item):
    """The label names of an issue or a PR (labels are dicts with a name)."""
    return [ps_compat.to_text(ps_compat.get_member(label, 'name')) for label in ps_compat.as_list(ps_compat.get_member(item, 'labels'))]
