"""The verdict actions on a finished PR (accept, iterate, restart, refuse), shared by the
pr-review and present skills, so that the rules live in one place. Also merges the docs PR of
a decision the human took in a session (action decision, the decide skill), and lists the
sensitive files of a PR with their diffs (action sensitive). Prints one JSON object
{ ok, message, ... }.

    python3 present_action.py --project-dir <dir> --pr <n> --action <action> --head <sha>
        [--text <text> | --text-file <file>] [--confirm-shown] [--confirm-sensitive <files>]
        [--declaration <hash>] [--mergeable-poll-seconds <seconds>]
    python3 present_action.py --project-dir <dir> --batch-file <json>

Every action needs --head, the head commit the human looked at: if the PR head moved, the
action changes nothing and answers stale = true (the caller reloads the card), unless the
current head only adds clean merges of origin/<base> on top of it (the rule of
runner_merge.test_accepted_head): the action then applies to the current head, and the answer
says so (movedFrom, head). A confirmation given with --confirm-sensitive does not cross such a
move: only --confirm-shown does, while the sensitive diff stays the one shown. Accept
answers stale = true too while the runner has the issue (not status:in-review or
status:blocked, or claimed), and refuses a PR whose stored security verdict is fix or blocking,
on any head (with the security agent off, on this one only), unless --accept-security (the human
saw its findings). It
merges with --match-head-commit, unless the head does not hold the current base commit:
it then gets merge:when-green and the runner merges it after testing it on the base. So does
a head without any check yet in a project that expects some (merge_method.get_unstarted_check),
one whose tgma/test says a confirmed toolchain file changed (the runner then tests it with that
file), and one whose declared generator did not run yet (the runner runs it and commits
the assets, runner_generate.py). While the runner is paused indefinitely, accept does none of
this and answers runnerPaused = true. A PR with sensitive changes or deleted test files gets
merge:when-green only in those cases (the confirmed files are recorded). Either needs
--confirm-sensitive naming every such file. A confirmation counts for --head only.

The PR of a trusted author on another branch than tgma/issue-<n> has no security verdict: every
file outside docs/ is confirmed too (on a proto/<slug> one, whose children were reviewed, only the
sensitive files). Without a linked issue, only accept applies. A phase/* PR may change nothing
but docs/ and, once confirmed, the `phase` key of .tgma/config.json.

Decision merges, without any runner review, a PR whose files are all Markdown under docs/ (no
CLAUDE.md, CLAUDE.local.md, .claude/ folder or symbolic link), on a tgma/issue-<n> branch, opened
by the account gh runs as, while its issue is still status:in-progress (the runner reviews no such
PR). It needs --confirm-sensitive naming every sensitive file. It merges the base into a
branch that is behind it, and refuses on a conflict or a failed check (conflict or ci: failed). While checks still have to pass, it records the accept,
gives the PR merge:when-green and sets the issue status:in-review: the runner merges it, without a
review and without a new question (recorded = true). review = true: the PR is not one for this
path, it goes through the runner's review.

--project-dir: the project's main checkout (gh runs there), or one of its worktrees, which
    stands for it.
--pr: the pull request number.
--action: accept, iterate (--text is the feedback), restart (--text is the reason), refuse
    (--text is the reason), decision (above) or sensitive (the sensitive files of the PR, and the
    diff of the hooks, permission rules and workflows among them).
--head: the head commit the caller showed to the human.
--text: the feedback or the reason. A value starting with '-' is read as an option name:
    use --text-file.
--text-file: a UTF-8 file holding the feedback or the reason, used instead of --text
    (giving both is an error).
--confirm-shown: accept only. Confirms exactly the files of the `Confirm list:` that
    `sensitive_changes.py --pr <n>` printed (its record .tgma/state/present/pr-<n>.shown.json),
    and refuses (stale) when the PR's sensitive files, deleted tests or sensitive diff are no
    longer those. --head defaults to the head of that record.
--confirm-sensitive: the files the human confirmed (those a needsConfirmation answer names),
    separated by commas or new lines. With --confirm-shown, only files beyond the record
    (those outside docs/ of a PR on another branch).
--declaration: the hash of the generator declaration the caller showed to the human
    (accept answers stale when the PR description declares another one by then).
--mergeable-poll-seconds: the delay between two polls while GitHub answers mergeable UNKNOWN.
--batch-file: several verdicts in one call, instead of the options above: a JSON array of
    { "pr": 5, "action": "accept", "head": "<sha>" } with, when the same option would be given,
    "text", "confirmShown": true, "confirmSensitive", "declaration" and "acceptSecurity": true.
    Each PR carries its own confirmations: none is accepted for the whole batch. Prints a JSON
    array with one { pr, ok, message, ... } per item, in order; an item that fails does not stop
    the next ones.
"""
import argparse
import contextlib
import json
import os
import re
import sys
import tempfile
import time
import urllib.parse

import accepted_merge
import branch_cleanup
import generated_assets
import gh_lib
import kit
import merge_log
import merge_method
import pause_flag
import pr_issue
import ps_compat
import security_review
import sensitive_changes
import toolchain_files

ACTIONS = ('accept', 'iterate', 'restart', 'refuse', 'decision', 'sensitive')

# How many times an UNKNOWN mergeable state is polled again before deciding.
MERGEABLE_TRIES = 4

# How many times the PR is read again until GitHub shows the head it merged the base into.
UPDATE_TRIES = 10

# The one file outside docs/ that a phase PR may change, and only its `phase` key.
CONFIG_FILE = '.tgma/config.json'

# The files that Claude Code loads as instructions, in any folder: never merged as a decision.
AGENT_INSTRUCTIONS = re.compile(r'(\A|/)(CLAUDE(\.local)?\.md\Z|\.claude/)', re.IGNORECASE)

# Said beside the files to confirm of a PR that is not on a tgma/issue-<n> branch.
NOT_REVIEWED_NOTE = 'No agent reviewed this PR (no final review, no security verdict).'

# What test_claim_live says of the stale claim it removed, for the answer of the command.
STALE_CLAIM_NOTE = ''

_SPACES = re.compile(r'\s+')


def _text(data, name):
    """[string]$data.name"""
    return ps_compat.to_text(ps_compat.get_member(data, name))


def _piped(value):
    """What a pipeline gets from a value: the items of an array, one null for null."""
    return list(value) if isinstance(value, (list, tuple)) else [value]


def _names(data, name):
    """The texts of 'name' of each item of a list (labels, files)."""
    return [_text(item, name) for item in data]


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


def set_issue_status(issue, new, add=(), project_dir='.'):
    """One issue edit: the new status replaces the other status:* labels, in the same command."""
    view = ps_compat.parse_json(gh_lib.gh_text(['issue', 'view', issue, '--json', 'labels'], cwd=project_dir))
    labels = _names(_piped(ps_compat.get_member(view, 'labels')), 'name')
    edit = ['issue', 'edit', issue]
    for old in [label for label in labels if label.lower().startswith('status:') and not ps_compat.same_text(label, new)]:
        edit += ['--remove-label', old]
    for label in [new] + list(add):
        if not ps_compat.has_text(labels, label):
            edit += ['--add-label', label]
    if len(edit) > 3:
        gh_lib.gh_text(edit, cwd=project_dir)


def add_accept_label(project_dir='.', pr='', head='', decision=False):
    """REST, not 'gh pr edit': gh 2.46 reads Projects (classic) there, which GitHub rejects.
    The runner merges a merge:when-green PR only at the head recorded here (runner_merge.py).
    decision: the runner gives it no security review (security_review.test_decision_accepted)."""
    folder = kit.project_path(ps_compat.resolve_path(project_dir), 'state', 'accepted')
    os.makedirs(folder, exist_ok=True)
    record = {'head': head}
    if decision:
        record['decision'] = True
    _write(os.path.join(folder, 'pr-{}.json'.format(pr)), kit.to_json(record, None))
    gh_lib.gh_text(['api', '-X', 'POST', 'repos/{{owner}}/{{repo}}/issues/{}/labels'.format(pr),
                    '-f', 'labels[]=merge:when-green'], cwd=project_dir)


