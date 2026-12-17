"""Brings the PRs in review that the runner can merge, and the open prototype branches, up to
date with the base branch.
"""
import json
import os
import re
import time

import block_triage
import kit
import runner_merge
import runner_native
import runner_queue
import runner_state
import runner_status
import runner_test_check
import runner_ticket_setup
import toolchain_files

# Conflict-resolution attempts per issue, in .tgma/state/conflict-attempts.json:
# { "<issue>": { attempts; sha } }, sha being the base commit of the last attempt. After
# CONFLICT_ATTEMPT_CAP attempts sent back that did not end in a branch holding their base
# commit, the issue escalates to needs:human. A branch that holds it resets its count.
CONFLICT_ATTEMPT_CAP = 2

# Between two reads of a PR whose new head GitHub does not show yet.
HEAD_POLL_SECONDS = 5

_ACCEPT_LABEL = 'merge:when-green'
_ACCEPT_LABEL_ENDPOINT = 'repos/{{owner}}/{{repo}}/issues/{}/labels/merge%3Awhen-green'


def _label_names(item):
    return [str(runner_native.get_opt(label, 'name', '')) for label in runner_native._list(runner_native.get_opt(item, 'labels'))]


def _contains(names, name):
    """PowerShell's -contains on texts: case ignored."""
    return str(name).lower() in [str(item).lower() for item in names]


def _same(text, other):
    """PowerShell's -eq on two texts: case ignored."""
    return str(text).lower() == str(other).lower()


def _log_stamp():
    """Get-Date -Format 'yyyyMMdd-HHmmss': the local time."""
    return kit.utc_now().astimezone().strftime('%Y%m%d-%H%M%S')


# ---------------------------------------------------------------- update PRs in review

def get_review_prs(base=''):
    """The open PRs into the base branch whose issue is status:in-review. A fork can use the
    same branch name: ignore it."""
    issues = runner_native._list(runner_native.invoke_gh_json(
        ['issue', 'list', '--state', 'open', '--label', 'status:in-review', '--limit', kit.GH_LIST_LIMIT, '--json', 'number,labels']))
    # A needs:human issue waits for the human: the runner leaves its PR alone.
    numbers = [runner_native._int(runner_native.get_opt(issue, 'number', 0)) for issue in issues
               if issue and not _contains(_label_names(issue), block_triage.NEEDS_HUMAN_LABEL)]
    if not numbers:
        return []
    prs = runner_native._list(runner_native.invoke_gh_json(
        ['pr', 'list', '--state', 'open', '--base', base, '--limit', kit.GH_LIST_LIMIT, '--json',
         'number,headRefName,headRefOid,baseRefName,isDraft,isCrossRepository,labels,statusCheckRollup']))
    return [pr for pr in prs
            if pr and not runner_native.get_opt(pr, 'isCrossRepository', False)
            and runner_merge.get_issue_number_from_branch(runner_native.get_opt(pr, 'headRefName', '')) in numbers]


def get_current_review_pr(number=0):
    """The PR read again, if it is still open and its issue still in review. None otherwise:
    the human can accept, restart or refuse it while the PRs are updated one by one."""
    pr = runner_native.invoke_gh_json(['pr', 'view', str(runner_native._int(number)), '--json', 'number,headRefName,state,labels'])
    if not _same(runner_native.get_opt(pr, 'state', ''), 'OPEN'):
        return None
    issue = runner_native.invoke_gh_json(
        ['issue', 'view', str(runner_merge.get_issue_number_from_branch(runner_native.get_opt(pr, 'headRefName', ''))), '--json', 'state,labels'])
    if _same(runner_native.get_opt(issue, 'state', ''), 'OPEN') and _contains(_label_names(issue), 'status:in-review'):
        return pr
    return None


