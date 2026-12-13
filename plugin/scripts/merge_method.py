"""Imported by present_action.py and runner_merge.py: the `gh pr merge` method of a PR."""
import kit


def get_pr_merge_method(project_dir, pr_base, base_branch, head):
    """A PR into proto/* whose head holds a merge of origin/<baseBranch> (a "Merge main into
    proto/<slug>" ticket) must keep that merge commit, or the prototype stays behind the
    base branch: --merge. Every other PR is squashed."""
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