def remove_accept_records(project_dir='.', pr='', issue=''):
    """Any other verdict ends what the human accepted of a PR sent back to merge the base."""
    accepted_merge.remove(project_dir, issue)
    try:
        os.remove(kit.project_path(project_dir, 'state', 'accepted-sensitive', 'pr-{}.json'.format(pr)))
    except OSError:
        pass


def remove_accept_label(labels, project_dir='.', pr=''):
    """A PR sent back is no longer accepted."""
    if ps_compat.has_text(labels, 'merge:when-green'):
        gh_lib.gh_text(['api', '-X', 'DELETE',
                        'repos/{{owner}}/{{repo}}/issues/{}/labels/merge%3Awhen-green'.format(pr)], cwd=project_dir)


def get_replaced_note(labels):
    """What a verdict other than accept says when the PR was already accepted: two sessions can
    present the same PR at once, and the human must know that the later verdict won."""
    return ' It replaces an earlier accept of this PR.' if ps_compat.has_text(labels, 'merge:when-green') else ''


def test_trusted_pr_author(project_dir='.', pr=''):
    """gh pr view has no author association (gh 2.106+): the REST API has it."""
    association = ps_compat.trim(gh_lib.gh_text(
        ['api', 'repos/{{owner}}/{{repo}}/pulls/{}'.format(pr), '--jq', '.author_association'], cwd=project_dir))
    return ps_compat.has_text(('OWNER', 'MEMBER', 'COLLABORATOR'), association)


def get_changed_paths(view, project_dir='.', pr=''):
    """The changed files of a PR, with the old names of the renamed ones. Raises when they cannot
    all be read."""
    unread = 'PR #{} was not accepted: its changed files could not all be read.'.format(pr)
    # gh pr view lists 100 files at most and only the new name of a renamed one: the REST files API
    # gives them all, one `[name, old name or null]` per line.
    try:
        listed = gh_lib.gh_text(['api', '--paginate', 'repos/{{owner}}/{{repo}}/pulls/{}/files'.format(pr), '--jq',
                                 '.[] | [.filename, .previous_filename] | @json'], cwd=project_dir)
        files = [json.loads(line) for line in re.split(r'\r?\n', listed) if ps_compat.trim(line)]
    except Exception:
        raise kit.KitError(unread)
    # The API stops at 3000 files.
    if not files or ps_compat.to_int(ps_compat.get_member(view, 'changedFiles')) > len(files):
        raise kit.KitError(unread)
    return [name for name, _ in files] + [old for _, old in files if old]


def get_outside_docs(view, project_dir='.', pr=''):
    """The changed files of a PR that are not under docs/. Raises when they cannot all be read."""
    return [path for path in get_changed_paths(view, project_dir, pr)
            if not re.search(r'\Adocs/', path) or re.search(r'(\A|/)\.\.(/|\Z)', path)]


def get_changed_links(project_dir, base, head):
    """The changed files that are a symbolic link before or after the PR. Raises when git fails."""
    fields = kit.run(['git', 'diff', '--raw', '--no-renames', '-z', 'refs/remotes/origin/{}...{}'.format(base, head)],
                     cwd=project_dir, check=True).out.split('\0')
    # ':<old mode> <new mode> <old id> <new id> <status>', then the path.
    return [path for entry, path in zip(fields[::2], fields[1::2]) if '120000' in entry.lstrip(':').split()[:2]]


def test_phase_key_only(base, head, project_dir='.'):
    """Whether the PR changes nothing but the `phase` key of CONFIG_FILE, against the commit it
    left the base branch at. Anything that cannot be read or compared is a no."""
    fork = kit.run(['git', 'merge-base', 'refs/remotes/origin/' + base, head], cwd=project_dir)
    if fork.code != 0:
        return False
    rest = []
    for commit in (ps_compat.trim(fork.out), head):
        shown = kit.run(['git', 'show', '{}:{}'.format(commit, CONFIG_FILE)], cwd=project_dir)
        try:
            config = ps_compat.parse_json(shown.out) if shown.code == 0 else None
        except Exception:
            config = None
        if not isinstance(config, dict):
            return False
        # As text: True equals 1 in Python.
        rest.append(json.dumps({key: value for key, value in config.items() if key != 'phase'}, sort_keys=True))
    return rest[0] == rest[1]


def read_shown(project_dir, pr):
    """The record of what `sensitive_changes.py --pr` showed the human, or None."""
    try:
        record = kit.read_json(sensitive_changes.get_shown_file(project_dir, pr))
    except Exception:
        return None
    return record if isinstance(record, dict) and re.search(r'\A[0-9a-f]{40}\Z', str(record.get('head') or '')) else None


def get_shown_answer(pr, found, shown):
    """The refusal when the sensitive files, deleted tests or sensitive diff of the PR are no
    longer those shown, or None."""
    def same(listed, current):
        return sorted(str(path).lower() for path in ps_compat.as_list(listed)) == sorted(path.lower() for path in current)
    if (shown.get('fingerprint') == found['Fingerprint'] and same(shown.get('files'), found['Sensitive'])
            and same(shown.get('deletedTests'), found['Deleted'])):
        return None
    return {'ok': False, 'stale': True, 'message': 'PR #{0} was not accepted: its sensitive changes are no longer those shown '
            'at head {1}. Run sensitive_changes.py --pr {0} again and show them to the human.'.format(pr, shown['head'][:12])}


def get_confirmed(confirm_sensitive, shown, moved):
    """The files the human confirmed: those of the shown record, and those --confirm-sensitive
    names unless the head moved since (they count for --head only)."""
    confirmed = [] if moved else [name for name in (ps_compat.trim(part) for part in re.split(r'[,\r\n]+', confirm_sensitive))
                                  if name]
    if shown:
        confirmed += [str(path) for path in ps_compat.as_list(shown.get('files')) + ps_compat.as_list(shown.get('deletedTests'))]
    return confirmed


def test_clean_base_merges(project_dir, pr, base, shown, current):
    """Whether 'current' is the 'shown' head plus only clean merges of origin/<base>, the rule of
    runner_merge.test_accepted_head. Fetches both first. Whatever git cannot tell is a no."""
    fetched = kit.run(['git', 'fetch', '--quiet', '--no-recurse-submodules', 'origin',
                       '+refs/heads/{0}:refs/remotes/origin/{0}'.format(base), 'pull/{}/head'.format(pr)], cwd=project_dir)
    return fetched.code == 0 and security_review.test_base_merge_only(shown, current, base, project_dir)


def get_confirmation_answer(pr, found, confirmed, note=''):
    """The refusal that asks the human to confirm the files of 'found', or None when
    'confirmed' (get_confirmed) names them all."""
    if all(ps_compat.has_text(confirmed, path) for path in found['Files']):
        return None
    answer = {'ok': False, 'needsConfirmation': True, 'files': list(found['Files']), 'reason': found['Why'],
              'message': 'PR #{} {}: confirm these files: {}.'.format(pr, found['Why'], ', '.join(found['Files']))}
    if found['Declaration']:
        answer['declaration'] = found['Declaration']
    if note:
        answer['note'] = note
        answer['message'] += ' ' + note
    return answer