def add_pr_comment(pr=0, body=''):
    """The body should start with 'tgma runner:', so that the improver ranks it as the
    runner's."""
    pr = runner_native._int(pr)
    file = os.path.join(runner_state.STATE_DIR, 'pr-comment-{}.md'.format(pr))
    runner_status.write_utf8_file(file, body)
    runner_native.invoke_gh(['pr', 'comment', str(pr), '--body-file', file])
    os.remove(file)


def add_submodule_comment(pr=0, worktree=''):
    """Says on the PR which submodules of its head 'worktree' does not have as the branch
    records them. A failure only warns."""
    try:
        refused = runner_native.get_refused_submodules(worktree)
        if refused:
            add_pr_comment(pr, (
                'tgma runner: unattended runs clone only the submodule URLs and commits of the base branch, so the '
                'agent and the tests did not have these changes of this PR:\n\n- ') + '\n- '.join(refused))
    except Exception as error:
        runner_status.write_log('Warning: could not report the refused submodules on PR #{}: {}'.format(pr, error))


def remove_accept_after_rerun(pr=0, sha=''):
    """An accept does not cover a head that passed tgma/test only on a timeout rerun, not even
    one given while the tests ran: the merge step ignores merge:present. False when the label
    may still be on: the caller then leaves tgma/test pending."""
    pr = runner_native._int(pr)
    res = runner_native.invoke_gh(['api', '-X', 'DELETE', _ACCEPT_LABEL_ENDPOINT.format(pr)], allow_fail=True)
    if res.code != 0 and not re.search('Label does not exist', '{} {}'.format(res.err, res.out), re.IGNORECASE):
        runner_status.write_log('Warning: could not remove merge:when-green from PR #{}: {}'.format(pr, res.err))
        return False
    # The label is off: a failed comment must not keep the status pending.
    try:
        add_pr_comment(pr, 'tgma runner: `tgma/test` passed on the head {} only on a timeout rerun, so `merge:when-green` is off. '
                           'Accept the PR (again) to merge it.'.format(sha))
    except Exception as error:
        runner_status.write_log('Warning: could not comment on PR #{}: {}'.format(pr, error))
    return True


def get_conflict_attempts():
    """{ '<issue>': {'attempts': int, 'sha': str} }, empty when the file is missing. A file
    that cannot be read warns, and what was read before the fault is kept."""
    result = {}
    file = os.path.join(runner_state.STATE_DIR, 'conflict-attempts.json')
    if not os.path.exists(file):
        return result
    try:
        with open(file, encoding='utf-8-sig') as stream:
            text = stream.read()
        if not text.strip():
            raise ValueError('the file is empty.')
        data = json.loads(text)
        if isinstance(data, dict):
            for name, value in data.items():
                sha = runner_native.get_opt(value, 'sha', '')
                result[name] = {'attempts': runner_native._int(runner_native.get_opt(value, 'attempts')), 'sha': str(sha)}
    except Exception as error:
        runner_status.write_log('Warning: could not read conflict-attempts.json: {}'.format(error))
    return result


def save_conflict_attempts(attempts=None):
    # The line ends of ConvertTo-Json, which the PowerShell runner writes.
    text = kit.to_json(attempts if attempts is not None else {}).replace('\n', os.linesep)
    runner_status.write_utf8_file(os.path.join(runner_state.STATE_DIR, 'conflict-attempts.json'), text)


def clear_conflict_attempts(issue=0):
    attempts = get_conflict_attempts()
    key = str(runner_native._int(issue))
    if key not in attempts:
        return
    del attempts[key]
    save_conflict_attempts(attempts)


def get_remote_base_sha(base=''):
    """The tip of the base branch on origin, to see whether it moved since the last update
    step."""
    res = runner_native.invoke_git(['ls-remote', 'origin', 'refs/heads/{}'.format(base)], allow_fail=True)
    if res.code != 0 or not res.out:
        return ''
    return re.split(r'\s+', res.out)[0].strip()


