"""The verdict actions on a finished PR (accept, iterate, restart, refuse), shared by the
review and present skills, so that the rules live in one place. Also lists the sensitive
files of a PR with their diffs (action sensitive). Prints one JSON object
{ ok, message, ... }.

    python3 present_action.py --project-dir <dir> --pr <n> --action <action> --head <sha>
        [--text <text> | --text-file <file>] [--confirm-sensitive <files>]
        [--mergeable-poll-seconds <seconds>]

Every action needs --head, the head commit the human looked at: if the PR head moved, the
action changes nothing and answers stale = true (the caller reloads the card). Accept
answers stale = true too while the runner has the issue (not status:in-review or
status:blocked, or claimed), and refuses a head whose security verdict is fix. It
merges with --match-head-commit, unless the head does not hold the current base commit:
it then gets merge:when-green and the runner merges it after testing it on the base. A PR
with sensitive changes gets merge:when-green only in that case (the confirmed files are
recorded); one that deletes test files never does. Either needs --confirm-sensitive naming
every such file. A confirmation counts for --head only.

--project-dir: the project's main checkout (gh runs there).
--pr: the pull request number.
--action: accept, iterate (--text is the feedback), restart (--text is the reason), refuse
    (--text is the reason) or sensitive (the sensitive files of the PR, and the diff of the
    hooks, permission rules and workflows among them).
--head: the head commit the caller showed to the human.
--text: the feedback or the reason. A value starting with '-' is read as an option name:
    use --text-file.
--text-file: a UTF-8 file holding the feedback or the reason, used instead of --text
    (giving both is an error).
--confirm-sensitive: the sensitive and deleted test files the human confirmed, separated by
    commas or new lines.
--mergeable-poll-seconds: the delay between two polls while GitHub answers mergeable UNKNOWN.
"""
import argparse
import os
import re
import sys
import tempfile
import time

import gh_lib
import kit
import merge_method
import pr_issue
import ps_compat
import sensitive_changes

ACTIONS = ('accept', 'iterate', 'restart', 'refuse', 'sensitive')

# How many times an UNKNOWN mergeable state is polled again before deciding.
MERGEABLE_TRIES = 4

# What test_claim_live says of the stale claim it removed, for the answer of the command.
STALE_CLAIM_NOTE = ''

_SPACES = re.compile(ps_compat.regex(r'\s+'))


def _text(data, name):
    """[string]$data.name"""
    return ps_compat.to_text(ps_compat.get_member(data, name))


def _piped(value):
    """What a pipeline gets from a value: the items of an array, one null for null."""
    return list(value) if isinstance(value, (list, tuple)) else [value]


def _names(data, name):
    """The texts of 'name' of each item of a list (labels, files)."""
    return [_text(item, name) for item in data]


def _has(texts, text):
    """-contains: the case is ignored."""
    return text.lower() in [str(item).lower() for item in texts]


def _same(text, other):
    """-eq on two texts: the case is ignored."""
    return str(text).lower() == str(other).lower()


def _content_json(path):
    """Get-Content -Raw | ConvertFrom-Json: an empty file is an error, not an empty document."""
    text = ps_compat.read_all_text(path)
    if text == '':
        raise ValueError("Cannot bind argument to parameter 'InputObject' because it is null.")
    return ps_compat.parse_json(text)


def _write(path, text):
    with open(path, 'w', encoding='utf-8', newline='') as stream:
        stream.write(text)


def add_present_comment(kind, number, body, project_dir='.'):
    """A comment goes through a file, never through an argument."""
    handle, file = tempfile.mkstemp()
    os.close(handle)
    try:
        _write(file, body)
        gh_lib.gh_text([kind, 'comment', number, '--body-file', file], cwd=project_dir)
    finally:
        try:
            os.remove(file)
        except OSError:
            pass


def get_ci_verdict(checks):
    """'failed', 'pending' or 'green'. No check at all counts as green."""
    # tgma/scan-size (a big diff or a deleted test) only keeps a PR out of the auto lane: it never blocks a merge.
    checks = [check for check in ps_compat.as_list(checks)
              if ps_compat.is_true(check) and not kit.is_check(_text(check, 'context'), 'scan-size')]
    failed = [check for check in checks
              if _has(('FAILURE', 'ERROR', 'TIMED_OUT', 'CANCELLED', 'ACTION_REQUIRED'), _text(check, 'conclusion'))
              or _has(('FAILURE', 'ERROR'), _text(check, 'state'))]
    if failed:
        return 'failed'
    pending = [check for check in checks
               if (_text(check, 'status') and not _same(_text(check, 'status'), 'COMPLETED'))
               or _same(_text(check, 'state'), 'PENDING')]
    if pending:
        return 'pending'
    return 'green'


