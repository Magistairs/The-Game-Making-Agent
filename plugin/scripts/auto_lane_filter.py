"""Imported by the your-turn counts (session_start.py, your_turn.py, runner_notifications.py)
and present_brief.py: the PRs to present (get_prs_to_present), which
leaves out the open PRs the runner handles alone, so that nobody presents them, and those
that are not ready for the human yet (get_waiting_reason).

A tgma/issue-<n> PR is left to the runner when its issue is in the auto lane
(runner_merge.get_merge_lane) and has no status:blocked label, neither the PR nor its issue has
needs:human or merge:present, the PR changes no path kept out of the auto lane, and the runner's last decision on it, recorded by its auto
merge step in state/auto-lane.json within the last 2 passes, is a reason it lifts by itself
(AUTO_LANE_RUNNER_REASONS: it merges, iterates, tests or waits for CI). A failed tgma/test is
such a reason: the runner sends the issue back to ready itself and ends in needs:human past its
limits.
A PR with no decision that was created after the last auto merge step is left to the runner too:
it waits for the next pass.
Any other reason, an older decision or none makes the PR stuck: the counts keep it, but present
does not present it and lists it as one line `stuck in the auto lane: <reason> (PR #n)`
(get_auto_lane_overview).
A PR the human accepted and that went back only to merge the base branch (accepted_merge.py) is
left to the runner in the same way, whatever its lane and its files, and presented otherwise.
Any failure makes the PR count as presented (never hide a PR on doubt).
"""
import datetime

import accepted_merge
import generated_assets
import kit
import pr_issue
import ps_compat
import runner_merge
import security_review
import sensitive_changes
import triage_rule

# The file of the runner's decisions (state/), and the reason it records when it merges the PR.
# runner_merge writes both; they live here because this module is imported while runner_merge loads.
DECISIONS_FILE = 'auto-lane.json'
MERGING = 'merging'

# Checks pending on the same head for longer than this are no real run: the PR is stuck, not
# left to the runner (GitHub may leave a finished check in progress).
PENDING_CHECKS = 'checks are pending'
PENDING_MAX_HOURS = 6
PENDING_TOO_LONG = 'checks have been pending for more than {} hours'.format(PENDING_MAX_HOURS)

# The reasons of runner_merge.get_auto_merge_blocker that the runner lifts by itself, in lower
# case. Any other reason needs the human: a new one is presented until it is listed here.
AUTO_LANE_RUNNER_REASONS = (
    MERGING,
    'waiting for the claude cross-review',
    # Stale: only an issue in review reaches the lane here.
    'its issue is not status:in-review',
    # The security step reviews the head again.
    'no security verdict',
    'the security verdict cannot be read',
    'security verdict is for an older head',
    'the security verdict is for another pr',
    # The final step reviews the head; a verdict other than approve needs the human.
    'waiting for the final review',
    # The runner tests the head, or sends a failed one back.
    'no tgma/test status',
    PENDING_CHECKS,
    'checks are failed',
    'head moved',
    # It merges once the red-base issue is fixed (runner_merge.test_red_base).
    'the base branch fails its own tests',
    # The run on the issue ends first.
    'a run still works on its issue',
)

# The line of a PR whose last decision the runner never logged.
NO_DECISION = 'the runner logged no decision on it'

# A decision older than this many passes of the runner's auto merge step counts as none.
DECISION_MAX_AGE_PASSES = 2


def get_auto_lane_decisions(project_dir):
    """{PR number: reason} of the runner's decisions made within the last DECISION_MAX_AGE_PASSES
    passes, read from the file the auto merge step writes (runner_merge.record_auto_lane_decision)."""
    doc = kit.read_json(kit.project_path(project_dir, 'state', DECISIONS_FILE))
    if not isinstance(doc, dict) or not isinstance(doc.get('prs'), dict) or not isinstance(doc.get('pass'), int):
        return {}
    decisions = {}
    for number, entry in doc['prs'].items():
        if (isinstance(entry, dict) and isinstance(entry.get('pass'), int) and isinstance(entry.get('reason'), str)
                and doc['pass'] - entry['pass'] < DECISION_MAX_AGE_PASSES and number.isdigit()):
            reason = entry['reason']
            # `since` restarts when the reason or the head changes (record_auto_lane_decision).
            since = kit.parse_time(entry.get('since'))
            if (reason == PENDING_CHECKS and since
                    and kit.utc_now() - since > datetime.timedelta(hours=PENDING_MAX_HOURS)):
                reason = PENDING_TOO_LONG
            decisions[int(number)] = reason
    return decisions