def test_base_branch_moved(base=''):
    sha = get_remote_base_sha(base)
    if not sha:
        return False
    file = os.path.join(runner_state.STATE_DIR, 'update-base-sha')
    if not os.path.exists(file):
        return True
    with open(file, encoding='utf-8-sig') as stream:
        return not _same(stream.read().strip(), sha)


def stop_conflicting_pr(pr=None, base='', files=None):
    """Comments the conflicted files, once per base commit, and sends the issue back to the
    implementer, whose iteration merges the base branch and resolves them. merge:when-green
    goes: the resolution needs its own review and tests. The accept itself stays on record
    (runner_merge.keep_accept_over_conflict)."""
    files = [str(file) for file in runner_native._list(files)]
    number = runner_native.get_opt(pr, 'number', '')
    accepted = _contains(_label_names(pr), _ACCEPT_LABEL)
    if accepted:
        runner_native.invoke_gh(['api', '-X', 'DELETE', _ACCEPT_LABEL_ENDPOINT.format(number)], allow_fail=True)
    sha = runner_native.invoke_git(['rev-parse', 'origin/{}'.format(base)]).out.strip()
    marker = '<!-- tgma:base-conflict {} -->'.format(sha)
    issue = runner_merge.get_issue_number_from_branch(runner_native.get_opt(pr, 'headRefName', ''))
    attempts = get_conflict_attempts()
    entry = attempts.get(str(issue)) or {'attempts': 0, 'sha': ''}
    if not _same(entry['sha'], sha) and entry['attempts'] >= CONFLICT_ATTEMPT_CAP:
        # No file name in the reason: the triage would read 'runner_quota_sleep.py' as a quota block.
        reason = 'PR #{} still conflicts with origin/{} after {} resolution attempts. Resolve the conflicts by hand.'.format(
            number, base, CONFLICT_ATTEMPT_CAP)
        add_pr_comment(number, 'tgma runner: {} Conflicted files:\n\n- '.format(reason) + '\n- '.join(files))
        block_triage.invoke_block_triage('runner', issue, reason, None, 'human', reason)
        return
    explained = [comment for comment in runner_native.invoke_gh_list('repos/{{owner}}/{{repo}}/issues/{}/comments'.format(number))
                 if runner_queue.test_trusted_author(comment) and kit.has_marker(runner_native.get_opt(comment, 'body', ''), marker)]
    if not explained:
        add_pr_comment(number, (
            'tgma runner: merging `origin/{base}` (commit {sha}) into this branch gives conflicts, so nothing was pushed. '
            'The issue goes back to `status:ready`: the next iteration resolves them, and no other change is asked for. '
            'Conflicted files:\n\n- ').format(base=base, sha=sha) + '\n- '.join(files) + '\n\n' + marker)
    if accepted:
        runner_merge.keep_accept_over_conflict(number, issue)
    runner_native.set_issue_status(issue, 'status:ready')
    # Counted only once the issue is sent back.
    if not _same(entry['sha'], sha):
        attempts[str(issue)] = {'attempts': entry['attempts'] + 1, 'sha': sha}
        save_conflict_attempts(attempts)