def get_sensitive_files(project_dir='.', pr=''):
    """Files holds every file the human confirms: the sensitive ones and the deleted test files."""
    found = sensitive_changes.get_sensitive_changes(pr=ps_compat.to_int(pr), project_dir=project_dir)
    sensitive = [path for path in ps_compat.as_list(found.get('Files')) if path]
    deleted = [path for path in ps_compat.as_list(found.get('DeletedTests')) if path]
    why = []
    if sensitive:
        why.append('changes what runs on your PC')
    generator = found.get('Generator') or {}
    if generator and not generator['Error']:
        why.append('declares a generator run with `{}`'.format(generator['Command']))
    if deleted:
        why.append('deletes test files')
    return {'Head': ps_compat.to_text(found.get('Head')), 'Base': ps_compat.to_text(found.get('Base')),
            'Refused': generator.get('Error', ''), 'Declaration': generator.get('Hash', ''),
            # The generator the runner still has to run: merged here, the PR would lack its assets.
            'ToGenerate': generator if generator and not generator['Error'] and not generated_assets.test_generated(
                project_dir, pr, ps_compat.to_text(found.get('Head')), generator) else None,
            'Files': ps_compat.unique(sensitive + deleted), 'Sensitive': sensitive, 'Deleted': deleted, 'Why': ' and '.join(why),
            'Toolchain': [path for path in ps_compat.as_list(found.get('Toolchain')) if path],
            'ToolchainPins': [path for path in ps_compat.as_list(found.get('ToolchainPins')) if path],
            'Fingerprint': ps_compat.to_text(found.get('Fingerprint'))}


def _refused_generator(pr, found):
    """A PR whose Generated assets block is refused is never merged."""
    return {'ok': False, 'message': 'PR #{} was not accepted: its Generated assets block is refused ({}). Iterate to fix '
            'the block, or to make it say None.'.format(pr, found['Refused'])}


def save_accepted_sensitive(found, project_dir='.', pr='', issue=''):
    """What the human accepted of a sensitive PR that the runner merges later (a conflict, a
    head behind the base, a changed toolchain file): its head, files, the hash of their diff
    against the base and the test files it deletes. It sits in the runner's state (never in a worktree, so the implementer
    cannot write it); while the fingerprint is unchanged (runner_merge.py,
    test_accepted_sensitive), or only merges of the base branch came since a conflict sent the PR
    back (get_accept_blocker), the runner merges it on a green tgma/test, and on that head, or
    clean base merges on top of it, may run the changed toolchain files to test it
    (test_toolchain_confirmed): 'run' is that consent, set when a confirmed file is a toolchain
    file, which Accept says before the confirmation. The PR comment is for the record only.
    A blocking security verdict of that head, which the human saw, is recorded by its key
    (sensitive_changes.get_report_key): the runner passes it on a later head that only merged
    the base branch cleanly (runner_merge.test_blocking_accepted)."""
    folder = kit.project_path(ps_compat.resolve_path(project_dir), 'state', 'accepted-sensitive')
    os.makedirs(folder, exist_ok=True)
    record = {'head': found['Head'], 'files': found['Sensitive'], 'fingerprint': found['Fingerprint']}
    if found['Deleted']:
        record['deletedTests'] = found['Deleted']
    if found['Declaration']:
        # With the security agent off, only this consent lets the runner run the generator.
        record['declaration'] = found['Declaration']
    if found['Toolchain']:
        record['run'] = True
    security_file = kit.project_path(ps_compat.resolve_path(project_dir), 'state', 'security', 'issue-{}.json'.format(issue))
    security = kit.read_json(security_file) if issue and os.path.exists(security_file) else None
    if (isinstance(security, dict) and security.get('verdict') == 'blocking'
            and ps_compat.same_text(security.get('head') or '', found['Head'])):
        record['securityReport'] = sensitive_changes.get_report_key(security)
    _write(os.path.join(folder, 'pr-{}.json'.format(pr)), kit.to_json(record, None))
    add_present_comment('pr', pr, 'tgma review: sensitive changes accepted by the human at head {}, to be tested and merged '
                        'by the runner if only merges of the base branch come after it.\n- Files: {}\n- Diff hash: {}'.format(
                            found['Head'], ', '.join(sensitive_changes.safe_file_name(path) for path in found['Files']),
                            found['Fingerprint']), project_dir)


def test_show_diff(path):
    """Hooks, permission rules and workflows: short, and what the human must never see change unseen."""
    return any(re.search(pattern, path, re.IGNORECASE) for pattern in (
        r'(^|/)\.claude/', r'(^|/)hooks?/', r'(^|/)\.github/workflows/', r'(^|/)settings(\.local)?\.json$',
        r'(^|/)hooks\.json$'))


def _config(project_dir):
    """.tgma/config.json of the project, None without one."""
    file = kit.config_path(project_dir)
    return _content_json(file) if os.path.exists(file) else None


def get_base_deletion_answer(view, project_dir, pr):
    """The refusal of a PR from baseBranch (a release, develop into main) that makes GitHub delete
    that branch once it is merged, or None. GitHub does so when the repository deletes merged
    branches by itself, unless the branch is the default one or a protected one. It also moves the
    open PRs of the deleted branch to the branch it was merged into. Raises when the setting
    cannot be read. No GitHub call for any other PR."""
    base = _text(_config(project_dir), 'baseBranch') or 'main'
    branch = _text(view, 'headRefName')
    if not ps_compat.same_text(branch, base):
        return None
    repo = ps_compat.parse_json(gh_lib.gh_text(['repo', 'view', '--json', 'deleteBranchOnMerge,defaultBranchRef'], cwd=project_dir))
    deletes = ps_compat.get_member(repo, 'deleteBranchOnMerge')
    if deletes is False or _text(ps_compat.get_member(repo, 'defaultBranchRef'), 'name') == branch:
        return None
    if deletes is not True:
        raise kit.KitError('PR #{} was not accepted: GitHub does not say if this repository deletes merged branches, and {} is '
                           'the base branch of the project.'.format(pr, branch))
    protected = gh_lib.gh_text(['api', 'repos/{{owner}}/{{repo}}/branches/{}'.format(urllib.parse.quote(branch, safe='')),
                                '--jq', '.protected'], cwd=project_dir)
    if ps_compat.trim(protected) == 'true':
        return None
    return {'ok': False, 'deletesBase': True, 'message': 'PR #{0} was not accepted: this repository deletes merged branches by '
            'itself, so GitHub would delete {1}, the base branch of the project, right after the merge. Turn that off with '
            '`gh repo edit --delete-branch-on-merge=false` (the runner deletes ticket branches itself), then accept '
            'again.'.format(pr, branch)}


def merge_present_pr(view, project_dir, pr, head):
    """Merges the PR, deletes its head branch (branch_cleanup.py, which never deletes baseBranch or
    the default branch) and returns the repository's default branch. A PR from baseBranch (a release,
    develop into main) gets a merge commit: a squash would make the two branches diverge. The other
    methods are those of merge_method.py."""
    base = _text(_config(project_dir), 'baseBranch') or 'main'
    branch = _text(view, 'headRefName')
    default = gh_lib.gh_text(['repo', 'view', '--json', 'defaultBranchRef', '--jq', '.defaultBranchRef.name'], cwd=project_dir)
    method = '--merge' if ps_compat.same_text(branch, base) else merge_method.get_pr_merge_method(
        project_dir, _text(view, 'baseRefName'), base, _text(view, 'headRefOid'))
    gh_lib.gh_text(['pr', 'merge', pr, method, '--match-head-commit', head], cwd=project_dir)
    clean_head_branch(project_dir, pr, branch, head)
    return default


def clean_head_branch(project_dir, pr, branch, head):
    """Deletes the head branch of a merged or closed PR at 'head', on origin and locally, or
    records what is left for the runner's retry. Never raises."""
    branch_cleanup.clean_branch(ps_compat.resolve_path(project_dir), pr, branch, head, lambda issue: test_claim_live(
        kit.project_path(project_dir, 'state', 'claims', 'issue-{}'.format(issue))))


def get_present_unstarted(view, found, ticket, project_dir='.'):
    """The check the PR still waits for while GitHub lists none (merge_method.get_unstarted_check),
    or ''. ticket: the PR is on a tgma/issue-<n> branch, so the runner can take the Accept given now.
    On another branch the runner never tests a changed toolchain file, and an adopted prototype was
    tested by its preview (prototypes.md)."""
    tested = ticket or not (found['Toolchain'] or _text(view, 'headRefName').lower().startswith('proto/'))
    return merge_method.get_unstarted_check(project_dir, _config(project_dir), view,
                                            kit.utc_now().timestamp() if ticket else 0, tested)