def _opened_after_last_pass(project_dir, pr):
    """Whether the PR was created after the last auto merge step listed the open PRs ('started'
    of its file, runner_merge.start_auto_lane_pass)."""
    doc = kit.read_json(kit.project_path(project_dir, 'state', DECISIONS_FILE))
    started = kit.parse_time(doc.get('started')) if isinstance(doc, dict) else None
    created = kit.parse_time(ps_compat.get_member(pr, 'createdAt'))
    return bool(started and created and created > started)


def get_auto_lane_status(project_dir, prs, issue_labels):
    """{PR number: reason} of the auto lane PRs (dicts with number, headRefName, baseRefName
    and createdAt). The reason is '' when the runner's last decision is to act on the PR, or when
    the PR is newer than its last pass, else why it is stuck. 'issue_labels' maps an issue number to its label names. The lane rules come from
    the autoMerge key of the project's .tgma/config.json."""
    lane = {}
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
            return {}
        auto_merge = ps_compat.get_member(ps_compat.parse_json(text), 'autoMerge')
    except Exception:
        return {}
    for pr in ps_compat.as_list(prs):
        try:
            number = kit.ticket_branch_number(ps_compat.to_text(ps_compat.get_member(pr, 'headRefName')))
            if not number:
                continue
            # @($IssueLabels[$number]): an issue that is not in the map has one empty label.
            known = issue_labels.get(number)
            labels = [''] if known is None else [ps_compat.to_text(label) for label in ps_compat.as_list(known)]
            lowered = [label.lower() for label in labels]
            # needs:human and merge:present count on the PR too, as in runner_merge.get_auto_merge_blocker.
            pr_labels = ps_compat.label_names(pr)
            if (not labels or 'needs:human' in lowered or 'status:blocked' in lowered
                    or ps_compat.has_text(pr_labels, 'needs:human')):
                continue
            pr_number = ps_compat.to_int(ps_compat.get_member(pr, 'number'))
            if accepted_merge.get_head(project_dir, number, pr_number):
                # Accepted, then sent back to merge the base: presented again, never stuck, once the runner leaves it.
                if get_auto_lane_decisions(project_dir).get(pr_number, '').lower() in AUTO_LANE_RUNNER_REASONS:
                    lane[pr_number] = ''
                continue
            overrides = [label for label in labels if label.lower() in ('merge:auto', 'merge:present')
                         and runner_merge.test_trusted_label(number, label, gh, project_dir)]
            overrides += [label for label in pr_labels if label.lower() == 'merge:present'
                          and runner_merge.test_trusted_label(pr_number, label, gh, project_dir)]
            in_prototype = ps_compat.to_text(ps_compat.get_member(pr, 'baseRefName')).lower().startswith('proto/')
            if str(runner_merge.get_merge_lane(labels, overrides, auto_merge, in_prototype)['lane']).lower() != 'auto':
                continue
            if reasons is None:
                reasons = get_auto_lane_decisions(project_dir)
            changes = sensitive_changes.get_sensitive_changes(pr=pr_number, project_dir=project_dir, auto_merge=True)
            if [path for path in ps_compat.as_list(changes.get('Files')) + ps_compat.as_list(changes.get('DeletedTests')) if path]:
                continue
            # Without the security agent, any sensitive file needs a person.
            if not sensitive_changes.test_security_agent(project_dir) and ps_compat.as_list(
                    sensitive_changes.get_sensitive_changes(pr=pr_number, project_dir=project_dir).get('Files')):
                continue
            # A refused generator block never merges by itself: a person has to see the PR.
            if (changes.get('Generator') or {}).get('Error'):
                continue
            # Hidden only when the runner's last decision says it acts; any other reason, or none, is stuck.
            reason = reasons.get(pr_number)
            if reason is None:
                # A PR opened after the last auto merge step only waits for the next one.
                lane[pr_number] = '' if _opened_after_last_pass(project_dir, pr) else NO_DECISION
            elif reason.lower() not in AUTO_LANE_RUNNER_REASONS:
                lane[pr_number] = reason
            else:
                lane[pr_number] = ''
        except Exception:
            continue
    return lane


