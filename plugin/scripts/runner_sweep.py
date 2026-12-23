"""Module of the runner: removes the worktrees under <project>.worktrees that nothing needs any
more, never work in progress, retries the pending branch cleanups of merged or closed PRs and
deletes the old backup branches (docs/runner/scheduling.md#sweep)."""
import os
import re

import branch_cleanup
import kit
import runner_merge
import runner_native
import runner_queue
import runner_state
import runner_status

# A tgma/backup/* branch is kept this long after its creation.
BACKUP_KEEP_DAYS = 14


def _issue_number(name):
    """The issue of a worktree folder ('issue-<n>[-suffix]') or of a ticket, side or backup
    branch ('tgma/[backup/]issue-<n>[-suffix]'), else None."""
    match = re.match(r'^(?:{}/(?:backup/)?)?issue-([0-9]{{1,9}})(?:-.*)?$'.format(kit.NAME), name)
    return int(match.group(1)) if match else None


def _git_lines(arguments, work_dir=None):
    return runner_native.invoke_git(arguments, work_dir=work_dir).out.splitlines()


def _list_worktrees():
    """(path, branch or '') of each worktree of the repository, the main checkout included."""
    found = []
    for line in _git_lines(['worktree', 'list', '--porcelain']):
        if line.startswith('worktree '):
            found.append([line[len('worktree '):], ''])
        elif line.startswith('branch refs/heads/'):
            found[-1][1] = line[len('branch refs/heads/'):]
    return found


def _remove_worktree(path, branch):
    root = os.path.normcase(os.path.realpath(runner_state.WORKTREES_ROOT)) + os.sep
    # A missing folder is left to 'git worktree prune'.
    if not os.path.normcase(os.path.realpath(path)).startswith(root) or not os.path.isdir(path):
        return
    number = _issue_number(os.path.basename(path))
    if number is None:
        number = _issue_number(branch)
    # A runner slot works on this issue.
    if number is not None and runner_queue.test_issue_claimed(number, quiet=True):
        return
    if _git_lines(['status', '--porcelain', '--untracked-files=normal'], path):
        # The date makes it one line per day.
        runner_status.write_skip_log('sweep-dirty:' + path, 'Sweep: worktree {} has uncommitted changes, kept ({}).'.format(
            path, kit.utc_now().astimezone().strftime('%Y-%m-%d')))
        return
    if number is None or (branch and runner_queue.get_open_pr(branch)) or not runner_queue.test_dependency_done(number):
        return
    if runner_state.DRY_RUN:
        runner_status.write_log('Dry run: would remove worktree {}.'.format(path))
        return
    # Without --force: git refuses a worktree that got changes meanwhile, or a locked one.
    runner_native.invoke_git(['worktree', 'remove', path])
    runner_status.write_log('Sweep: removed worktree {}.'.format(path))


def _backup_is_young(branch):
    ref = 'refs/heads/' + branch
    # The last reflog entry of a backup is its creation; an expired reflog leaves the commit date.
    entry = re.search(r'@\{([0-9]+)', runner_native.invoke_git(['log', '-g', '-1', '--date=unix', '--format=%gd', ref]).out)
    created = entry.group(1) if entry else runner_native.invoke_git(['log', '-1', '--format=%ct', ref]).out
    return kit.utc_now().timestamp() - int(created) < BACKUP_KEEP_DAYS * 86400


def _delete_old_backups(checked_out):
    refs = ['refs/heads/{}/backup/'.format(name) for name in kit.names()]
    for line in _git_lines(['for-each-ref', '--format=%(objectname) %(refname)'] + refs):
        tip, ref = line.split(' ', 1)
        branch = ref[len('refs/heads/'):]
        if branch in checked_out or _backup_is_young(branch):
            continue
        if runner_state.DRY_RUN:
            runner_status.write_log('Dry run: would delete branch {}.'.format(branch))
            continue
        runner_native.invoke_git(['branch', '-D', branch])
        runner_status.write_log('Sweep: deleted branch {} (was {}).'.format(branch, tip))


