"""Module of the runner: the merge step of accepted PRs, the health step, and the auto merge
lane.

The runner's variables come from runner_state, and the functions of the other runner files
are called in their module. MERGED, AUTO_MERGED and AUTO_MERGE_MAX_CONFLICTS belong to this
file.
"""
import json
import os
import re

import accepted_merge
import auto_lane_filter
import block_triage
import branch_cleanup
import cross_review
import final_review
import generated_assets
import gh_cache
import gh_lib
import kit
import merge_log
import merge_method
import ps_compat
import runner_generate
import runner_native
import runner_queue
import runner_state
import runner_status
import runner_test_check
import runner_update
import security_review
import sensitive_changes
import toolchain_files
import triage_rule

# The PRs that the last invoke_merge_step and invoke_auto_merge_step merged.
MERGED = 0
AUTO_MERGED = 0

# The merges of one accepted PR tried in a merge step while GitHub answers that its base moved.
MERGE_TRIES = 3


def _opt(obj, name, default=None):
    """Get-Opt of the runner: the value of a key, or 'default' when 'obj' is no JSON
    object, has no such key or holds null there."""
    value = obj.get(name) if isinstance(obj, dict) else None
    return default if value is None else value


def _list(value):
    """PowerShell's @(): nothing gives an empty list, one item a list of one."""
    if value is None:
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


def _has_label(pr, name):
    return ps_compat.has_text([str(_opt(label, 'name', '')) for label in _list(_opt(pr, 'labels'))], name)


def _read_json(path):
    """[IO.File]::ReadAllText | ConvertFrom-Json: raises when the file cannot be read or
    parsed; an empty file gives None."""
    text = kit.read_text(path)
    if text is None:
        raise kit.KitError('Could not read {}.'.format(path))
    return json.loads(text) if text.strip() else None


# ---------------------------------------------------------------- merge accepted PRs

def get_issue_number_from_branch(branch):
    return kit.ticket_branch_number(branch) or 0


def stop_auto_merge(pr, reason, human_reason=''):
    """human_reason: a cause the runner knows only you can fix, instead of a classification."""
    # REST, not 'gh pr edit': gh 2.46 reads Projects (classic) there, which GitHub rejects.
    runner_native.invoke_gh(['api', '-X', 'DELETE', 'repos/{{owner}}/{{repo}}/issues/{}/labels/merge%3Awhen-green'.format(pr['number'])],
              allow_fail=True)
    file = os.path.join(runner_state.STATE_DIR, 'pr-comment-{}.md'.format(pr['number']))
    runner_status.write_utf8_file(file, 'tgma runner: {} Fix it, then accept the PR again.'.format(reason))
    runner_native.invoke_gh(['pr', 'comment', str(pr['number']), '--body-file', file])
    os.remove(file)
    issue_number = get_issue_number_from_branch(_opt(pr, 'headRefName'))
    if issue_number > 0:
        runner_native.set_issue_status(issue_number, 'status:blocked')
        forced = 'human' if human_reason else ''
        block_triage.invoke_block_triage('runner', issue_number,
                            'The accepted PR #{} was not merged: {}'.format(pr['number'], reason), None, forced, human_reason)


def send_back_failed_checks(pr, output):
    """An accepted PR whose checks failed after acceptance goes back to the implementer, as
    for any failed tgma/test: merge:when-green goes, the issue returns to status:ready with
    the failure output, and nobody is blocked or classified. The acceptance records stay, so
    the fixed PR merges without a new presentation while its sensitive changes are the
    accepted ones (get_auto_merge_blocker), unless it changes a toolchain file: that fix is
    presented again (test_toolchain_confirmed)."""
    runner_native.invoke_gh(['api', '-X', 'DELETE', 'repos/{{owner}}/{{repo}}/issues/{}/labels/merge%3Awhen-green'.format(pr['number'])],
              allow_fail=True)
    # The iteration removes the label too: this mark tells a send-back (the accept stays) from a
    # label removed by hand (test_toolchain_confirmed).
    try:
        record = get_accepted_sensitive(pr['number'])
        if record:
            record['sentBack'] = True
            runner_status.write_utf8_file(os.path.join(runner_state.STATE_DIR, 'accepted-sensitive', 'pr-{}.json'.format(pr['number'])),
                                          kit.to_json(record, None))
    except Exception as error:
        runner_status.write_log('PR #{}: could not mark the send-back on its accept record: {}'.format(pr['number'], error))
    try:
        runner_update.add_pr_comment(pr['number'], (
            'tgma runner: a check (CI or tgma/test) failed after acceptance: {}. Back to `status:ready`: the next run must make '
            'it pass. Your acceptance stays on record.').format(output))
    except Exception as error:
        runner_status.write_log('PR #{}: could not comment: {}'.format(pr['number'], error))
    issue_number = get_issue_number_from_branch(_opt(pr, 'headRefName'))
    if issue_number > 0:
        runner_native.set_issue_status(issue_number, 'status:ready')


def stop_sensitive_merge(pr, files, deleted_tests):
    """Sends back a PR with sensitive changes or deleted test files the human did not confirm.
    The issue stays in review, so that the present skill picks the PR up again."""
    runner_native.invoke_gh(['api', '-X', 'DELETE', 'repos/{{owner}}/{{repo}}/issues/{}/labels/merge%3Awhen-green'.format(pr['number'])],
              allow_fail=True)
    file = os.path.join(runner_state.STATE_DIR, 'pr-comment-{}.md'.format(pr['number']))
    parts = []
    for title, names in (('This PR changes what runs on your PC', files), ('This PR deletes test files', deleted_tests)):
        if names:
            parts.append(title + ':\n\n' + '\n'.join('- `{}`'.format(sensitive_changes.safe_file_name(name)) for name in names))
    runner_status.write_utf8_file(file, 'tgma runner: not merged. Run /tgma:present to review and accept these changes.\n\n'
                          + '\n\n'.join(parts))
    runner_native.invoke_gh(['pr', 'comment', str(pr['number']), '--body-file', file])
    os.remove(file)


def clean_merged_branch(number, pr, head):
    """Deletes the head branch of the PR just merged at 'head', on origin and locally, or
    records what is left for the sweep's retry (branch_cleanup.py). Never raises."""
    branch_cleanup.clean_branch(runner_state.PROJECT_DIR, number, str(_opt(pr, 'headRefName', '')), str(head or ''),
                                lambda issue: runner_queue.test_issue_claimed(issue, quiet=True), runner_status.write_log)


def close_merged_issue(pr):
    """GitHub closes an issue through 'Closes #n' only on a merge into the default branch.
    So the issue of a PR merged into another branch (a prototype, or a baseBranch that is not
    the default one) is closed here, which lets the tickets that depend on it start, and its
    status:* labels go. A failure only warns. True when the issue was closed here."""
    base = str(_opt(pr, 'baseRefName', ''))
    number = get_issue_number_from_branch(_opt(pr, 'headRefName'))
    if number <= 0:
        return False
    if not base.lower().startswith('proto/'):
        res = runner_native.invoke_gh(['repo', 'view', '--json', 'defaultBranchRef', '--jq', '.defaultBranchRef.name'],
                                      allow_fail=True)
        default = res.out.strip()
        if res.code != 0 or not default:
            runner_status.write_log('Warning: could not read the default branch: issue #{} may stay open after its '
                                    'merge into {}: {}'.format(number, base, res.err))
            return False
        if default.lower() == base.lower():
            return False
    res = runner_native.invoke_gh(['issue', 'close', str(number), '--reason', 'completed', '--comment',
                     'tgma runner: merged into `{}` by PR #{}.'.format(base, pr['number'])], allow_fail=True)
    if res.code != 0:
        runner_status.write_log('Warning: could not close issue #{} after its merge into {}: {}'.format(number, base, res.err))
        return False
    try:
        status = [name for name in (str(_opt(label, 'name', '')) for label in _list(_opt(runner_queue.get_issue_data(number), 'labels')))
                  if name.lower().startswith('status:')]
        if status:
            res = runner_native.invoke_gh(['issue', 'edit', str(number), '--remove-label', ','.join(status)], allow_fail=True)
            if res.code != 0:
                raise kit.KitError(res.err)
    except Exception as error:
        runner_status.write_log('Warning: could not remove the status labels of issue #{}: {}'.format(number, error))
    return True


def get_failed_output(head):
    """The description of each failed status of 'head' (the rollup of 'gh pr view' has none),
    for the implementer. A failure to read them gives a generic text."""
    try:
        statuses = runner_native.invoke_gh_list('repos/{{owner}}/{{repo}}/commits/{}/statuses'.format(head))
    except Exception:
        statuses = []
    seen, lines = set(), []
    # The newest status of each context comes first.
    for status in _list(statuses):
        context = str(_opt(status, 'context', ''))
        if context in seen:
            continue
        seen.add(context)
        if str(_opt(status, 'state', '')).lower() in ('failure', 'error'):
            lines.append('{}: {}'.format(context, block_triage.format_safe_reason(str(_opt(status, 'description', 'no description')))))
    return '; '.join(lines) or 'see the checks of the PR'


