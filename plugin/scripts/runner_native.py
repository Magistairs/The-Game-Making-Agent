"""Module of the runner: native commands, GitHub and git helpers.

invoke_native, invoke_gh and invoke_git return a kit.Result: 'code', 'out' (stdout without
its trailing white space) and 'err' (stderr as it came). A command that fails without
allow_fail raises kit.CommandError, whose 'result' holds that Result.

JSON read from gh stays as json.loads gives it: a timestamp is text (kit.parse_time reads
it), an empty array is [] and an array of one item stays a list.
"""
import datetime
import json
import os
import re
import time

import kit
import runner_quota_sleep
import runner_state
import runner_status

# The waits for the GitHub API rate limit (wait_gh_rate_limit): after one, what was checked
# before is old (time window, user, merge gate). GH_WAIT_PAUSED: the pause flag ended one.
GH_WAITS = 0
GH_WAIT_PAUSED = False


def reset():
    """Back to the values of a module that was just imported. Tests get it through
    support.KitTest.runner_project()."""
    global GH_WAITS, GH_WAIT_PAUSED
    GH_WAITS = 0
    GH_WAIT_PAUSED = False


def _strings(values):
    """[string[]]: nothing gives an empty list, one value a list of one."""
    if values is None:
        return []
    if isinstance(values, (list, tuple)):
        return ['' if value is None else str(value) for value in values]
    return [str(values)]


def _list(value):
    """PowerShell's @(): nothing gives an empty list, one item a list of one."""
    if value is None:
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


def _int(value):
    """[int]: nothing is 0, a text is read as a number, and a half rounds to even."""
    if value is None or value == '':
        return 0
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return round(float(value))
    return round(value)


def _slot_role():
    slot = runner_state.SLOT
    return slot['role'] if slot else ''


def get_opt(object=None, name='', default=None):
    """The value of a key, or 'default' when 'object' is no JSON object, has no such key
    or holds null there."""
    value = object.get(name) if isinstance(object, dict) else None
    return default if value is None else value


def invoke_native(exe='', arguments=None, work_dir=None, allow_fail=False, on_line=None):
    """Runs a command in 'work_dir' (the project by default) and returns its kit.Result.
    'on_line' is called with each line of stdout as it comes; a failure in it is ignored."""
    arguments = _strings(arguments)
    folder = work_dir or runner_state.PROJECT_DIR
    if on_line:
        def feed(line):
            try:
                on_line(line)
            except Exception:
                pass
        done = kit.run([exe] + arguments, cwd=folder, on_line=feed)
    else:
        done = kit.run([exe] + arguments, cwd=folder)
    res = kit.Result(done.argv, done.code, done.out.rstrip(), done.err)
    if res.code != 0 and not allow_fail:
        raise kit.CommandError('{} {} failed with exit code {}. {} {}'.format(
            exe, ' '.join(arguments), res.code, res.err, res.out), res)
    return res


_GH_TRANSIENT = re.compile(
    r'(\b50[0234] (Bad Gateway|Service Unavailable|Gateway Time-?out|Internal Server Error)'
    r'|status code:? 50[0234]|HTTP 50[0234]|connection reset|broken pipe|i/o timeout'
    r'|TLS handshake timeout|unexpected EOF|connection refused|timed out|could not resolve host'
    r'|failed to connect|network is unreachable|remote end hung up|RPC failed'
    r'|could not read (Username|Password) for)', re.IGNORECASE)


def test_gh_transient_error(text=''):
    """True if gh failed on a transient GitHub or network error (a 5xx answer, a timeout,
    a dropped connection), so that the same call can succeed a few seconds later."""
    return bool(_GH_TRANSIENT.search(str(text or '')))


def test_gh_comment_posted(arguments=None):
    """True if the last comment of the target of a `pr comment` / `issue comment` call
    already holds the body of the call (--body or --body-file). False when it cannot tell."""
    arguments = _strings(arguments)
    body = None
    for index in range(len(arguments) - 1):
        option = arguments[index].lower()
        if option == '--body':
            body = arguments[index + 1]
        elif option == '--body-file' and os.path.exists(arguments[index + 1]):
            body = kit.read_text(arguments[index + 1])
    if body is None or len(arguments) < 3:
        return False
    last = invoke_native('gh', [arguments[0], 'view', arguments[2], '--json', 'comments', '--jq',
                                '.comments[-1].body // ""'], allow_fail=True)
    return last.code == 0 and last.out.strip() == body.strip()