def update_review_pr(pr=None, base=''):
    """Merges origin/<base> into the branch of a PR, in a temporary worktree and without
    Claude, then pushes and tests the result. A merge and a plain push, never a rebase or a
    force push: a branch that moved meanwhile refuses the push."""
    branch = runner_native.get_opt(pr, 'headRefName', '')
    pr_number = runner_native.get_opt(pr, 'number', '')
    number = runner_merge.get_issue_number_from_branch(branch)
    # A branch that holds the base commit of the last attempt had that conflict resolved.
    entry = get_conflict_attempts().get(str(number))
    if entry and runner_native.invoke_git(['merge-base', '--is-ancestor', entry['sha'], 'origin/{}'.format(branch)], allow_fail=True).code == 0:
        clear_conflict_attempts(number)
    up_to_date = runner_native.invoke_git(['merge-base', '--is-ancestor', 'origin/{}'.format(base), 'origin/{}'.format(branch)], allow_fail=True)
    if up_to_date.code == 0:
        return
    if up_to_date.code != 1:
        raise kit.KitError('Could not compare origin/{} with origin/{}. {}'.format(branch, base, up_to_date.err))

    runner_status.set_agent_status('merge', 'working', 'Merging {} into PR #{}'.format(base, pr_number))
    log_name = '{}-issue-{}-merge'.format(_log_stamp(), number)
    log_base = os.path.join(runner_state.LOG_DIR, log_name)
    # Not the folder of a ticket, which an interactive session may be using.
    worktree = os.path.join(runner_state.WORKTREES_ROOT, 'merge-{}'.format(number))
    os.makedirs(runner_state.WORKTREES_ROOT, exist_ok=True)
    runner_ticket_setup.remove_worktree(worktree)
    try:
        installed = runner_ticket_setup.new_ticket_worktree(worktree, '', base, 'origin/{}'.format(branch), log_base)
        if not installed:
            runner_status.write_log('Warning: toolchain.install failed for PR #{}. Log: .tgma/state/logs/{}.install.log'.format(pr_number, log_name))
        conflicts = [str(file) for file in runner_native._list(
            runner_ticket_setup.merge_base_branch(worktree, base, 'Merge origin/{} into {}'.format(base, branch), log_base))]
        if conflicts:
            runner_native.invoke_git(['merge', '--abort'], work_dir=worktree)
        # Read again just before acting. A push would bring a deleted branch back.
        current = get_current_review_pr(pr_number)
        if not current or not runner_native.invoke_git(['ls-remote', 'origin', 'refs/heads/{}'.format(branch)]).out:
            runner_status.write_log('PR #{}: no longer in review, or its branch is gone: nothing pushed.'.format(pr_number))
            return
        if conflicts:
            runner_status.write_log('PR #{}: merging origin/{} gives conflicts, nothing pushed: {}'.format(pr_number, base, ', '.join(conflicts)))
            stop_conflicting_pr(current, base, conflicts)
            return
        push_and_test(current, branch, base, worktree, log_base, 'the merge of `origin/{}`'.format(base),
                      '`origin/{}` is merged into this branch and pushed'.format(base),
                      lambda: runner_status.write_log('PR #{}: merged origin/{} into {} and pushed.'.format(pr_number, base, branch)))
    finally:
        runner_ticket_setup.remove_worktree(worktree)


def get_confirmed_head(pr, base, worktree, accepted):
    """The commit just pushed from 'worktree' when it changes toolchain files that the human
    confirmed for it (runner_merge.test_toolchain_confirmed), so that its tests may run now, else
    ''. 'accepted': the runner took merge:when-green off for this push. A failure only warns: the
    head then gets the toolchain marker, and invoke_pr_check_step looks at it again."""
    try:
        if (not runner_test_check.get_changed_toolchain_file(worktree, base)
                or runner_native.get_opt(runner_merge.get_accepted_sensitive(pr), 'run') is not True):
            return ''
        head = runner_native.invoke_git(['rev-parse', 'HEAD'], work_dir=worktree).out.strip()
        # GitHub may need a moment to show a pushed head.
        for attempt in range(3):
            if attempt:
                time.sleep(HEAD_POLL_SECONDS)
            shown = runner_native.invoke_gh_json(['pr', 'view', str(pr), '--json', 'headRefOid'])
            if _same(runner_native.get_opt(shown, 'headRefOid', ''), head):
                return head if runner_merge.test_toolchain_confirmed(pr, base, head, accepted) else ''
        raise kit.KitError('GitHub does not show the head {} yet'.format(head))
    except Exception as error:
        runner_status.write_log('Warning: could not check the confirmed toolchain of PR #{}: {}'.format(pr, error))
        return ''