def _close_merged_review_issues():
    """Closes each open status:in-review issue that has no open PR and whose latest
    tgma/issue-<n> PR is merged into the base branch or a proto/ branch, whoever merged it
    (close_merged_issue). One read of the open PRs, then one per issue without an open one. An
    issue whose latest PR was closed without a merge is logged once and left to the human."""
    issues = runner_native._list(runner_native.invoke_gh_json(
        ['issue', 'list', '--state', 'open', '--label', 'status:in-review', '--limit', kit.GH_LIST_LIMIT, '--json', 'number']))
    numbers = [runner_native._int(runner_native.get_opt(issue, 'number', 0)) for issue in issues if issue]
    if not numbers:
        return
    open_heads = {str(runner_native.get_opt(pr, 'headRefName', '')) for pr in runner_native._list(runner_native.invoke_gh_json(
        ['pr', 'list', '--state', 'open', '--limit', kit.GH_LIST_LIMIT, '--json', 'headRefName,isCrossRepository']))
        if pr and not runner_native.get_opt(pr, 'isCrossRepository', False)}
    base = str(runner_native.get_opt(runner_state.CONFIG, 'baseBranch', 'main'))
    for number in numbers:
        try:
            _close_if_merged(number, base, open_heads)
        except Exception as error:
            runner_status.write_log('Warning: sweep of in-review issue #{} failed: {}'.format(number, error))


def _close_if_merged(number, base, open_heads):
    branch = kit.ticket_branch(number)
    if number <= 0 or branch in open_heads or runner_queue.test_issue_claimed(number, quiet=True):
        return
    prs = [pr for pr in runner_native._list(runner_native.invoke_gh_json(
        ['pr', 'list', '--state', 'all', '--head', branch, '--limit', kit.GH_LIST_LIMIT, '--json',
         'number,state,headRefName,baseRefName,isCrossRepository'])) if pr and not runner_native.get_opt(pr, 'isCrossRepository', False)]
    if not prs:
        return
    latest = max(prs, key=lambda pr: runner_native._int(runner_native.get_opt(pr, 'number', 0)))
    state = str(runner_native.get_opt(latest, 'state', '')).upper()
    target = str(runner_native.get_opt(latest, 'baseRefName', ''))
    if state == 'CLOSED':
        runner_status.write_skip_log('sweep-closed-pr:{}'.format(number), (
            'Sweep: issue #{} is status:in-review but its latest PR #{} was closed without a merge: left to the human.').format(
                number, latest['number']))
    elif state == 'MERGED' and (target.lower() == base.lower() or target.lower().startswith('proto/')):
        if runner_merge.close_merged_issue(latest):
            runner_status.write_log('Sweep: closed issue #{}, its PR #{} was merged into {}.'.format(number, latest['number'], target))


def invoke_sweep_step():
    """The main run, after the merge steps. A failure only warns, and keeps what it was on."""
    try:
        if not runner_state.DRY_RUN:
            try:
                _close_merged_review_issues()
            except Exception as error:
                runner_status.write_log('Warning: sweep of merged in-review issues failed: {}'.format(error))
        for path, branch in _list_worktrees():
            try:
                _remove_worktree(path, branch)
            except Exception as error:
                runner_status.write_log('Warning: sweep of worktree {} failed: {}'.format(path, error))
        if runner_state.DRY_RUN:
            pending = sorted(branch_cleanup.read_pending(runner_state.PROJECT_DIR))
            if pending:
                runner_status.write_log('Dry run: would retry the cleanup of branches {}.'.format(', '.join(pending)))
        else:
            # A failed prune must not skip the branches: git refuses to delete a checked-out one.
            runner_native.invoke_git(['worktree', 'prune'], allow_fail=True)
            branch_cleanup.retry_pending(runner_state.PROJECT_DIR, lambda issue: runner_queue.test_issue_claimed(issue, quiet=True),
                                         runner_status.write_log)
        _delete_old_backups([branch for _path, branch in _list_worktrees()])
    except Exception as error:
        runner_status.write_log('Warning: sweep step failed: {}'.format(error))