def test_gh_rate_limit(text=''):
    """True if gh failed because GitHub refused the call for its API rate limit: the hourly
    quota of REST or GraphQL calls, or a secondary limit. The call was not made. Give it the
    stderr of gh only: stdout can hold pages already read, with text written by anyone."""
    return bool(re.search(r'(rate limit (already )?exceeded|secondary rate limit|HTTP 429)',
                          str(text or ''), re.IGNORECASE))


def get_gh_quota():
    """The GitHub API quota: 'remaining', the calls left this hour in the lower of REST
    core and GraphQL, and 'reset', when that one comes back (an aware datetime). None if
    gh cannot read it. Free of quota."""
    res = invoke_native('gh', ['api', 'rate_limit'], allow_fail=True)
    if res.code != 0:
        return None
    try:
        resources = get_opt(json.loads(res.out), 'resources', None)
        kinds = [kind for kind in (get_opt(resources, 'core'), get_opt(resources, 'graphql')) if kind]
        if not kinds:
            return None
        low = sorted(kinds, key=lambda kind: _int(get_opt(kind, 'remaining', 0)))[0]
        reset = datetime.datetime.fromtimestamp(_int(get_opt(low, 'reset', 0)), datetime.timezone.utc)
        return {'remaining': _int(get_opt(low, 'remaining', 0)), 'reset': reset}
    except Exception:
        return None


def wait_gh_rate_limit(quota=None, role=None):
    """Waits out the GitHub API rate limit: until 30 seconds after the reset of the quota,
    or 2 minutes when the quota is not low (a secondary limit has no reset time). Logged
    once across lanes, shown in the status of 'role' (the slot of the run by default). The
    pause flag ends the wait. False if it did. Without 'quota', reads it (get_gh_quota)."""
    global GH_WAITS, GH_WAIT_PAUSED
    if quota is None:
        quota = get_gh_quota()
    if role is None:
        role = _slot_role()
    GH_WAITS += 1
    now = kit.utc_now()
    resume = now + datetime.timedelta(minutes=2)
    if quota and quota['remaining'] < runner_state.GH_QUOTA_RESERVE and quota['reset'] > now:
        resume = quota['reset'] + datetime.timedelta(seconds=30)
    at = resume.astimezone()
    runner_status.write_skip_log('github-rate-limit', (
        'GitHub API rate limit reached: no agent session starts, and gh calls wait until {}.'
    ).format(at.strftime('%Y-%m-%d %H:%M')))
    before = runner_status.AGENT_STATUS.get(role)
    runner_status.set_agent_status(role, 'paused', 'GitHub API limit reached: resumes at {}'.format(at.strftime('%H:%M')))
    runner_quota_sleep.wait_until(resume)
    if before:
        runner_status.AGENT_STATUS[role] = before
        runner_status.write_status_file()
    GH_WAIT_PAUSED = bool(runner_status.test_paused())
    return not GH_WAIT_PAUSED


def wait_gh_quota(role=None):
    """Before an agent session: true once at least runner_state.GH_QUOTA_RESERVE GitHub
    calls of each kind are left to record its result, after waiting for the reset if
    needed. False if the pause flag ended the wait. A quota that cannot be read holds
    nothing back."""
    if role is None:
        role = _slot_role()
    while True:
        quota = get_gh_quota()
        if not quota or quota['remaining'] >= runner_state.GH_QUOTA_RESERVE:
            return True
        if not wait_gh_rate_limit(quota, role):
            return False