def push_and_test(current, branch, base, worktree, log_base, what, pushed, on_pushed):
    """Pushes the HEAD of 'worktree', a commit of the runner, to the branch of the PR 'current'
    (just read again), then tests it, with its own toolchain when the human confirmed it
    (get_confirmed_head). 'what' and 'pushed' name the change in the comments of a failure;
    'on_pushed' is called right after the push."""
    pr_number = runner_native.get_opt(current, 'number', '')
    number = runner_merge.get_issue_number_from_branch(branch)
    accepted = _contains(_label_names(current), _ACCEPT_LABEL)
    if runner_ticket_setup.stop_workflow_push(
            number, worktree, [base], kept='Only {} is missing from `{}` on origin.'.format(what, branch)):
        # Else every merge step would prepare and refuse the same push.
        if accepted:
            runner_native.invoke_gh(['api', '-X', 'DELETE', _ACCEPT_LABEL_ENDPOINT.format(pr_number)], allow_fail=True)
        return
    # The label stays off until the new head has its tgma/test status, and for good if the push
    # or that status fails.
    if accepted:
        # A label left on a head held after a timeout rerun is no accept to restore.
        old = runner_native.invoke_git(['rev-parse', 'origin/{}'.format(branch)]).out.strip()
        statuses = [status for status in runner_native.invoke_gh_list('repos/{{owner}}/{{repo}}/commits/{}/statuses'.format(old))
                    if _same(runner_native.get_opt(status, 'context', ''), 'tgma/test')]
        if runner_test_check.test_accept_held(statuses):
            # Not removed: nothing is pushed, so that the held head stays pending.
            if not remove_accept_after_rerun(pr_number, old):
                return
            accepted = False
    if accepted:
        runner_native.invoke_gh(['api', '-X', 'DELETE', _ACCEPT_LABEL_ENDPOINT.format(pr_number)], allow_fail=True)
    try:
        runner_native.invoke_git(['push', 'origin', 'HEAD:refs/heads/{}'.format(branch)], work_dir=worktree)
    except Exception:
        if accepted:
            add_pr_comment(pr_number, 'tgma runner: could not push {}, and `merge:when-green` is removed. '
                                      'Accept the PR again.'.format(what))
        raise
    on_pushed()
    try:
        confirmed_head = get_confirmed_head(pr_number, base, worktree, accepted)
        if confirmed_head:
            # It installs with its own toolchain, as in invoke_pr_check_step: the worktree holds the base branch's install.
            runner_ticket_setup.remove_worktree(worktree)
            if not runner_ticket_setup.new_ticket_worktree(worktree, '', base, confirmed_head, log_base, install_on_start=True):
                runner_status.write_log('Warning: toolchain.install failed for PR #{}. Log: {}.install.log'.format(pr_number, log_base))
        check = runner_test_check.invoke_test_check(number, worktree, log_base, 'merge', base, accept_pr=runner_native._int(pr_number),
                                                    toolchain_confirmed=bool(confirmed_head))
    except Exception:
        # Later runs do not push this change again: say so on the PR.
        add_pr_comment(pr_number, (
            'tgma runner: {}, but the new head has no test result: '
            '`tgma/test` is missing or pending (see `.tgma/state/runner.log`). Test this head before you '
            'accept the PR.').format(pushed))
        raise
    rerun = bool(check and runner_native.get_opt(check, 'passed_on_rerun', False))
    # The marker on an accepted toolchain PR (get_confirmed_head said no): invoke_pr_check_step or
    # the merge step handles it, so nothing failed yet. The scan is commented all the same.
    report = check
    if (accepted and check and toolchain_files.get_marker_file([dict(check, context='tgma/test')])
            and runner_merge.get_accepted_sensitive(pr_number)):
        report = dict(check, state='pending')
    runner_test_check.add_test_failure_comment(str(pr_number), report)
    # The tests take time: the PR may have been restarted or sent back meanwhile.
    if accepted and not rerun and get_current_review_pr(pr_number):
        runner_native.invoke_gh(['api', '-X', 'POST', 'repos/{{owner}}/{{repo}}/issues/{}/labels'.format(pr_number),
                                 '-f', 'labels[]=merge:when-green'])