def get_runner_merge_method(pr, head):
    """'--merge' for a base-branch merge into proto/*, else '--squash' (merge_method.py)."""
    return merge_method.get_pr_merge_method(runner_state.PROJECT_DIR, str(_opt(pr, 'baseRefName', '')),
                                            _opt(runner_state.CONFIG, 'baseBranch', 'main'), head)


def test_accepted_head(pr, base, head):
    """True if 'head' is the head the human accepted (.tgma/state/accepted/pr-<n>.json,
    written by the present action), or adds only clean merges of origin/<base> on top of
    it. No record means not accepted. Raises when git cannot tell."""
    file = os.path.join(runner_state.STATE_DIR, 'accepted', 'pr-{}.json'.format(pr))
    if not os.path.exists(file):
        return False
    return test_clean_merges_since(str(_opt(_read_json(file), 'head', '')), base, head)


def test_fixed_after_accept(pr, issue, head):
    """True for a PR that has sensitive changes whose diff is still the accepted one, with
    commits after the accept (a fix sent back by send_back_failed_checks) that the final review
    approved on exactly 'head'. The tests still run on its current head before it merges."""
    record = get_accepted_sensitive(pr)
    final = final_review.read_final_verdict(issue)
    if (not record or str(_opt(final, 'verdict', '')) != 'approve' or str(_opt(final, 'pr', '')) != str(pr)
            or str(_opt(final, 'head', '')) != str(head)):
        return False
    changes = get_auto_merge_changes(pr, plain=True)
    return test_accepted_sensitive(changes, record)


def test_clean_merges_since(accepted, base, head):
    """True if 'head' is 'accepted', or adds only clean merges of origin/<base> on top of
    it: each commit since is a merge of a base commit whose tree is exactly what git merges
    by itself. Raises when git cannot tell."""
    if accepted == head:
        return True
    runner_native.invoke_git(['fetch', '--quiet', 'origin', '--prune'])
    return runner_native.test_only_clean_merges(accepted, base, head)


def test_red_base(pr, number, base):
    """True when the base branch fails its own tests: no PR merges into it, but the one of the
    red-base issue. Tests the base branch first if it moved since (a merge by hand)."""
    if str(base).lower() != str(_opt(runner_state.CONFIG, 'baseBranch', 'main')).lower():
        return False
    runner_test_check.check_base()
    if not runner_test_check.test_merge_stopped(number, base):
        return False
    runner_status.write_skip_log('pr-{}'.format(pr['number']), 'PR #{}: not merged automatically: the base branch fails its own tests.'.format(
        pr['number']))
    return True


def invoke_merge_step(only=None):
    """Merges the accepted PRs, oldest first, as a train: one whose tests did not run on the
    current base gets the base merged in and is tested again, then merges in the same step,
    so that each merge does not leave every other accepted PR for a later pass. Returns the
    number of PRs it merged, or None while a single drained accept waits for CI."""
    global MERGED
    MERGED = 0
    prs = _list(runner_native.invoke_gh_json(['pr', 'list', '--state', 'open', '--label', 'merge:when-green', '--limit',
                                kit.GH_LIST_LIMIT, '--json', 'number,headRefName,baseRefName,labels']))
    waits = runner_native.GH_WAITS
    for pr in sorted(prs, key=lambda item: item['number']):
        if only is not None and str(pr['number']) != str(only):
            continue
        outcome = merge_accepted_pr(pr, waits)
        updated, tries = False, 1
        while (outcome == 'updated' and not updated) or (outcome == 'base-moved' and tries < MERGE_TRIES):
            if outcome == 'updated':
                updated = True
            else:
                tries += 1
            # Read again: the update puts merge:when-green back only on a green new head.
            pr = runner_native.invoke_gh_json(['pr', 'view', str(pr['number']), '--json',
                                               'number,headRefName,baseRefName,labels,state'])
            if _opt(pr, 'state') != 'OPEN' or not _has_label(pr, 'merge:when-green'):
                break
            outcome = merge_accepted_pr(pr, waits, updated)
        if only is not None and outcome == 'waiting':
            return None  # The drained pass must read the checks again.
        if outcome == 'merged':
            MERGED += 1
        elif outcome == 'stop':
            break
    runner_status.set_merge_status('idle', 'Looking for a ticket or final review')
    return MERGED


def update_behind_pr(pr, base, head, updated):
    """'' when 'head' holds the current base commit. Else merges the base into the PR and tests
    it (the update step), and returns the outcome for merge_accepted_pr: 'updated', or 'skipped'
    when that failed or 'updated' says it was already done in this step."""
    number = pr['number']
    if runner_native.invoke_git(['fetch', '--quiet', 'origin', '--prune'], allow_fail=True).code != 0:
        runner_status.write_log('PR #{}: could not fetch origin, not merging.'.format(number))
        return 'skipped'
    holds_base = runner_native.invoke_git(['merge-base', '--is-ancestor', 'origin/{}'.format(base), head], allow_fail=True)
    if holds_base.code == 0:
        return ''
    if holds_base.code > 1:
        runner_status.write_log('PR #{}: could not compare its head with origin/{}, not merging.'.format(number, base))
        return 'skipped'
    if updated:
        # The base moved again during the test (a merge by the present skill or by hand).
        runner_status.write_skip_log('pr-{}'.format(number), 'PR #{}: the base moved during its test, will merge later.'.format(number))
        return 'skipped'
    runner_status.write_log('PR #{}: its tests did not run on the current {}: merging it in and testing again.'.format(number, base))
    try:
        runner_update.update_review_pr(pr, base)
    except Exception as error:
        runner_status.write_log('Warning: could not update PR #{} with origin/{}: {}'.format(number, base, error))
        return 'skipped'
    return 'updated'


def merge_accepted_pr(pr, waits, updated=False):
    number = get_issue_number_from_branch(_opt(pr, 'headRefName'))
    with runner_queue.claim_issue_work(number, base=_opt(pr, 'baseRefName', '')) as claimed:
        if not claimed:
            runner_status.write_skip_log('pr-{}'.format(pr['number']), 'PR #{}: a run still works on its issue, will merge later.'.format(pr['number']))
            return 'skipped'
        return _merge_accepted_pr(pr, waits, updated)