def set_issue_status(issue, new, add=(), project_dir='.'):
    """One issue edit: the new status replaces the other status:* labels, in the same command."""
    view = ps_compat.parse_json(gh_lib.gh_text(['issue', 'view', issue, '--json', 'labels'], cwd=project_dir))
    labels = _names(_piped(ps_compat.get_member(view, 'labels')), 'name')
    edit = ['issue', 'edit', issue]
    for old in [label for label in labels if label.lower().startswith('status:') and not _same(label, new)]:
        edit += ['--remove-label', old]
    for label in [new] + list(add):
        if not _has(labels, label):
            edit += ['--add-label', label]
    if len(edit) > 3:
        gh_lib.gh_text(edit, cwd=project_dir)


def add_accept_label(project_dir='.', pr='', head=''):
    """REST, not 'gh pr edit': gh 2.46 reads Projects (classic) there, which GitHub rejects.
    The runner merges a merge:when-green PR only at the head recorded here (runner_merge.py)."""
    folder = kit.project_path(ps_compat.resolve_path(project_dir), 'state', 'accepted')
    os.makedirs(folder, exist_ok=True)
    _write(os.path.join(folder, 'pr-{}.json'.format(pr)), kit.to_json({'head': head}, None))
    gh_lib.gh_text(['api', '-X', 'POST', 'repos/{{owner}}/{{repo}}/issues/{}/labels'.format(pr),
                    '-f', 'labels[]=merge:when-green'], cwd=project_dir)


def remove_accepted_sensitive(project_dir='.', pr=''):
    """Any other verdict ends what the human accepted of a sensitive PR."""
    try:
        os.remove(kit.project_path(project_dir, 'state', 'accepted-sensitive', 'pr-{}.json'.format(pr)))
    except OSError:
        pass


def remove_accept_label(labels, project_dir='.', pr=''):
    """A PR sent back is no longer accepted."""
    if _has(labels, 'merge:when-green'):
        gh_lib.gh_text(['api', '-X', 'DELETE',
                        'repos/{{owner}}/{{repo}}/issues/{}/labels/merge%3Awhen-green'.format(pr)], cwd=project_dir)


def test_trusted_pr_author(project_dir='.', pr=''):
    """gh pr view has no author association (gh 2.106+): the REST API has it."""
    association = ps_compat.trim(gh_lib.gh_text(
        ['api', 'repos/{{owner}}/{{repo}}/pulls/{}'.format(pr), '--jq', '.author_association'], cwd=project_dir))
    return _has(('OWNER', 'MEMBER', 'COLLABORATOR'), association)


def get_not_docs_only(view, project_dir='.', pr=''):
    """Why a PR without a reviewer or security verdict is not docs only, or '' when it is."""
    paths = _names(_piped(ps_compat.get_member(view, 'files')), 'path')
    # gh may list only the first files of a big PR.
    if not paths or ps_compat.to_int(ps_compat.get_member(view, 'changedFiles')) > len(paths):
        return 'its changed files could not all be read'
    # gh pr view lists only the new name of a renamed file: the old one comes from the REST files API.
    try:
        listed = gh_lib.gh_text(['api', '--paginate', 'repos/{{owner}}/{{repo}}/pulls/{}/files'.format(pr), '--jq',
                                 '.[] | select(.previous_filename != null) | .previous_filename'], cwd=project_dir)
        old = [ps_compat.trim(line) for line in re.split(r'\r?\n', listed) if ps_compat.trim(line)]
    except Exception:
        return 'its renamed files could not be read'
    outside = [path for path in paths + old
               if not re.search(r'\Adocs/', path) or re.search(r'(\A|/)\.\.(/|\Z)', path)]
    if ps_compat.is_true(outside):
        return 'it changes files outside docs/ ({})'.format(', '.join(outside))
    return ''