def get_unstarted_answer(pr, unstarted):
    """The refusal of a PR that the runner never merges, while its checks have not run."""
    return {'ok': False, 'ci': 'pending', 'message': 'The checks of PR #{} have not run yet ({}) and the runner never merges '
            'this branch: accept it again when they are green.'.format(pr, unstarted)}


def get_present_mergeable(view, project_dir='.', pr='', mergeable_poll_seconds=3):
    """GitHub answers UNKNOWN while it recomputes mergeability (right after a merge into the base)."""
    state = _text(view, 'mergeable')
    tries = 0
    while ps_compat.same_text(state, 'UNKNOWN') and tries < MERGEABLE_TRIES:
        time.sleep(mergeable_poll_seconds)
        state = _text(ps_compat.parse_json(gh_lib.gh_text(['pr', 'view', pr, '--json', 'mergeable'], cwd=project_dir)),
                      'mergeable')
        tries += 1
    return state


def test_merge_conflict_error(message):
    """`gh pr merge` refused because the PR cannot be merged cleanly (a conflict GitHub saw late)."""
    return bool(re.search(r'not mergeable|cannot be cleanly created|merge conflict', message, re.IGNORECASE))


def finish_drained_accept(project_dir, pr):
    import runner
    # Keep the command's stdout a single JSON answer, including in batch mode.
    with contextlib.redirect_stdout(sys.stderr):
        return runner.finish_drained_accept(project_dir, pr)


def accept_session_update(view, found, project_dir, pr, head):
    """Keep an explicit accept when the only remaining change is a clean base merge."""
    branch = _text(view, 'headRefName')
    base = _text(_config(project_dir), 'baseBranch') or 'main'
    if (_text(view, 'baseRefName') != base or not kit.updatable_branch(branch, base)
            or view.get('isDraft') or found['Toolchain']
            or not ps_compat.same_text(_text(view.get('author'), 'login'),
                                       gh_lib.gh_text(['api', 'user', '--jq', '.login'], cwd=project_dir).strip())):
        return get_base_moved_answer(pr, _text(view, 'baseRefName'))
    pause = pause_flag.get_pause_flag(kit.project_path(project_dir, 'state', 'pause'))
    if pause and pause['reason'] != 'drained' and pause['left'] is None:
        return {'ok': False, 'runnerPaused': True, 'message': 'Runner paused: resume before accepting PR #{}.'.format(pr)}
    if found['Files']:
        if not found['Fingerprint']:
            return get_base_moved_answer(pr, base)
        save_accepted_sensitive(found, project_dir, pr, 0)
    add_accept_label(project_dir, pr, head)
    if pause and pause['reason'] == 'drained':
        return finish_drained_accept(project_dir, pr)
    return {'ok': True, 'message': 'PR #{} accepted. The runner will update and test it.'.format(pr)}


def get_base_moved_answer(pr, base):
    """The refusal of a merge whose base moved meanwhile (merge_method.test_base_moved_error)."""
    return {'ok': False, 'message': 'PR #{} was not merged: {} moved during the merge. Nothing is wrong with the PR: accept it '
            'again.'.format(pr, base)}


def get_conflict_answer(view, issue, branch_issue, found, issue_labels, pr_labels, project_dir='.', pr=''):
    """A conflicting tgma/issue-<n> PR goes back to the runner to merge the base branch, with merge:auto
    or, for sensitive changes and a PR or issue with a held label (accepted_merge.py), a record of the accept.
    With a changed toolchain file, the resolved head is not tested before a new accept."""
    base = _text(view, 'baseRefName')
    sensitive = len(found['Files']) > 0
    if not branch_issue:
        return {'ok': False, 'conflict': True, 'message': 'PR #{} conflicts with {} and the runner does not work on its '
                'branch: merge the base branch into it by hand{}.'.format(pr, base, ', or Restart' if issue else '')}
    held = accepted_merge.test_held(issue_labels + pr_labels)
    if sensitive and not found['Fingerprint']:
        return {'ok': False, 'conflict': True, 'message': "PR #{} conflicts with {}: Iterate with 'merge the base "
                "branch'.".format(pr, base)}
    if sensitive or held:
        # No merge:auto: the records let the runner merge this PR after the merge-only iteration.
        if held:
            accepted_merge.save(ps_compat.resolve_path(project_dir), issue, pr, _text(view, 'headRefOid'))
        if sensitive:
            save_accepted_sensitive(found, project_dir, pr, branch_issue)
        add_present_comment('pr', pr, 'Feedback from the human review:\n- Merge the current {} branch into this branch '
                            '(never rebase or force push), resolve the conflict and check the tests. Change nothing '
                            'else{}.'.format(base, ', especially no sensitive file' if sensitive else ''), project_dir)
        remove_accept_label(pr_labels, project_dir, pr)
        set_issue_status(issue, 'status:ready', (), project_dir)
        then = ('The runner does not run the toolchain files you confirmed on a resolved conflict, so the PR then comes '
                'back to you.' if found['Toolchain']
                else 'Its declared generator did not run yet, so the PR then comes back to you.' if found['ToGenerate']
                else 'The runner merges it, new text in the conflicting files included, if the reviews pass and nothing else '
                     'changes.')
        return {'ok': True, 'conflict': True, 'message': 'PR #{} conflicts with {}: sent back to merge it. {}'.format(pr, base, then)}
    add_present_comment('pr', pr, 'Feedback from the human review:\n- Merge the current {} branch into this branch '
                        '(never rebase or force push), resolve the conflict and check the tests.'.format(base), project_dir)
    remove_accept_label(pr_labels, project_dir, pr)
    set_issue_status(issue, 'status:ready', ('merge:auto',), project_dir)
    return {'ok': True, 'conflict': True, 'message': 'PR #{} conflicts with {}: sent back to merge it (merge:auto).'.format(pr, base)}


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
    owner = (kit.parse_int32(fields[0]) or 0) if fields else 0
    live = False
    if owner > 0:
        if kit.process_alive(owner):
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


def record_accepted_merge(project_dir, pr):
    """Logs the merge of a PR the human accepted (merge_log.py) and returns the message of that
    merge, with a warning when the log could not be written."""
    error = merge_log.record(project_dir, pr, True)
    return 'PR #{} merged.'.format(pr) + (
        ' Warning: it could not be recorded for the next present overview ({}).'.format(error) if error else '')


def merge_and_close(view, project_dir, pr, head, issue):
    """Merges the PR, records the merge and returns its message. Closes its issue when GitHub does
    not: it closes one only on a merge into the default branch."""
    default = merge_present_pr(view, project_dir, pr, head)
    merged = record_accepted_merge(project_dir, pr)
    if issue and not ps_compat.same_text(_text(view, 'baseRefName'), default):
        gh_lib.gh_text(['issue', 'close', issue, '--reason', 'completed'], cwd=project_dir)
    return merged


def update_pr_branch(view, project_dir, pr, head, poll_seconds):
    """Makes GitHub merge the base into the PR at 'head'. Returns the view of the PR at its new
    head, or None when GitHub does not show it yet or that head holds anything else than clean
    merges of the base."""
    gh_lib.gh_text(['api', '-X', 'PUT', 'repos/{{owner}}/{{repo}}/pulls/{}/update-branch'.format(pr),
                    '-f', 'expected_head_sha=' + head], cwd=project_dir)
    for _ in range(UPDATE_TRIES):
        time.sleep(poll_seconds)
        shown = ps_compat.parse_json(gh_lib.gh_text(
            ['pr', 'view', pr, '--json', 'headRefOid,mergeable,statusCheckRollup'], cwd=project_dir))
        current = _text(shown, 'headRefOid')
        if not ps_compat.same_text(current, head):
            return dict(view, **shown) if test_clean_base_merges(
                project_dir, pr, _text(view, 'baseRefName'), head, current) else None
    return None


