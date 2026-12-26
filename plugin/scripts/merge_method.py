"""Imported by present_action.py and runner_merge.py: the `gh pr merge` method of a PR, the
check that a PR without any check still has to get before it merges, and the refusal of a merge
whose base moved."""
import re

import gh_lib
import kit
import ps_compat

# GitHub lists a workflow run seconds after the push. A head older than this without any check
# gets none from its workflows (a path filter, Actions turned off): it stops waiting for them.
CI_START_MINUTES = 10

# A line of a workflow that names the pull_request trigger: 'pull_request:', '- pull_request',
# 'on: pull_request', 'on: [push, pull_request]'.
_PULL_REQUEST = r'''^(["']?on["']?:)?[][ ,a-z_-]*pull_request(_target)?([]:, ]|$)'''


def get_unstarted_check(project_dir, config, view, accepted_at=0, runner_tests=True):
    """The check that a PR still waits for: 'tgma/test' (the runner tests
    this PR, see get_untested_pr of runner_test_check.py), 'CI' (a workflow of its base branch
    runs on pull requests) or ''. No check in a project that expects some is not a green one.
    view: statusCheckRollup, baseRefName, headRefOid and author of the PR, as gh gives them.
    accepted_at: when the human accepted it (seconds since 1970): CI gets CI_START_MINUTES to
    start from there, or from the commit of the head when that is later.
    runner_tests: False for a PR that the runner never tests."""
    def text(data, *names):
        for name in names:
            data = ps_compat.get_member(data, name)
        return ps_compat.to_text(data)

    # A green workflow alone cannot stand in for the runner's test.
    checks = [check for check in ps_compat.as_list(ps_compat.get_member(view, 'statusCheckRollup'))
              if check and not kit.is_check(text(check, 'context'), 'scan-size')]
    if any(kit.is_check(text(check, 'context'), 'test') for check in checks):
        return ''
    base = text(view, 'baseRefName')
    command = text(config, 'toolchain', 'testChanged') or text(config, 'toolchain', 'test')
    if runner_tests and command.strip() and base.lower() == (text(config, 'baseBranch') or 'main').lower():
        login = gh_lib.gh_text(['api', 'user', '--jq', '.login'], cwd=project_dir).strip()
        if login.lower() == text(view, 'author', 'login').lower():
            return 'tgma/test'
    if checks:
        return ''
    workflows = kit.run(['git', 'grep', '-lE', _PULL_REQUEST, 'refs/remotes/origin/' + base, '--', '.github/workflows'],
                        cwd=project_dir)
    if workflows.code != 0:
        return ''
    committed = kit.run(['git', 'log', '-1', '--format=%ct', text(view, 'headRefOid')], cwd=project_dir)
    if committed.code == 0:
        since = max(accepted_at, int(committed.out))
        if kit.utc_now().timestamp() - since >= CI_START_MINUTES * 60:
            return ''
    return 'CI'


def test_base_moved_error(message):
    """`gh pr merge` refused only because another merge moved the base meanwhile: "Base branch was
    modified. Review and try the merge again". Nothing is wrong with the PR."""
    return bool(re.search(r'base branch was modified', message, re.IGNORECASE))


def get_pr_merge_method(project_dir, pr_base, base_branch, head):
    """A PR into proto/* whose head holds a merge of origin/<baseBranch> (a "Merge main into
    proto/<slug>" ticket) must keep that merge commit, or the prototype stays behind the
    base branch: --merge. Every other PR is squashed, but one whose head is baseBranch
    (present_action.merge_present_pr: the runner merges no such PR)."""
    pr_base = str(pr_base or '')
    if not pr_base.lower().startswith('proto/') or not base_branch or not head:
        return '--squash'
    merges = kit.run(['git', 'rev-list', '--merges', '--parents',
                      'refs/remotes/origin/{}..{}'.format(pr_base, head)], cwd=project_dir)
    if merges.code != 0:
        return '--squash'
    for line in merges.lines:
        parts = line.split()
        if len(parts) < 3:
            continue
        in_base = kit.run(['git', 'merge-base', '--is-ancestor', parts[2],
                           'refs/remotes/origin/{}'.format(base_branch)], cwd=project_dir)
        if in_base.code == 0:
            return '--merge'
    return '--squash'