def get_sensitive_files(project_dir='.', pr=''):
    """Files holds every file the human confirms: the sensitive ones and the deleted test files."""
    found = sensitive_changes.get_sensitive_changes(pr=ps_compat.to_int(pr), project_dir=project_dir)
    sensitive = [path for path in ps_compat.as_list(found.get('Files')) if path]
    deleted = [path for path in ps_compat.as_list(found.get('DeletedTests')) if path]
    why = []
    if sensitive:
        why.append('changes what runs on your PC')
    if deleted:
        why.append('deletes test files')
    return {'Head': ps_compat.to_text(found.get('Head')), 'Base': ps_compat.to_text(found.get('Base')),
            'Files': ps_compat.unique(sensitive + deleted), 'Deleted': deleted, 'Why': ' and '.join(why),
            'Fingerprint': ps_compat.to_text(found.get('Fingerprint'))}


def save_accepted_sensitive(found, project_dir='.', pr=''):
    """What the human accepted of a sensitive PR that conflicts: its head, files and the hash
    of their diff against the base. It sits in the runner's state (never in a worktree, so the
    implementer cannot write it); after a merge-only iteration the runner merges the PR if the
    fingerprint is unchanged (runner_merge.py, test_accepted_sensitive). The PR comment is for
    the record only."""
    folder = kit.project_path(ps_compat.resolve_path(project_dir), 'state', 'accepted-sensitive')
    os.makedirs(folder, exist_ok=True)
    record = {'head': found['Head'], 'files': list(found['Files']), 'fingerprint': found['Fingerprint']}
    _write(os.path.join(folder, 'pr-{}.json'.format(pr)), kit.to_json(record, None))
    add_present_comment('pr', pr, 'tgma review: sensitive changes accepted by the human at head {}, to be merged after '
                        'a merge of the base branch if they stay identical.\n- Files: {}\n- Diff hash: {}'.format(
                            found['Head'], ', '.join(found['Files']), found['Fingerprint']), project_dir)


def test_show_diff(path):
    """Hooks, permission rules and workflows: short, and what the human must never see change unseen."""
    return any(re.search(pattern, path, re.IGNORECASE) for pattern in (
        r'(^|/)\.claude/', r'(^|/)hooks?/', r'(^|/)\.github/workflows/', r'(^|/)settings(\.local)?\.json$',
        r'(^|/)hooks\.json$'))


def get_present_merge_method(view, project_dir='.'):
    """The `gh pr merge` method of the PR (see merge_method.py); the base branch comes from .tgma/config.json."""
    base = 'main'
    cfg = kit.config_path(project_dir)
    if os.path.exists(cfg):
        value = _text(_content_json(cfg), 'baseBranch')
        if value:
            base = value
    return merge_method.get_pr_merge_method(project_dir, _text(view, 'baseRefName'), base, _text(view, 'headRefOid'))


def get_present_mergeable(view, project_dir='.', pr='', mergeable_poll_seconds=3):
    """GitHub answers UNKNOWN while it recomputes mergeability (right after a merge into the base)."""
    state = _text(view, 'mergeable')
    tries = 0
    while _same(state, 'UNKNOWN') and tries < MERGEABLE_TRIES:
        time.sleep(mergeable_poll_seconds)
        state = _text(ps_compat.parse_json(gh_lib.gh_text(['pr', 'view', pr, '--json', 'mergeable'], cwd=project_dir)),
                      'mergeable')
        tries += 1
    return state


def test_merge_conflict_error(message):
    """`gh pr merge` refused because the PR cannot be merged cleanly (a conflict GitHub saw late)."""
    return bool(re.search(r'not mergeable|cannot be cleanly created|merge conflict', message, re.IGNORECASE))