def accept_decision(view, project_dir, pr, head, confirm_sensitive, poll_seconds):
    """Merges the docs PR of a decision that the human approved in this session, or records their
    yes for the runner (see the top of this file). A refusal records nothing."""
    base = _text(view, 'baseRefName')

    def refused(why, **flags):
        return dict({'ok': False, 'message': 'PR #{} was not merged: {}'.format(pr, why)}, **flags)

    def to_review(why):
        return refused(why + ". Leave it to the runner's review.", review=True)

    def conflict():
        return refused('it conflicts with {}. Merge the base branch into it, resolve the conflict, then show the human the '
                       'text again if it changed.'.format(base), conflict=True)

    issue = str(kit.ticket_branch_number(_text(view, 'headRefName')) or '')
    if not issue:
        return to_review('it is not on a tgma/issue-<n> branch')
    if not ps_compat.same_text(_text(ps_compat.get_member(view, 'author'), 'login'),
                               ps_compat.trim(gh_lib.gh_text(['api', 'user', '--jq', '.login'], cwd=project_dir))):
        return to_review('another account opened it')
    issue_view = ps_compat.parse_json(gh_lib.gh_text(['issue', 'view', issue, '--json', 'labels'], cwd=project_dir))
    if (not ps_compat.has_text(_names(_piped(ps_compat.get_member(issue_view, 'labels')), 'name'), 'status:in-progress')
            or test_claim_live(kit.project_path(project_dir, 'state', 'claims', 'issue-{}'.format(issue)))):
        return refused('#{} is not status:in-progress, or the runner works on it.'.format(issue), stale=True)
    paths = get_changed_paths(view, project_dir, pr)
    others = [path for path in paths
              if not re.search(r'\Adocs/.*\.md\Z', path, re.DOTALL) or re.search(r'(\A|/)\.\.(/|\Z)', path)]
    if others:
        return to_review('it changes more than Markdown files under docs/ ({})'.format(', '.join(others)))
    instructions = [path for path in paths if AGENT_INSTRUCTIONS.search(path)]
    if instructions:
        return to_review('it changes files that Claude Code loads as instructions ({})'.format(', '.join(instructions)))
    found = get_sensitive_files(project_dir, pr)
    if not ps_compat.same_text(found['Head'], head):
        return refused('it changed since it was loaded.', stale=True)
    # get_sensitive_files fetched both commits.
    links = get_changed_links(project_dir, found['Base'], found['Head'])
    if links:
        return to_review('it changes symbolic links ({})'.format(', '.join(links)))
    if found['Refused'] or found['Declaration']:
        return to_review('it declares an asset generator')
    stored = kit.read_json(kit.project_path(project_dir, 'state', 'security', 'issue-{}.json'.format(issue)))
    if _text(stored, 'verdict').lower() in ('fix', 'blocking') and ps_compat.same_text(_text(stored, 'pr'), pr):
        return to_review('its security verdict is {}'.format(_text(stored, 'verdict')))
    # Also when the head only gained clean merges of the base: they change no line of these docs.
    answer = get_confirmation_answer(pr, found, get_confirmed(confirm_sensitive, None, False))
    if answer:
        return answer
    failed = refused('a check failed. Fix it, then show the human the text again if it changed.', ci='failed')
    if gh_lib.checks_state(ps_compat.get_member(view, 'statusCheckRollup')) == 'failed':
        return failed
    if ps_compat.same_text(get_present_mergeable(view, project_dir, pr, poll_seconds), 'CONFLICTING'):
        return conflict()
    behind = ps_compat.to_int(ps_compat.trim(gh_lib.gh_text(
        ['api', 'repos/{{owner}}/{{repo}}/compare/{}...{}'.format(base, head), '--jq', '.behind_by'], cwd=project_dir)))
    try:
        if behind > 0:
            view = update_pr_branch(view, project_dir, pr, head, poll_seconds)
            if not view:
                return refused('{} was merged into its branch, but GitHub does not show a clean new head yet. Run the same command '
                               'again: the yes still holds.'.format(base), retry=True)
            if ps_compat.same_text(get_present_mergeable(view, project_dir, pr, poll_seconds), 'CONFLICTING'):
                return conflict()
        ci = gh_lib.checks_state(ps_compat.get_member(view, 'statusCheckRollup'))
        if ci == 'failed':
            return failed
        if ci != 'pending' and not get_present_unstarted(view, found, True, project_dir):
            return {'ok': True, 'message': merge_and_close(view, project_dir, pr, _text(view, 'headRefOid'), issue)}
    except Exception as error:
        if test_merge_conflict_error(str(error)):
            return conflict()
        if merge_method.test_base_moved_error(str(error)):
            return refused('{} moved during the merge. Run the same command again: the yes still holds.'.format(base), retry=True)
        raise
    # Both records name the head the human saw: the runner accepts clean merges of the base on top.
    # The status comes last: the runner looks at the PR from then on, and must find it accepted.
    if found['Files']:
        if not found['Fingerprint']:
            return to_review('its sensitive diff could not be hashed')
        save_accepted_sensitive(found, project_dir, pr, issue)
    add_accept_label(project_dir, pr, head, decision=True)
    set_issue_status(issue, 'status:in-review', (), project_dir)
    pause = pause_flag.get_pause_flag(kit.project_path(project_dir, 'state', 'pause'))
    return {'ok': True, 'recorded': True, 'message': 'PR #{0} accepted: the runner merges it once its checks are green, without a '
            'review or a new question. Put `Depends on #{1}.` in the tickets that follow from it.{2}'.format(
                pr, issue, ' The runner is paused: it merges once resumed.' if pause and pause['left'] is None else '')}


def invoke_present_action(project_dir, pr, action, head='', text='', text_file='', confirm_sensitive='',
                          mergeable_poll_seconds=3, declaration='', accept_security=False, confirm_shown=False):
    """The action, on the current head when it only adds clean base merges to 'head': the answer
    then says so."""
    moved = {}
    answer = _present_action(project_dir, pr, action, head, text, text_file, confirm_sensitive, mergeable_poll_seconds,
                             declaration, accept_security, confirm_shown, moved)
    if moved and isinstance(answer, dict):
        answer['movedFrom'], answer['head'] = moved['from'], moved['to']
        answer['message'] = 'The head of PR #{} moved from {} to {} by clean merges of {} only: applied to {}. {}'.format(
            pr, moved['from'][:12], moved['to'][:12], moved['base'], moved['to'][:12], answer['message'])
    return answer