def _merge_accepted_pr(pr, waits, updated=False):
    """One accepted PR of invoke_merge_step: 'merged', 'updated' (the base was merged into it or
    its declared assets were generated, and it was tested: the caller reads it again),
    'base-moved' (GitHub refused the merge for that alone: the caller tries again, with every
    check), 'stop' (the step ends: a GitHub rate limit) or 'skipped'.
    'updated' is True for a look after an update, which never updates it again."""
    number = pr['number']
    key = 'pr-{}'.format(number)
    # Accepted before the Claude cross-review: it merges once that review approves.
    if _has_label(pr, cross_review.CROSS_REVIEW_LABEL):
        runner_status.write_skip_log(key, 'PR #{}: waiting for the Claude cross-review, will merge later.'.format(number))
        return 'skipped'
    if runner_queue.test_issue_claimed(get_issue_number_from_branch(_opt(pr, 'headRefName')), quiet=True):
        runner_status.write_skip_log(key, 'PR #{}: a run still works on its issue, will merge later.'.format(number))
        return 'skipped'
    view = runner_native.invoke_gh_json(['pr', 'view', str(number), '--json', 'statusCheckRollup,headRefOid,author,state,labels'])
    if _opt(view, 'state') != 'OPEN' or not _has_label(view, 'merge:when-green') or _has_label(view, cross_review.CROSS_REVIEW_LABEL):
        return 'skipped'
    head = _opt(view, 'headRefOid')
    base = _opt(pr, 'baseRefName')
    try:
        covered = (test_accepted_head(number, base, head)
                   or test_fixed_after_accept(number, get_issue_number_from_branch(_opt(pr, 'headRefName')), head))
    except Exception as error:
        runner_status.write_log('PR #{}: could not compare its head with the accepted one, not merging: {}'.format(number, error))
        return 'skipped'
    if not covered:
        runner_status.write_log('PR #{}: its head is not the accepted one, not merging.'.format(number))
        runner_status.write_skip_log(key, '')
        if not runner_state.DRY_RUN:
            runner_native.remove_accept_label(number)
            try:
                runner_update.add_pr_comment(number, 'tgma runner: not merged, because the head {} is not the one you accepted. '
                               'Run /tgma:present to review and accept it.'.format(head))
            except Exception as error:
                runner_status.write_log('PR #{}: could not comment: {}'.format(number, error))
        return 'skipped'
    # A tgma/test that waits for the generated assets does not hold back the generator below.
    settled, assets_pending = runner_test_check.split_assets_pending(_opt(view, 'statusCheckRollup'), head)
    state = gh_lib.checks_state(settled)
    try:
        changes = sensitive_changes.get_sensitive_changes(pr=number, project_dir=runner_state.PROJECT_DIR)
    except Exception as error:
        runner_status.write_log('PR #{}: could not check sensitive paths, not merging: {}'.format(number, error))
        return 'skipped'
    # A GitHub rate limit wait since the list: its labels and checks are old. The next pass
    # reads them again.
    if runner_native.GH_WAITS != waits:
        return 'stop'
    if _opt(changes, 'Head') != head:
        runner_status.write_skip_log(key, 'PR #{}: head moved, will check again later.'.format(number))
        return 'skipped'
    # A refused generator block: the label stays, the PR merges once the block is fixed.
    refused = _opt(_opt(changes, 'Generator', None), 'Error', '')
    if refused:
        runner_status.write_skip_log(key, 'PR #{}: its Generated assets block is refused, not merging.'.format(number))
        if not runner_state.DRY_RUN:
            security_review.report_generator_error(number, refused)
        return 'skipped'
    # Sensitive changes and deleted tests merge only if they are the ones the human confirmed at
    # accept: the same files with the same diff hash, and exactly the same deleted tests (a head
    # behind the base is merged here, after its test).
    files = _list(_opt(changes, 'Files'))
    deleted = [name for name in _list(_opt(changes, 'DeletedTests')) if name]
    confirmed = True
    if files or deleted:
        record = get_accepted_sensitive(number)
        confirmed = bool(record) and test_accepted_deletions(changes, record) and (
            test_accepted_sensitive(changes, record) or test_sensitive_rebased(number, files, record, base, head))
    if not confirmed:
        runner_status.write_log('PR #{}: changes sensitive paths or deletes tests, not merging: {}'.format(
            number, ', '.join(files + deleted)))
        runner_status.write_skip_log(key, '')
        if not runner_state.DRY_RUN:
            stop_sensitive_merge(pr, files, deleted)
        return 'skipped'
    # Accepted before its checks started: they come first.
    try:
        accepted = os.path.join(runner_state.STATE_DIR, 'accepted', 'pr-{}.json'.format(number))
        unstarted = merge_method.get_unstarted_check(
            runner_state.PROJECT_DIR, runner_state.CONFIG, dict(view, baseRefName=base),
            os.path.getmtime(accepted) if os.path.exists(accepted) else 0)
    except Exception as error:
        runner_status.write_log('PR #{}: could not tell which checks it waits for, not merging: {}'.format(number, error))
        return 'skipped'
    # The toolchain marker of a confirmed PR (a head the runner did not update) is no test result:
    # invoke_pr_check_step runs the tests, and a later pass reads their tgma/test. That step gives
    # an unconfirmed head no status at all.
    rollup = _list(_opt(view, 'statusCheckRollup'))
    untested = unstarted == 'tgma/test' and bool(_list(_opt(changes, 'Toolchain')))
    if untested or (state == 'failed' and files and gh_lib.checks_state(
            [item for item in rollup if not toolchain_files.is_failed_test(item)]) != 'failed'):
        try:
            marker = untested or get_toolchain_marker(head)
            tested = bool(marker) and test_toolchain_confirmed(number, base, head)
        except Exception as error:
            runner_status.write_log('PR #{}: could not check its confirmed toolchain, not merging: {}'.format(number, error))
            return 'skipped'
        if tested:
            runner_status.write_skip_log(key, 'PR #{}: waiting for the tests with the confirmed toolchain.'.format(number))
            return 'skipped'
        if marker:
            # The runner will not test this head: it comes back to the human instead of waiting.
            runner_status.write_log('PR #{}: its toolchain files may not run, not merging.'.format(number))
            runner_status.write_skip_log(key, '')
            violations = [str(text) for text in _list(_opt(changes, 'Violations')) if text]
            if not runner_state.DRY_RUN:
                if violations:
                    stop_auto_merge(pr, 'the stub rule is violated ({}), so this PR was not tested or merged.'.format(
                        '; '.join(violations)))
                else:
                    stop_sensitive_merge(pr, files, deleted)
            return 'skipped'
    if runner_state.DRAIN_ACCEPT and (state == 'pending' or unstarted):
        # Update even when the old head never received its checks. The next
        # read still enforces the accepted head, review and all check gates.
        outcome = update_behind_pr(pr, base, head, updated)
        if outcome:
            return outcome
        if any(kit.is_check(_opt(item, 'context', ''), 'test') for item in rollup):
            statuses = runner_native.invoke_gh_list('repos/{owner}/{repo}/commits/' + head + '/statuses')
            latest = next((item for item in statuses if kit.is_check(_opt(item, 'context', ''), 'test')), {})
            if _opt(latest, 'description') == runner_test_check.SCAFFOLD_WAIT:
                return 'skipped'
        return 'waiting'
    if state == 'pending':
        runner_status.write_skip_log(key, 'PR #{}: checks pending, will merge later.'.format(number))
        return 'skipped'
    if unstarted:
        runner_status.write_skip_log(key, 'PR #{}: its checks have not run yet ({}), will merge later.'.format(number, unstarted))
        return 'skipped'
    # Nothing makes it wait any more.
    runner_status.write_skip_log(key, '')
    if runner_state.DRY_RUN:
        runner_status.write_log('Dry run: PR #{} checks are {}.'.format(number, state))
        return 'skipped'
    if state == 'failed':
        runner_status.write_log('PR #{}: checks failed, not merging.'.format(number))
        why = 'a check (CI or tgma/test) failed after acceptance'
        timeouts = runner_test_check.get_load_timeout_reason(get_issue_number_from_branch(_opt(pr, 'headRefName')), head)
        # A failed tgma/scan is more than load.
        if [item for item in _list(_opt(view, 'statusCheckRollup'))
                if item and kit.is_check(_opt(item, 'context', ''), 'scan') and str(_opt(item, 'state', '')) == 'FAILURE']:
            timeouts = ''
        if timeouts:
            why = timeouts
        # Named in the report, so that the block classifier sends it to the human.
        toolchain = runner_test_check.get_toolchain_status(head)
        if toolchain:
            why = '{}: {}'.format(why, toolchain)
        # A real failure next to the marker goes back to the implementer when the human
        # accepted the toolchain files with consent to run them.
        try:
            consent = bool(toolchain) and not timeouts and test_toolchain_confirmed(number, base, head)
        except Exception as error:
            runner_status.write_log('PR #{}: could not check its confirmed toolchain: {}'.format(number, error))
            consent = False
        if (toolchain or timeouts) and not consent:
            stop_auto_merge(pr, '{}, so this PR was not merged.'.format(why), timeouts)
            return 'skipped'
        # Tests that fail on the base branch too are not the PR's: it keeps its accept and waits.
        issue_number = get_issue_number_from_branch(_opt(pr, 'headRefName'))
        failures = runner_test_check.read_test_failures()
        signature = runner_test_check.get_only_test_signature(
            {'headRefName': _opt(pr, 'headRefName'), 'baseRefName': base, 'headRefOid': head, 'statusCheckRollup': rollup}, failures)
        record = runner_test_check.check_base() if signature else None
        try:
            if runner_test_check.test_from_base(issue_number, signature, record, failures=failures):
                runner_test_check.hold_base_failure(number, issue_number, head, record)
                return 'skipped'
        except Exception as error:
            runner_status.write_log('Warning: could not hold PR #{} for the red base: {}'.format(number, error))
            return 'skipped'
        # A test that failed on an older base may have failed because of it (a red base fixed
        # since): it is tested on the current one before it goes back.
        outcome = update_behind_pr(pr, base, head, updated) if signature else ''
        if outcome:
            return outcome
        send_back_failed_checks(pr, get_failed_output(head))
        return 'skipped'
    if test_red_base(pr, get_issue_number_from_branch(_opt(pr, 'headRefName')), base):
        return 'skipped'
    # Before the base merge: the security verdict is for this head. After the red base: the
    # tests of the generated head would fail on it.
    try:
        generated = runner_generate.invoke_generator(pr, _opt(changes, 'Generator', None), head)
    except Exception as error:
        runner_status.write_log('Warning: could not run the generator of PR #{}: {}'.format(number, error))
        return 'skipped'
    if generated:
        return generated
    # The green tgma/test must have run on a head that holds the current base commit.
    outcome = update_behind_pr(pr, base, head, updated)
    if outcome:
        return outcome
    # Its generator changed nothing, or is no longer declared: invoke_pr_check_step tests it again.
    if assets_pending:
        runner_status.write_skip_log(key, 'PR #{}: no test passed yet, its generated assets were pending: tested again, will '
                                          'merge later.'.format(number))
        return 'skipped'
    if runner_state.DRAIN_ACCEPT and runner_status.test_paused():
        return 'stop'
    runner_status.set_merge_status('working', 'Merging PR #{}'.format(number))
    merge = runner_native.invoke_gh(['pr', 'merge', str(number), get_runner_merge_method(pr, head),
                       '--match-head-commit', head], allow_fail=True)
    done = merge.code == 0
    if not done and runner_native.test_gh_rate_limit(merge.err):
        # Not replayed (invoke_gh). The refused call may be one that gh makes after the merge.
        done = runner_native.invoke_gh(['pr', 'view', str(number), '--json', 'state', '--jq', '.state'],
                         allow_fail=True).out.strip() == 'MERGED'
        if not done:
            runner_status.write_log('PR #{}: merge refused by the GitHub rate limit, the next pass checks it again.'.format(number))
            return 'stop'
    if done:
        runner_status.write_log('PR #{}: merged.'.format(number))
        record_merge(number, True)
        close_merged_issue(pr)
        clean_merged_branch(number, pr, head)
        runner_test_check.check_base()
        return 'merged'
    if merge_method.test_base_moved_error(merge.err):
        runner_status.write_log('PR #{}: its base moved during the merge, it stays accepted and is tried again.'.format(number))
        return 'base-moved'
    runner_status.write_log('PR #{}: merge failed: {}'.format(number, merge.err.strip()))
    stop_auto_merge(pr, 'the merge failed (conflict or branch protection): {}'.format(merge.err.strip()))
    return 'skipped'


