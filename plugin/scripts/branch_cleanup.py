"""Deletes the head branch of a merged or discarded PR, on GitHub and locally, at the head the
PR had, and keeps what could not be done yet for a targeted retry
(docs/runner/scheduling.md#branch-cleanup).

The runner's merge lanes, present_action.py (merge, Restart, Refuse) and the gardener's
leftover report record a cleanup; the runner's sweep retries the pending ones."""
import re
import urllib.parse

import kit
import ps_compat

REMOTE = 'remote'
LOCAL = 'local'
ACTIONS = (REMOTE, LOCAL)


def pending_file(project_dir):
    return kit.project_path(project_dir, 'state', 'branch-cleanup.json')


def read_pending(project_dir):
    """{branch: {'pr': n, 'head': sha, 'actions': [...]}} of the cleanups still to do."""
    data = kit.read_json(pending_file(project_dir), {})
    return data if isinstance(data, dict) else {}


def _save(project_dir, branch, entry):
    pending = read_pending(project_dir)
    if entry:
        pending[branch] = entry
    else:
        pending.pop(branch, None)
    kit.write_json_atomic(pending_file(project_dir), pending)


def _git(project_dir, *arguments):
    return kit.run(['git'] + list(arguments), cwd=project_dir)


def _gh(project_dir, *arguments):
    return kit.run(['gh'] + list(arguments), cwd=project_dir)


def _kept_name(project_dir, branch):
    """Why this branch is never deleted here, or ''. baseBranch and the repository's default
    branch, the retained backups, the prototypes and the designer's sync branch."""
    base = ps_compat.to_text(ps_compat.get_member(kit.read_config(project_dir), 'baseBranch')) or 'main'
    if (branch == base or branch.startswith(kit.NAME + '/backup/') or branch.startswith('proto/')
            or branch.endswith('designer-sync')):
        return 'protected name'
    default = _gh(project_dir, 'repo', 'view', '--json', 'defaultBranchRef', '--jq', '.defaultBranchRef.name')
    if default.code != 0:
        raise kit.KitError('could not read the default branch: {}'.format(default.err.strip()))
    return 'default branch' if default.out.strip() == branch else ''


def _checked_out(project_dir, branch):
    lines = _git(project_dir, 'worktree', 'list', '--porcelain').out.splitlines()
    return 'branch refs/heads/' + branch in lines


def _clean_remote(project_dir, branch, head):
    """True when the branch is gone from origin, False to retry, or why it is kept."""
    found = _git(project_dir, 'ls-remote', 'origin', 'refs/heads/' + branch)
    if found.code != 0:
        return False
    tip = found.out.split()[0] if found.out.strip() else ''
    if tip and tip != head:
        return 'kept: origin has commits after the PR head ({})'.format(tip[:12])
    if tip:
        protected = _gh(project_dir, 'api', 'repos/{owner}/{repo}/branches/' + urllib.parse.quote(branch, safe='/'),
                        '--jq', '.protected')
        if protected.code != 0:
            return False
        if protected.out.strip() == 'true':
            return 'kept: protected on GitHub'
        # The lease makes the deletion fail when someone pushed since the check.
        if _git(project_dir, 'push', '--force-with-lease=refs/heads/{}:{}'.format(branch, head),
                'origin', ':refs/heads/' + branch).code != 0:
            return False
    # The stale remote-tracking ref.
    _git(project_dir, 'update-ref', '-d', 'refs/remotes/origin/' + branch)
    return True


def _clean_local(project_dir, branch, head):
    """True when the local branch is gone, False to retry, or why it is kept."""
    found = _git(project_dir, 'rev-parse', '--verify', '--quiet', 'refs/heads/' + branch)
    tip = found.out.strip()
    if found.code != 0 or not tip:
        # 1 without output: no such branch. Any other failure is retried.
        return found.code == 1 and not tip
    if tip != head and _git(project_dir, 'merge-base', '--is-ancestor', tip, head).code != 0:
        return 'kept: the local branch has commits after the PR head'
    # A worktree still holds it: retried once the sweep released that worktree.
    if _checked_out(project_dir, branch):
        return False
    return _git(project_dir, 'branch', '-D', branch).code == 0