def _present_action(project_dir, pr, action, head, text, text_file, confirm_sensitive, mergeable_poll_seconds,
                    declaration, accept_security, confirm_shown, moved):
    pr = str(pr)
    action = action.lower()
    if not re.search(r'\A[1-9][0-9]{0,8}\Z', pr):
        return {'ok': False, 'message': "Invalid PR number '{}'.".format(pr)}
    shown = None
    if confirm_shown:
        if action != 'accept':
            return {'ok': False, 'message': '--confirm-shown applies to accept only.'}
        shown = read_shown(project_dir, pr)
        if not shown:
            return {'ok': False, 'message': 'PR #{0} has no record of what was shown: run sensitive_changes.py --pr {0} and '
                    'show its output to the human first.'.format(pr)}
        if not head:
            head = shown['head']
        elif not ps_compat.same_text(head, shown['head']):
            return {'ok': False, 'stale': True, 'message': 'PR #{0}: --head is not the head that sensitive_changes.py showed '
                    '({1}): run it again.'.format(pr, shown['head'][:12])}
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
         'body,closingIssuesReferences,changedFiles,author,isCrossRepository,isDraft,url'], cwd=project_dir))
    if ps_compat.same_text(_text(view, 'state'), 'MERGED'):
        return {'ok': False, 'merged': True, 'message': 'PR #{} is already merged (the runner merges auto lane PRs by '
                'itself): nothing was changed. Put the feedback in a new ticket.'.format(pr)}
    if not ps_compat.same_text(_text(view, 'state'), 'OPEN'):
        return {'ok': False, 'stale': True, 'message': 'PR #{} is not open any more.'.format(pr)}
    if ps_compat.is_true(ps_compat.get_member(view, 'isCrossRepository')):
        return {'ok': False, 'message': 'PR #{} comes from a fork: review it by hand.'.format(pr)}
    current = _text(view, 'headRefOid')
    if not ps_compat.same_text(current, head):
        if not (re.search(r'\A[0-9a-f]{40}\Z', current)
                and test_clean_base_merges(project_dir, pr, _text(view, 'baseRefName'), head, current)):
            return dict(stale)
        moved.update({'from': head, 'to': current, 'base': _text(view, 'baseRefName')})
        head = current
    pr_labels = _names(_piped(ps_compat.get_member(view, 'labels')), 'name')
    base_name = _text(view, 'baseRefName')
    author = _text(ps_compat.get_member(view, 'author'), 'login')
    # Ticket-specific actions need the issue encoded in the branch name.
    branch_issue = ''
    number = kit.ticket_branch_number(_text(view, 'headRefName'))
    if number:
        branch_issue = str(number)
    # A tgma/issue-<n> branch names its issue. Elsewhere the body is untrusted text: only an open
    # `status:in-review` candidate is ever acted on.
    issue = branch_issue
    # A linked issue that is open but not in review (or cannot be read): the runner may work on it.
    not_in_review = ''
    # The adoption PR of a prototype closes its epic, which is never in review.
    proto_head = _text(view, 'headRefName').lower().startswith('proto/')
    if not branch_issue and not proto_head:
        for candidate in [str(number) for number in pr_issue.get_pr_issue_numbers(view if isinstance(view, dict) else {})]:
            try:
                found = ps_compat.parse_json(gh_lib.gh_text(['issue', 'view', candidate, '--json', 'labels,state'], cwd=project_dir))
            except Exception:
                not_in_review = candidate
                continue
            if ps_compat.same_text(_text(found, 'state'), 'CLOSED'):
                continue
            if ps_compat.has_text(_names(_piped(ps_compat.get_member(found, 'labels')), 'name'), 'status:in-review'):
                issue = candidate
                break
            not_in_review = candidate
    if action == 'sensitive':
        found = get_sensitive_files(project_dir, pr)
        if not ps_compat.same_text(found['Head'], head):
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
    if action == 'decision':
        return accept_decision(view, project_dir, pr, head, confirm_sensitive, mergeable_poll_seconds)
    # By the branch alone: a `Closes #N` in its body must not skip the phase checks.
    if _text(view, 'headRefName').lower().startswith('phase/'):
        # A phase PR has no issue, final review or security verdict: only Accept, a plain merge.
        if action != 'accept':
            return {'ok': False, 'message': 'PR #{} is a phase PR: only Accept applies; close it by hand to drop it.'.format(pr)}
        found = get_sensitive_files(project_dir, pr)
        if not ps_compat.same_text(found['Head'], head):
            return dict(stale)
        if found['Refused']:
            return _refused_generator(pr, found)
        if shown and get_shown_answer(pr, found, shown):
            return get_shown_answer(pr, found, shown)
        if not test_trusted_pr_author(project_dir, pr):
            return {'ok': False, 'message': 'PR #{} is a phase PR from an untrusted author ({}): review it by hand.'.format(pr, author)}
        found['Files'] = ps_compat.unique(found['Files'] + get_outside_docs(view, project_dir, pr))
        others = [path for path in found['Files'] if path != CONFIG_FILE]
        if others:
            return {'ok': False, 'message': 'PR #{} is a phase PR but also changes {}: it may only change docs/ and the `phase` '
                    'key of {}. Move the rest to its own PR.'.format(pr, ', '.join(others), CONFIG_FILE)}
        if found['Files']:
            if not test_phase_key_only(found['Base'], head, project_dir):
                return {'ok': False, 'message': 'PR #{} is a phase PR but changes more than the `phase` key of {} (or it could '
                        'not be read). Move the rest to its own PR.'.format(pr, CONFIG_FILE)}
            answer = get_confirmation_answer(pr, found, get_confirmed(confirm_sensitive, shown, moved), NOT_REVIEWED_NOTE)
            if answer:
                return answer
        ci = gh_lib.checks_state(ps_compat.get_member(view, 'statusCheckRollup'))
        if ci == 'failed':
            return {'ok': False, 'ci': 'failed', 'message': 'CI failed on PR #{}: do not merge.'.format(pr)}
        if ci == 'pending':
            return {'ok': False, 'ci': 'pending', 'message': 'CI of PR #{} is still running: accept it again when CI is green.'.format(pr)}
        conflict_answer = {'ok': False, 'conflict': True,
                           'message': 'PR #{} conflicts with {}: resolve it by hand.'.format(pr, base_name)}
        if ps_compat.same_text(get_present_mergeable(view, project_dir, pr, mergeable_poll_seconds), 'CONFLICTING'):
            return conflict_answer
        unstarted = get_present_unstarted(view, found, False, project_dir)
        if unstarted:
            return get_unstarted_answer(pr, unstarted)
        try:
            merge_present_pr(view, project_dir, pr, head)
        except Exception as error:
            if test_merge_conflict_error(str(error)):
                return conflict_answer
            if merge_method.test_base_moved_error(str(error)):
                return accept_session_update(view, found, project_dir, pr, head)
            raise
        return {'ok': True, 'message': record_accepted_merge(project_dir, pr)}
    if not issue and action != 'accept':
        return {'ok': False, 'message': 'PR #{}: no linked open issue in review could be found or read, so only Accept applies: '
                'close it by hand to drop it.'.format(pr)}
    if not issue and not_in_review:
        return {'ok': False, 'message': 'PR #{} is linked to #{}, which is not status:in-review or could not be read: set that '
                'status first, unless the runner works on it.'.format(pr, not_in_review)}
    # The branch name proves nothing about the author: an outsider (a bot, an app) can name a branch
    # tgma/issue-<n>, and a verdict would then act on the real issue.
    if not test_trusted_pr_author(project_dir, pr):
        return {'ok': False, 'message': 'PR #{} comes from an untrusted author ({}): review it by hand.'.format(pr, author)}

    if action == 'accept':
        if ps_compat.has_text(pr_labels, 'review:claude-pending'):
            return {'ok': False, 'message': 'PR #{} waits for its Claude review: present it again later.'.format(pr)}
        answer = get_base_deletion_answer(view, project_dir, pr)
        if answer:
            return answer
        issue_labels = []
        if issue:
            # Never merge under the runner: it works on the issue, or is about to.
            issue_view = ps_compat.parse_json(gh_lib.gh_text(['issue', 'view', issue, '--json', 'labels'], cwd=project_dir))
            issue_labels = _names(_piped(ps_compat.get_member(issue_view, 'labels')), 'name')
            waiting = ps_compat.has_text(issue_labels, 'status:in-review') or ps_compat.has_text(issue_labels, 'status:blocked')
            if not waiting or test_claim_live(kit.project_path(project_dir, 'state', 'claims', 'issue-{}'.format(issue))):
                return {'ok': False, 'stale': True, 'message': 'The runner has #{} (not in review, or claimed): PR #{} was not '
                        'accepted, present it again later.'.format(issue, pr)}
        found = get_sensitive_files(project_dir, pr)
        if not ps_compat.same_text(found['Head'], head):
            return dict(stale)
        if shown and get_shown_answer(pr, found, shown):
            return get_shown_answer(pr, found, shown)
        stopping = ''
        verdict_file = kit.project_path(project_dir, 'state', 'security', 'issue-{}.json'.format(issue))
        if issue and os.path.exists(verdict_file):
            stored = _content_json(verdict_file)
            # Whatever head it was given on: a later head may differ from it by a base merge only, and the
            # security run replaces the file when the sensitive diff changes. Only the flag overrides it.
            # With the security agent off no run replaces it: only a verdict about this head counts.
            if (_text(stored, 'verdict').lower() in ('fix', 'blocking') and ps_compat.same_text(_text(stored, 'pr'), pr)
                    and (sensitive_changes.test_security_agent(project_dir)
                         or security_review.test_verdict_current(stored, head, found, project_dir))):
                stopping = _text(stored, 'verdict').lower()
            if stopping and not accept_security:
                return {'ok': False, 'securityVerdict': stopping, 'message': 'PR #{} was not accepted: its security verdict is {} '
                        '(head {}). Show the findings to the human: iterate to apply them, or accept again with '
                        '--accept-security once they saw them.'.format(pr, stopping, _text(stored, 'head')[:12])}
        if found['Refused']:
            return _refused_generator(pr, found)
        # The description can change without the head: what the human confirms is also the declaration they saw.
        if (declaration or confirm_sensitive) and declaration != found['Declaration']:
            return dict(stale)
        if not branch_issue:
            # The PRs of a prototype's children were reviewed: only its sensitive files are confirmed.
            outside = [] if proto_head else get_outside_docs(view, project_dir, pr)
            if outside:
                found['Files'] = ps_compat.unique(found['Files'] + outside)
                found['Why'] = ' and '.join(filter(None, [found['Why'], 'changes files outside docs/']))
        sensitive = len(found['Files']) > 0
        generate = found['ToGenerate']
        if generate and stopping:
            return {'ok': False, 'message': 'PR #{} was not accepted: the runner only runs a declared generator on a security '
                    'verdict ok, and this one is {}: iterate.'.format(pr, stopping)}
        # A test run keeps the base branch's pin, so a green one would not cover the new code.
        if found['ToolchainPins']:
            return {'ok': False, 'message': 'PR #{} moves a submodule that holds a toolchain file ({}), which the runner '
                    'cannot test: test and merge it by hand.'.format(pr, ', '.join(found['ToolchainPins']))}
        checks = ps_compat.as_list(ps_compat.get_member(view, 'statusCheckRollup'))
        # A tgma/test that only says a toolchain file changed: no test ran. Confirming that
        # file lets the runner run it, and the PR still merges on a green tgma/test only.
        marker = ''
        if sensitive and any(toolchain_files.is_failed_test(check) for check in checks):
            marker = toolchain_files.get_marker_file(ps_compat.parse_json(gh_lib.gh_text(
                ['api', 'repos/{{owner}}/{{repo}}/commits/{}/statuses'.format(head)], cwd=project_dir)))
        needs_run = bool(marker) and any(toolchain_files.test_marker_names(marker, path) for path in found['Files'])
        if (needs_run or generate) and not branch_issue:
            return {'ok': False, 'message': 'PR #{} {}, which the runner only does on a tgma/issue-<n> branch: move the '
                    'change to a ticket.'.format(pr, 'needs a test run with its changed toolchain files' if needs_run
                                                 else 'needs a run of its declared generator')}
        # invoke_pr_check_step only tests the PRs of the account gh runs as.
        if needs_run and not ps_compat.same_text(author, ps_compat.trim(gh_lib.gh_text(['api', 'user', '--jq', '.login'], cwd=project_dir))):
            return {'ok': False, 'message': 'PR #{} changes a toolchain file and was opened by {}: the runner only tests the '
                    'PRs of its own account, so test and merge it by hand.'.format(pr, author)}
        # Every Accept that can record the consent to run the toolchain files says it first.
        note = ''
        if not branch_issue:
            note = NOT_REVIEWED_NOTE
            if found['Toolchain']:
                note += ' It changes toolchain files: the runner does not test it before the merge.'
        elif needs_run:
            note = ('No test ran. The runner will then install and test the whole head of this PR on '
                    'your PC, these toolchain files included, and merges it only if the tests pass.')
        elif found['Toolchain']:
            note = ('The runner may then install and test the whole head of this PR on your PC, these '
                    'toolchain files included.')
        if generate:
            note = ' '.join(filter(None, [note, (
                'The runner will then run `{}` in a sandbox on your PC and commit the files it writes to: {}.').format(
                    generate['Command'], ', '.join(generate['Paths']))]))
        answer = get_confirmation_answer(pr, found, get_confirmed(confirm_sensitive, shown, moved), note)
        if answer:
            return answer
        assets_pending = False
        if branch_issue:
            # A tgma/test that waits for the generated assets: the Accept is what runs their generator.
            checks, assets_pending = generated_assets.split_pending(checks, lambda: ps_compat.parse_json(gh_lib.gh_text(
                ['api', 'repos/{{owner}}/{{repo}}/commits/{}/statuses'.format(head)], cwd=project_dir)))
        ci = gh_lib.checks_state([check for check in checks if not (needs_run and toolchain_files.is_failed_test(check))])
        if ci == 'failed':
            return {'ok': False, 'ci': 'failed', 'message': 'CI failed on PR #{}: do not merge. Iterate with the failure as feedback.'.format(pr)}
        if ps_compat.same_text(get_present_mergeable(view, project_dir, pr, mergeable_poll_seconds), 'CONFLICTING'):
            return get_conflict_answer(view, issue, branch_issue, found, issue_labels, pr_labels, project_dir, pr)
        # The runner merges only tgma/issue-<n> branches: merge:when-green would strand any other PR.
        if ci == 'pending' and not branch_issue:
            return {'ok': False, 'ci': ci, 'message': 'PR #{} is not a tgma/issue-<n> branch, so the runner never merges it: accept '
                    'it again when CI is green.'.format(pr)}
        pause = pause_flag.get_pause_flag(kit.project_path(project_dir, 'state', 'pause'))
        drained = pause and pause['reason'] == 'drained'
        if ci == 'pending':
            if sensitive:
                return {'ok': False, 'ci': 'pending', 'message': 'CI of PR #{} is still running and it needs your confirmation: '
                        'accept it again when CI is green.'.format(pr)}
            if pause and pause['left'] is None and not drained:
                return {'ok': False, 'runnerPaused': True, 'message': 'Runner paused: resume before accepting PR #{}.'.format(pr)}
            add_accept_label(project_dir, pr, head)
            if drained:
                return finish_drained_accept(project_dir, pr)
            return {'ok': True, 'message': 'PR #{} accepted: the runner merges it when CI turns green.'.format(pr)}
        # No check listed yet in a project that expects some: the runner merges it once they pass.
        unstarted = get_present_unstarted(view, found, bool(branch_issue), project_dir)
        if unstarted and not branch_issue:
            return get_unstarted_answer(pr, unstarted)
        # The green tgma/test of a head behind the base never saw the commits merged since: the
        # runner merges the base into the PR, tests the result and merges it then.
        behind = ps_compat.to_int(ps_compat.trim(gh_lib.gh_text(
            ['api', 'repos/{{owner}}/{{repo}}/compare/{}...{}'.format(base_name, head), '--jq', '.behind_by'], cwd=project_dir)))
        if unstarted or behind > 0 or needs_run or generate:
            why = ('has no check result yet ({})'.format(unstarted) if unstarted
                   else 'is behind {}'.format(base_name) if behind > 0 else 'changes a toolchain file' if needs_run
                   else 'declares a generator that the runner must run')
            if not branch_issue and behind > 0 and not unstarted:
                return accept_session_update(view, found, project_dir, pr, head)
            if not branch_issue:
                return {'ok': False, 'message': 'PR #{} {} and the runner does not work on its branch: merge the base '
                        'branch into it by hand, then accept it again.'.format(pr, why)}
            # An indefinite (human) pause: the PR would wait forever. A timed one expires.
            if pause and pause['left'] is None and not drained:
                return {'ok': False, 'runnerPaused': True, 'message': 'PR #{} {} and the runner is paused: it '
                        'was not accepted. It can merge once the runner is resumed and you accept it '
                        'again.'.format(pr, why)}
            # The sensitive files, the hash of their diff and the deleted tests go in the accepted-sensitive record
            # the runner already checks (get_accepted_sensitive, test_accepted_sensitive).
            if sensitive:
                if not found['Fingerprint']:
                    return {'ok': False, 'message': 'PR #{} {} and its sensitive diff could not be hashed: merge the '
                            'base branch into it, then accept it again.'.format(pr, why)}
                save_accepted_sensitive(found, project_dir, pr, branch_issue)
            add_accept_label(project_dir, pr, head)
            if drained:
                return finish_drained_accept(project_dir, pr)
            if unstarted:
                return {'ok': True, 'message': 'PR #{} accepted, but its checks have not run yet ({}): the runner merges it once '
                        'they pass.'.format(pr, unstarted)}
            if needs_run:
                return {'ok': True, 'message': 'PR #{} accepted: the runner tests it with the toolchain files you confirmed and '
                        'merges it only if the tests pass.'.format(pr)}
            if generate:
                return {'ok': True, 'message': 'PR #{} accepted: the runner runs its generator, commits the assets and merges '
                        'it if the tests pass.'.format(pr)}
            return {'ok': True, 'message': 'PR #{} accepted: the runner merges it after testing it on the current base.'.format(pr)}
        # Its generator is no longer pending (else the runner merges it, above), and no test ran since.
        if assets_pending:
            return {'ok': False, 'ci': 'pending', 'message': 'PR #{} was not accepted: its tgma/test says "{}" and it no longer '
                    'waits for a generator. The runner tests it again: accept it when that test is green.'.format(
                        pr, generated_assets.PENDING_STATUS)}
        try:
            return {'ok': True, 'message': merge_and_close(view, project_dir, pr, head, issue)}
        except Exception as error:
            if test_merge_conflict_error(str(error)):
                return get_conflict_answer(view, issue, branch_issue, found, issue_labels, pr_labels, project_dir, pr)
            if merge_method.test_base_moved_error(str(error)):
                if not branch_issue:
                    return accept_session_update(view, found, project_dir, pr, head)
                return get_base_moved_answer(pr, base_name)
            raise
    if action == 'iterate':
        text = re.sub(r'^(?:Feedback from the human review:\s*)+', '', text, flags=re.IGNORECASE)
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
        remove_accept_records(project_dir, pr, issue)
        set_issue_status(issue, 'status:ready', (), project_dir)
        return {'ok': True, 'message': message + get_replaced_note(pr_labels)}
    if action == 'restart':
        if not text:
            return {'ok': False, 'message': 'Write what went wrong first.'}
        remove_accept_records(project_dir, pr, issue)
        add_present_comment('issue', issue, 'Restarted at presentation: ' + text, project_dir)
        add_present_comment('pr', pr, 'Restarted at presentation: ' + text, project_dir)
        gh_lib.gh_text(['pr', 'close', pr], cwd=project_dir)
        clean_head_branch(project_dir, pr, _text(view, 'headRefName'), head)
        set_issue_status(issue, 'status:ready', (), project_dir)
        return {'ok': True, 'message': 'PR #{} closed: #{} starts again.'.format(pr, issue) + get_replaced_note(pr_labels)}
    if action == 'refuse':
        if not text:
            return {'ok': False, 'message': 'Write the reason first.'}
        remove_accept_records(project_dir, pr, issue)
        add_present_comment('pr', pr, 'Refused at presentation: ' + text, project_dir)
        gh_lib.gh_text(['pr', 'close', pr], cwd=project_dir)
        clean_head_branch(project_dir, pr, _text(view, 'headRefName'), head)
        add_present_comment('issue', issue, 'Refused at presentation: ' + text, project_dir)
        gh_lib.gh_text(['issue', 'close', issue, '--reason', 'not planned'], cwd=project_dir)
        return {'ok': True, 'message': 'PR #{} and #{} refused.'.format(pr, issue) + get_replaced_note(pr_labels)}
    return None