def get_unclaimed_review_prs():
    """The numbers of the PRs in review whose issue no other run holds."""
    base = runner_native.get_opt(runner_state.CONFIG, 'baseBranch', 'main')
    return [pr['number'] for pr in get_review_prs(base)
            if not runner_queue.test_issue_claimed(
                runner_merge.get_issue_number_from_branch(runner_native.get_opt(pr, 'headRefName', '')), quiet=True)]


def test_runner_merges(pr):
    """True for a PR that the human accepted, or that the auto lane can merge on its current
    head. Any other PR in review waits for the human: it is updated once accepted."""
    if _contains(_label_names(pr), _ACCEPT_LABEL):
        return True
    if runner_native.get_opt(pr, 'isDraft', False):
        return False
    number = runner_merge.get_issue_number_from_branch(runner_native.get_opt(pr, 'headRefName', ''))
    return not runner_merge.get_auto_merge_blocker(pr, number)['blocker']


def invoke_update_step(only=None):
    """Brings the PRs in review that the runner can merge (test_runner_merges) up to date with
    the base branch. A PR that fails only logs a warning, and the others still get their turn.
    'only' holds the numbers of the PRs that may be updated (None: all). When one is left out,
    the base commit is not stored, so that the next start looks again."""
    base = runner_native.get_opt(runner_state.CONFIG, 'baseBranch', 'main')
    if runner_state.DRY_RUN:
        runner_status.write_log('Dry run: would merge origin/{} into the accepted and auto lane PRs in review.'.format(base))
        return
    prs = runner_native._list(get_review_prs(base))
    seen = get_remote_base_sha(base)
    if only is not None:
        kept = [pr for pr in prs if pr['number'] in only]
        if len(kept) < len(prs):
            seen = ''
        prs = kept
    if prs:
        runner_native.invoke_git(['fetch', 'origin', '--prune'])
    for pr in prs:
        if runner_status.test_paused():
            break
        try:
            if test_runner_merges(pr):
                update_review_pr(pr, base)
        except Exception as error:
            runner_status.write_log('Warning: could not update PR #{} with origin/{}: {}'.format(runner_native.get_opt(pr, 'number', ''), base, error))
    # Paused: the PRs not reached keep the next start's check alive.
    if seen and not runner_status.test_paused():
        runner_status.write_utf8_file(os.path.join(runner_state.STATE_DIR, 'update-base-sha'), seen)
    runner_status.set_agent_status('merge', 'idle', 'Waiting for accepted PRs')


# ---------------------------------------------------------------- prototype branches

_PROTOTYPE_BRANCH = re.compile(r'^[ \t]*Branch:[ \t]*(proto/[a-z0-9][a-z0-9-]*)[ \t]*\r?$', re.MULTILINE)
_CONTROL_CHARACTERS = re.compile('[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')


def get_open_prototypes():
    """The proto/<slug> branches of the open type:prototype epics of trusted authors, named
    by the `Branch: proto/<slug>` line of the epic body and still on origin: a list of
    {'epic': number, 'branch': name}."""
    res = runner_native.invoke_gh(['api', '--paginate', 'repos/{owner}/{repo}/issues?state=open&labels=type%3Aprototype&per_page=100',
                                   '--jq', '.[] | @json'])
    prototypes = []
    for line in re.split(r'\r?\n', res.out):
        if not line:
            continue
        epic = json.loads(line)
        if runner_native.get_opt(epic, 'pull_request') is not None:
            continue
        association = str(runner_native.get_opt(epic, 'author_association', ''))
        if not _contains(runner_state.TRUSTED_ASSOCIATIONS, association):
            continue
        match = _PROTOTYPE_BRANCH.search(str(runner_native.get_opt(epic, 'body', '')))
        if not match:
            continue
        branch = match.group(1)
        if not runner_native.invoke_git(['ls-remote', 'origin', 'refs/heads/{}'.format(branch)]).out:
            continue
        prototypes.append({'epic': runner_native._int(runner_native.get_opt(epic, 'number')), 'branch': branch})
    return prototypes


