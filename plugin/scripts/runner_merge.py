"""Module of the runner: the merge step of accepted PRs, the health step, and the auto merge
lane.

The runner's variables come from runner_state, and the functions of the other runner files
are called in their module. MERGED, AUTO_MERGED and AUTO_MERGE_MAX_CONFLICTS belong to this
file.
"""
import json
import os
import re

import block_triage
import cross_review
import kit
import merge_method
import runner_native
import runner_queue
import runner_state
import runner_status
import runner_test_check
import runner_update
import security_review
import sensitive_changes

# The PRs that the last invoke_merge_step and invoke_auto_merge_step merged.
MERGED = 0
AUTO_MERGED = 0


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


def _contains(names, name):
    """PowerShell's -contains: the comparison ignores case."""
    return name.lower() in [str(item).lower() for item in names]


def _has_label(pr, name):
    return _contains([str(_opt(label, 'name', '')) for label in _list(_opt(pr, 'labels'))], name)


def _read_json(path):
    """[IO.File]::ReadAllText | ConvertFrom-Json: raises when the file cannot be read or
    parsed; an empty file gives None."""
    text = kit.read_text(path)
    if text is None:
        raise kit.KitError('Could not read {}.'.format(path))
    return json.loads(text) if text.strip() else None


# ---------------------------------------------------------------- merge accepted PRs

def get_checks_state(rollup):
    # tgma/scan-size (a big diff or a deleted test) is no check to wait for: a big diff only
    # leaves the auto lane, and deleted tests are gated from the diff itself (sensitive changes).
    items = [item for item in _list(rollup) if item and not kit.is_check(_opt(item, 'context', ''), 'scan-size')]
    if not items:
        return 'green'
    failed = [item for item in items
              if _opt(item, 'conclusion') in ('FAILURE', 'CANCELLED', 'TIMED_OUT', 'ACTION_REQUIRED', 'STARTUP_FAILURE')
              or _opt(item, 'state') in ('FAILURE', 'ERROR')]
    if failed:
        return 'failed'
    pending = [item for item in items
               if (_opt(item, 'status') and _opt(item, 'status') != 'COMPLETED')
               or _opt(item, 'state') in ('PENDING', 'EXPECTED')]
    if pending:
        return 'pending'
    return 'green'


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


def stop_sensitive_merge(pr, files, deleted_tests):
    """Only the human's session merges a PR with sensitive changes or deleted test files.
    The issue stays in review, so that the present skill picks the PR up again."""
    runner_native.invoke_gh(['api', '-X', 'DELETE', 'repos/{{owner}}/{{repo}}/issues/{}/labels/merge%3Awhen-green'.format(pr['number'])],
              allow_fail=True)
    file = os.path.join(runner_state.STATE_DIR, 'pr-comment-{}.md'.format(pr['number']))
    parts = []
    if files:
        parts.append('This PR changes what runs on your PC:\n\n- ' + '\n- '.join(files))
    if deleted_tests:
        parts.append('This PR deletes test files:\n\n'
                     + '\n'.join('- `{}`'.format(runner_test_check.format_scan_text(name, 200)) for name in deleted_tests))
    runner_status.write_utf8_file(file, 'tgma runner: not merged. Run /tgma:present to review and accept these changes.\n\n'
                          + '\n\n'.join(parts))
    runner_native.invoke_gh(['pr', 'comment', str(pr['number']), '--body-file', file])
    os.remove(file)