def get_main_checkout(project_dir):
    """The absolute path of the project's main checkout, also when 'project_dir' is relative or
    one of its worktrees: the merge removes the ticket's worktree, and the state files and the
    later gh calls need a folder that stays."""
    project_dir = os.path.abspath(project_dir)
    # The .git of a linked worktree is a file.
    if os.path.isfile(os.path.join(project_dir, '.git')):
        common = kit.run(['git', 'rev-parse', '--git-common-dir'], cwd=project_dir)
        folder = os.path.abspath(os.path.join(project_dir, common.text))
        if common.ok and os.path.basename(folder) == '.git':
            return os.path.dirname(folder)
    return project_dir


# The keys of a --batch-file item beside pr and action, and the parameter each one gives.
BATCH_FIELDS = {'head': str, 'text': str, 'confirmShown': bool, 'confirmSensitive': str, 'declaration': str,
                'acceptSecurity': bool}
_BATCH_PARAMETERS = {'confirmShown': 'confirm_shown', 'confirmSensitive': 'confirm_sensitive', 'acceptSecurity': 'accept_security'}


def run_action(project_dir, pr, action, **options):
    """The answer of one action (options: those of invoke_present_action), a failure included. A
    success marks the Your turn counts stale."""
    global STALE_CLAIM_NOTE
    STALE_CLAIM_NOTE = ''
    try:
        outcome = invoke_present_action(project_dir, pr, action, **options)
    except Exception as error:
        outcome = {'ok': False, 'message': str(error)}
    if STALE_CLAIM_NOTE and isinstance(outcome, dict):
        outcome['staleClaim'] = STALE_CLAIM_NOTE
    # 'sensitive' only lists files: nothing changed on GitHub.
    if outcome and outcome.get('ok') and action.lower() != 'sensitive':
        gh_lib.set_your_turn_stale(project_dir)
    return outcome


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description='The verdict actions on a finished PR.')
    parser.add_argument('--project-dir', required=True)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument('--pr')
    target.add_argument('--batch-file')
    parser.add_argument('--action', type=str.lower, choices=ACTIONS)
    parser.add_argument('--head', default='')
    parser.add_argument('--text', default='')
    parser.add_argument('--text-file', default='')
    parser.add_argument('--confirm-shown', action='store_true')
    parser.add_argument('--confirm-sensitive', default='')
    parser.add_argument('--declaration', default='')
    parser.add_argument('--accept-security', action='store_true')
    parser.add_argument('--mergeable-poll-seconds', type=int, default=3)
    options = parser.parse_args(argv)
    batch = options.batch_file is not None
    # A confirmation given for the whole batch would cover PRs the human did not confirm.
    if batch and (options.action or options.head or options.text or options.text_file or options.confirm_shown
                  or options.confirm_sensitive or options.declaration or options.accept_security):
        parser.error('--batch-file takes the action and the confirmations of each PR from the file')
    if not batch and not options.action:
        parser.error('--pr needs --action')
    # Once for the whole batch: a merge may remove the worktree that --project-dir names.
    project_dir = get_main_checkout(options.project_dir)
    if batch:
        def run_item(item):
            given = {_BATCH_PARAMETERS.get(name, name): value for name, value in item.items()}
            return run_action(project_dir, mergeable_poll_seconds=options.mergeable_poll_seconds, **given)
        outcome = kit.run_batch(options.batch_file, 'pr', ACTIONS, BATCH_FIELDS, run_item)
    else:
        outcome = run_action(project_dir, options.pr, options.action, head=options.head, text=options.text,
                             text_file=options.text_file, confirm_sensitive=options.confirm_sensitive,
                             mergeable_poll_seconds=options.mergeable_poll_seconds, declaration=options.declaration,
                             accept_security=options.accept_security, confirm_shown=options.confirm_shown)
    print(kit.to_json(outcome, None))
    return 0


if __name__ == '__main__':
    sys.exit(main())