def invoke_health_step():
    """Appends one line to .tgma/state/health.jsonl after a merge (health_metrics.py). The
    merge worker holds the merge claim. A failure only warns."""
    if runner_state.DRY_RUN:
        return
    try:
        base = _opt(runner_state.CONFIG, 'baseBranch', 'main')
        runner_native.invoke_git(['fetch', '--quiet', 'origin', base], allow_fail=True)
        line = ' '.join(kit.run(kit.script_command('health_metrics', '--project-dir', runner_state.PROJECT_DIR, '--append'),
                                check=True).lines)
        runner_status.write_log('Health: {}'.format(line))
    except Exception as error:
        runner_status.write_log('Warning: could not record the health metrics: {}'.format(error))


# ---------------------------------------------------------------- auto merge lane

def get_merge_lane(labels, overrides, auto_merge, in_prototype=False):
    """The merge lane of a ticket: 'auto' or 'present', with the reason. 'overrides' holds
    only the merge:* labels that a trusted person added. A ticket with several type labels
    takes the strictest lane. A missing config value counts as true, any other only if it is
    exactly true. A child PR of a prototype (in_prototype) takes the auto lane whatever its
    type, unless autoMerge.prototypes.enabled is set to something other than true: the adopt
    PR is the review. feedback:play wins over everything: the owner replays the fix first."""
    labels = [str(label) for label in _list(labels)]
    overrides = _list(overrides)
    for play_label in ('feedback:play', 'play:recommended'):
        if ps_compat.has_text(labels, play_label):
            return {'lane': 'present', 'reason': 'label ' + play_label}
    if ps_compat.has_text(overrides, 'merge:present'):
        return {'lane': 'present', 'reason': 'label merge:present'}
    if ps_compat.has_text(overrides, 'merge:auto'):
        return {'lane': 'auto', 'reason': 'label merge:auto'}
    if in_prototype:
        if _opt(_opt(auto_merge, 'prototypes', None), 'enabled', True) is True:
            return {'lane': 'auto', 'reason': 'child of a prototype, allowed by autoMerge.prototypes'}
    keys = {'type:bug': 'fixes', 'type:chore': 'fixes', 'type:workflow': 'fixes',
            'type:tweak': 'featureChanges', 'type:feature': 'newFeatures'}
    # Sort-Object -Unique: sorted and deduplicated without regard to case.
    types = []
    for label in sorted([label for label in labels if label.lower() in keys], key=str.lower):
        if not ps_compat.has_text(types, label):
            types.append(label)
    if not types:
        return {'lane': 'present', 'reason': 'no type label'}
    for type in types:
        key = keys[type.lower()]
        if _opt(auto_merge, key, True) is not True:
            return {'lane': 'present', 'reason': '{}, and autoMerge.{} is not true'.format(type, key)}
    return {'lane': 'auto', 'reason': ', '.join(types) + ', allowed by autoMerge'}


def test_trusted_label(number, label, gh=None, project_dir=None):
    """True if the last time the label was added to the issue, it was by someone with write
    access to the repository. gh runs one gh call (an argument list) and returns a result
    with code and out without raising: the runner's invoke_gh, or another caller's plain gh.
    A failed events read raises, so that no caller takes a lost override for an ignored one."""
    if gh is None:
        def gh(arguments):
            return runner_native.invoke_gh(arguments, allow_fail=True)
    return _read_trusted_label(number, label, gh, project_dir or runner_state.PROJECT_DIR)


# How long a login's permission is kept in the memory of this process (gh_cache.remember): one
# read per login every 10 minutes, instead of one per label check. Never kept in a file that
# another process could write, and a failed or unknown answer is never kept. The label events
# are read on GitHub each time: who added a label last can change any moment.
PERMISSION_CACHE_SECONDS = 600
PERMISSIONS = ('admin', 'maintain', 'write', 'triage', 'read', 'none')


@gh_cache.fresh_reads
def _read_trusted_label(number, label, gh, project_dir):
    res = gh(['api', '--paginate', 'repos/{{owner}}/{{repo}}/issues/{}/events'.format(number), '--jq',
              '.[] | select(.event == "labeled") | [.label.name, .actor.login] | @tsv'])
    if res.code != 0:
        raise kit.KitError('could not read the events of issue #{}: {}'.format(number, res.out))
    events = [line for line in re.split('\r?\n', str(res.out)) if line and line.split('\t')[0].lower() == label.lower()]
    if not events:
        return False
    fields = events[-1].split('\t')
    login = fields[1] if len(fields) > 1 else ''
    if not re.search(r'^[A-Za-z0-9-]+$', login):
        return False
    key = ('permission', os.path.abspath(project_dir or '.'), login.lower())
    permission = gh_cache.recall(key, PERMISSION_CACHE_SECONDS)
    if permission is None:
        res = gh(['api', 'repos/{{owner}}/{{repo}}/collaborators/{}/permission'.format(login), '--jq', '.permission'])
        if res.code != 0:
            return False
        permission = str(res.out).strip().lower()
        if permission not in PERMISSIONS:
            return False
        gh_cache.remember(key, permission)
    return permission in ('admin', 'maintain', 'write')


def get_auto_merge_changes(pr, plain=False):
    """The paths of the PR that keep it out of the auto lane, with the head that was
    checked: the dict of sensitive_changes.get_sensitive_changes (Head, Files, DeletedTests,
    Violations, Fingerprint). plain: every sensitive path, as the present lane counts them
    (for test_accepted_sensitive)."""
    return sensitive_changes.get_sensitive_changes(pr=pr, project_dir=runner_state.PROJECT_DIR, auto_merge=not plain)


def get_accepted_sensitive(pr):
    """The sensitive diff the human accepted for the PR (the present action writes it on an
    Accept that the runner completes later), or None. It is read from the runner's state only: never from a
    worktree or a comment."""
    file = os.path.join(runner_state.STATE_DIR, 'accepted-sensitive', 'pr-{}.json'.format(pr))
    if not os.path.exists(file):
        return None
    record = kit.read_json(file)
    if not str(_opt(record, 'fingerprint', '')):
        return None
    return record


def _sorted_names(doc, key):
    return sorted(str(name) for name in _list(_opt(doc, key)) if name)


def test_accepted_deletions(changes, accepted):
    """True if the test files the PR deletes are exactly those the human confirmed."""
    return _sorted_names(changes, 'DeletedTests') == _sorted_names(accepted, 'deletedTests')


def test_accepted_sensitive(changes, accepted):
    """True if the files of the PR that count as sensitive, the diff of each against the base,
    and the test files it deletes are exactly those the human accepted."""
    files = _sorted_names(changes, 'Files')
    if not files and not _sorted_names(changes, 'DeletedTests'):
        return False
    if files != _sorted_names(accepted, 'files') or not test_accepted_deletions(changes, accepted):
        return False
    return str(_opt(changes, 'Fingerprint', '')) == str(_opt(accepted, 'fingerprint', ''))