def close_prototype_issue(pr):
    """GitHub closes an issue through 'Closes #n' only on a merge into the default branch.
    So the issue of a PR merged into a prototype branch is closed here, which lets the next
    child of that prototype start, and its status:* labels go. A failure only warns."""
    base = str(_opt(pr, 'baseRefName', ''))
    number = get_issue_number_from_branch(_opt(pr, 'headRefName'))
    if not base.lower().startswith('proto/') or number <= 0:
        return
    res = runner_native.invoke_gh(['issue', 'close', str(number), '--reason', 'completed', '--comment',
                     'tgma runner: merged into `{}` by PR #{}.'.format(base, pr['number'])], allow_fail=True)
    if res.code != 0:
        runner_status.write_log('Warning: could not close issue #{} after its merge into {}: {}'.format(number, base, res.err))
        return
    try:
        status = [name for name in (str(_opt(label, 'name', '')) for label in _list(_opt(runner_queue.get_issue_data(number), 'labels')))
                  if name.lower().startswith('status:')]
        if not status:
            return
        res = runner_native.invoke_gh(['issue', 'edit', str(number), '--remove-label', ','.join(status)], allow_fail=True)
        if res.code != 0:
            raise kit.KitError(res.err)
    except Exception as error:
        runner_status.write_log('Warning: could not remove the status labels of issue #{}: {}'.format(number, error))


def get_runner_merge_method(pr, head):
    """'--merge' for a base-branch merge into proto/*, else '--squash' (merge_method.py)."""
    return merge_method.get_pr_merge_method(runner_state.PROJECT_DIR, str(_opt(pr, 'baseRefName', '')),
                                            _opt(runner_state.CONFIG, 'baseBranch', 'main'), head)


def test_accepted_head(pr, base, head):
    """True if 'head' is the head the human accepted (.tgma/state/accepted/pr-<n>.json,
    written by the present action), or adds only clean merges of origin/<base> on top of
    it: each commit since is a merge of a base commit whose tree is exactly what git merges
    by itself. No record means not accepted. Raises when git cannot tell."""
    file = os.path.join(runner_state.STATE_DIR, 'accepted', 'pr-{}.json'.format(pr))
    if not os.path.exists(file):
        return False
    accepted = str(_opt(_read_json(file), 'head', ''))
    if accepted == head:
        return True
    runner_native.invoke_git(['fetch', '--quiet', 'origin', '--prune'])
    commit = head
    while commit != accepted:
        commit = runner_native.get_clean_merge_parent(commit, base)
        if not commit:
            return False
    return True


def invoke_merge_step():
    """Merges the accepted PRs, oldest first, as a train: one whose tests did not run on the
    current base gets the base merged in and is tested again, then merges in the same step,
    so that each merge does not leave every other accepted PR for a later pass. Returns the
    number of PRs it merged."""
    global MERGED
    MERGED = 0
    prs = _list(runner_native.invoke_gh_json(['pr', 'list', '--state', 'open', '--label', 'merge:when-green', '--limit',
                                str(runner_queue.OPEN_PR_LIMIT), '--json', 'number,headRefName,baseRefName,labels']))
    waits = runner_native.GH_WAITS
    for pr in sorted(prs, key=lambda item: item['number']):
        outcome = merge_accepted_pr(pr, waits)
        if outcome == 'updated':
            # Read again: the update puts merge:when-green back only on a green new head.
            pr = runner_native.invoke_gh_json(['pr', 'view', str(pr['number']), '--json',
                                               'number,headRefName,baseRefName,labels,state'])
            if _opt(pr, 'state') == 'OPEN' and _has_label(pr, 'merge:when-green'):
                outcome = merge_accepted_pr(pr, waits, updated=True)
        if outcome == 'merged':
            MERGED += 1
        elif outcome == 'stop':
            break
    runner_status.set_agent_status('merge', 'idle', 'Waiting for accepted PRs')
    return MERGED


