"""The final review of a ticket PR (docs/runner.md, *Final review*): once the implementer run
is over, tgma:reviewer on opus judges the PR's final diff. A defect sends the ticket back for
an iteration, at most FINAL_REVIEW_MAX_SENDBACKS times per PR.

The stored verdict, .tgma/state/final/issue-<n>.json: 'issue', 'pr', 'head', 'verdict',
'rounds' (send-backs done), 'defects' and 'judgment' (lines of the review), 'note', 'report',
'updatedAt', and the marks 'answered' (mark_answered) and 'returned' (mark_no_change_return),
which the next stored verdict drops. The verdicts:
  'approve'  no defect
  'defects'  sent back to the implementer
  'stopped'  defects left, the human decides
  'none'     the review could not run, the human reviews
Only 'approve' for the PR head lets the PR merge in the auto lane.
"""
import accepted_merge
import backends
import block_triage
import cross_review
import generated_assets
import gh_lib
import kit
import ps_compat
import runner_environment
import runner_merge
import runner_native
import runner_queue
import runner_review
import runner_state
import runner_status
import runner_test_check
import runner_ticket_setup
import runner_update
import security_review
import sensitive_changes

import os
import re

FINAL_REVIEW_MAX_SENDBACKS = 2
_PR_FIELDS = 'number,headRefName,headRefOid,baseRefName,isCrossRepository,statusCheckRollup,labels,body,state'

# An untagged [must] of the reviewer counts as a defect.
_DEFECT = re.compile(r'^\s*(?:[-*]|\d+[.)])\s+[*_`]*\[(defect|must)\]', re.IGNORECASE)
_JUDGMENT = re.compile(r'^\s*(?:[-*]|\d+[.)])\s+[*_`]*\[human-judgment\]', re.IGNORECASE)
_REPEAT = re.compile(r'\[repeat\]', re.IGNORECASE)
# The file a defect starts with: '- [defect] `tools/a.py:12-14` (also line 20): ...'.
_DEFECT_FILE = re.compile(r'\[(?:defect|must)\][\s*_`]*(?:\[repeat\][\s*_`]*)?(?:\./)?([^\s`*:,()]+)', re.IGNORECASE)


def get_final_file(number=0):
    return os.path.join(runner_state.STATE_DIR, 'final', 'issue-{}.json'.format(number))


def read_final_verdict(number=0):
    """The stored verdict of the issue, or None if there is none that can be read."""
    try:
        doc = ps_compat.parse_json(ps_compat.read_all_text(get_final_file(number)))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def _save(doc):
    path = get_final_file(doc['issue'])
    os.makedirs(os.path.dirname(path), exist_ok=True)
    doc['updatedAt'] = runner_status.format_local_time()
    runner_status.write_atomic_file(path, kit.to_json(doc))


def test_own_check_failed(pr):
    """True if a check of the runner itself failed: its failure step handles the PR first."""
    rollup = ps_compat.as_list(runner_native.get_opt(pr, 'statusCheckRollup', None))
    own = [item for item in rollup
           if any(kit.is_check(runner_native.get_opt(item, 'context', ''), name) for name in ('test', 'scan'))]
    return gh_lib.checks_state(own) == 'failed'


def test_final_review_owed(number, pr):
    """True if a pass of the step, now or once the checks end, still reviews the head of this
    PR of an in-review issue."""
    previous = read_final_verdict(number)
    reviewed = (runner_native.get_opt(previous, 'pr', None) == runner_native.get_opt(pr, 'number', None)
                and runner_native.get_opt(previous, 'head', None) == runner_native.get_opt(pr, 'headRefOid', None))
    answered = bool(runner_native.get_opt(previous, 'answered', False))
    return (not reviewed or answered) and not test_own_check_failed(pr)


def get_final_remarks(report=''):
    """(defects, judgment), the tagged lines of the review, or None without a usable verdict:
    no VERDICT line, or changes requested with no defect found (it may be written untagged)."""
    verdict = runner_review.get_review_verdict(report)
    if not verdict:
        return None
    lines = [ps_compat.trim(line) for line in ps_compat.to_text(report).splitlines()]
    defects = [line for line in lines if _DEFECT.search(line)]
    judgment = [line for line in lines if _JUDGMENT.search(line)]
    if verdict['verdict'] != 'approve' and not defects:
        return None
    return defects, judgment


