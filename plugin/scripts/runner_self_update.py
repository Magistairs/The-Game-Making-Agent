"""The self update of the main checkout, at the start of a run.

update_main_checkout is a security gate:
what it lets in is run by the next runner, with the rights of the user.
"""
import json
import os
import re

import generated_assets
import kit  # noqa: F401
import ps_compat
import runner
import runner_environment
import runner_native
import runner_state
import runner_status
import runner_test_check


def _one_line(res):
    return re.sub(r'\s+', ' ', '{} {}'.format(res.err, res.out).strip())


def _warn(message):
    """Logs why the checkout was not updated, once until that changes (an empty message
    forgets it): each pass is a new process, which would repeat it."""
    runner_status.write_skip_log('self-update', message)


def _docs_only(number):
    """True when every file of the PR, renamed ones with their old name, is under docs/ and
    none is a sensitive path (docs/design/art-pipeline.md names what unattended runs may run)."""
    files = runner_native.invoke_gh_list('repos/{{owner}}/{{repo}}/pulls/{}/files'.format(number))
    if len(files) >= 3000:  # GitHub's files endpoint stops at 3000: a file may hide past it
        return False
    paths = []
    for item in files:
        paths += [runner_native.get_opt(item, 'filename', ''), runner_native.get_opt(item, 'previous_filename', '')]
    paths = [path for path in paths if path]
    # The config of the main checkout (the base), never the one of the PR head.
    sensitive = generated_assets.get_sensitive_pattern(json.dumps(runner_state.CONFIG), runner_state.PROJECT_DIR)
    return bool(paths) and all(path.startswith('docs/') and '..' not in path.split('/')
                               and not generated_assets.test_sensitive_path(path, sensitive) for path in paths)


def convert_to_repo_key(url=''):
    """One form of a remote URL for comparing two of them: no scheme, user, port, trailing
    .git or slash, and case. https://example.com/o/r, git@example.com:o/r.git -> example.com/o/r."""
    key = str(url or '').strip().lower().replace('\\', '/')
    key = re.sub(r'^[a-z][a-z0-9+.-]*://', '', key)
    key = re.sub(r'^[^/@]+@', '', key)
    key = re.sub(r'^([^/:]+):\d+/', r'\1/', key)
    key = re.sub(r'^([^/:]+):(?!/)', r'\1/', key)
    return re.sub(r'(\.git)?/*$', '', key)


