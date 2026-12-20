"""The final review of a ticket PR (docs/runner.md, *Final review*): once the implementer run
is over, tgma:reviewer on opus judges the PR's final diff. A defect sends the ticket back for
an iteration, at most FINAL_REVIEW_MAX_SENDBACKS times per PR.

The stored verdict, .tgma/state/final/issue-<n>.json: 'issue', 'pr', 'head', 'verdict',
'rounds' (send-backs done), 'defects' and 'judgment' (lines of the review), 'note', 'report',
'updatedAt'. The verdicts:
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
import gh_lib
import kit
import ps_compat
import runner_environment
import runner_merge
import runner_native
import runner_review
import runner_state
import runner_status
import runner_ticket_setup
import runner_update
import security_review

import os
import re

FINAL_REVIEW_MAX_SENDBACKS = 2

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


def _own_check_failed(pr):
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
    return not reviewed and not _own_check_failed(pr)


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
    # A 'TYPE: mismatch' line keeps the PR out of the auto lane, as after a cross-review.
    cross_review.save_cross_review_type(number, head, run)

    report = ''
    if ps_compat.trim(run_report):
        report = '\n\n{}'.format(security_review.format_security_text(run_report))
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
    if not any(backend['kind'] != 'agy' and backend['rank'] >= backends.get_tier_rank(floor)
               for backend in backends.get_backends()):
        run = {'verdict': None, 'report': '', 'failure': 'no backend at the floor of the review is configured'}
        publish_final_review(number, pr_number, head, run, previous, human_lane)
        return None
    if not runner_native.wait_gh_quota('reviewer'):
        return 'stop'
    backend = None
    if runner_environment.test_in_window():
        backend = backends.select_backend(floor)
    if not backend:
        runner_status.write_log('PR #{}: final review put off (outside the time window, you are using Claude, '
                                'or no top backend is free).'.format(pr_number))
        return 'stop'
    name = backend['name']
    runner_status.write_log('PR #{}: starting the final review on {}.'.format(pr_number, name))
    runner_status.set_agent_status('reviewer', 'working', 'Final review of #{} (PR #{}) on {}'.format(number, pr_number, name))
    try:
        repeated = []
        if get_opt(previous, 'verdict', '') == 'defects':
            repeated = ps_compat.as_list(get_opt(previous, 'defects', []))
        context = '## CI result\n\n{}\n\n## Defects of the previous final review\n\n{}\n'.format(
            '\n'.join(_ci_lines(get_opt(pr, 'statusCheckRollup', None))), '\n'.join(repeated) or 'None.')
        try:
            run = cross_review.invoke_cross_review_agent(number, pr_number, head, backend, base, final_context=context)
        except Exception as error:
            run = {'quota': False, 'verdict': None, 'report': '', 'failure': 'the run failed: {}'.format(error)}
        if run['quota']:
            runner_status.write_log('PR #{}: quota reached during the final review.'.format(pr_number))
            return 'quota'
        view = runner_native.invoke_gh_json(['pr', 'view', str(pr_number), '--json', 'headRefOid'])
        if get_opt(view, 'headRefOid', None) != head:
            runner_status.write_log('PR #{}: head moved during the final review, will review again later.'.format(pr_number))
            return None
        verdict = publish_final_review(number, pr_number, head, run, previous, human_lane)
        runner_status.write_log('PR #{}: final review {}.'.format(pr_number, verdict))
    finally:
        runner_status.set_agent_status('reviewer', 'idle', 'Waiting for PRs to review')
    return None


def invoke_final_step():
    """Gives the open PRs of in-review issues whose head has no final verdict yet that
    verdict, once their checks ended and any cross-review approved. Returns 'quota' if the
    quota is reached, else None. A failure only warns."""
    get_opt = runner_native.get_opt
    try:
        prs = ps_compat.as_list(runner_native.invoke_gh_json(
            ['pr', 'list', '--state', 'open', '--limit', kit.GH_LIST_LIMIT, '--json',
             'number,headRefName,headRefOid,baseRefName,isCrossRepository,statusCheckRollup,labels']))
        prs = [pr for pr in prs if ps_compat.is_true(pr) and not ps_compat.is_true(get_opt(pr, 'isCrossRepository', None))
               and runner_merge.get_issue_number_from_branch(get_opt(pr, 'headRefName', '')) > 0]
        if not prs:
            return None
        issues = ps_compat.as_list(runner_native.invoke_gh_json(
            ['issue', 'list', '--state', 'open', '--label', 'status:in-review', '--limit', kit.GH_LIST_LIMIT, '--json', 'number,labels']))
        in_review = {ps_compat.to_int(get_opt(issue, 'number', None)):
                     [get_opt(label, 'name', '') for label in ps_compat.as_list(get_opt(issue, 'labels', None))]
                     for issue in issues}
    except Exception as error:
        runner_status.write_log('Warning: could not list the PRs for the final review: {}'.format(error))
        return None
    for pr in prs:
        if runner_status.test_paused():
            return None
        number = runner_merge.get_issue_number_from_branch(get_opt(pr, 'headRefName', ''))
        if number not in in_review:
            continue
        pr_number = ps_compat.to_int(get_opt(pr, 'number', 0))
        head = ps_compat.to_text(get_opt(pr, 'headRefOid', ''))
        previous = read_final_verdict(number)
        if get_opt(previous, 'pr', None) != pr_number:
            previous = None
        if get_opt(previous, 'head', None) == head:
            if get_opt(previous, 'verdict', '') == 'defects' and not runner_state.DRY_RUN:
                try:
                    _stop_unchanged(number, pr_number, previous)
                except Exception as error:
                    runner_status.write_log('Warning: PR #{}: could not stop the final review: {}'.format(pr_number, error))
            continue
        labels = [get_opt(label, 'name', '') for label in ps_compat.as_list(get_opt(pr, 'labels', None))]
        # An accepted PR is decided; a pending cross-review may still send it back.
        if 'merge:when-green' in labels or cross_review.CROSS_REVIEW_LABEL in labels:
            continue
        # The review judges the CI result. A failure of the runner's own checks is for its
        # failure step, which knows a red base branch or a load timeout.
        rollup = ps_compat.as_list(get_opt(pr, 'statusCheckRollup', None))
        if gh_lib.checks_state(rollup) == 'pending' or _own_check_failed(pr):
            continue
        if runner_state.DRY_RUN:
            runner_status.write_log('Dry run: would give PR #{} (#{}) its final review.'.format(pr_number, number))
            continue
        try:
            human_lane = bool(('merge:auto' in in_review[number] and runner_merge.test_trusted_label(number, 'merge:auto'))
                              or runner_merge.get_accepted_sensitive(pr_number)
                              or accepted_merge.get_head(runner_state.PROJECT_DIR, number, pr_number))
            outcome = _review_pr(pr, number, previous, human_lane)
        except Exception as error:
            runner_status.write_log('Warning: PR #{}: final review failed, a later start tries again: {}'.format(pr_number, error))
            continue
        if outcome:
            return 'quota' if outcome == 'quota' else None
    return None