def _ci_lines(rollup):
    lines = []
    for item in ps_compat.as_list(rollup):
        # tgma/scan-size (a big diff or a deleted test) is for a person, never a defect.
        if not item or kit.is_check(runner_native.get_opt(item, 'context', ''), 'scan-size'):
            continue
        name = runner_native.get_opt(item, 'context', '') or runner_native.get_opt(item, 'name', '')
        state = (runner_native.get_opt(item, 'state', '') or runner_native.get_opt(item, 'conclusion', '')
                 or runner_native.get_opt(item, 'status', ''))
        lines.append('- {}: {}'.format(' '.join(ps_compat.to_text(name).split()), ps_compat.to_text(state)))
    return lines or ['- no check reported']


def _human_only_files(defects):
    """The toolchain files the defects start with, if every defect starts with one: the
    implementer may not edit them, so a send-back could fix nothing. Else an empty list."""
    protected = {file.lower() for file in block_triage.get_protected_toolchain_file(runner_state.PROJECT_DIR)}
    found = [_DEFECT_FILE.search(line) for line in defects]
    files = [match.group(1) if match else '' for match in found]
    return ps_compat.unique(files) if all(file.lower() in protected for file in files) else []


def _decide(number, pr, head, previous, remarks):
    """(verdict, send-backs done after it, why it stops) for the remarks of a review."""
    rounds = ps_compat.to_int(runner_native.get_opt(previous, 'rounds', 0))
    defects = remarks[0]
    if not defects:
        return 'approve', rounds, ''
    human_only = _human_only_files(defects)
    if human_only:
        return 'stopped', rounds, 'only you can change {}, a toolchain file'.format(', '.join(human_only))
    if rounds >= FINAL_REVIEW_MAX_SENDBACKS:
        return 'stopped', rounds, 'the limit of automatic send-backs is reached'
    # One answer per send-back: defects left after it are for the human.
    if runner_native.get_opt(previous, 'answered', False):
        return 'stopped', rounds, 'the implementer answered without a file change and the defects remain'
    before = ps_compat.as_list(runner_native.get_opt(previous, 'defects', []))
    if (runner_native.get_opt(previous, 'verdict', '') == 'defects' and len(defects) >= len(before)
            and all(_REPEAT.search(line) for line in defects)):
        return 'stopped', rounds, 'no progress: the defects of the previous round remain'
    # A blocking security verdict is a decision for the human: the issue stays in review.
    if security_review.test_security_verdict(number, pr, head, 'blocking'):
        return 'stopped', rounds, 'the security verdict is blocking'
    return 'defects', rounds + 1, ''


def _keep_out_of_auto_lane(number):
    runner_native.invoke_gh(['issue', 'edit', str(number), '--add-label', 'merge:present'])


def _stop_unchanged(number, pr, previous):
    """The issue is back in review on the head that was sent back: no progress."""
    note = 'no progress: the iteration changed nothing'
    _keep_out_of_auto_lane(number)
    runner_update.add_pr_comment(pr, (
        'tgma runner: final review of commit {}: **defects left**: {}. Run `/tgma:present {}` to decide.'
    ).format(previous['head'], note, pr))
    _save(dict(previous, verdict='stopped', note=note))
    runner_status.write_log('PR #{}: final review stopped: {}.'.format(pr, note))


def test_sent_back(number, pr, head):
    """True if the stored verdict is 'defects' for this PR head: an answer without a file
    change can follow."""
    previous = read_final_verdict(number)
    return (runner_native.get_opt(previous, 'verdict', '') == 'defects' and runner_native.get_opt(previous, 'pr', None) == pr
            and runner_native.get_opt(previous, 'head', None) == head)


def mark_answered(number):
    """The answer is on the PR: the next final step reviews the same head once more."""
    _save(dict(read_final_verdict(number), answered=True))


def test_no_change_return(number, pr, head):
    """True if the stored verdict approves this PR head and no run without a change was sent
    back to review on it yet (mark_no_change_return)."""
    previous = read_final_verdict(number)
    return (runner_native.get_opt(previous, 'verdict', '') == 'approve' and runner_native.get_opt(previous, 'pr', None) == pr
            and runner_native.get_opt(previous, 'head', None) == head
            and not ps_compat.is_true(runner_native.get_opt(previous, 'returned', False)))


def mark_no_change_return(number):
    """Once per head: the next verdict stored for the issue drops the mark."""
    _save(dict(read_final_verdict(number), returned=True))


