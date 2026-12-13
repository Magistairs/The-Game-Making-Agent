"""Module of the runner: removes the worktrees under <project>.worktrees and the local ticket
branches that nothing needs any more, never work in progress (docs/runner.md#sweep)."""
import os
import re

import kit
import ps_compat
import runner_native
import runner_queue
import runner_state
import runner_status

# A tgma/backup/* branch is kept this long after its creation.
BACKUP_KEEP_DAYS = 14


def _issue_number(name):
    """The issue of a worktree folder ('issue-<n>[-suffix]') or of a ticket, side or backup
    branch ('tgma/[backup/]issue-<n>[-suffix]'), else None."""
    match = re.match(r'^(?:{}/(?:backup/)?)?issue-([0-9]{{1,9}})(?:-.*)?$'.format(kit.names_pattern()), name)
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


def _delete_branch(branch, tip):
    if branch.endswith('designer-sync'):
        return
    number = _issue_number(branch)
    if number is not None and runner_queue.test_issue_claimed(number, quiet=True):
        return
    if re.match(r'^{}/backup/'.format(kit.names_pattern()), branch) and _backup_is_young(branch):
        return
    prs = [pr for pr in ps_compat.as_list(runner_native.invoke_gh_json(
        ['pr', 'list', '--state', 'all', '--head', branch, '--limit', '100', '--json', 'state,headRefOid,isCrossRepository']))
        if pr and not ps_compat.is_true(runner_native.get_opt(pr, 'isCrossRepository'))]
    states = [str(runner_native.get_opt(pr, 'state', '')).upper() for pr in prs]
    if 'OPEN' in states:
        return
    closed = number is not None and runner_queue.test_dependency_done(number)
    # While the issue is open, a finished PR covers only the commits it holds: a branch with
    # newer ones is work in progress.
    done = any(closed or runner_native.invoke_git(
        ['merge-base', '--is-ancestor', tip, str(runner_native.get_opt(pr, 'headRefOid', ''))], allow_fail=True).code == 0
        for pr in prs)
    if not done:
        if not closed:
            return
        base = 'origin/{}'.format(runner_native.get_opt(runner_state.CONFIG, 'baseBranch', 'main'))
        if any(line.startswith('+') for line in _git_lines(['cherry', base, branch])):
            return
    if runner_state.DRY_RUN:
        runner_status.write_log('Dry run: would delete branch {}.'.format(branch))
        return
    runner_native.invoke_git(['branch', '-D', branch])
    runner_status.write_log('Sweep: deleted branch {} (was {}).'.format(branch, tip))


def invoke_sweep_step():
    """The main run, after the merge steps. A failure only warns, and keeps what it was on."""
    try:
        for path, branch in _list_worktrees():
            try:
                _remove_worktree(path, branch)
            except Exception as error:
                runner_status.write_log('Warning: sweep of worktree {} failed: {}'.format(path, error))
        if not runner_state.DRY_RUN:
            # A failed prune must not skip the branches: git refuses to delete a checked-out one.
            runner_native.invoke_git(['worktree', 'prune'], allow_fail=True)
        checked_out = [branch for _path, branch in _list_worktrees()]
        refs = ['refs/heads/{}'.format(name) for name in kit.names()]
        for line in _git_lines(['for-each-ref', '--format=%(objectname) %(refname)'] + refs):
            tip, ref = line.split(' ', 1)
            branch = ref[len('refs/heads/'):]
            if branch in checked_out:
                continue
            try:
                _delete_branch(branch, tip)
            except Exception as error:
                runner_status.write_log('Warning: sweep of branch {} failed: {}'.format(branch, error))
    except Exception as error:
        runner_status.write_log('Warning: sweep step failed: {}'.format(error))