def invoke_gh(arguments=None, allow_fail=False):
    """Runs gh and returns its kit.Result.

    A call that the rate limit refused waits for the reset and is made again
    (wait_gh_rate_limit), so that a label change or a verdict is not lost; with the pause
    flag, it fails. Except `pr merge`: it fails after the wait, as the checks that allowed
    it are old. Retried a few times on a transient error. A comment is retried once, after
    checking that the target's last comment is not already this body. Issues and reviews
    are not retried: their request may have succeeded before the error. A pull request is
    retried too, once no open PR exists yet for its --head branch."""
    arguments = _strings(arguments)
    what = ' '.join(arguments[:2])
    kind = what.lower()
    attempts = 3
    if kind in ('issue create', 'pr review'):
        attempts = 1
    if kind in ('issue comment', 'pr comment'):
        attempts = 2
    attempt = 1
    while True:
        res = invoke_native('gh', arguments, allow_fail=True)
        while res.code != 0 and test_gh_rate_limit(res.err) and wait_gh_rate_limit() and kind != 'pr merge':
            res = invoke_native('gh', arguments, allow_fail=True)
        if res.code == 0 or attempt >= attempts or not test_gh_transient_error('{} {}'.format(res.err, res.out)):
            break
        runner_status.write_log('gh {} failed on a transient error, retrying ({}/{}).'.format(what, attempt, attempts - 1))
        time.sleep(5 * attempt)
        if kind in ('issue comment', 'pr comment'):
            # The request may have gone through before the connection dropped.
            if test_gh_comment_posted(arguments):
                res = kit.Result(['gh'] + arguments, 0, '', '')
                break
        if kind == 'pr create':
            # The request may have gone through before the connection dropped.
            head = arguments.index('--head') if '--head' in arguments else -1
            if 0 <= head < len(arguments) - 1:
                found = invoke_native('gh', ['pr', 'list', '--state', 'open', '--head', arguments[head + 1],
                                             '--json', 'url', '--jq', '.[0].url'], allow_fail=True)
                if found.code == 0 and found.out.strip():
                    res = found
                    break
        attempt += 1
    if res.code != 0:
        missing = get_missing_kit_label(arguments, '{} {}'.format(res.err, res.out))
        if missing and new_kit_label(missing):
            runner_status.write_log('gh {} failed on the missing label {}: created it, retrying once.'.format(
                what, get_opt(missing, 'name', '')))
            res = invoke_native('gh', arguments, allow_fail=True)
    if res.code != 0 and not allow_fail:
        raise kit.CommandError('gh {} failed with exit code {}. {} {}'.format(
            ' '.join(arguments), res.code, res.err, res.out), res)
    return res


def get_kit_labels():
    """The labels of the kit (config/labels.json), with name, color and description."""
    path = os.path.join(runner_state.SCRIPTS_DIR, '..', 'config', 'labels.json')
    text = kit.read_text(path)
    if text is None:
        raise kit.KitError('Could not read {}.'.format(path))
    return _list(json.loads(text))


def get_missing_kit_label(arguments=None, text=''):
    """The kit label that a failed gh call names as not found ("'needs:human' not found"),
    if the call adds it (--add-label or --label), else None."""
    arguments = _strings(arguments)
    match = re.search(r"'([^']+)' not found", str(text or ''), re.IGNORECASE)
    if not match:
        return None
    name = match.group(1).lower()
    added = []
    for index in range(len(arguments) - 1):
        if arguments[index].lower() in ('--add-label', '--label'):
            added += arguments[index + 1].split(',')
    if name not in [label.lower() for label in added]:
        return None
    try:
        return [label for label in get_kit_labels() if str(get_opt(label, 'name', '')).lower() == name][0]
    except Exception:
        return None


def new_kit_label(label=None):
    """Creates one kit label, as setup-labels does but without --force, so that a label
    the user already has keeps its colour. True if gh created it. A failure is logged."""
    name = str(get_opt(label, 'name', ''))
    res = invoke_native('gh', ['label', 'create', name, '--color', str(get_opt(label, 'color', '')),
                               '--description', str(get_opt(label, 'description', ''))], allow_fail=True)
    if res.code != 0:
        runner_status.write_log('Warning: could not create the label {}: {} {}'.format(name, res.err, res.out))
    return res.code == 0


def sync_kit_labels():
    """At each start: creates the kit labels the repository lacks, including the ones
    added to labels.json after onboarding. Never changes nor removes an existing label. A
    failure only warns."""
    try:
        existing = [str(get_opt(label, 'name', '')).lower()
                    for label in _list(invoke_gh_json(['label', 'list', '--limit', '1000', '--json', 'name']))]
        for label in get_kit_labels():
            name = str(get_opt(label, 'name', ''))
            if name.lower() in existing:
                continue
            if new_kit_label(label):
                runner_status.write_log('Created the missing label {}.'.format(name))
    except Exception as error:
        runner_status.write_log('Warning: could not check the repository labels: {}'.format(error))


def invoke_gh_json(arguments=None):
    """The JSON that a gh call prints, or None when it prints nothing."""
    res = invoke_gh(arguments)
    if not res.out:
        return None
    return json.loads(res.out)