def publish_final_review(number=0, pr=0, head='', run=None, previous=None, human_lane=False):
    """Posts the verdict on the PR and acts on it, then stores it: a failure stores nothing,
    so a later pass reviews again. human_lane: the human already chose the lane of this PR
    (merge:auto, or an accept kept over a base merge), which judgment remarks do not change.
    Returns the stored verdict."""
    run_report = ps_compat.to_text(runner_native.get_opt(run, 'report', ''))
    remarks = None
    if runner_native.get_opt(run, 'verdict', None):
        remarks = get_final_remarks(run_report)
    if remarks is None:
        note = ps_compat.to_text(runner_native.get_opt(run, 'failure', '')) or 'the review does not sort its remarks'
        verdict, rounds = 'none', ps_compat.to_int(runner_native.get_opt(previous, 'rounds', 0))
        remarks = [], []
    else:
        verdict, rounds, note = _decide(number, pr, head, previous, remarks)
    defects, judgment = remarks
    # A 'TYPE: mismatch' line keeps the PR out of the auto lane: the type check is stored.
    cross_review.save_cross_review_type(number, head, run)

    # What goes to GitHub is masked whole; the remarks are read from the raw report.
    published = block_triage.mask_published_text(run_report)
    report = ''
    if ps_compat.trim(published):
        report = '\n\n{}'.format(security_review.format_security_text(published))
    present = verdict in ('stopped', 'none')
    if verdict == 'approve':
        title = 'final review of commit {}: **approve**.'.format(head)
        # Judgment remarks leave the auto lane, so that the human sees them.
        present = bool(judgment) and not human_lane
        if present:
            title += ' Some remarks need your judgment: run `/tgma:present {}`.'.format(pr)
    elif verdict == 'defects':
        title = 'final review of commit {}: **defects** (round {}/{}; sending back to the implementer).'.format(
            head, rounds, FINAL_REVIEW_MAX_SENDBACKS)
    elif verdict == 'stopped':
        title = ('final review of commit {}: **defects left** after {} automatic send-back(s): {}. '
                 'Run `/tgma:present {}` to decide.').format(head, rounds, note, pr)
    else:
        title = ('the final review of commit {} could not run ({}), so this PR is kept out of the auto merge lane '
                 '(`merge:present`). Run `/tgma:present {}` to review it.').format(head, note, pr)
    # Before the comment and the save: a PR must never stay in the auto lane unreviewed.
    if present:
        _keep_out_of_auto_lane(number)
    # The report quotes the unreviewed diff: a marker in it must not count as the runner's own.
    runner_update.add_pr_comment(pr, 'tgma runner: {}{}'.format(title, report).replace('<!--', '<! --'))
    if verdict == 'defects':
        runner_native.remove_accept_label(pr)
        runner_native.set_issue_status(number, 'status:ready')
    _save({'issue': number, 'pr': pr, 'head': head, 'verdict': verdict, 'rounds': rounds, 'defects': defects,
           'judgment': judgment, 'note': note, 'report': runner_ticket_setup.get_excerpt(run_report, 20000)})
    return verdict


def _review_pr(pr, number, previous, human_lane):
    """One PR without a verdict for its head. Returns 'quota', 'stop' (no session can start
    now) or None."""
    get_opt = runner_native.get_opt
    pr_number = ps_compat.to_int(get_opt(pr, 'number', 0))
    head = ps_compat.to_text(get_opt(pr, 'headRefOid', ''))
    base = ps_compat.to_text(get_opt(pr, 'baseRefName', ''))
    # A merge of the base branch without a conflict leaves the reviewed diff as it was.
    if (get_opt(previous, 'verdict', '') in ('approve', 'stopped', 'none')
            and runner_merge.test_clean_merges_since(ps_compat.to_text(get_opt(previous, 'head', '')), base, head)):
        _save(dict(previous, head=head))
        return None
    floor = backends.get_role_floor('reviewer')
    if not _review_backend_configured(floor):
        run = {'verdict': None, 'report': '', 'failure': 'no backend at the floor of the review is configured'}
        publish_final_review(number, pr_number, head, run, previous, human_lane)
        return None
    role = runner_state.SLOT['role']
    if not runner_native.wait_gh_quota(role):
        return 'stop'
    backend = None
    if not runner_status.test_paused() and runner_environment.test_in_window():
        backend = backends.select_backend(floor)
    if not backend:
        runner_status.write_log('PR #{}: final review put off (outside the time window, you are using Claude, '
                                'or no top backend is free).'.format(pr_number))
        return 'stop'
    if not _fresh_candidate(pr, number):
        return None
    name = backend['name']
    runner_status.write_log('PR #{}: starting the final review on {}.'.format(pr_number, name))
    runner_status.set_agent_status(role, 'working', 'Final review of #{} (PR #{}) on {}'.format(number, pr_number, name))
    try:
        repeated = []
        if get_opt(previous, 'verdict', '') == 'defects':
            repeated = ps_compat.as_list(get_opt(previous, 'defects', []))
        ci = _ci_lines(get_opt(pr, 'statusCheckRollup', None))
        if runner_test_check.split_assets_pending(get_opt(pr, 'statusCheckRollup', None), head)[1]:
            ci.append('- tgma/test says "{}": the tests or the build fail (output in a `tgma runner:` comment of the PR), and '
                      'the runner tests again after the human\'s Accept, once it ran the declared generator. A failure that '
                      'only comes from the missing generated files is no defect; any other one is.'.format(
                          generated_assets.PENDING_STATUS))
        context = '## CI result\n\n{}\n\n## Defects of the previous final review\n\n{}\n'.format(
            '\n'.join(ci), '\n'.join(repeated) or 'None.')
        try:
            run = cross_review.invoke_cross_review_agent(number, pr_number, head, backend, base, final_context=context)
        except Exception as error:
            run = {'quota': False, 'verdict': None, 'report': '', 'failure': 'the run failed: {}'.format(error)}
        if run['quota']:
            runner_status.write_log('PR #{}: quota reached during the final review (backend {}).'.format(
                pr_number, backend['name']))
            return 'quota'
        current = _fresh_candidate(pr, number)
        if not current:
            runner_status.write_log('PR #{}: no longer ready for the final review, will check again later.'.format(pr_number))
            return None
        _, issue_labels, _ = current
        verdict = publish_final_review(number, pr_number, head, run, previous, _human_lane(number, pr_number, issue_labels))
        runner_status.write_log('PR #{}: final review {}.'.format(pr_number, verdict))
    finally:
        runner_status.set_agent_status(role, 'idle', 'Looking for a ticket or final review')
    return None