def _clean(project_dir, pr, branch, head, actions, claimed):
    """The actions still to retry, and the notes of what was kept."""
    kept = _kept_name(project_dir, branch)
    if kept:
        return [], ['kept: ' + kept]
    # A PR from a fork says nothing about the project's own branch of the same name.
    view = _gh(project_dir, 'pr', 'view', str(pr), '--json', 'isCrossRepository')
    if view.code != 0:
        return list(actions), []
    if ps_compat.get_member(ps_compat.parse_json(view.out), 'isCrossRepository') is not False:
        return [], ['kept: the PR comes from a fork']
    # An open PR from it, or onto it (the children of an active prototype).
    for side in ('--head', '--base'):
        others = _gh(project_dir, 'pr', 'list', '--state', 'open', side, branch, '--json', 'number',
                     '--limit', kit.GH_LIST_LIMIT)
        if others.code != 0:
            return list(actions), []
        if any(str(ps_compat.get_member(item, 'number')) != str(pr)
               for item in ps_compat.as_list(ps_compat.parse_json(others.out))):
            return [], ['kept: another PR is open on it']
    number = kit.ticket_branch_number(branch)
    if number is not None and claimed and claimed(number):
        return list(actions), []
    left, notes = [], []
    for action in ACTIONS:
        if action not in actions:
            continue
        done = (_clean_remote if action == REMOTE else _clean_local)(project_dir, branch, head)
        if done is False:
            left.append(action)
        else:
            notes.append('{} {}'.format(action, 'done' if done is True else done))
    if left:
        notes.append('left to retry: ' + ', '.join(left))
    return left, notes


def clean_branch(project_dir, pr, branch, head, claimed=None, log=None, actions=ACTIONS):
    """Deletes 'branch', the head of PR 'pr' at commit 'head', on origin and locally, when that
    is safe, and records what is left for retry_pending. claimed(issue) is True while a live
    process works on the issue. Never raises: a failure is left to the retry. Returns the
    actions left."""
    log = log or (lambda text: None)
    # A name starting with '-' would read as an option of git.
    if not branch or not head or branch.startswith('-'):
        return []
    try:
        left, notes = _clean(project_dir, pr, branch, head, actions, claimed)
    except Exception as error:
        left, notes = list(actions), ['failed: {}'.format(error)]
    if notes:
        log('Branch cleanup of {} (PR #{}): {}.'.format(branch, pr, '; '.join(notes)))
    try:
        _save(project_dir, branch, {'pr': int(pr), 'head': head, 'actions': left} if left else None)
    except Exception as error:
        log('Warning: could not record the branch cleanup of {}: {}'.format(branch, error))
    return left


def record(project_dir, pr, branch, head):
    """Queues a full cleanup of 'branch' (a gardener's leftover) for the next retry_pending."""
    if branch and head and branch not in read_pending(project_dir):
        _save(project_dir, branch, {'pr': int(pr), 'head': head, 'actions': list(ACTIONS)})


def retry_pending(project_dir, claimed=None, log=None):
    """Retries each recorded cleanup, after checking again that its PR is merged or closed with
    that branch and head. An entry that no longer matches is dropped."""
    log = log or (lambda text: None)
    for branch, entry in sorted(read_pending(project_dir).items()):
        pr, head = ps_compat.get_member(entry, 'pr'), ps_compat.to_text(ps_compat.get_member(entry, 'head'))
        view = _gh(project_dir, 'pr', 'view', str(pr), '--json', 'state,headRefName,headRefOid')
        if view.code != 0:
            log('Branch cleanup of {} (PR #{}): could not read the PR, retried later.'.format(branch, pr))
            continue
        data = ps_compat.parse_json(view.out)
        if (ps_compat.to_text(ps_compat.get_member(data, 'state')) not in ('MERGED', 'CLOSED')
                or ps_compat.get_member(data, 'headRefName') != branch or ps_compat.get_member(data, 'headRefOid') != head):
            log('Branch cleanup of {} (PR #{}): the PR is open again or has another head, dropped.'.format(branch, pr))
            _save(project_dir, branch, None)
            continue
        actions = [action for action in ps_compat.as_list(ps_compat.get_member(entry, 'actions')) if action in ACTIONS]
        clean_branch(project_dir, pr, branch, head, claimed, log, actions or ACTIONS)


_LEFTOVER = re.compile(r'^\s*[-*]\s*`?([A-Za-z0-9][A-Za-z0-9._/-]*)`?\s+PR\s+#([0-9]{1,9})\s+head\s+`?([0-9a-f]{40})`?\s*$')


def record_leftovers(project_dir, report):
    """Queues the lines '- <branch> PR #<n> head <sha>' of the '## Branch leftovers' section
    of a gardener report, for the kit's ticket branches only. Returns how many it queued."""
    section = re.search(r'^## Branch leftovers[ \t]*$(.*?)(?=^## |\Z)', report or '', re.MULTILINE | re.DOTALL)
    count = 0
    for line in (section.group(1).splitlines() if section else []):
        match = _LEFTOVER.match(line)
        if match and kit.ticket_branch_number(match.group(1)) is not None:
            record(project_dir, int(match.group(2)), match.group(1), match.group(3))
            count += 1
    return count