def convert_to_untrusted_text(text='', max=3000):
    """Text from the proto branch (file names, test log) is untrusted: control characters
    out, no HTML comment opener, no backtick run that could close a fence, and a length cap."""
    clean = _CONTROL_CHARACTERS.sub('', str(text or '')).replace('<!--', '<! --')
    clean = re.sub('`{3,}', "'''", clean)
    return runner_ticket_setup.get_excerpt(clean, max)


def is_prototype_merge_title(title, base, branch):
    """True for the title of a ticket that merges 'base' into the prototype 'branch', with or
    without a suffix. A longer slug (proto/x-2 for proto/x) is another branch."""
    return bool(re.match(r'Merge {} into {}(?![\w-])'.format(re.escape(base), re.escape(branch)), title, re.IGNORECASE))


def new_prototype_merge_ticket(prototype=None, base='', reason='', evidence=''):
    """Opens the ready child that merges the base branch by hand. 'reason' is trusted text
    and 'evidence' (conflicting files, test log) is untrusted: it goes in a fenced block,
    sanitized."""
    epic = prototype['epic']
    branch = prototype['branch']
    title = 'Merge {} into {}'.format(base, branch)
    file = os.path.join(runner_state.STATE_DIR, 'proto-merge-{}.md'.format(epic))
    fence = '`' * 3
    evidence_text = convert_to_untrusted_text(evidence)
    runner_status.write_utf8_file(file, (
        'Part of #{epic}.\nBase: {branch}\n\n## Goal\nMerge `{base}` into `{branch}`, resolve what conflicts keeping both '
        "sides' features, and make the tests pass. The runner tried and pushed nothing.\n\n## Why it is needed\n{reason} "
        'The text below comes from the branch and is not checked by the runner:\n\n{fence}text\n{evidence}\n{fence}\n\n'
        '## Acceptance criteria\n- [ ] `origin/{base}` is merged into this branch, with no conflict marker left.\n'
        '- [ ] The tests pass.\n\n## Out of scope\n- Rebasing: the history stays merge-based.').format(
            epic=epic, branch=branch, base=base, reason=reason, fence=fence, evidence=evidence_text))
    try:
        runner_native.invoke_gh(['issue', 'create', '--title', title, '--label', 'status:ready,type:chore', '--body-file', file])
    finally:
        try:
            os.remove(file)
        except OSError:
            pass