def _review_backend_configured(floor):
    return any(backend['kind'] != 'agy' and backend['rank'] >= backends.get_tier_rank(floor)
               for backend in backends.get_backends())


def _human_lane(number, pr_number, issue_labels):
    return bool(('merge:auto' in issue_labels and runner_merge.test_trusted_label(number, 'merge:auto'))
                or runner_merge.get_accepted_sensitive(pr_number)
                or accepted_merge.get_head(runner_state.PROJECT_DIR, number, pr_number))


def _candidate(pr, number, security_enabled):
    """Whether a final review can act on this head, and its previous verdict (if any)."""
    get_opt = runner_native.get_opt
    pr_number = ps_compat.to_int(get_opt(pr, 'number', 0))
    head = ps_compat.to_text(get_opt(pr, 'headRefOid', ''))
    previous = read_final_verdict(number)
    if get_opt(previous, 'pr', None) != pr_number:
        previous = None
    if get_opt(previous, 'head', None) == head:
        return get_opt(previous, 'verdict', '') == 'defects', previous
    labels = ps_compat.label_names(pr)
    # An accepted PR is decided; a pending cross-review may still send it back.
    if 'merge:when-green' in labels or cross_review.CROSS_REVIEW_LABEL in labels:
        return False, previous
    # The final review needs the CI result and the security step's decision. In particular,
    # the security step must not send the issue back while another lane reviews that head.
    rollup = ps_compat.as_list(get_opt(pr, 'statusCheckRollup', None))
    declaration = generated_assets.get_declaration_hash(get_opt(pr, 'body', ''))
    if declaration:
        # Its generator runs after Accept only: the review does not wait for that test.
        rollup = runner_test_check.split_assets_pending(rollup, head)[0]
    if gh_lib.checks_state(rollup) == 'pending' or test_own_check_failed(pr):
        return False, previous
    if security_enabled:
        security = security_review.read_stored(number)
        if (get_opt(security, 'verdict', '') not in ('not-needed', 'ok', 'blocking')
                or not security_review.test_verdict_holds(security, pr_number, head, declaration)):
            return False, previous
    return True, previous


def _fresh_candidate(pr, number):
    """Re-read both objects under the issue claim. The lists can lag, and a human can
    change or merge a PR even while a lane holds a claim."""
    get_opt = runner_native.get_opt
    current = runner_native.invoke_gh_json(['pr', 'view', str(get_opt(pr, 'number')), '--json', _PR_FIELDS])
    issue = runner_native.invoke_gh_json(['issue', 'view', str(number), '--json', 'state,labels'])
    labels = ps_compat.label_names(issue)
    if (not ps_compat.same_text(get_opt(current, 'state', ''), 'OPEN')
            or not ps_compat.same_text(get_opt(issue, 'state', ''), 'OPEN')
            or 'status:in-review' not in labels
            or get_opt(current, 'headRefOid', None) != get_opt(pr, 'headRefOid', None)
            or get_opt(current, 'headRefName', None) != get_opt(pr, 'headRefName', None)
            or not ps_compat.same_text(get_opt(current, 'baseRefName', ''), get_opt(pr, 'baseRefName', ''))
            or ps_compat.is_true(get_opt(current, 'isCrossRepository', False))):
        return None
    eligible, previous = _candidate(current, number, sensitive_changes.test_security_agent(runner_state.PROJECT_DIR))
    return (current, labels, previous) if eligible else None