def _get_generator_blocker(pr, changes, security, assets_pending):
    """Why the generator declaration of the PR stops an auto merge, or ''. Only the merge step
    runs a generator, on an Accept of the current head. security: the stored verdict, None
    with the security agent off. assets_pending: see runner_test_check.split_assets_pending."""
    generator = _opt(changes, 'Generator', None)
    if _opt(generator, 'Error', ''):
        return 'its Generated assets block is refused: ' + generator['Error']
    if security is not None and str(_opt(generator, 'Hash', '')) != str(_opt(security, 'declaration', '')):
        return 'security verdict is for another generator declaration'
    if generator and not generated_assets.test_generated(runner_state.PROJECT_DIR, pr, _opt(changes, 'Head', ''), generator):
        return 'its declared generator did not run yet: accept the PR to run it'
    # Its declaration went after the test: invoke_pr_check_step tests the head again.
    if assets_pending:
        return auto_lane_filter.PENDING_CHECKS
    return ''


def test_blocking_accepted(accepted, security, base, head):
    """True if a blocking security verdict is the one the human saw when they accepted the
    PR, and the PR did nothing since but merge the base branch cleanly: the accepted record
    holds the key of that report, the agent read the accepted head, and 'head' only adds clean
    merges of the base to it (security_review.test_base_merge_only)."""
    key = str(_opt(accepted, 'securityReport', ''))
    accepted_head = str(_opt(accepted, 'head', ''))
    reviewed = str(_opt(security, 'reviewedHead', '') or _opt(security, 'head', ''))
    if not key or not accepted_head or reviewed != accepted_head:
        return False
    if sensitive_changes.get_report_key(security) != key:
        return False
    return security_review.test_base_merge_only(accepted_head, head, base)


def _get_security_blocker(pr, security_file, accepted, base, head):
    """(why the security verdict stops an auto merge, or '', the stored verdict): only a
    passing one that counts for this head and PR lets it merge."""
    if not os.path.exists(security_file):
        return 'no security verdict', None
    security = kit.read_json(security_file)
    if not security and not isinstance(security, dict):
        return 'the security verdict cannot be read', None
    verdict = str(_opt(security, 'verdict', ''))
    if verdict not in ('ok', 'not-needed') and not (
            verdict == 'blocking' and accepted and test_blocking_accepted(accepted, security, base, head)):
        return "security verdict is '{}'".format(verdict), security
    # plain: the hash of the verdict covers every sensitive path, not only those of this lane.
    if str(_opt(security, 'head', '')) != head and not security_review.test_verdict_current(
            security, head, get_auto_merge_changes(pr, plain=True)):
        return 'security verdict is for an older head', security
    security_pr = _opt(security, 'pr', None)
    if security_pr is not None and str(security_pr) != str(pr):
        return 'the security verdict is for another PR', security
    if verdict == 'not-needed' and not sensitive_changes.test_not_needed_holds(security, runner_state.PROJECT_DIR):
        return 'no security verdict', security
    return '', security


def _get_agent_off_blocker(pr, security_file, accepted, base, head):
    """Why a PR cannot merge alone with the security agent off, or '': a stored finding about
    its current head still counts, and only the human lets sensitive changes through."""
    changes = get_auto_merge_changes(pr, plain=True)
    if _opt(changes, 'Head') != head:
        return 'head moved'
    if os.path.exists(security_file):
        security = kit.read_json(security_file)
        if not isinstance(security, dict):
            # No security run replaces it, and it may hold a finding.
            return 'the stored security verdict cannot be read and the security agent is off: a person decides'
        verdict = str(_opt(security, 'verdict', ''))
        if (verdict in ('fix', 'blocking') and str(_opt(security, 'pr', '')) == str(pr)
                and security_review.test_verdict_current(security, head, changes)
                and not (verdict == 'blocking' and accepted and test_blocking_accepted(accepted, security, base, head))):
            return "security verdict is '{}'".format(verdict)
    files = _list(_opt(changes, 'Files'))
    if files and not accepted:
        return 'it changes sensitive paths and the security agent is off, a person decides: ' + ', '.join(files)
    return ''


def get_toolchain_marker(head):
    """The toolchain file named by the tgma/test of 'head' when that says no test ran
    (toolchain_files.get_marker_file), else ''."""
    return toolchain_files.get_marker_file(
        runner_native.invoke_gh_list('repos/{{owner}}/{{repo}}/commits/{}/statuses'.format(head)))


def test_toolchain_confirmed(pr, base, head, label_held=False):
    """True when the runner may run the toolchain files that the PR changes: the human
    confirmed its sensitive changes, was told they would run ('run' of the accept record),
    the PR still has merge:when-green (or was sent back by send_back_failed_checks, which
    marks the record), 'head' holds no stub rule violation, and is the accepted head with clean
    base merges and the same sensitive diff (its line numbers may have moved:
    test_sensitive_rebased). A fix commit on top of it is a head you did not accept: no review
    can approve it before its tests run, so it comes back to you.
    label_held: the runner itself just took merge:when-green off while it tests the head it
    pushed (runner_update.push_and_test), so a missing label is no Accept taken back."""
    accepted = get_accepted_sensitive(pr)
    if _opt(accepted, 'run') is not True:
        return False
    # Read now: removing the label by hand takes the Accept back.
    view = runner_native.invoke_gh_json(['pr', 'view', str(pr), '--json', 'labels'])
    if not (label_held or _has_label(view, 'merge:when-green') or _opt(accepted, 'sentBack') is True):
        return False
    changes = get_auto_merge_changes(pr, plain=True)
    if _opt(changes, 'Head') != head or _list(_opt(changes, 'Violations')):
        return False
    if not test_accepted_head(pr, base, head):
        return False
    return test_accepted_sensitive(changes, accepted) or (
        test_accepted_deletions(changes, accepted)
        and test_sensitive_rebased(pr, _list(_opt(changes, 'Files')), accepted, base, head))


def get_changed_lines(base, commit, files):
    """The hunks of the commit in these files since it left origin/<base>, in order, with
    their 3 lines of context but without their line numbers: what stays the same when only the
    base moves far from them."""
    fork = runner_native.invoke_git(['merge-base', 'origin/{}'.format(base), commit]).out.strip()
    lines = []
    for name in sorted(files):
        # --text and --no-textconv: a binary file, or one marked -diff, gives its lines too.
        diff = runner_native.invoke_git(['diff', '--no-color', '--no-ext-diff', '--text', '--no-textconv', '-U3', fork,
                                         commit, '--', ':(literal)' + name]).out
        hunks = [line for line in diff.splitlines() if line.startswith((' ', '+', '-'))]
        changed = [line for line in hunks if line.startswith(('+', '-'))]
        if not changed:
            raise kit.KitError('no changed line to compare in {}'.format(name))
        lines += hunks
    return lines


def test_sensitive_rebased(pr, files, accepted, base, head):
    """True if the sensitive diff is the accepted one carried over clean base merges: the
    sensitive record was written at the same Accept as the head record (test_accepted_head
    already found the head to hold it with only clean merges of the base on top), no file
    became sensitive since, and the lines the PR adds and removes in its sensitive files are
    exactly those of the accepted head, with their context lines. The fingerprint alone breaks
    there: it hashes line numbers, which any base change to the same file moves. A base change
    to the PR's lines or next to them still sends it back to the human."""
    file = os.path.join(runner_state.STATE_DIR, 'accepted', 'pr-{}.json'.format(pr))
    accepted_head = str(_opt(accepted, 'head', ''))
    if not os.path.exists(file) or not accepted_head:
        return False
    if str(_opt(_read_json(file), 'head', '')) != accepted_head:
        return False
    expected = set(str(name) for name in _list(_opt(accepted, 'files')) if name)
    names = set(str(name) for name in files if name)
    if not names or not names <= expected:
        return False
    try:
        return get_changed_lines(base, accepted_head, expected) == get_changed_lines(base, head, expected)
    except kit.KitError as error:
        runner_status.write_log('PR #{}: could not compare its sensitive lines with the accepted ones: {}'.format(pr, error))
        return False


TYPE_LABEL_NOT_PASSED = 'type label not passed to the reviewer'
CHANGED_SINCE_ACCEPT = ('since you accepted it, the PR changed more than merges of the base branch and the files that conflict '
                        'in them (another commit, or a merge that changes a file without a conflict)')


def keep_accept_over_conflict(pr, number, pr_labels):
    """Keeps the accept of a merge:when-green PR that goes back to resolve a conflict with the base,
    when a label of the PR or its issue would present it again (accepted_merge.py)."""
    file = os.path.join(runner_state.STATE_DIR, 'accepted', 'pr-{}.json'.format(pr))
    head = str(_opt(_read_json(file), 'head', '')) if os.path.exists(file) else ''
    if head and accepted_merge.test_held(pr_labels + ps_compat.label_names(runner_queue.get_issue_data(number))):
        accepted_merge.save(runner_state.PROJECT_DIR, number, pr, head)