def get_conflict_answer(view, issue, branch_issue, found, issue_labels, pr_labels, project_dir='.', pr=''):
    """A conflicting tgma/issue-<n> PR goes back to the runner to merge the base branch (merge:auto)."""
    base = _text(view, 'baseRefName')
    sensitive = len(found['Files']) > 0
    if not branch_issue:
        return {'ok': False, 'conflict': True, 'message': 'PR #{} conflicts with {} and the runner does not work on its '
                'branch: merge the base branch into it by hand, or Restart.'.format(pr, base)}
    if sensitive and not _has(issue_labels, 'merge:present') and found['Fingerprint']:
        # No merge:auto for sensitive changes: the fingerprint lets the runner merge after the merge-only iteration.
        save_accepted_sensitive(found, project_dir, pr)
        add_present_comment('pr', pr, 'Feedback from the human review:\n- Merge the current {} branch into this branch '
                            '(never rebase or force push), resolve the conflict and check the tests. Change nothing '
                            'else, especially no sensitive file.'.format(base), project_dir)
        remove_accept_label(pr_labels, project_dir, pr)
        set_issue_status(issue, 'status:ready', (), project_dir)
        return {'ok': True, 'conflict': True, 'message': 'PR #{} conflicts with {}: sent back to merge it. The runner merges '
                'it if its sensitive changes stay identical to the ones you accepted.'.format(pr, base)}
    if sensitive or _has(issue_labels, 'merge:present'):
        return {'ok': False, 'conflict': True, 'message': "PR #{} conflicts with {}: Iterate with 'merge the base "
                "branch'.".format(pr, base)}
    add_present_comment('pr', pr, 'Feedback from the human review:\n- Merge the current {} branch into this branch '
                        '(never rebase or force push), resolve the conflict and check the tests.'.format(base), project_dir)
    remove_accept_label(pr_labels, project_dir, pr)
    set_issue_status(issue, 'status:ready', ('merge:auto',), project_dir)
    return {'ok': True, 'conflict': True, 'message': 'PR #{} conflicts with {}: sent back to merge it (merge:auto).'.format(pr, base)}


def _process_exists(pid):
    """Whether a process has this id (Get-Process -Id)."""
    if os.name == 'nt':
        import ctypes
        kernel = ctypes.windll.kernel32
        kernel.OpenProcess.restype = ctypes.c_void_p
        handle = kernel.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ctypes.GetLastError() == 5  # Access denied: it exists.
        try:
            code = ctypes.c_ulong()
            if not kernel.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code)):
                return True
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel.CloseHandle(ctypes.c_void_p(handle))
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def _process_start(pid):
    """When the process started, in seconds since 1970, or None when it cannot be read."""
    try:
        if os.name == 'nt':
            import ctypes
            kernel = ctypes.windll.kernel32
            kernel.OpenProcess.restype = ctypes.c_void_p
            handle = kernel.OpenProcess(0x1000, False, int(pid))
            if not handle:
                return None
            try:
                times = [ctypes.c_ulonglong() for _ in range(4)]
                if not kernel.GetProcessTimes(ctypes.c_void_p(handle), *[ctypes.byref(value) for value in times]):
                    return None
                # A FILETIME counts 100 ns steps since 1601.
                return times[0].value / 10000000.0 - 11644473600
            finally:
                kernel.CloseHandle(ctypes.c_void_p(handle))
        if os.path.exists('/proc/{}/stat'.format(pid)):
            with open('/proc/{}/stat'.format(pid), 'r', encoding='utf-8', errors='replace') as stream:
                fields = stream.read().rpartition(')')[2].split()
            with open('/proc/stat', 'r', encoding='utf-8', errors='replace') as stream:
                boot = [line.split()[1] for line in stream if line.startswith('btime ')][0]
            return int(boot) + int(fields[19]) / float(os.sysconf('SC_CLK_TCK'))
        shown = kit.run(['ps', '-o', 'lstart=', '-p', str(pid)], env=dict(os.environ, LC_ALL='C'))
        if shown.code != 0 or not shown.out.strip():
            return None
        return time.mktime(time.strptime(' '.join(shown.out.split()), '%a %b %d %H:%M:%S %Y'))
    except Exception:
        return None


def test_claim_live(file):
    """A claim file reads "<pid> <ISO time> ...". It is live only while that process runs and
    started before the claim was written: a process that started later reuses the PID.
    A claim being written (no PID yet) is live for a minute. A stale claim file is removed."""
    global STALE_CLAIM_NOTE
    if not os.path.exists(file):
        return False
    try:
        fields = [field for field in _SPACES.split(ps_compat.read_all_text(file)) if field]
    except Exception:
        return True
    owner = 0
    live = False
    if fields and re.search(r'\A[+-]?[0-9]+\Z', fields[0]) and -2147483648 <= int(fields[0]) <= 2147483647:
        owner = int(fields[0])
    if owner > 0:
        if _process_exists(owner):
            live = True
            written = kit.parse_time(fields[1]) if len(fields) > 1 else None
            if written is not None:
                started = _process_start(owner)
                if started is not None and started > written.timestamp() + 5:
                    live = False
    elif kit.utc_now().timestamp() - os.path.getmtime(file) < 60:
        return True
    if not live:
        try:
            os.remove(file)
        except OSError:
            pass
        STALE_CLAIM_NOTE = 'A stale claim (process {} is gone or was reused) was removed.'.format(owner)
    return live