def invoke_gh_list(endpoint=''):
    """Every item of a paginated REST list. One JSON document per line, whatever the gh
    version does with pages."""
    res = invoke_gh(['api', '--paginate', '{}?per_page=100'.format(endpoint), '--jq', '.[] | @json'])
    return [json.loads(line) for line in re.split(r'\r?\n', res.out) if line]


def get_merging_prs(sha='', base=''):
    """The merged pull requests into 'base' whose merge (or squash) commit is 'sha'."""
    return [pr for pr in invoke_gh_list('repos/{{owner}}/{{repo}}/commits/{}/pulls'.format(sha))
            if get_opt(pr, 'merged_at')
            and str(get_opt(pr, 'merge_commit_sha', '')).lower() == sha.lower()
            and str(get_opt(get_opt(pr, 'base'), 'ref', '')).lower() == base.lower()]


def get_clean_merge_parent(commit='', base=''):
    """The first parent of 'commit' if it is a clean merge of origin/<base>: two parents, the
    second in origin/<base>, and exactly the tree git merges by itself. Otherwise ''. Raises
    when git cannot tell."""
    # The commit, then its parents: three words for a merge of two.
    ids = invoke_git(['rev-list', '--parents', '-n', '1', commit]).out.split()
    if len(ids) != 3:
        return ''
    # Exit code 1 answers no (not in the base, conflicts); above it git could not tell.
    in_base = invoke_git(['merge-base', '--is-ancestor', ids[2], 'origin/{}'.format(base)], allow_fail=True)
    if in_base.code > 1:
        raise kit.KitError('git merge-base failed ({}).'.format(in_base.code))
    if in_base.code != 0:
        return ''
    clean = invoke_git(['merge-tree', '--write-tree', ids[1], ids[2]], allow_fail=True)
    if clean.code > 1:
        raise kit.KitError('git merge-tree failed ({}).'.format(clean.code))
    if clean.code != 0 or clean.out.strip() != invoke_git(['rev-parse', commit + '^{tree}']).out.strip():
        return ''
    return ids[1]


def test_git_lock_error(text=''):
    """True if git failed on a lock file that another git process of this repository holds
    (index.lock, config.lock, shallow.lock, a ref lock): the main run and the slots share it."""
    return bool(re.search(r'(\.lock\b.*(File exists|exists)|Unable to create .*\.lock|could not lock'
                          r'|cannot lock ref|unable to lock)', str(text or ''), re.IGNORECASE))


def remove_corrupt_remote_ref(ref='', work_dir=''):
    """Deletes a remote-tracking ref whose loose file is empty or holds no object id (an
    interrupted write), which makes every fetch fail. True if the fetch is worth another
    try: the ref was deleted, or has no loose file (another run deleted it meanwhile). A
    symbolic ref is kept."""
    if not ref.lower().startswith('refs/remotes/origin/') or '..' in ref:
        return False
    # The refs of a worktree are in the common git directory.
    common = invoke_native('git', ['rev-parse', '--git-common-dir'], work_dir, allow_fail=True).out.strip()
    if not common:
        return False
    file = os.path.join(work_dir, common, ref)
    if not os.path.isfile(file):
        return True
    try:
        with open(file, 'rb') as handle:
            content = handle.read().decode('utf-8-sig', errors='replace').strip()
        if re.search(r'^(ref:.*|[0-9a-f]{40}|[0-9a-f]{64})$', content, re.IGNORECASE):
            return False
        os.remove(file)
    except OSError as error:
        runner_status.write_log('Warning: could not repair the remote-tracking ref {}: {}'.format(ref, error))
        return not os.path.exists(file)
    runner_status.write_log('Deleted the corrupt remote-tracking ref {}.'.format(ref))
    return True