def require_presentation(number):
    """The human must see the PR of this issue, whatever they accepted before."""
    accepted_merge.remove(runner_state.PROJECT_DIR, number)
    runner_native.invoke_gh(['issue', 'edit', str(number), '--add-label', 'merge:present'])


def get_accept_blocker(accepted_head, accepted, base, head, changes):
    """Why the human's accept no longer counts for 'head', or '': only merges of the base branch
    may have come since, and the files that conflict in them may hold new content, which the final
    review and the security agent then judge. accepted_head: the record of a PR that a label
    asked to see (accepted_merge.py), or ''. accepted: that of its sensitive changes, None when
    it had none. changes: every sensitive path of the PR (get_auto_merge_changes, plain), which
    also fetched the base and the head."""
    unchanged = bool(accepted) and test_accepted_sensitive(changes, accepted)
    heads = {accepted_head} if accepted_head else set()
    # The fix the runner asked for after a failed check (send_back_failed_checks) is another
    # commit: it keeps the accept while the sensitive diff is the accepted one.
    if accepted and not (unchanged and _opt(accepted, 'sentBack') is True):
        heads.add(str(_opt(accepted, 'head', '')))
    if not all(runner_native.test_only_base_merges(since, base, head) for since in heads):
        return CHANGED_SINCE_ACCEPT
    declaration = str(_opt(_opt(changes, 'Generator', None), 'Hash', ''))
    if (_sorted_names(changes, 'Files') != _sorted_names(accepted, 'files') or not test_accepted_deletions(changes, accepted)
            or declaration != str(_opt(accepted, 'declaration', ''))):
        return 'its sensitive changes are not the ones the human accepted: they go back to the presentation'
    # No agent reads new sensitive content: only a merge without any conflict may move the diff.
    if (accepted and not unchanged and not sensitive_changes.test_security_agent(runner_state.PROJECT_DIR)
            and not security_review.test_base_merge_only(str(_opt(accepted, 'head', '')), head, base)):
        return 'a sensitive file changed since you accepted it and the security agent is off: a person decides'
    return ''


def get_auto_merge_blocker(pr, number):
    """Why the PR of the issue cannot merge in the auto lane, or '' if it can. 'lane' is the
    reason of the lane, for the log and the comment.
    'released' lists the sensitive paths that only autoMerge.sensitive lets through. 'labels'
    are those of its issue, and 'human' says whether it merges on an accept of the human."""
    result = {'blocker': '', 'lane': '', 'comment': '', 'released': [], 'labels': [], 'human': False}

    def blocked(blocker, comment=''):
        result['blocker'] = blocker
        result['comment'] = comment
        return result

    if _has_label(pr, cross_review.CROSS_REVIEW_LABEL):
        return blocked('waiting for the Claude cross-review')
    issue = runner_queue.get_issue_data(number)
    if str(_opt(issue, 'state', '')).lower() != 'open':
        return blocked('its issue is closed')
    labels = [str(_opt(label, 'name', '')) for label in _list(_opt(issue, 'labels'))]
    result['labels'] = labels
    if not ps_compat.has_text(labels, 'status:in-review'):
        return blocked('its issue is not status:in-review')
    # A needs:human issue waits for the human: the runner leaves its PR alone (no merge, no
    # update, no cross-review, no send-back, no comment).
    if ps_compat.has_text(labels, block_triage.NEEDS_HUMAN_LABEL):
        return blocked('its issue is needs:human')
    # needs:human and merge:present hold the PR from the PR itself too; merge:auto counts on the issue only.
    if _has_label(pr, block_triage.NEEDS_HUMAN_LABEL):
        return blocked('it is needs:human')
    overrides = []
    for owner, label in ([(number, label) for label in labels if label.lower() in ('merge:auto', 'merge:present')]
                         + [(pr['number'], label) for label in ps_compat.label_names(pr) if label.lower() == 'merge:present']):
        if test_trusted_label(owner, label):
            overrides.append(label)
        else:
            runner_status.write_log('PR #{}: ignoring {}, not added by someone with write access.'.format(pr['number'], label))
    head = str(_opt(pr, 'headRefOid', ''))
    base = str(_opt(pr, 'baseRefName', '') or _opt(runner_state.CONFIG, 'baseBranch', '') or 'main')
    lane = get_merge_lane(labels, overrides, _opt(runner_state.CONFIG, 'autoMerge', None),
                          str(_opt(pr, 'baseRefName', '')).lower().startswith('proto/'))
    result['lane'] = lane['reason']
    # The human accepted the PR, then it went back to merge the base branch: the records of that
    # accept. Without the first one, merge:present and feedback:play always win.
    accepted_head = accepted_merge.get_head(runner_state.PROJECT_DIR, number, pr['number'])
    accepted = None
    requires_presentation = (ps_compat.has_text(overrides, 'merge:present')
                             or any(ps_compat.has_text(labels, label) for label in ('feedback:play', 'play:recommended')))
    if accepted_head or not requires_presentation:
        accepted = get_accepted_sensitive(pr['number'])
    result['human'] = bool(accepted_head or accepted)
    if result['human']:
        changes = get_auto_merge_changes(pr['number'], plain=True)
        if _opt(changes, 'Head') != head:
            return blocked('head moved')
        ended = get_accept_blocker(accepted_head, accepted, base, head, changes)
        if ended:
            return blocked(ended)
        result['lane'] = 'accepted by the human'
    elif lane['lane'] != 'auto':
        return blocked('present lane ({})'.format(lane['reason']))

    # The type check of the final review or of the cross-review (cross_review.save_cross_review_type).
    # No file: no review ran the check yet, and the final review below is still required.
    review_file = os.path.join(runner_state.STATE_DIR, 'reviews', 'issue-{}.json'.format(number))
    review = _read_json(review_file) if os.path.exists(review_file) else None
    # A type mismatch keeps the PR in the present lane. Before the missing label line: a
    # mismatch the cross-review found keeps typeLabelMissing, and asking for that review again
    # would loop.
    mismatch = str(_opt(review, 'typeMismatch', '') or '')
    if mismatch:
        return blocked('type mismatch: {}'.format(mismatch), 'not merged automatically: type mismatch: {}'.format(mismatch))
    if bool(_opt(review, 'typeLabelMissing', False)):
        # The issue has a type label: the Claude cross-review, whose prompt always holds the
        # ticket's 'Type label:' line, runs the type check (invoke_auto_merge_step asks for it).
        if any(label.lower().startswith('type:') for label in labels):
            return blocked(TYPE_LABEL_NOT_PASSED)
        return blocked('its issue has no type label',
                       'not merged automatically: issue #{} has no `type:` label, so the review could not check '
                       'the change against its type. Add the right `type:` label to the issue: the runner then asks '
                       'for the Claude cross-review, which runs that check.'.format(number))

    security_file = security_review.get_security_file(number)
    security = None
    if sensitive_changes.test_security_agent(runner_state.PROJECT_DIR):
        stopped, security = _get_security_blocker(pr['number'], security_file, accepted, base, head)
    else:
        stopped = _get_agent_off_blocker(pr['number'], security_file, accepted, base, head)
    if stopped:
        return blocked(stopped)

    rollup = [item for item in _list(_opt(pr, 'statusCheckRollup')) if item]
    tests = [item for item in rollup if kit.is_check(_opt(item, 'context', ''), 'test')]
    if not tests:
        return blocked('no tgma/test status')
    # A tgma/test that waits for the generated assets: the generator blocker below answers for it.
    settled, assets_pending = runner_test_check.split_assets_pending(rollup, head)
    state = gh_lib.checks_state(settled)
    own = [item for item in rollup if any(kit.is_check(_opt(item, 'context', ''), name) for name in ('test', 'scan'))]
    # The runner sends only its own failures back: another failed check would wait unseen.
    if state == 'failed' and gh_lib.checks_state(own) != 'failed':
        return blocked('a CI check failed: a person decides')
    if state != 'green':
        return blocked('checks are {}'.format(state))
    if [item for item in rollup
            if kit.is_check(_opt(item, 'context', ''), 'scan-size') and str(_opt(item, 'state', '')) != 'SUCCESS']:
        return blocked('the diff scan found findings (tgma/scan-size): a person decides')

    final = final_review.read_final_verdict(number)
    if str(_opt(final, 'head', '')) != head or str(_opt(final, 'pr', '')) != str(pr['number']):
        return blocked('waiting for the final review')
    if str(_opt(final, 'verdict', '')) != 'approve':
        return blocked("final review verdict is '{}'".format(_opt(final, 'verdict', '')))

    if not result['human']:
        changes = get_auto_merge_changes(pr['number'])
    if _opt(changes, 'Head') != _opt(pr, 'headRefOid'):
        return blocked('head moved')
    violations = [text for text in _list(_opt(changes, 'Violations')) if text]
    if violations:
        return blocked('stub rule violated: ' + '; '.join(violations))
    refused = _get_generator_blocker(pr['number'], changes, security, assets_pending)
    if refused:
        return blocked(refused)
    # Its sensitive files and deleted tests are the accepted ones (get_accept_blocker).
    if result['human']:
        return result
    deleted = [name for name in _list(_opt(changes, 'DeletedTests')) if name]
    if deleted:
        return blocked('it deletes test files, a person decides: ' + ', '.join(deleted))
    files = _list(_opt(changes, 'Files'))
    if files:
        return blocked('it changes paths kept out of the auto lane: ' + ', '.join(files))
    # Sensitive changes that only autoMerge.sensitive lets through need every gate to have
    # run: a verdict 'ok' (not 'not-needed') and a tgma/scan status.
    released = _list(_opt(changes, 'Released'))
    if released:
        security_verdict = str(_opt(security, 'verdict', ''))
        if security_verdict != 'ok':
            return blocked("it changes sensitive paths and the security verdict is '{}'".format(security_verdict))
        if not [item for item in rollup if kit.is_check(_opt(item, 'context', ''), 'scan')]:
            return blocked('it changes sensitive paths and has no tgma/scan status: a person decides')
        result['released'] = released
    return result