def get_final_candidates():
    """Unclaimed ticket PRs that are ready for a final review now. A claim and a fresh
    read are still required before doing any work on one of these candidates."""
    get_opt = runner_native.get_opt
    try:
        prs = ps_compat.as_list(runner_native.invoke_gh_json(
            ['pr', 'list', '--state', 'open', '--limit', kit.GH_LIST_LIMIT, '--json', _PR_FIELDS]))
        prs = [pr for pr in prs if ps_compat.is_true(pr) and not ps_compat.is_true(get_opt(pr, 'isCrossRepository', None))
               and runner_merge.get_issue_number_from_branch(get_opt(pr, 'headRefName', '')) > 0]
        if not prs:
            return []
        issues = ps_compat.as_list(runner_native.invoke_gh_json(
            ['issue', 'list', '--state', 'open', '--label', 'status:in-review', '--limit', kit.GH_LIST_LIMIT, '--json', 'number']))
        in_review = {ps_compat.to_int(get_opt(issue, 'number', None)) for issue in issues}
        security_enabled = sensitive_changes.test_security_agent(runner_state.PROJECT_DIR)
        candidates = []
        for pr in prs:
            number = runner_merge.get_issue_number_from_branch(get_opt(pr, 'headRefName', ''))
            if number in in_review and not runner_queue.test_issue_claimed(number, quiet=True) and _candidate(pr, number, security_enabled)[0]:
                candidates.append((pr, number))
        return candidates
    except Exception as error:
        runner_status.write_log('Warning: could not list the PRs for the final review: {}'.format(error))
        return []


def test_final_review_ready():
    """True if a stopped implementer lane could take a final review now."""
    if not get_final_candidates():
        return False
    floor = backends.get_role_floor('reviewer')
    return not _review_backend_configured(floor) or bool(backends.select_backend(floor))


def invoke_final_step(max_reviews=0):
    """Take eligible final reviews on this implementer slot, one at a time. The claim is
    shared with implementation and merge/update steps. With max_reviews, return 'worked'
    after that many completed attempts, 'quota' if the backend quota was reached, else None.
    With no limit, preserve the catch-up pass over every eligible PR."""
    get_opt = runner_native.get_opt
    if runner_status.test_paused() or not runner_environment.test_in_window():
        return None
    completed = 0
    for pr, number in get_final_candidates():
        if runner_status.test_paused() or not runner_environment.test_in_window():
            break
        pr_number = ps_compat.to_int(get_opt(pr, 'number', 0))
        if runner_state.DRY_RUN:
            runner_status.write_log('Dry run: would give PR #{} (#{}) its final review.'.format(pr_number, number))
            continue
        try:
            claimed = runner_queue.new_issue_claim(number, floor=backends.get_role_floor('reviewer'),
                                                   base=get_opt(pr, 'baseRefName', ''), kind='final-review')
        except OSError as error:
            runner_status.write_log('Warning: PR #{}: could not claim the issue for final review: {}'.format(pr_number, error))
            continue
        if not claimed:
            continue
        try:
            fresh = _fresh_candidate(pr, number)
            if not fresh:
                continue
            current, issue_labels, previous = fresh
            # The same head is reviewed again only after an answer without a file change.
            if (get_opt(previous, 'head', None) == get_opt(current, 'headRefOid', None)
                    and not get_opt(previous, 'answered', False)):
                _stop_unchanged(number, pr_number, previous)
            else:
                outcome = _review_pr(current, number, previous, _human_lane(number, pr_number, issue_labels))
                if outcome == 'quota':
                    return 'quota'
                if outcome == 'stop':
                    break
            completed += 1
        except Exception as error:
            runner_status.write_log('Warning: PR #{}: final review failed, a later start tries again: {}'.format(pr_number, error))
        finally:
            runner_queue.remove_issue_claim(number)
        if max_reviews and completed >= max_reviews:
            break
    return 'worked' if max_reviews and completed else None