def invoke_git(arguments=None, work_dir=None, allow_fail=False):
    """Runs git in 'work_dir' (the project by default) and returns its kit.Result.

    fetch and worktree add are retried a few times when they fail on a lock file. fetch,
    ls-remote and push are retried on a transient network or credential error (all safe to
    repeat). A fetch that fails on a corrupt remote-tracking ref deletes it and is retried
    once."""
    arguments = _strings(arguments)
    work_dir = work_dir or runner_state.PROJECT_DIR
    retry = ' '.join(arguments[:2])
    first = arguments[0].lower() if arguments else ''
    attempts = 1
    if first == 'fetch' or retry.lower() == 'worktree add':
        attempts = 5
    if first in ('push', 'ls-remote'):
        attempts = 3
    repaired = False
    attempt = 1
    while True:
        res = invoke_native('git', arguments, work_dir, allow_fail=True)
        if res.code == 0:
            break
        text = '{} {}'.format(res.err, res.out)
        bad = re.search(r'bad object (refs/remotes/origin/[^\s\'":]+)', text, re.IGNORECASE)
        if not repaired and first == 'fetch' and bad and remove_corrupt_remote_ref(bad.group(1), work_dir):
            # The repair counts as one attempt: in PowerShell, `continue` runs the
            # increment of the loop.
            repaired = True
            attempt += 1
            continue
        if attempt >= attempts:
            break
        if first in ('fetch', 'worktree') and test_git_lock_error(text):
            runner_status.write_log('git {} failed on a lock file, retrying ({}/{}).'.format(retry, attempt, attempts - 1))
            time.sleep(2 * attempt)
        elif first in ('fetch', 'ls-remote', 'push') and test_gh_transient_error(text):
            runner_status.write_log('git {} failed on a transient network or credential error, retrying ({}/{}).'.format(
                arguments[0], attempt, attempts - 1))
            time.sleep(5 * attempt)
        else:
            break
        attempt += 1
    if res.code != 0 and not allow_fail:
        raise kit.CommandError('git {} failed with exit code {}. {} {}'.format(
            ' '.join(arguments), res.code, res.err, res.out), res)
    return res


def get_mode_changes(diff_args=None, work_dir=''):
    """The modified files whose mode changed in `git diff --raw` of 'diff_args': a list of
    'path', 'old' mode and 'new' mode."""
    parts = invoke_git(['diff', '--raw', '--no-renames', '-z'] + _strings(diff_args), work_dir).out.split('\0')
    changes = []
    for index in range(0, len(parts) - 1, 2):
        match = re.search(r'^:(\d{6}) (\d{6}) (\w+) (\w+) M$', parts[index])
        if match and match.group(1) != match.group(2):
            changes.append({'path': parts[index + 1], 'old': match.group(1), 'new': match.group(2)})
    return changes


def add_leftover_changes(worktree='', since='', add_args=None):
    """Stages the changes an unattended run left (`git add <add_args>`), but keeps the mode
    of a file whose mode a commit of the run changed since 'since' (a mode set through the
    index only leaves the working file at the old mode). Any other staged mode change is
    logged."""
    invoke_git(['add'] + _strings(add_args), worktree)
    committed = [change['path'].lower() for change in get_mode_changes([since, 'HEAD'], worktree)]
    for change in get_mode_changes(['--cached'], worktree):
        if change['path'].lower() in committed:
            flag = '--chmod=+x' if change['old'] == '100755' else '--chmod=-x'
            invoke_git(['update-index', flag, '--', change['path']], worktree)
            runner_status.write_log((
                'Left-over changes: kept the mode {} of {} committed by the run (the working file has mode {}).'
            ).format(change['old'], change['path'], change['new']))
        else:
            runner_status.write_log('Left-over changes: the commit changes the mode of {} from {} to {}.'.format(
                change['path'], change['old'], change['new']))


def set_issue_status(number=0, status=''):
    issue = invoke_gh_json(['issue', 'view', str(_int(number)), '--json', 'labels'])
    names = [str(get_opt(label, 'name', '')) for label in _list(get_opt(issue, 'labels'))]
    current = [name for name in names if name.lower().startswith('status:') and name.lower() != status.lower()]
    gh_args = ['issue', 'edit', str(_int(number)), '--add-label', status]
    if current:
        gh_args += ['--remove-label', ','.join(current)]
    invoke_gh(gh_args)


def remove_accept_label(pr=0):
    """Takes back the human's accept of a PR. REST, not 'gh pr edit': gh 2.46 reads
    Projects (classic) there, which GitHub rejects."""
    invoke_gh(['api', '-X', 'DELETE', 'repos/{{owner}}/{{repo}}/issues/{}/labels/merge%3Awhen-green'.format(_int(pr))],
              allow_fail=True)


def add_issue_comment(number=0, body=''):
    # One file per process: a lane and the main run can comment on the same issue at once,
    # and a shared name let one remove the other's file (a lane crash on comment-<n>.md).
    file = os.path.join(runner_state.STATE_DIR, 'comment-{}-{}.md'.format(_int(number), os.getpid()))
    runner_status.write_utf8_file(file, body)
    try:
        invoke_gh(['issue', 'comment', str(_int(number)), '--body-file', file])
    finally:
        if os.path.exists(file):
            os.remove(file)