def record_merge(pr, human, title='', labels=(), files=()):
    """Records a merge in .tgma/state/merged.jsonl (merge_log.py): the present overview lists
    it. A failure only warns."""
    error = merge_log.record(runner_state.PROJECT_DIR, pr, human, title, labels, files)
    if error:
        runner_status.write_log('Warning: could not record the merge of PR #{}: {}'.format(pr, error))


# Conflicts in a row on the same PR, at which the auto merge step asks the human (needs:human)
# instead of sending the issue back to ready.
AUTO_MERGE_MAX_CONFLICTS = 3


def get_pr_count(pr, name='merge-conflicts'):
    """.tgma/state/<name>.json: per PR number, the failures in a row of one kind (by default
    the conflicts seen by the auto merge step)."""
    path = os.path.join(runner_state.STATE_DIR, name + '.json')
    if not os.path.exists(path):
        return 0
    try:
        return int(_opt(_read_json(path), str(pr), 0))
    except Exception:
        return 0


def set_pr_count(pr, count, name='merge-conflicts'):
    path = os.path.join(runner_state.STATE_DIR, name + '.json')
    counts = {}
    if os.path.exists(path):
        try:
            for key, value in _read_json(path).items():
                counts[key] = int(value)
        except Exception:
            pass
    if count <= 0:
        if str(pr) not in counts:
            return
        del counts[str(pr)]
    else:
        counts[str(pr)] = count
    runner_status.write_utf8_file(path, kit.to_json(counts, None))


# The runner's last decision on each auto lane PR, read by auto_lane_filter.py: the pass that
# made it and why. Each poll is a new process, so the pass count lives in this file.
def _auto_lane_decisions_path():
    return os.path.join(runner_state.STATE_DIR, auto_lane_filter.DECISIONS_FILE)


def start_auto_lane_pass(open_numbers, started):
    """Counts a pass of the auto merge step, stores when it listed the open PRs ('started') and
    forgets the PRs that left that list."""
    doc = kit.read_json(_auto_lane_decisions_path())
    old = doc.get('prs') if isinstance(doc, dict) and isinstance(doc.get('prs'), dict) else {}
    number = int(doc.get('pass', 0)) if isinstance(doc, dict) and isinstance(doc.get('pass'), int) else 0
    keep = {key: value for key, value in old.items() if key in [str(n) for n in open_numbers]}
    _write_auto_lane_decisions({'pass': number + 1, 'started': started, 'prs': keep})


def record_auto_lane_decision(pr_number, reason, head=''):
    """Stores the reason of this pass's decision on a PR (auto_lane_filter.MERGING when it merges).
    'since' is when that reason began on this head: kept while both stay the same."""
    doc = kit.read_json(_auto_lane_decisions_path())
    if not isinstance(doc, dict) or not isinstance(doc.get('prs'), dict):
        return
    old = doc['prs'].get(str(pr_number))
    same = isinstance(old, dict) and old.get('reason') == reason and old.get('head', '') == head and old.get('since')
    doc['prs'][str(pr_number)] = {'reason': reason, 'pass': doc.get('pass', 0), 'head': head,
                                  'since': old['since'] if same else kit.format_time()}
    _write_auto_lane_decisions(doc)


def _write_auto_lane_decisions(doc):
    try:
        runner_status.write_utf8_file(_auto_lane_decisions_path(), kit.to_json(doc, None))
    except OSError:
        pass