def update_main_checkout(base=''):
    """The scheduler runs the runner from the main checkout, which nothing else updates. When
    selfUpdate is not false, a checkout on the base branch is fast-forwarded at start
    from the base branch of origin, named explicitly (fetch origin <base>), whatever the
    branch tracks, only if origin is the repository gh works on and every new commit is the
    merge of a pull request that passed the tgma gates. Uncommitted changes stay as they are:
    git refuses the whole fast-forward when it would overwrite one. Returns True if the
    checkout moved. Any other case only warns, and the run goes on as is."""
    try:
        res = runner_native.invoke_git(['rev-parse', '--abbrev-ref', 'HEAD'], allow_fail=True)
        if res.code != 0:
            _warn('Warning: could not update the main checkout: it is not a git repository. {}'.format(res.err.strip()))
            return False
        branch = res.out.strip()
        if not ps_compat.same_text(branch, base):
            _warn("Warning: the main checkout is on '{}', not '{}': it is not updated.".format(branch, base))
            return False
        origin = runner_native.invoke_git(['remote', 'get-url', 'origin'], allow_fail=True)
        repo = runner_native.invoke_gh(['repo', 'view', '--json', 'url', '--jq', '.url'], allow_fail=True)
        if (origin.code != 0 or repo.code != 0 or not origin.out.strip()
                or convert_to_repo_key(origin.out) != convert_to_repo_key(repo.out)):
            _warn(
                "Warning: origin ('{}') is not the repository gh resolves ('{}'): the main checkout is not updated.".format(
                    origin.out.strip(), repo.out.strip()))
            return False
        res = runner_native.invoke_git(['fetch', '--quiet', 'origin', base], allow_fail=True)
        if res.code != 0:
            _warn('Warning: could not fetch {} from origin: {}'.format(base, _one_line(res)))
            return False
        target = runner_native.invoke_git(['rev-parse', 'FETCH_HEAD']).out.strip()
        # Only what went through the tgma gates: every new commit of the base branch (first
        # parent) must be the merge commit of a merged PR into it, merged by the account gh
        # uses here (the runner's merge step, its auto lane, or the present skill). The newest
        # one also needs a green tgma/test posted by that account on the PR head (only when
        # toolchain.test is set). A commit pushed straight to the remote, or a PR merged by someone else, is never run.
        new = runner_native.invoke_git(['rev-list', '--first-parent', 'HEAD..{}'.format(target)]).out.split()
        if not new:
            _warn('')
            return False
        me = runner_native.invoke_gh(['api', 'user', '--jq', '.login']).out.strip()
        if not me:
            _warn('Warning: could not resolve the gh account: the main checkout is not updated.')
            return False
        has_test_command = bool(runner_test_check.get_pr_test_command())
        tested = False
        prs = []
        for sha in new:  # newest first
            short = sha[:7]
            merged = runner_native.get_merging_prs(sha, base)
            if not merged:
                _warn(
                    'Warning: commit {} of origin/{} is not the merge of a pull request: the main checkout is not updated.'.format(short, base))
                return False
            pr = merged[0]
            number = runner_native.get_opt(pr, 'number', '')
            by = runner_native.invoke_gh(['api', 'repos/{{owner}}/{{repo}}/pulls/{}'.format(number), '--jq', '.merged_by.login']).out.strip()
            if not ps_compat.same_text(by, me):
                _warn(
                    "Warning: PR #{} (commit {}) was merged by '{}', not by '{}': the main checkout is not updated.".format(number, short, by, me))
                return False
            # The latest tgma/test status of the PR head (newest first), and who posted it: the
            # runner posts it with this same account, so a status forged by another is refused.
            # Read 100 per page (invoke_gh_list), filtered here. A project without a test
            # command never gets one: the merge by this account is then the gate. Only the head
            # of the base branch needs it: once green, an older merge without one holds nothing back.
            if has_test_command and not tested:
                head = runner_native.get_opt(runner_native.get_opt(pr, 'head'), 'sha', '')
                tests = [status for status in runner_native.invoke_gh_list('repos/{{owner}}/{{repo}}/commits/{}/statuses'.format(head))
                         if kit.is_check(runner_native.get_opt(status, 'context', ''), 'test')]
                test = tests[0] if tests else None
                green = (test and runner_native.get_opt(test, 'state') == 'success'
                         and runner_native.get_opt(runner_native.get_opt(test, 'creator'), 'login') == me)
                # A docs only PR (designer PRs) with no tgma/test at all does not hold the checkout
                # back: the merge before it is then checked. A red or pending status still does.
                if not green and not (test is None and _docs_only(number)):
                    # Its own key, never forgotten: once per commit, even with another warning in between.
                    _warn('')
                    runner_status.write_skip_log('self-update-test', (
                        "Warning: PR #{0} (commit {1}) has no green tgma/test posted by '{2}' on its head: the main checkout is not updated. "
                        'Run the tests on commit {1}, then accept the update with `git pull --ff-only origin {3}` in the main checkout, '
                        'or wait for the next merge with a green tgma/test.').format(number, short, me, base))
                    return False
                tested = bool(green)
            # The number only: a title is agent-written text that later readers of the log
            # could take as instructions.
            prs.append('#{}'.format(runner_native._int(number)))
        # No autostash, whatever the user's config says: its re-apply can leave conflicts.
        res = runner_native.invoke_git(['-c', 'merge.autostash=false', 'merge', '--ff-only', '--quiet', target], allow_fail=True)
        if res.code != 0:
            # git's message names the files in the way.
            _warn('Warning: could not fast-forward the main checkout: {}'.format(_one_line(res)))
            return False
        _warn('')
        # What now runs here, so the human can see it and stop the runner.
        runner_status.write_log('Main checkout updated to {} ({} merged pull request(s): {}).'.format(target[:7], len(new), ', '.join(prs)))
        return True
    except Exception as error:
        _warn('Warning: could not update the main checkout: {}'.format(error))
        return False


def _enabled():
    """On unless selfUpdate is false, and by the main run only, since a dry run changes nothing."""
    enabled = runner_native.get_opt(runner_state.CONFIG, 'selfUpdate', True)
    return enabled is True and not runner_state.DRY_RUN and not runner_state.WORKER_RUN


def update_between_passes():
    """The self update between two passes of the main run (invoke_main) and at each check of
    its lane wait (runner_steps.invoke_lane_update_step), with the checks of
    the start, also in a runner started by a hand-over: a long run uses what was merged since
    it started. Silent while paused or outside the time window: the loop stops on them.
    Returns True if the checkout moved. The caller's check of the scripts hash then hands
    over to a fresh runner, which happens only when the scripts changed, so an update that
    changes nothing or fails never restarts the run."""
    if not _enabled() or runner_status.test_paused() or not runner_environment.test_in_window():
        return False
    return update_main_checkout(runner_native.get_opt(runner_state.CONFIG, 'baseBranch', 'main'))


def invoke_self_update():
    """The self update at start: see _enabled. Skipped while paused or outside the time
    window. A runner started by this hand-over (TGMA_RUNNER_RESTARTED) does not update again
    at start (update_between_passes still does). Returns True when the pull changed the
    runner scripts: the run then hands over to a fresh runner before any work."""
    if not _enabled():
        return False
    if runner_status.test_paused() or not runner_environment.test_in_window():
        runner_status.write_log('Self update skipped: the runner is paused or outside its time window.')
        return False
    if kit.getenv('RUNNER_RESTARTED'):
        runner_status.write_log('Self update skipped: this runner was started by a restart (TGMA_RUNNER_RESTARTED is set).')
        return False
    if not update_main_checkout(runner_native.get_opt(runner_state.CONFIG, 'baseBranch', 'main')):
        return False
    if not runner.test_scripts_changed():
        return False
    runner_status.write_log('The pull changed the runner scripts: handing over to a fresh runner.')
    runner_status.set_agent_status(runner_state.SLOT['role'], 'idle', 'Restarting on the updated scripts')
    runner_state.SLOT['summary']['reason'] = 'restarted on the updated scripts'
    os.environ['TGMA_RUNNER_RESTARTED'] = '1'
    return True