def invoke_present_action(project_dir, pr, action, head='', text='', text_file='', confirm_sensitive='',
                          mergeable_poll_seconds=3):
    pr = str(pr)
    action = action.lower()
    if not re.search(r'\A[1-9][0-9]{0,8}\Z', pr):
        return {'ok': False, 'message': "Invalid PR number '{}'.".format(pr)}
    if not re.search(r'\A[0-9a-f]{7,64}\Z', head):
        return {'ok': False, 'message': 'The head commit of the PR is needed: reload the card.'}
    if text_file:
        if text:
            return {'ok': False, 'message': 'Give --text or --text-file, not both.'}
        if not os.path.isfile(text_file):
            return {'ok': False, 'message': "Text file '{}' not found.".format(text_file)}
        text = ps_compat.read_all_text(ps_compat.resolve_path(text_file))
    text = ps_compat.trim(text)
    stale = {'ok': False, 'stale': True, 'message': 'PR #{} changed since it was loaded: reloading.'.format(pr)}
    view = ps_compat.parse_json(gh_lib.gh_text(
        ['pr', 'view', pr, '--json', 'state,headRefName,headRefOid,baseRefName,labels,mergeable,statusCheckRollup,'
         'body,closingIssuesReferences,files,changedFiles,author,isCrossRepository,url'], cwd=project_dir))
    if _same(_text(view, 'state'), 'MERGED'):
        return {'ok': False, 'merged': True, 'message': 'PR #{} is already merged (the runner merges auto lane PRs by '
                'itself): nothing was changed. Put the feedback in a new ticket.'.format(pr)}
    if not _same(_text(view, 'state'), 'OPEN'):
        return {'ok': False, 'stale': True, 'message': 'PR #{} is not open any more.'.format(pr)}
    if ps_compat.is_true(ps_compat.get_member(view, 'isCrossRepository')):
        return {'ok': False, 'message': 'PR #{} comes from a fork: review it by hand.'.format(pr)}
    if not _same(_text(view, 'headRefOid'), head):
        return dict(stale)
    pr_labels = _names(_piped(ps_compat.get_member(view, 'labels')), 'name')
    base_name = _text(view, 'baseRefName')
    author = _text(ps_compat.get_member(view, 'author'), 'login')
    # The runner works on tgma/issue-<n> branches only: it never merges nor updates another one.
    branch_issue = ''
    number = kit.ticket_branch_number(_text(view, 'headRefName'))
    if number:
        branch_issue = str(number)
    # A tgma/issue-<n> branch names its issue. Elsewhere the body is untrusted text: only an open
    # `status:in-review` candidate is ever acted on.
    issue = branch_issue
    if not branch_issue:
        for candidate in [str(number) for number in pr_issue.get_pr_issue_numbers(view if isinstance(view, dict) else {})]:
            try:
                found = ps_compat.parse_json(gh_lib.gh_text(['issue', 'view', candidate, '--json', 'labels,state'], cwd=project_dir))
            except Exception:
                continue
            found_labels = _names(_piped(ps_compat.get_member(found, 'labels')), 'name')
            if _has(found_labels, 'status:in-review') and not _same(_text(found, 'state'), 'CLOSED'):
                issue = candidate
                break
    is_proto = base_name.lower().startswith('proto/')
    if action == 'sensitive':
        found = get_sensitive_files(project_dir, pr)
        if not _same(found['Head'], head):
            return dict(stale)
        files = []
        for path in found['Files']:
            diff = ''
            if test_show_diff(path):
                shown = kit.run(['git', '-c', 'core.quotepath=false', 'diff', '--no-color', '--no-ext-diff', '--no-textconv',
                                 '--no-renames', '--text', 'refs/remotes/origin/{}...{}'.format(found['Base'], head),
                                 '--', ':(literal)' + path], cwd=project_dir)
                if shown.code == kit.NOT_FOUND:
                    raise kit.KitError(shown.err)
                # 2>&1 | Out-String: every line of both streams, each with the line end of the OS.
                diff = ps_compat.trim(''.join(line + os.linesep for line in
                                              ps_compat.output_lines(shown.out) + ps_compat.output_lines(shown.err)))
            files.append({'path': path, 'diff': diff})
        return {'ok': True, 'head': head, 'files': files, 'message': ''}
    # By the branch alone: a `Closes #N` in its body must not skip the phase checks.
    if _text(view, 'headRefName').lower().startswith('phase/'):
        # A phase PR has no issue, reviewer or security verdict: only Accept, a plain merge.
        if action != 'accept':
            return {'ok': False, 'message': 'PR #{} is a phase PR: only Accept applies; close it by hand to drop it.'.format(pr)}
        found = get_sensitive_files(project_dir, pr)
        if not _same(found['Head'], head):
            return dict(stale)
        if found['Files']:
            return {'ok': False, 'message': 'PR #{} is a phase PR but {} ({}): review it by hand.'.format(
                pr, found['Why'], ', '.join(found['Files']))}
        if not test_trusted_pr_author(project_dir, pr):
            return {'ok': False, 'message': 'PR #{} is a phase PR from an untrusted author ({}): review it by hand.'.format(pr, author)}
        not_docs = get_not_docs_only(view, project_dir, pr)
        if not_docs:
            return {'ok': False, 'message': 'PR #{} is a phase PR but {}: review it by hand.'.format(pr, not_docs)}
        ci = get_ci_verdict(ps_compat.get_member(view, 'statusCheckRollup'))
        if ci == 'failed':
            return {'ok': False, 'ci': 'failed', 'message': 'CI failed on PR #{}: do not merge.'.format(pr)}
        if ci == 'pending':
            return {'ok': False, 'ci': 'pending', 'message': 'CI of PR #{} is still running: accept it again when CI is green.'.format(pr)}
        conflict_answer = {'ok': False, 'conflict': True,
                           'message': 'PR #{} conflicts with {}: resolve it by hand.'.format(pr, base_name)}
        if _same(get_present_mergeable(view, project_dir, pr, mergeable_poll_seconds), 'CONFLICTING'):
            return conflict_answer
        try:
            gh_lib.gh_text(['pr', 'merge', pr, get_present_merge_method(view, project_dir), '--delete-branch',
                            '--match-head-commit', head], cwd=project_dir)
        except Exception as error:
            if test_merge_conflict_error(str(error)):
                return conflict_answer
            raise
        return {'ok': True, 'message': 'PR #{} merged.'.format(pr)}
    if not issue:
        return {'ok': False, 'message': 'PR #{}: no linked open issue in review could be found or read: handle it in the review skill.'.format(pr)}
    # The branch name proves nothing about the author: an outsider (a bot, an app) can name a branch
    # tgma/issue-<n>, and a verdict would then act on the real issue.
    if not test_trusted_pr_author(project_dir, pr):
        return {'ok': False, 'message': 'PR #{} comes from an untrusted author ({}): review it by hand.'.format(pr, author)}

    if action == 'accept':
        # Never merge under the runner: it works on the issue, or is about to.
        issue_view = ps_compat.parse_json(gh_lib.gh_text(['issue', 'view', issue, '--json', 'labels'], cwd=project_dir))
        issue_labels = _names(_piped(ps_compat.get_member(issue_view, 'labels')), 'name')
        waiting = _has(issue_labels, 'status:in-review') or _has(issue_labels, 'status:blocked')
        if not waiting or test_claim_live(kit.project_path(project_dir, 'state', 'claims', 'issue-{}'.format(issue))):
            return {'ok': False, 'stale': True, 'message': 'The runner has #{} (not in review, or claimed): PR #{} was not '
                    'accepted, present it again later.'.format(issue, pr)}
        verdict_file = kit.project_path(project_dir, 'state', 'security', 'issue-{}.json'.format(issue))
        if os.path.exists(verdict_file):
            stored = _content_json(verdict_file)
            if _same(_text(stored, 'verdict'), 'fix') and _same(_text(stored, 'pr'), pr) and _same(_text(stored, 'head'), head):
                return {'ok': False, 'message': 'PR #{} was not accepted: its security verdict is fix. Iterate to apply the findings.'.format(pr)}
        found = get_sensitive_files(project_dir, pr)
        if not _same(found['Head'], head):
            return dict(stale)
        listed = ', '.join(found['Files'])
        sensitive = len(found['Files']) > 0
        if sensitive and not branch_issue:
            return {'ok': False, 'message': 'PR #{} has no security verdict (not a tgma/issue-<n> branch) and {} ({}): '
                    'review it by hand.'.format(pr, found['Why'], listed)}
        if not branch_issue:
            not_docs = get_not_docs_only(view, project_dir, pr)
            if not_docs:
                return {'ok': False, 'message': 'PR #{} has no security verdict (not a tgma/issue-<n> branch) and {}: '
                        'review it by hand.'.format(pr, not_docs)}
        if sensitive:
            confirmed = [name for name in (ps_compat.trim(part) for part in re.split(r'[,\r\n]+', confirm_sensitive)) if name]
            missing = [path for path in found['Files'] if not _has(confirmed, path)]
            if missing:
                return {'ok': False, 'needsConfirmation': True, 'files': list(found['Files']), 'reason': found['Why'],
                        'message': 'PR #{} {}: confirm these files: {}.'.format(pr, found['Why'], listed)}
        ci = get_ci_verdict(ps_compat.get_member(view, 'statusCheckRollup'))
        if ci == 'failed':
            return {'ok': False, 'ci': 'failed', 'message': 'CI failed on PR #{}: do not merge. Iterate with the failure as feedback.'.format(pr)}
        if _same(get_present_mergeable(view, project_dir, pr, mergeable_poll_seconds), 'CONFLICTING'):
            return get_conflict_answer(view, issue, branch_issue, found, issue_labels, pr_labels, project_dir, pr)
        # The runner merges only tgma/issue-<n> branches: merge:when-green would strand any other PR.
        if (_has(pr_labels, 'review:claude-pending') or ci == 'pending') and not branch_issue:
            return {'ok': False, 'ci': ci, 'message': 'PR #{} is not a tgma/issue-<n> branch, so the runner never merges it: accept '
                    'it again when CI is green and its review is done.'.format(pr)}
        if _has(pr_labels, 'review:claude-pending'):
            if sensitive:
                return {'ok': False, 'message': 'PR #{} waits for its Claude review and needs your confirmation: present it again later.'.format(pr)}
            add_accept_label(project_dir, pr, head)
            return {'ok': True, 'message': 'PR #{} accepted: the runner merges it once Claude approved it and CI is green.'.format(pr)}
        if ci == 'pending':
            if sensitive:
                return {'ok': False, 'ci': 'pending', 'message': 'CI of PR #{} is still running and it needs your confirmation: '
                        'accept it again when CI is green.'.format(pr)}
            add_accept_label(project_dir, pr, head)
            return {'ok': True, 'message': 'PR #{} accepted: the runner merges it when CI turns green.'.format(pr)}
        # The green tgma/test of a head behind the base never saw the commits merged since: the
        # runner merges the base into the PR, tests the result and merges it then.
        behind = ps_compat.to_int(ps_compat.trim(gh_lib.gh_text(
            ['api', 'repos/{{owner}}/{{repo}}/compare/{}...{}'.format(base_name, head), '--jq', '.behind_by'], cwd=project_dir)))
        if behind > 0:
            # The runner neither updates nor merges any other branch.
            if not branch_issue:
                return {'ok': False, 'message': 'PR #{} is behind {} and the runner does not work on its branch: merge the base '
                        'branch into it by hand, then accept it again.'.format(pr, base_name)}
            # The runner never merges a PR that deletes test files.
            if found['Deleted']:
                return {'ok': False, 'message': 'PR #{} is behind {} and deletes test files, which the runner never merges: merge '
                        'the base branch into it by hand, then accept it again.'.format(pr, base_name)}
            # The sensitive files and the hash of their diff go in the accepted-sensitive record
            # the runner already checks (get_accepted_sensitive, test_accepted_sensitive).
            if sensitive:
                if not found['Fingerprint']:
                    return {'ok': False, 'message': 'PR #{} is behind {} and its sensitive diff could not be hashed: merge the '
                            'base branch into it, then accept it again.'.format(pr, base_name)}
                save_accepted_sensitive(found, project_dir, pr)
            add_accept_label(project_dir, pr, head)
            return {'ok': True, 'message': 'PR #{} accepted: the runner merges it after testing it on the current base.'.format(pr)}
        try:
            gh_lib.gh_text(['pr', 'merge', pr, get_present_merge_method(view, project_dir), '--delete-branch',
                            '--match-head-commit', head], cwd=project_dir)
        except Exception as error:
            if test_merge_conflict_error(str(error)):
                return get_conflict_answer(view, issue, branch_issue, found, issue_labels, pr_labels, project_dir, pr)
            raise
        if is_proto:
            gh_lib.gh_text(['issue', 'close', issue, '--reason', 'completed'], cwd=project_dir)
        return {'ok': True, 'message': 'PR #{} merged.'.format(pr)}
    if action == 'iterate':
        if not text:
            return {'ok': False, 'message': 'Write the feedback first.'}
        add_present_comment('pr', pr, 'Feedback from the human review:\n' + text, project_dir)
        message = 'PR #{} sent back to the implementer.'.format(pr)
        if not branch_issue:
            # The implementer never reads this PR: the issue carries the feedback to it.
            add_present_comment('issue', issue, 'Feedback from the human review of PR #{} (branch {}):\n{}'.format(
                pr, _text(view, 'headRefName'), text), project_dir)
            message = 'Feedback recorded on #{}: the runner starts it on a new branch. Close PR #{} once it is replaced.'.format(issue, pr)
        # The next brief presents the PR as a follow-up since this head (present_brief.py).
        folder = kit.project_path(ps_compat.resolve_path(project_dir), 'state', 'reviewed')
        os.makedirs(folder, exist_ok=True)
        _write(os.path.join(folder, 'pr-{}.json'.format(pr)), kit.to_json({'head': head}, None))
        remove_accept_label(pr_labels, project_dir, pr)
        remove_accepted_sensitive(project_dir, pr)
        set_issue_status(issue, 'status:ready', (), project_dir)
        return {'ok': True, 'message': message}
    if action == 'restart':
        if not text:
            return {'ok': False, 'message': 'Write what went wrong first.'}
        remove_accepted_sensitive(project_dir, pr)
        add_present_comment('issue', issue, 'Restarted at presentation: ' + text, project_dir)
        add_present_comment('pr', pr, 'Restarted at presentation: ' + text, project_dir)
        gh_lib.gh_text(['pr', 'close', pr, '--delete-branch'], cwd=project_dir)
        set_issue_status(issue, 'status:ready', (), project_dir)
        return {'ok': True, 'message': 'PR #{} closed: #{} starts again.'.format(pr, issue)}
    if action == 'refuse':
        if not text:
            return {'ok': False, 'message': 'Write the reason first.'}
        remove_accepted_sensitive(project_dir, pr)
        add_present_comment('pr', pr, 'Refused at presentation: ' + text, project_dir)
        gh_lib.gh_text(['pr', 'close', pr, '--delete-branch'], cwd=project_dir)
        add_present_comment('issue', issue, 'Refused at presentation: ' + text, project_dir)
        gh_lib.gh_text(['issue', 'close', issue, '--reason', 'not planned'], cwd=project_dir)
        return {'ok': True, 'message': 'PR #{} and #{} refused.'.format(pr, issue)}
    return None