def invoke_auto_merge_step():
    """Merges the PRs of issues in the auto lane: approved by the final review, a passing
    security verdict, tgma/test green, and no path kept out of the lane (see
    sensitive_changes.py, --auto-merge). Every other PR waits for the present skill."""
    global AUTO_MERGED
    AUTO_MERGED = 0
    started = kit.format_time()
    prs = _list(runner_native.invoke_gh_json(['pr', 'list', '--state', 'open', '--limit', kit.GH_LIST_LIMIT, '--json',
                                'number,title,headRefName,headRefOid,baseRefName,isDraft,isCrossRepository,labels,statusCheckRollup']))
    # A PR merged or closed is no longer listed.
    runner_status.clear_skip_logs('pr', [int(pr['number']) for pr in prs if pr])
    start_auto_lane_pass([int(pr['number']) for pr in prs if pr], started)
    waits = runner_native.GH_WAITS
    for pr in prs:
        number = get_issue_number_from_branch(_opt(pr, 'headRefName'))
        if number <= 0 or _opt(pr, 'isDraft') or _opt(pr, 'isCrossRepository'):
            continue
        # A PR the human accepted is merged by invoke_merge_step.
        if _has_label(pr, 'merge:when-green'):
            continue
        pr_number = pr['number']
        key = 'pr-{}'.format(pr_number)
        with runner_queue.claim_issue_work(number, base=_opt(pr, 'baseRefName', '')) as claimed:
            if not claimed:
                runner_status.write_skip_log(key, 'PR #{}: not merged automatically: a run still works on its issue.'.format(pr_number))
                record_auto_lane_decision(pr_number, 'a run still works on its issue')
                continue
            try:
                check = get_auto_merge_blocker(pr, number)
            except Exception as error:
                runner_status.write_log('PR #{}: could not check the auto lane, not merging: {}'.format(pr_number, error))
                record_auto_lane_decision(pr_number, 'could not check the auto lane: {}'.format(error))
                continue
            # As in invoke_merge_step: after a wait, the PR list is old.
            if runner_native.GH_WAITS != waits:
                break
            if check['blocker']:
                runner_status.write_skip_log(key, 'PR #{}: not merged automatically: {}.'.format(pr_number, check['blocker']))
                record_auto_lane_decision(pr_number, check['blocker'], str(_opt(pr, 'headRefOid', '') or ''))
                # The cross-review step runs the type check that the review skipped.
                if check['blocker'] == TYPE_LABEL_NOT_PASSED and not runner_state.DRY_RUN:
                    try:
                        cross_review.request_cross_review(pr_number)
                        runner_status.write_log('PR #{}: asked for the Claude cross-review.'.format(pr_number))
                        # The decision auto_lane_filter reads: present must leave this PR alone.
                        runner_status.write_skip_log(key, 'PR #{}: not merged automatically: waiting for the Claude cross-review.'.format(pr_number))
                        record_auto_lane_decision(pr_number, 'waiting for the Claude cross-review')
                    except Exception as error:
                        runner_status.write_log('Warning: could not ask for the cross-review of PR #{}: {}'.format(pr_number, error))
                if check['comment'] and not runner_state.DRY_RUN:
                    # Once: the runner looks again at every pass, so it skips a PR that has the comment
                    # from a trusted author. If gh fails, a later pass tries again.
                    text = 'tgma runner: {}'.format(check['comment'])
                    try:
                        known = [comment for comment in _list(runner_native.invoke_gh_list('repos/{{owner}}/{{repo}}/issues/{}/comments'.format(pr_number)))
                                 if runner_queue.test_trusted_author(comment) and str(_opt(comment, 'body', '')) == text]
                        if not known:
                            runner_update.add_pr_comment(pr_number, text)
                    except Exception as error:
                        runner_status.write_log('Warning: could not comment why it is not merged on PR #{}: {}'.format(pr_number, error))
                continue
            runner_status.write_skip_log(key, '')
            record_auto_lane_decision(pr_number, auto_lane_filter.MERGING)
            if runner_state.DRY_RUN:
                runner_status.write_log('Dry run: would merge PR #{} in the auto lane ({}).'.format(pr_number, check['lane']))
                continue
            # Its green tgma/test must have run on a head that holds the current base commit, which
            # an earlier merge of this pass moved. Else merge the base into it and test it now (as
            # merge_pr does); it merges on a later pass if that test is green.
            base = str(_opt(pr, 'baseRefName', '') or _opt(runner_state.CONFIG, 'baseBranch', '') or 'main')
            if test_red_base(pr, number, base):
                # A reason auto_lane_filter knows: present must leave this PR alone.
                record_auto_lane_decision(pr_number, 'the base branch fails its own tests')
                continue
            if runner_native.invoke_git(['fetch', '--quiet', 'origin', '--prune'], allow_fail=True).code != 0:
                runner_status.write_log('PR #{}: could not fetch origin, not merging.'.format(pr_number))
                record_auto_lane_decision(pr_number, 'could not fetch origin')
                continue
            holds_base = runner_native.invoke_git(['merge-base', '--is-ancestor', 'origin/{}'.format(base), _opt(pr, 'headRefOid')],
                                                  allow_fail=True)
            if holds_base.code > 1:
                runner_status.write_log('PR #{}: could not compare its head with origin/{}, not merging.'.format(pr_number, base))
                record_auto_lane_decision(pr_number, 'could not compare its head with origin/{}'.format(base))
                continue
            if holds_base.code == 1:
                runner_status.write_skip_log(key, 'PR #{}: not merged automatically: its tests did not run on the current {}, '
                                                  'testing it on {}.'.format(pr_number, base, base))
                try:
                    runner_update.update_review_pr(pr, base)
                except Exception as error:
                    runner_status.write_log('Warning: could not update PR #{} with origin/{}: {}'.format(pr_number, base, error))
                    record_auto_lane_decision(pr_number, 'could not update it with origin/{}'.format(base))
                continue

            runner_status.set_merge_status('working', 'Merging PR #{}'.format(pr_number))
            merge = runner_native.invoke_gh(['pr', 'merge', str(pr_number), get_runner_merge_method(pr, _opt(pr, 'headRefOid')),
                               '--match-head-commit', _opt(pr, 'headRefOid')], allow_fail=True)
            file = os.path.join(runner_state.STATE_DIR, 'pr-comment-{}.md'.format(pr_number))
            view = {'state': '', 'mergeable': ''}
            res = runner_native.invoke_gh(['pr', 'view', str(pr_number), '--json', 'state,mergeable'], allow_fail=True)
            if res.code == 0 and res.out:
                view = json.loads(res.out)
            # gh may fail after the merge itself (a lost answer): the PR state tells.
            if merge.code == 0 or _opt(view, 'state') == 'MERGED':
                runner_status.write_log('PR #{}: merged in the auto lane ({}).'.format(pr_number, check['lane']))
                AUTO_MERGED += 1
                record_merge(pr_number, check['human'], str(_opt(pr, 'title', '')), check['labels'], check['released'])
                close_merged_issue(pr)
                clean_merged_branch(pr_number, pr, _opt(pr, 'headRefOid'))
                set_pr_count(pr_number, 0)
                accepted_merge.remove(runner_state.PROJECT_DIR, number)
                try:
                    os.remove(os.path.join(runner_state.STATE_DIR, 'accepted-sensitive', 'pr-{}.json'.format(pr_number)))
                except OSError:
                    pass
                runner_status.write_utf8_file(file, 'tgma runner: merged in the auto lane ({}): the final review approved this head, '
                                      'no security verdict stops it and `tgma/test` is green.'.format(check['lane']))
            elif runner_native.test_gh_rate_limit(merge.err):
                # Not replayed (invoke_gh): no block, the next pass runs the whole gate again.
                runner_status.write_log('PR #{}: merge refused by the GitHub rate limit, the next pass checks it again.'.format(pr_number))
                break
            elif merge_method.test_base_moved_error(merge.err):
                # No block either: the next pass runs the whole gate again.
                runner_status.write_log('PR #{}: its base moved during the merge, the next pass tries again.'.format(pr_number))
                continue
            else:
                err = merge.err.strip()
                if _opt(view, 'mergeable') == 'CONFLICTING':
                    conflicts = get_pr_count(pr_number) + 1
                    set_pr_count(pr_number, conflicts)
                    if conflicts >= AUTO_MERGE_MAX_CONFLICTS:
                        reason = ('PR #{} still conflicts with the base branch after the run that resolved its conflicts '
                                  '({} conflicts in a row)'.format(pr_number, conflicts))
                        runner_status.write_log('PR #{}: {} conflicts in a row, issue #{} needs:human.'.format(pr_number, conflicts, number))
                        runner_status.write_utf8_file(file, 'tgma runner: this PR conflicts with the base branch again after {} '
                                              'send-backs. It needs a human.'.format(conflicts - 1))
                        block_triage.invoke_block_triage('runner', number, reason, None, 'human', reason)
                    else:
                        # A new run merges the base branch into the PR and resolves the conflicts.
                        runner_status.write_log('PR #{}: conflicts with the base branch, issue #{} back to ready.'.format(pr_number, number))
                        runner_status.write_utf8_file(file, 'tgma runner: this PR is in the auto lane but conflicts with the base '
                                              'branch. The next run merges the base branch into it and resolves the '
                                              'conflicts, without other changes.')
                        runner_native.set_issue_status(number, 'status:ready')
                else:
                    runner_status.write_log('PR #{}: auto merge failed: {}'.format(pr_number, err))
                    runner_status.write_utf8_file(file, 'tgma runner: this PR is in the auto lane, but the merge failed: {}'.format(err))
                    runner_native.set_issue_status(number, 'status:blocked')
                    block_triage.invoke_block_triage('runner', number, 'The auto merge of PR #{} failed: {}'.format(pr_number, err))
            runner_native.invoke_gh(['pr', 'comment', str(pr_number), '--body-file', file], allow_fail=True)
            os.remove(file)
            if merge.code == 0 or _opt(view, 'state') == 'MERGED':
                runner_test_check.check_base()
    runner_status.set_merge_status('idle', 'Looking for a ticket or final review')


def invoke_tracker_step():
    """Closes each open status:accepted tracker (an issue with children, see
    triage_rule.get_parent_number) whose children are all closed, whatever closed them. Children are of any
    state. A type:prototype epic is left to the present skill, and so is a tracker of an
    untrusted author. A milestone epic (with an "## Exit criteria" section) is left to the
    milestone gate (gate.py). Returns the number of trackers it closed."""
    closed = 0
    # The author association comes with the list: one query, not one REST read per issue.
    # Read now: a child reopened since an earlier read must keep its tracker open.
    issues = [issue for issue in runner_queue.get_issues_with_authors(use_memory=False) if issue]
    children = {}
    for issue in issues:
        parent = triage_rule.get_parent_number(_opt(issue, 'body', ''))
        if parent is not None:
            children.setdefault(parent, []).append(issue)
    for issue in issues:
        number = int(issue['number'])
        if _opt(issue, 'state') != 'OPEN' or number not in children:
            continue
        names = [str(_opt(label, 'name', '')) for label in _list(_opt(issue, 'labels'))]
        if not ps_compat.has_text(names, 'status:accepted') or ps_compat.has_text(names, 'type:prototype'):
            continue
        # A milestone epic is closed by the milestone gate (gate.py), once it passed.
        if runner_queue.get_exit_criteria(str(_opt(issue, 'body', ''))) is not None:
            continue
        # A child counts only when its author is trusted: anyone can open "Part of #n." (REST, as below).
        kids = sorted([kid for kid in children[number]
                       if runner_queue.test_trusted_author(kid)],
                      key=lambda kid: int(kid['number']))
        if not kids:
            continue
        if [kid for kid in kids if _opt(kid, 'state') == 'OPEN']:
            continue
        if not runner_queue.test_trusted_author(issue):
            continue
        if runner_state.DRY_RUN:
            runner_status.write_log('Dry run: would close tracker #{}, all its children are closed.'.format(number))
            continue
        listing = '\n'.join('- #{} {} (closed)'.format(kid['number'], _opt(kid, 'title', '')) for kid in kids)
        text = 'tgma runner: all children of this tracker are done:\n\n{}\n\nReopen this issue to file more parts.'.format(listing)
        res = runner_native.invoke_gh(['issue', 'close', str(number), '--reason', 'completed', '--comment', text], allow_fail=True)
        if res.code != 0:
            runner_status.write_log('Warning: could not close tracker #{}: {}'.format(number, res.err))
            continue
        runner_status.write_log('Tracker #{} closed: its {} children are all closed.'.format(number, len(kids)))
        closed += 1
    return closed