def get_auto_lane_handled_prs(project_dir, prs, issue_labels):
    """The numbers of the auto lane PRs the runner acts on, which nobody presents."""
    return [number for number, reason in get_auto_lane_status(project_dir, prs, issue_labels).items() if not reason]


def get_auto_lane_overview(project_dir, prs, issues, waiting=None):
    """(the PRs of get_prs_to_present, {number: reason} of the stuck auto lane PRs), from one
    status computation. The first holds the stuck PRs too, except those that wait: present lists
    every stuck PR as one line `stuck in the auto lane: <reason> (PR #n)`
    (get_auto_lane_stuck_lines) instead of presenting it, so 'waiting' never names one. A PR
    that waits for a bug is in 'waiting' only."""
    candidates, issue_labels = _candidates(prs, issues)
    status = get_auto_lane_status(project_dir, candidates, issue_labels)
    waiting = {} if waiting is None else waiting
    ready = _ready(project_dir, candidates, issues, [number for number, reason in status.items() if not reason], waiting)
    # A PR that waits for a bug is not stuck: it goes on when the bug closes.
    stuck = {number: reason for number, reason in status.items()
             if reason and not waiting.get(number, '').startswith(_BUG_REASON)}
    for number in stuck:
        waiting.pop(number, None)
    return ready, stuck


def get_auto_lane_stuck_lines(stuck):
    """One line per stuck PR of get_auto_lane_overview (a line, not a presentation)."""
    return ['stuck in the auto lane: {} (PR #{})'.format(reason, number) for number, reason in stuck.items()]


_BUG_REASON = 'bug #'


def _get_bug_reason(pr, issues):
    """'bug #n' when an issue of the PR waits for an open bug the runner linked to it
    (triage_rule.get_block_bugs) and not for the human, else ''."""
    by_number = {ps_compat.to_int(ps_compat.get_member(issue, 'number')): issue
                 for issue in ps_compat.as_list(issues) if issue}
    for number in pr_issue.get_pr_issue_numbers(pr):
        issue = by_number.get(number)
        if issue and 'needs:human' not in [name.lower() for name in ps_compat.label_names(issue)]:
            bugs = triage_rule.get_block_bugs(issue, by_number)
            if bugs:
                return _BUG_REASON + ', #'.join(str(bug) for bug in bugs)
    return ''


def get_waiting_reason(project_dir, pr, issues):
    """What keeps a PR from being presented ('the Claude cross-review', 'bug #n' or 'the security
    verdict'), else ''. 'issues' are the open issues, with number, labels and body.
    A tgma/issue-<n> PR with sensitive files needs a verdict stored for it
    and its current head, or still current for it (a 'not-needed' counts only while the
    sensitivity rules are those it was given under). The runner reviews no other branch, and none
    with the security agent off: such a PR is presented as usual, and Accept makes the human
    confirm its files (present_action.py).
    If the sensitive files cannot be told, it is presented too (its brief says the check
    failed). 'pr' needs number, headRefName, headRefOid, labels and what get_pr_issue_numbers
    reads."""
    if 'review:claude-pending' in [name.lower() for name in ps_compat.label_names(pr)]:
        return 'the Claude cross-review'
    bug = _get_bug_reason(pr, issues)
    if bug:
        return bug
    # The stored verdict comes first: it spares the sensitive check, and the session start is timed.
    branch = ps_compat.to_text(ps_compat.get_member(pr, 'headRefName'))
    if (not kit.ticket_branch_number(branch) or _has_security_verdict(project_dir, pr)
            or not sensitive_changes.test_security_agent(project_dir)):
        return ''
    try:
        changes = sensitive_changes.get_sensitive_changes(
            pr=ps_compat.to_int(ps_compat.get_member(pr, 'number')), project_dir=project_dir)
        files = [path for path in ps_compat.as_list(changes.get('Files')) if path]
    except Exception:
        return ''
    # A verdict of an older head may still count, which only the sensitive diff tells.
    if not files or _has_security_verdict(project_dir, pr, changes):
        return ''
    return 'the security verdict'