def merge_accepted_pr(pr, waits, updated=False):
    """One accepted PR of invoke_merge_step: 'merged', 'updated' (the base was merged into it
    and tested, the caller reads it again), 'stop' (the step ends: a GitHub rate limit) or
    'skipped'. 'updated' is True for the second look after an update, which never updates it
    again."""
    number = pr['number']
    key = 'pr-{}'.format(number)
    # Accepted before the Claude cross-review: it merges once that review approves.
    if _has_label(pr, cross_review.CROSS_REVIEW_LABEL):
        runner_status.write_skip_log(key, 'PR #{}: waiting for the Claude cross-review, will merge later.'.format(number))
        return 'skipped'
    if runner_queue.test_issue_claimed(get_issue_number_from_branch(_opt(pr, 'headRefName')), quiet=True):
        runner_status.write_skip_log(key, 'PR #{}: a run still works on its issue, will merge later.'.format(number))
        return 'skipped'
    view = runner_native.invoke_gh_json(['pr', 'view', str(number), '--json', 'statusCheckRollup,headRefOid'])
    head = _opt(view, 'headRefOid')
    base = _opt(pr, 'baseRefName')
    try:
        covered = test_accepted_head(number, base, head)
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
    state = get_checks_state(_opt(view, 'statusCheckRollup'))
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
    # Deleted tests never merge here. Sensitive changes merge only if they are the ones the
    # human confirmed at accept: the same files with the same diff hash (a head behind the
    # base is merged here, after its test).
    files = _list(_opt(changes, 'Files'))
    deleted = [name for name in _list(_opt(changes, 'DeletedTests')) if name]
    confirmed = not deleted
    if confirmed and files:
        record = get_accepted_sensitive(number)
        confirmed = bool(record) and (test_accepted_sensitive(changes, record) or test_sensitive_rebased(number, files, record, base, head))
    if not confirmed:
        runner_status.write_log('PR #{}: changes sensitive paths or deletes tests, not merging: {}'.format(
            number, ', '.join(files + deleted)))
        runner_status.write_skip_log(key, '')
        if not runner_state.DRY_RUN:
            stop_sensitive_merge(pr, files, deleted)
        return 'skipped'
    if state == 'pending':
        runner_status.write_skip_log(key, 'PR #{}: checks pending, will merge later.'.format(number))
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
        stop_auto_merge(pr, '{}, so this PR was not merged.'.format(why), timeouts)
        return 'skipped'
    # The green tgma/test must have run on a head that holds the current base commit: else
    # merge the base into the PR and test it (the update step), and the caller looks again.
    if runner_native.invoke_git(['fetch', '--quiet', 'origin', '--prune'], allow_fail=True).code != 0:
        runner_status.write_log('PR #{}: could not fetch origin, not merging.'.format(number))
        return 'skipped'
    holds_base = runner_native.invoke_git(['merge-base', '--is-ancestor', 'origin/{}'.format(base), head], allow_fail=True)
    if holds_base.code > 1:
        runner_status.write_log('PR #{}: could not compare its head with origin/{}, not merging.'.format(number, base))
        return 'skipped'
    if holds_base.code == 1:
        if updated:
            # The base moved again during the test (a merge by the present skill or by hand).
            runner_status.write_skip_log(key, 'PR #{}: the base moved during its test, will merge later.'.format(number))
            return 'skipped'
        runner_status.write_log('PR #{}: its tests did not run on the current {}: merging it in and testing again.'.format(number, base))
        try:
            runner_update.update_review_pr(pr, base)
        except Exception as error:
            runner_status.write_log('Warning: could not update PR #{} with origin/{}: {}'.format(number, base, error))
            return 'skipped'
        return 'updated'
    runner_status.set_agent_status('merge', 'working', 'Merging PR #{}'.format(number))
    merge = runner_native.invoke_gh(['pr', 'merge', str(number), get_runner_merge_method(pr, head), '--delete-branch',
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
        close_prototype_issue(pr)
        return 'merged'
    runner_status.write_log('PR #{}: merge failed: {}'.format(number, merge.err.strip()))
    stop_auto_merge(pr, 'the merge failed (conflict or branch protection): {}'.format(merge.err.strip()))
    return 'skipped'


def invoke_health_step():
    """Appends one line to .tgma/state/health.jsonl after a merge (health_metrics.py). The
    main run only. A failure only warns."""
    if runner_state.WORKER_RUN or runner_state.DRY_RUN:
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
    takes the strictest lane. A config value counts only if it is exactly true. A child PR
    of a prototype (in_prototype) takes the auto lane whatever its type, unless
    autoMerge.prototypes.enabled is set to something other than true: the adopt PR is the
    review."""
    labels = [str(label) for label in _list(labels)]
    overrides = _list(overrides)
    if _contains(overrides, 'merge:present'):
        return {'lane': 'present', 'reason': 'label merge:present'}
    if _contains(overrides, 'merge:auto'):
        return {'lane': 'auto', 'reason': 'label merge:auto'}
    if in_prototype:
        if _opt(_opt(auto_merge, 'prototypes', None), 'enabled', True) is True:
            return {'lane': 'auto', 'reason': 'child of a prototype, allowed by autoMerge.prototypes'}
    keys = {'type:bug': 'fixes', 'type:chore': 'fixes', 'type:workflow': 'fixes',
            'type:tweak': 'featureChanges', 'type:feature': 'newFeatures'}
    defaults = {'fixes': True, 'featureChanges': False, 'newFeatures': False}
    # Sort-Object -Unique: sorted and deduplicated without regard to case.
    types = []
    for label in sorted([label for label in labels if label.lower() in keys], key=str.lower):
        if not _contains(types, label):
            types.append(label)
    if not types:
        return {'lane': 'present', 'reason': 'no type label'}
    for type in types:
        key = keys[type.lower()]
        if _opt(auto_merge, key, defaults[key]) is not True:
            return {'lane': 'present', 'reason': '{}, and autoMerge.{} is not true'.format(type, key)}
    return {'lane': 'auto', 'reason': ', '.join(types) + ', allowed by autoMerge'}


def test_trusted_label(number, label, gh=None):
    """True if the last time the label was added to the issue, it was by someone with write
    access to the repository. gh runs one gh call (an argument list) and returns a result
    with code and out without raising: the runner's invoke_gh, or another caller's plain gh.
    A failed events read raises, so that no caller takes a lost override for an ignored one."""
    if gh is None:
        def gh(arguments):
            return runner_native.invoke_gh(arguments, allow_fail=True)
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
    res = gh(['api', 'repos/{{owner}}/{{repo}}/collaborators/{}/permission'.format(login), '--jq', '.permission'])
    return res.code == 0 and str(res.out).strip().lower() in ('admin', 'maintain', 'write')


def get_auto_merge_changes(pr, plain=False):
    """The paths of the PR that keep it out of the auto lane, with the head that was
    checked: the dict of sensitive_changes.get_sensitive_changes (Head, Files, DeletedTests,
    Violations, Fingerprint). plain: every sensitive path, as the present lane counts them
    (for test_accepted_sensitive)."""
    return sensitive_changes.get_sensitive_changes(pr=pr, project_dir=runner_state.PROJECT_DIR, auto_merge=not plain)


def get_accepted_sensitive(pr):
    """The sensitive diff the human accepted for the PR (the present action writes it on
    Accept of a conflict), or None. It is read from the runner's state only: never from a
    worktree or a comment."""
    file = os.path.join(runner_state.STATE_DIR, 'accepted-sensitive', 'pr-{}.json'.format(pr))
    if not os.path.exists(file):
        return None
    record = kit.read_json(file)
    if not str(_opt(record, 'fingerprint', '')):
        return None
    return record


def test_accepted_sensitive(changes, accepted):
    """True if the files of the PR that count as sensitive, and the diff of each against
    the base, are exactly those the human accepted."""
    files = sorted(str(name) for name in _list(_opt(changes, 'Files')) if name)
    expected = sorted(str(name) for name in _list(_opt(accepted, 'files')) if name)
    if not files or '\n'.join(files) != '\n'.join(expected):
        return False
    return str(_opt(changes, 'Fingerprint', '')) == str(_opt(accepted, 'fingerprint', ''))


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


def get_auto_merge_blocker(pr, number):
    """Why the PR of the issue cannot merge in the auto lane, or '' if it can. 'lane' is the
    reason of the lane, for the log and the comment."""
    result = {'blocker': '', 'lane': '', 'comment': ''}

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
    if not _contains(labels, 'status:in-review'):
        return blocked('its issue is not status:in-review')
    overrides = []
    for label in [label for label in labels if label.lower() in ('merge:auto', 'merge:present')]:
        if test_trusted_label(number, label):
            overrides.append(label)
        else:
            runner_status.write_log('PR #{}: ignoring {}, not added by someone with write access.'.format(pr['number'], label))
    head = str(_opt(pr, 'headRefOid', ''))
    lane = get_merge_lane(labels, overrides, _opt(runner_state.CONFIG, 'autoMerge', None),
                          str(_opt(pr, 'baseRefName', '')).lower().startswith('proto/'))
    result['lane'] = lane['reason']
    # A sensitive PR the human accepted, sent back only to merge the base branch, may merge if
    # its sensitive diff is the accepted one (checked below). merge:present always wins.
    accepted = None
    if not _contains(overrides, 'merge:present'):
        accepted = get_accepted_sensitive(pr['number'])
    if lane['lane'] != 'auto' and not accepted:
        return blocked('present lane ({})'.format(lane['reason']))
    if accepted:
        result['lane'] = 'sensitive changes accepted by the human, unchanged'

    review_file = os.path.join(runner_state.STATE_DIR, 'reviews', 'issue-{}.json'.format(number))
    if not os.path.exists(review_file):
        return blocked('no reviewer verdict')
    review = _read_json(review_file)
    # A type mismatch keeps the PR in the present lane, whatever the verdict.
    mismatch = str(_opt(review, 'typeMismatch', ''))
    if bool(_opt(review, 'typeLabelMissing', False)):
        return blocked('type label not passed to the reviewer',
                       'not merged automatically: type label not passed to the reviewer')
    if mismatch:
        return blocked('type mismatch: {}'.format(mismatch), 'not merged automatically: type mismatch: {}'.format(mismatch))
    if str(_opt(review, 'verdict', '')) != 'approve':
        return blocked("reviewer verdict is '{}'".format(_opt(review, 'verdict', '')))
    if str(_opt(review, 'head', '')) != head:
        return blocked('the reviewer did not see the current head')

    # Only a passing security verdict for this head and PR (the security review) lets it merge.
    security_file = security_review.get_security_file(number)
    if not os.path.exists(security_file):
        return blocked('no security verdict')
    security = kit.read_json(security_file)
    if not security and not isinstance(security, dict):
        return blocked('the security verdict cannot be read')
    security_verdict = str(_opt(security, 'verdict', ''))
    if security_verdict not in ('ok', 'not-needed'):
        return blocked("security verdict is '{}'".format(security_verdict))
    if str(_opt(security, 'head', '')) != head:
        return blocked('security verdict is for an older head')
    security_pr = _opt(security, 'pr', None)
    if security_pr is not None and str(security_pr) != str(pr['number']):
        return blocked('the security verdict is for another PR')

    rollup = [item for item in _list(_opt(pr, 'statusCheckRollup')) if item]
    tests = [item for item in rollup if kit.is_check(_opt(item, 'context', ''), 'test')]
    if not tests:
        return blocked('no tgma/test status')
    state = get_checks_state(rollup)
    own = [item for item in rollup if any(kit.is_check(_opt(item, 'context', ''), name) for name in ('test', 'scan'))]
    # The runner sends only its own failures back: another failed check would wait unseen.
    if state == 'failed' and get_checks_state(own) != 'failed':
        return blocked('a CI check failed: a person decides')
    if state != 'green':
        return blocked('checks are {}'.format(state))
    if [item for item in rollup
            if kit.is_check(_opt(item, 'context', ''), 'scan-size') and str(_opt(item, 'state', '')) != 'SUCCESS']:
        return blocked('the diff scan found findings (tgma/scan-size): a person decides')

    if accepted:
        changes = get_auto_merge_changes(pr['number'], plain=True)
        if _opt(changes, 'Head') != _opt(pr, 'headRefOid'):
            return blocked('head moved')
        violations = [text for text in _list(_opt(changes, 'Violations')) if text]
        if violations:
            return blocked('stub rule violated: ' + '; '.join(violations))
        if not test_accepted_sensitive(changes, accepted):
            return blocked('its sensitive changes are not the ones the human accepted: they go back to the presentation')
        return result
    changes = get_auto_merge_changes(pr['number'])
    if _opt(changes, 'Head') != _opt(pr, 'headRefOid'):
        return blocked('head moved')
    violations = [text for text in _list(_opt(changes, 'Violations')) if text]
    if violations:
        return blocked('stub rule violated: ' + '; '.join(violations))
    deleted = [name for name in _list(_opt(changes, 'DeletedTests')) if name]
    if deleted:
        return blocked('it deletes test files, a person decides: ' + ', '.join(deleted))
    files = _list(_opt(changes, 'Files'))
    if files:
        return blocked('it changes paths kept out of the auto lane: ' + ', '.join(files))
    return result


# Conflicts in a row on the same PR, at which the auto merge step asks the human (needs:human)
# instead of sending the issue back to ready.
AUTO_MERGE_MAX_CONFLICTS = 3


def get_conflict_count(pr):
    """.tgma/state/merge-conflicts.json: per PR number, the conflicts in a row seen by the
    auto merge step."""
    path = os.path.join(runner_state.STATE_DIR, 'merge-conflicts.json')
    if not os.path.exists(path):
        return 0
    try:
        return int(_opt(_read_json(path), str(pr), 0))
    except Exception:
        return 0


def set_conflict_count(pr, count):
    path = os.path.join(runner_state.STATE_DIR, 'merge-conflicts.json')
    counts = {}
    if os.path.exists(path):
        try:
            for name, value in _read_json(path).items():
                counts[name] = int(value)
        except Exception:
            pass
    if count <= 0:
        if str(pr) not in counts:
            return
        del counts[str(pr)]
    else:
        counts[str(pr)] = count
    runner_status.write_utf8_file(path, kit.to_json(counts, None))


def invoke_auto_merge_step():
    """Merges the PRs of issues in the auto lane: approved by the reviewer, a passing
    security verdict, tgma/test green, and no path that is always presented. Every other PR
    waits for the present skill."""
    global AUTO_MERGED
    AUTO_MERGED = 0
    prs = _list(runner_native.invoke_gh_json(['pr', 'list', '--state', 'open', '--limit', '100', '--json',
                                'number,headRefName,headRefOid,baseRefName,isDraft,isCrossRepository,labels,statusCheckRollup']))
    # A PR merged or closed is no longer listed.
    runner_status.clear_skip_logs('pr', [int(pr['number']) for pr in prs if pr])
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
        if runner_queue.test_issue_claimed(number, quiet=True):
            runner_status.write_skip_log(key, 'PR #{}: not merged automatically: a run still works on its issue.'.format(pr_number))
            continue
        try:
            check = get_auto_merge_blocker(pr, number)
        except Exception as error:
            runner_status.write_log('PR #{}: could not check the auto lane, not merging: {}'.format(pr_number, error))
            continue
        # As in invoke_merge_step: after a wait, the PR list is old.
        if runner_native.GH_WAITS != waits:
            break
        if check['blocker']:
            runner_status.write_skip_log(key, 'PR #{}: not merged automatically: {}.'.format(pr_number, check['blocker']))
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
        if runner_state.DRY_RUN:
            runner_status.write_log('Dry run: would merge PR #{} in the auto lane ({}).'.format(pr_number, check['lane']))
            continue

        runner_status.set_agent_status('merge', 'working', 'Merging PR #{}'.format(pr_number))
        merge = runner_native.invoke_gh(['pr', 'merge', str(pr_number), get_runner_merge_method(pr, _opt(pr, 'headRefOid')),
                           '--delete-branch', '--match-head-commit', _opt(pr, 'headRefOid')], allow_fail=True)
        file = os.path.join(runner_state.STATE_DIR, 'pr-comment-{}.md'.format(pr_number))
        view = {'state': '', 'mergeable': ''}
        res = runner_native.invoke_gh(['pr', 'view', str(pr_number), '--json', 'state,mergeable'], allow_fail=True)
        if res.code == 0 and res.out:
            view = json.loads(res.out)
        # gh may fail after the merge itself, on a local git step such as deleting the branch.
        if merge.code == 0 or _opt(view, 'state') == 'MERGED':
            runner_status.write_log('PR #{}: merged in the auto lane ({}).'.format(pr_number, check['lane']))
            AUTO_MERGED += 1
            close_prototype_issue(pr)
            set_conflict_count(pr_number, 0)
            try:
                os.remove(os.path.join(runner_state.STATE_DIR, 'accepted-sensitive', 'pr-{}.json'.format(pr_number)))
            except OSError:
                pass
            runner_status.write_utf8_file(file, 'tgma runner: merged in the auto lane ({}): the reviewer approved this head, '
                                  'its security verdict passed and `tgma/test` is green.'.format(check['lane']))
        elif runner_native.test_gh_rate_limit(merge.err):
            # Not replayed (invoke_gh): no block, the next pass runs the whole gate again.
            runner_status.write_log('PR #{}: merge refused by the GitHub rate limit, the next pass checks it again.'.format(pr_number))
            break
        else:
            err = merge.err.strip()
            if _opt(view, 'mergeable') == 'CONFLICTING':
                conflicts = get_conflict_count(pr_number) + 1
                set_conflict_count(pr_number, conflicts)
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
    runner_status.set_agent_status('merge', 'idle', 'Waiting for accepted PRs')


def invoke_tracker_step():
    """Closes each open status:accepted tracker (an issue with children, "Part of #<n>." in
    their body) whose children are all closed, whatever closed them. Children are of any
    state. A type:prototype epic is left to the present skill, and so is a tracker of an
    untrusted author. A milestone epic (with an "## Exit criteria" section) is left to the
    milestone gate (gate.py). Returns the number of trackers it closed."""
    closed = 0
    issues = [issue for issue in _list(runner_native.invoke_gh_json(['issue', 'list', '--state', 'all', '--limit', '1000', '--json',
                                                       'number,title,state,body,labels'])) if issue]
    children = {}
    for issue in issues:
        match = re.search(r'^\s*Part of #(\d+)\.', str(_opt(issue, 'body', '')), re.IGNORECASE)
        if match:
            children.setdefault(int(match.group(1)), []).append(issue)
    for issue in issues:
        number = int(issue['number'])
        if _opt(issue, 'state') != 'OPEN' or number not in children:
            continue
        names = [str(_opt(label, 'name', '')) for label in _list(_opt(issue, 'labels'))]
        if not _contains(names, 'status:accepted') or _contains(names, 'type:prototype'):
            continue
        # A milestone epic is closed by the milestone gate (gate.py), once it passed.
        if runner_queue.get_exit_criteria(str(_opt(issue, 'body', ''))) is not None:
            continue
        # A child counts only when its author is trusted: anyone can open "Part of #n." (REST, as below).
        kids = sorted([kid for kid in children[number]
                       if runner_queue.test_trusted_author(runner_queue.get_issue_data(int(kid['number'])))],
                      key=lambda kid: int(kid['number']))
        if not kids:
            continue
        if [kid for kid in kids if _opt(kid, 'state') == 'OPEN']:
            continue
        # gh issue list has no authorAssociation field: read it through the REST API.
        if not runner_queue.test_trusted_author(runner_queue.get_issue_data(number)):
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