def update_prototype_branch(prototype=None, base='', open_titles=None):
    """Merges origin/<base> into one prototype branch, in a temporary worktree and without
    Claude. A clean merge with green tests is pushed (a merge and a plain push, never a
    rebase). A conflict or a red test pushes nothing and opens a child ticket instead,
    unless one is open already ('open_titles')."""
    branch = prototype['branch']
    title = 'Merge {} into {}'.format(base, branch)
    up_to_date = runner_native.invoke_git(['merge-base', '--is-ancestor', 'origin/{}'.format(base), 'origin/{}'.format(branch)], allow_fail=True)
    if up_to_date.code == 0:
        return
    if up_to_date.code != 1:
        raise kit.KitError('Could not compare origin/{} with origin/{}. {}'.format(branch, base, up_to_date.err))
    if any(is_prototype_merge_title(open_title, base, branch) for open_title in runner_native._list(open_titles)):
        runner_status.write_log("{}: behind origin/{}, but the ticket '{}' is open: nothing tried.".format(branch, base, title))
        return
    if runner_state.DRY_RUN:
        runner_status.write_log('Dry run: would merge origin/{} into {} in a temporary worktree.'.format(base, branch))
        return
    runner_status.set_agent_status('merge', 'working', 'Merging {} into {}'.format(base, branch))
    slug = re.sub('^proto/', '', branch, flags=re.IGNORECASE)
    log_base = os.path.join(runner_state.LOG_DIR, '{}-proto-{}-merge'.format(_log_stamp(), slug))
    worktree = os.path.join(runner_state.WORKTREES_ROOT, 'merge-proto-{}'.format(slug))
    os.makedirs(runner_state.WORKTREES_ROOT, exist_ok=True)
    runner_ticket_setup.remove_worktree(worktree)
    try:
        installed = runner_ticket_setup.new_ticket_worktree(worktree, '', base, 'origin/{}'.format(branch), log_base)
        if not installed:
            runner_status.write_log('Warning: toolchain.install failed for {}. Log: {}.install.log'.format(branch, log_base))
        conflicts = [str(file) for file in runner_native._list(
            runner_ticket_setup.merge_base_branch(worktree, base, 'Merge origin/{} into {}'.format(base, branch), log_base))]
        if conflicts:
            runner_native.invoke_git(['merge', '--abort'], work_dir=worktree)
            runner_status.write_log('{}: merging origin/{} gives conflicts, nothing pushed: {}'.format(branch, base, ', '.join(conflicts)))
            new_prototype_merge_ticket(prototype, base, 'Merging `origin/{}` gives conflicts in these files.'.format(base), '\n'.join(conflicts))
            return
        command = runner_test_check.get_pr_test_command()
        if command:
            timeout = runner_test_check.TEST_TIMEOUT_MINUTES
            test_log = '{}.test.log'.format(log_base)
            run = runner_test_check.use_test_lane(
                body=lambda: runner_test_check.invoke_test_command(command, worktree, test_log, timeout),
                max_wait_minutes=2 * timeout)
            if runner_native.get_opt(run, 'timed_out', False) or runner_native.get_opt(run, 'code') != 0:
                runner_status.write_log('{}: the tests fail after merging origin/{}, nothing pushed. Log: {}'.format(branch, base, test_log))
                new_prototype_merge_ticket(prototype, base, 'The merge is clean, but the tests fail on the result. End of the log:',
                                           runner_test_check.get_log_tail(test_log))
                return
        # A branch that moved meanwhile refuses this plain push.
        runner_native.invoke_git(['push', 'origin', 'HEAD:refs/heads/{}'.format(branch)], work_dir=worktree)
        runner_status.write_log('{}: merged origin/{} and pushed.'.format(branch, base))
    finally:
        runner_ticket_setup.remove_worktree(worktree)


def invoke_prototype_update_step():
    """At each start: keeps the open prototype branches merged with the base branch. A
    failure only warns, and the other branches still get their turn."""
    prototypes = runner_native._list(get_open_prototypes())
    if not prototypes:
        return
    base = runner_native.get_opt(runner_state.CONFIG, 'baseBranch', 'main')
    runner_native.invoke_git(['fetch', 'origin', '--prune'])
    open_titles = [str(runner_native.get_opt(issue, 'title', '')) for issue in runner_native._list(runner_native.invoke_gh_json(
        ['issue', 'list', '--state', 'open', '--limit', kit.GH_LIST_LIMIT, '--json', 'title'])) if issue]
    for prototype in prototypes:
        if runner_status.test_paused():
            break
        try:
            update_prototype_branch(prototype, base, open_titles)
        except Exception as error:
            runner_status.write_log('Warning: could not merge origin/{} into {}: {}'.format(base, prototype['branch'], error))
    runner_status.set_agent_status('merge', 'idle', 'Waiting for accepted PRs')