def _has_security_verdict(project_dir, pr, changes=None):
    """Whether a verdict of this PR at its head and for its generator declaration is stored
    (by issue). With its sensitive 'changes', one of an older head that still counts is enough
    (security_review.test_verdict_holds)."""
    head = ps_compat.to_text(ps_compat.get_member(pr, 'headRefOid'))
    number = ps_compat.to_int(ps_compat.get_member(pr, 'number'))
    declaration = generated_assets.get_declaration_hash(ps_compat.get_member(pr, 'body'))
    for issue in pr_issue.get_pr_issue_numbers(pr):
        try:
            if security_review.test_verdict_holds(security_review.read_stored(issue, project_dir), number, head,
                                                  declaration, changes, project_dir):
                return True
        except Exception:
            continue
    return False


def get_prs_to_present(project_dir, prs, issues, waiting=None):
    """The PRs that are the user's turn, as the present skill: not from a fork, without
    merge:when-green, a phase/* branch or a PR linked to an issue that is status:in-review
    (pr_issue.get_pr_issue_numbers), minus the PRs the runner acts on and those that
    wait (get_waiting_reason), which go into 'waiting' ({PR number: reason}) if it is given.
    'prs' need number, headRefName, baseRefName, createdAt, labels, isCrossRepository and what
    get_pr_issue_numbers reads; 'issues' are all the open ones, with number, labels (dicts with
    a name) and body."""
    candidates, issue_labels = _candidates(prs, issues)
    handled = get_auto_lane_handled_prs(project_dir, candidates, issue_labels)
    return _ready(project_dir, candidates, issues, handled, waiting)


def _ready(project_dir, candidates, issues, handled, waiting):
    """The candidates neither handled by the runner nor waiting (see get_prs_to_present)."""
    ready = []
    for pr in candidates:
        number = ps_compat.to_int(ps_compat.get_member(pr, 'number'))
        if number in handled:
            continue
        reason = get_waiting_reason(project_dir, pr, issues)
        if not reason:
            ready.append(pr)
        elif waiting is not None:
            waiting[number] = reason
    return ready


def get_candidate_prs(prs, issues):
    """The PRs that pass the candidate rules of get_prs_to_present, before the runner's own are removed."""
    return _candidates(prs, issues)[0]


def _candidates(prs, issues):
    """(the PRs that pass the candidate rules, the label names per issue number)."""
    issue_labels = {}
    for issue in ps_compat.as_list(issues):
        number = ps_compat.get_member(issue, 'number')
        if number is not None:
            issue_labels[ps_compat.to_int(number)] = ps_compat.label_names(issue)

    def candidate(pr):
        if (ps_compat.is_true(ps_compat.get_member(pr, 'isCrossRepository'))
                or 'merge:when-green' in [name.lower() for name in ps_compat.label_names(pr)]):
            return False
        if ps_compat.to_text(ps_compat.get_member(pr, 'headRefName')).lower().startswith('phase/'):
            return True
        return bool([number for number in pr_issue.get_pr_issue_numbers(pr)
                     if 'status:in-review' in [name.lower() for name in issue_labels.get(number, [])]])

    return [pr for pr in ps_compat.as_list(prs) if pr is not None and candidate(pr)], issue_labels