def main(argv=None):
    global STALE_CLAIM_NOTE
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description='The verdict actions on a finished PR.')
    parser.add_argument('--project-dir', required=True)
    parser.add_argument('--pr', required=True)
    parser.add_argument('--action', required=True, type=str.lower, choices=ACTIONS)
    parser.add_argument('--head', default='')
    parser.add_argument('--text', default='')
    parser.add_argument('--text-file', default='')
    parser.add_argument('--confirm-sensitive', default='')
    parser.add_argument('--mergeable-poll-seconds', type=int, default=3)
    options = parser.parse_args(argv)
    STALE_CLAIM_NOTE = ''
    try:
        outcome = invoke_present_action(options.project_dir, options.pr, options.action, options.head, options.text,
                                        options.text_file, options.confirm_sensitive, options.mergeable_poll_seconds)
    except Exception as error:
        outcome = {'ok': False, 'message': str(error)}
    if STALE_CLAIM_NOTE and isinstance(outcome, dict):
        outcome['staleClaim'] = STALE_CLAIM_NOTE
    # 'sensitive' only lists files: nothing changed on GitHub.
    if outcome and outcome.get('ok') and options.action != 'sensitive':
        gh_lib.set_your_turn_stale(options.project_dir)
    print(kit.to_json(outcome, None))
    return 0


if __name__ == '__main__':
    sys.exit(main())
