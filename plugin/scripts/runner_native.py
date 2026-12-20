"""Module of the runner: native commands, GitHub and git helpers.

invoke_native, invoke_gh and invoke_git return a kit.Result: 'code', 'out' (stdout without
its trailing white space) and 'err' (stderr as it came). A command that fails without
allow_fail raises kit.CommandError, whose 'result' holds that Result.

JSON read from gh stays as json.loads gives it: a timestamp is text (kit.parse_time reads
it), an empty array is [] and an array of one item stays a list.
"""
import contextlib
import datetime
import json
import os
import re
import shutil
import subprocess
import time

import kit
import runner_quota_sleep
import runner_state
import runner_status

# The waits for the GitHub API rate limit (wait_gh_rate_limit): after one, what was checked
# before is old (time window, user, merge gate). GH_WAIT_PAUSED: the pause flag ended one.
GH_WAITS = 0
GH_WAIT_PAUSED = False
# The limits of a gh and of a git call, in seconds: past one, the call is killed and fails
# like a transient network error.
GH_TIMEOUT = kit.GH_TIMEOUT
GIT_TIMEOUT = kit.GIT_TIMEOUT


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


def invoke_native(exe='', arguments=None, work_dir=None, allow_fail=False, on_line=None, timeout=None):
    """Runs a command in 'work_dir' (the project by default) and returns its kit.Result.
    'on_line' is called with each line of stdout as it comes; a failure in it is ignored.
    Past 'timeout' seconds (by default GH_TIMEOUT for gh, GIT_TIMEOUT for git, none for
    another program) the command is killed, which is logged, and counts as failed with code
    kit.TIMED_OUT."""
    arguments = _strings(arguments)
    folder = work_dir or runner_state.PROJECT_DIR
    what = ' '.join([exe] + arguments[:2])
    if timeout is None:
        timeout = {'gh': GH_TIMEOUT, 'git': GIT_TIMEOUT}.get(exe)
    # By default git fetches the new pin inside a submodule that is checked out, and with a
    # user's submodule.recurse moves it: both would follow a pin that only a branch records.
    if exe == 'git' and arguments[:1] == ['fetch']:
        arguments = ['fetch', '--no-recurse-submodules'] + arguments[1:]
    elif exe == 'git' and arguments[:1] in (['checkout'], ['merge'], ['reset']):
        arguments = ['-c', 'submodule.recurse=false'] + arguments
    options = {}
    if on_line:
        def feed(line):
            try:
                on_line(line)
            except Exception:
                pass
        options['on_line'] = feed
    try:
        done = kit.run([exe] + arguments, cwd=folder, timeout=timeout, **options)
    except subprocess.TimeoutExpired:
        message = '{} timed out after {} s.'.format(what, timeout)
        runner_status.write_log(message)
        done = kit.Result([exe] + arguments, kit.TIMED_OUT, '', message)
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
    # gh's own words for a failed DNS lookup, then Go's for a connection that could not open.
    r'|error connecting to \S*github|dial tcp|context deadline exceeded'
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
    runner_status.set_lane_reason('GitHub API limit reached until {}'.format(at.strftime('%H:%M')), role)
    runner_status.set_agent_status(role, 'paused', 'GitHub API limit reached: resumes at {}'.format(at.strftime('%H:%M')))
    runner_quota_sleep.wait_until(resume)
    runner_status.set_lane_reason('', role)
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
                    for label in _list(invoke_gh_json(['label', 'list', '--limit', kit.GH_LIST_LIMIT, '--json', 'name']))]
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


def get_clean_merge_parent(commit='', base='', work_dir=None):
    """The first parent of 'commit' if it is a clean merge of origin/<base>: two parents, the
    second in origin/<base>, and exactly the tree git merges by itself. Otherwise ''. Raises
    when git cannot tell."""
    # The commit, then its parents: three words for a merge of two.
    ids = invoke_git(['rev-list', '--parents', '-n', '1', commit], work_dir).out.split()
    if len(ids) != 3:
        return ''
    # Exit code 1 answers no (not in the base, conflicts); above it git could not tell.
    in_base = invoke_git(['merge-base', '--is-ancestor', ids[2], 'origin/{}'.format(base)], work_dir, allow_fail=True)
    if in_base.code > 1:
        raise kit.KitError('git merge-base failed ({}).'.format(in_base.code))
    if in_base.code != 0:
        return ''
    clean = invoke_git(['merge-tree', '--write-tree', ids[1], ids[2]], work_dir, allow_fail=True)
    if clean.code > 1:
        raise kit.KitError('git merge-tree failed ({}).'.format(clean.code))
    if clean.code != 0 or clean.out.strip() != invoke_git(['rev-parse', commit + '^{tree}'], work_dir).out.strip():
        return ''
    return ids[1]


def test_only_clean_merges(since='', base='', head='', work_dir=None):
    """True if 'head' is 'since', or adds only clean merges of origin/<base> on top of it
    (get_clean_merge_parent). Raises when git cannot tell."""
    commit = head
    while commit != since:
        commit = get_clean_merge_parent(commit, base, work_dir)
        if not commit:
            return False
    return True


def test_only_base_merges(since='', base='', head='', work_dir=None):
    """test_only_clean_merges, but a merge may also hold the resolution of its conflicts, and
    nothing else (get_resolved_merge_parent)."""
    commit = head
    while commit != since:
        commit = get_clean_merge_parent(commit, base, work_dir) or get_resolved_merge_parent(commit, base, work_dir)
        if not commit:
            return False
    return True


# The only files whose whole side a merge may take without the human seeing the PR again: assets
# and plain text, never code (nor an executable or link mode).
WHOLE_SIDE_SUFFIXES = ('.png', '.jpg', '.jpeg', '.webp', '.gif', '.ico', '.ogg', '.wav', '.mp3', '.ttf', '.otf',
                       '.woff2', '.txt', '.md')


def get_resolved_merge_parent(commit='', base='', work_dir=None):
    """The first parent of 'commit' if it merges origin/<base> and differs from what git merges by
    itself only where that merge conflicts: each conflict region of a text file replaced by one
    side as is (ours, theirs, or ours then theirs), or one side taken of a file that conflicts as
    a whole (deleted, binary) and is an asset or plain text (WHOLE_SIDE_SUFFIXES). Otherwise ''.
    Raises when git cannot tell."""
    ids = invoke_git(['rev-list', '--parents', '-n', '1', commit], work_dir).out.split()
    if len(ids) != 3:
        return ''
    if invoke_git(['merge-base', '--is-ancestor', ids[2], 'origin/{}'.format(base)], work_dir, allow_fail=True).code != 0:
        return ''
    merged = invoke_git(['merge-tree', '--write-tree', '-z', '--name-only', '--no-messages', ids[1], ids[2]], work_dir,
                        allow_fail=True)
    # 1: the merge has conflicts, the tree is written with their markers.
    if merged.code != 1:
        return ''
    tree, *conflicted = merged.out.split('\0')
    # Pairs: ':<old mode> <new mode> <old id> <new id> <letter>', then the path.
    fields = invoke_git(['diff', '--raw', '-z', '--no-abbrev', '--no-renames', tree, commit], work_dir).out.split('\0')
    for change, path in zip(fields[::2], fields[1::2]):
        old_mode, new_mode, old, new = change.lstrip(':').split()[:4]
        if path not in conflicted:
            return ''
        resolved = None
        if old_mode == new_mode and old_mode.startswith('100'):
            resolved = _test_conflicts_resolved(invoke_git(['cat-file', 'blob', old], work_dir).out,
                                                invoke_git(['cat-file', 'blob', new], work_dir).out, ids[1], ids[2])
        if resolved is None:
            # '<mode> blob <id>\t<path>' per side, nothing for a side that has no such file.
            sides = [invoke_git(['ls-tree', '-z', side, '--', path], work_dir).out.split('\t')[0].split() for side in ids[1:]]
            modes = {old_mode, new_mode}.union(side[0] for side in sides if side)
            if not path.lower().endswith(WHOLE_SIDE_SUFFIXES) or modes - {'100644', '000000'}:
                return ''
            resolved = ([new_mode, new] if int(new, 16) else []) in [side[::2] for side in sides]
        if not resolved:
            return ''
    return ids[1]


def _test_conflicts_resolved(merged, final, ours, theirs):
    """True if the text 'final' is the conflicted merge 'merged' with each conflict region
    replaced by one of its sides as is: ours, theirs, or ours then theirs. None when 'merged' has
    no such region."""
    # The lines git merged by itself (before, between and after the regions), and the two sides
    # of each region. A diff3 base section is left out.
    kept, regions, state = [[]], [], ''
    for line in merged.split('\n'):
        mark = line.rstrip('\r')
        if not state:
            if mark.startswith('<<<<<<< ' + ours):
                state = 'ours'
                regions.append(([], []))
            else:
                kept[-1].append(line)
        elif state == 'ours' and mark.startswith('|||||||'):
            state = 'base'
        elif state != 'theirs' and mark == '=======':
            state = 'theirs'
        elif state == 'theirs' and mark.startswith('>>>>>>> ' + theirs):
            state = ''
            kept.append([])
        elif state != 'base':
            regions[-1][state == 'theirs'].append(line)
    if not regions:
        return None
    # Bytes that are not UTF-8 all read the same.
    if state or '\ufffd' in merged + final:
        return False
    lines = final.split('\n')
    # Where the final text can stand after each kept part, over every choice of sides.
    ends = {len(kept[0])} if lines[:len(kept[0])] == kept[0] else set()
    for (mine, other), part in zip(regions, kept[1:]):
        ends = {at + len(side) + len(part) for at in ends for side in (mine, other, mine + other)
                if lines[at:at + len(side) + len(part)] == side + part}
    return len(lines) in ends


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

    fetch, worktree add and submodule update are retried a few times when they fail on a
    lock file. fetch, submodule update, ls-remote and push are retried on a transient network
    or credential error (all safe to repeat). A fetch that fails on a corrupt remote-tracking
    ref deletes it and is retried once."""
    arguments = _strings(arguments)
    work_dir = work_dir or runner_state.PROJECT_DIR
    retry = ' '.join(arguments[:2])
    first = arguments[0].lower() if arguments else ''
    attempts = 1
    if first in ('fetch', 'submodule') or retry.lower() == 'worktree add':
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
        if first in ('fetch', 'worktree', 'submodule') and test_git_lock_error(text):
            runner_status.write_log('git {} failed on a lock file, retrying ({}/{}).'.format(retry, attempt, attempts - 1))
            time.sleep(2 * attempt)
        elif first in ('fetch', 'submodule', 'ls-remote', 'push') and test_gh_transient_error(text):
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


def add_worktree(arguments=None):
    """`git worktree add <arguments>`, which end with the folder and the start point, then
    the submodules of the new worktree (update_submodules)."""
    arguments = _strings(arguments)
    invoke_git(['worktree', 'add'] + arguments)
    update_submodules(arguments[-2])


class SubmoduleError(kit.KitError):
    """A git failure on submodules. It is posted on the issue, so it holds no local path."""


def _trusted_commit():
    """The reviewed commit that says which submodules to clone and at which commit."""
    return 'origin/{}'.format(get_opt(runner_state.CONFIG, 'baseBranch', 'main'))


@contextlib.contextmanager
def _submodule_errors():
    """Logs a failure in full and raises it again with git's reason alone, cut before any
    path."""
    try:
        yield
    except (kit.KitError, OSError) as error:
        runner_status.write_log('Submodule update failed: {}'.format(error))
        found = re.search(r'(?m)(?:fatal|error): .*$', str(error))
        reason = re.sub(r"'[^'\n]*'|\"[^\"\n]*\"", '…', found.group(0)) if found else ''
        reason = re.sub(r'\S*[/\\].*', '…', reason).replace('`', "'").strip()[:200]
        raise SubmoduleError('git submodule update failed: {} (details in .tgma/state/runner.log)'.format(
            reason or 'no reason from git'))


def _has_submodules(worktree):
    """True if 'worktree' or the main checkout has a .gitmodules: a branch may delete its
    own and keep a gitlink."""
    return any(os.path.isfile(os.path.join(folder, '.gitmodules'))
               for folder in (worktree, runner_state.PROJECT_DIR))


def update_submodules(worktree=''):
    """Checks out the submodules, nested ones included: git does not do it on `worktree add`,
    checkout or merge. The URL, the `update` mode and the commit are those that the base
    branch on origin records, so that a branch cannot choose what the runner downloads or
    runs, or writes to the shared .git/config. A submodule that is new, redirected or removed
    from .gitmodules is left empty. A clone borrows the objects of the same submodule of the
    main checkout, so that it downloads none it has."""
    if not _has_submodules(worktree):
        return
    with _submodule_errors():
        common = invoke_git(['rev-parse', '--git-common-dir'], worktree).out.strip()
        _update_submodules(worktree, os.path.join(worktree, common, 'modules'), _trusted_commit())


def get_refused_submodules(worktree=''):
    """One line for each submodule of 'worktree' that is not checked out as the branch
    records it (see update_submodules), to report it. The paths are the branch's: they are
    made safe for a code span, and their length and number are capped."""
    if not _has_submodules(worktree):
        return []
    trusted = _trusted_commit()
    changed = invoke_git(['diff', '--name-only', '-z', '--no-renames', '--ignore-submodules=none',
                          trusted + '...HEAD'], worktree).out.split('\0')
    lines = []
    for path, _names, pin, refused, recorded in _get_submodules(worktree, trusted):
        if refused:
            reason = ('left empty: it is new or removed from `.gitmodules`, its name is unsafe or its URL or '
                      '`update` mode differs from `{}`').format(trusted)
        elif recorded != pin and path in changed:
            reason = 'new commit not checked out: it has the one that `{}` records'.format(trusted)
        else:
            continue
        name = re.sub('[\\x00-\\x1F\\x7F]+', ' ', path).replace('`', "'").replace('@', '')[:200]
        lines.append('`{}`: {}'.format(name, reason))
    if len(lines) > 10:
        lines[10:] = ['and {} more'.format(len(lines) - 10)]
    return lines


def _read_gitmodules(folder, source):
    """{name: {'path': [...], 'url': [...], 'update': [...]}} of the .gitmodules that 'source'
    names for `git config`. All values are kept: of a repeated key, git uses the first."""
    listed = invoke_git(['config', '-z'] + source + ['--get-regexp', r'^submodule\..*\.(path|url|update)$'],
                        folder, allow_fail=True)
    if listed.code == 1:
        return {}
    if listed.code != 0:
        raise kit.CommandError('git config {} failed with exit code {}. {}'.format(
            ' '.join(source), listed.code, listed.err), listed)
    modules = {}
    for entry in filter(None, listed.out.split('\0')):
        key, _, value = entry.partition('\n')
        name, variable = key[len('submodule.'):].rsplit('.', 1)
        modules.setdefault(name, {'path': [], 'url': [], 'update': []})[variable].append(value)
    return modules


def _is_unsafe_name(name):
    """True for a submodule name that would lead out of .git/modules."""
    return name.startswith(('/', '\\')) or bool(os.path.splitdrive(name)[0]) or '..' in re.split(r'[\\/]', name)


def _get_gitlinks(folder):
    """{path: commit} of the submodules in the index, those in a merge conflict left out."""
    staged = invoke_git(['ls-files', '--stage', '-z'], folder).out.split('\0')
    return {path: sha for sha, path in
            (match.groups() for match in (re.search(r'^160000 (\S+) 0\t(.+)$', entry) for entry in staged) if match)}


def _get_pin(folder, trusted, path):
    """The commit that 'trusted' records for the submodule at 'path', '' without one. An
    empty 'trusted' records nothing."""
    if not trusted:
        return ''
    listed = invoke_git(['ls-tree', '-z', trusted, '--', ':(literal)' + path], folder, allow_fail=True)
    match = re.search(r'^160000 commit (\S+)\t', listed.out)
    return match.group(1) if listed.code == 0 and match else ''


def _get_submodules(folder, trusted):
    """(path, names, pin, refused, recorded) for each submodule that the .gitmodules of
    'folder' names, and for each gitlink of an entry of 'trusted' that it no longer has (no
    'names'): 'recorded' is its commit in the index, 'pin' the one of 'trusted', and
    'refused' is true when nothing may be cloned there."""
    listed = {}
    if os.path.isfile(os.path.join(folder, '.gitmodules')):
        listed = _read_gitmodules(folder, ['-f', '.gitmodules'])
    known = {}
    # An empty 'trusted' must trust nothing: ':.gitmodules' alone is the index of the branch.
    if trusted and invoke_git(['cat-file', '-e', trusted + ':.gitmodules'], folder, allow_fail=True).code == 0:
        known = _read_gitmodules(folder, ['--blob', trusted + ':.gitmodules'])
    gitlinks = _get_gitlinks(folder)
    claims = {}
    for name, module in listed.items():
        for path in module['path']:
            if path in gitlinks:
                claims.setdefault(path, []).append(name)
    for module in known.values():
        for path in module['path']:
            if path in gitlinks:
                claims.setdefault(path, [])
    submodules = []
    for path, names in claims.items():
        pin = _get_pin(folder, trusted, path)
        # Every name of the path: git alone decides which one it takes. `update --init`
        # copies the URL and the `update` mode into the shared .git/config.
        refused = not names or not pin or any(
            _is_unsafe_name(name) or name not in known or path not in known[name]['path']
            or len(set(known[name]['url'])) != 1 or set(listed[name]['url']) != set(known[name]['url'])
            or listed[name]['update'] != known[name]['update']
            for name in names)
        submodules.append((path, names, pin, refused, gitlinks[path]))
    return submodules


def _set_gitlink(folder, path, sha):
    invoke_git(['update-index', '--cacheinfo', '160000,{},{}'.format(sha, path)], folder)


def _hold_gitlink(folder, path, held):
    """With 'held', `git add -u` and `git status` ignore the submodule at 'path', whose
    checkout is not the commit the index records: the pin of the branch stays."""
    invoke_git(['update-index', '--skip-worktree' if held else '--no-skip-worktree', '--', path], folder)


def _update_submodules(folder, modules, trusted):
    """One level of update_submodules: 'modules' holds the git directories of the
    submodules of 'folder' in the main checkout, and 'trusted' is the reviewed commit of
    'folder'. Not `--recursive`: --reference names the repository of one submodule, and each
    level needs its URLs and commits checked."""
    for path, names, pin, refused, recorded in _get_submodules(folder, trusted):
        inner = os.path.join(folder, path)
        _hold_gitlink(folder, path, False)
        if refused:
            runner_status.write_log(
                'Warning: submodule {} not cloned: it is new or removed from .gitmodules, its name is unsafe or '
                'its URL or update mode differs from {}. A human must review and merge that change of '
                '.gitmodules first.'.format(path, trusted))
            # A checkout left from another commit would let `git add -u` move the pin back.
            if os.path.exists(os.path.join(inner, '.git')):
                shutil.rmtree(inner)
                os.mkdir(inner)
            continue
        reference = os.path.join(modules, names[0])
        borrow = []
        # git refuses a shallow reference.
        if os.path.isdir(reference) and not os.path.exists(os.path.join(reference, 'shallow')):
            borrow = ['--reference', reference]
        # git checks out the commit of the index: it holds the trusted one during the update.
        if recorded != pin:
            runner_status.write_log('Warning: submodule {} is checked out at the commit of {}, not at {}.'.format(
                path, trusted, recorded))
            _set_gitlink(folder, path, pin)
        try:
            invoke_git(['submodule', 'update', '--init', '--checkout'] + borrow + ['--', ':(literal)' + path], folder)
        finally:
            if recorded != pin:
                _set_gitlink(folder, path, recorded)
        _hold_gitlink(folder, path, recorded != pin)
        _update_submodules(inner, os.path.join(reference, 'modules'), pin)


def move_submodules(worktree=''):
    """For a merge that left .gitmodules in conflict, where `git submodule` ignores that
    file: checks out, in each submodule already there, the commit that the base branch
    records, so that `git add -u` cannot move a merged pin back."""
    with _submodule_errors():
        trusted = _trusted_commit()
        for path, recorded in _get_gitlinks(worktree).items():
            folder = os.path.join(worktree, path)
            pin = _get_pin(worktree, trusted, path)
            if not pin or not os.path.exists(os.path.join(folder, '.git')):
                continue
            checkout = ['checkout', '--quiet', '--detach', pin]
            if invoke_git(checkout, folder, allow_fail=True).code != 0:
                invoke_git(['fetch', '--quiet', 'origin'], folder)
                invoke_git(checkout, folder)
            _hold_gitlink(worktree, path, recorded != pin)


def get_mode_changes(diff_args=None, work_dir=''):
    """The modified files whose mode changed and the files added as executable ('old' is then
    000000) in `git diff --raw` of 'diff_args': a list of 'path', 'old' mode and 'new' mode."""
    parts = invoke_git(['diff', '--raw', '--no-renames', '-z'] + _strings(diff_args), work_dir).out.split('\0')
    changes = []
    for index in range(0, len(parts) - 1, 2):
        match = re.search(r'^:(\d{6}) (\d{6}) (\w+) (\w+) ([AM])$', parts[index])
        if match and match.group(1) != match.group(2) and (match.group(5) == 'M' or match.group(2) == '100755'):
            changes.append({'path': parts[index + 1], 'old': match.group(1), 'new': match.group(2)})
    return changes


# The commit of what a ticket run left uncommitted. A resolved merge that the runner concludes
# has the same subject, but it is a merge commit.
LEFTOVER_SUBJECT = 'Uncommitted changes left by the unattended run for #{}'


def get_leftover_files(number, base, head, project_dir=''):
    """The files of the leftover commits of ticket 'number' that 'head' has and origin/<base>
    does not."""
    out = invoke_git(['log', '--no-merges', '--no-renames', '--name-only', '-z', '--format=',
                      '--grep', '^{}$'.format(LEFTOVER_SUBJECT.format(_int(number))),
                      'origin/{}..{}'.format(base, head), '--'], project_dir).out
    return sorted({path for path in out.split('\0') if path})


def add_leftover_changes(worktree='', since='', add_args=None):
    """Stages the changes an unattended run left (`git add <add_args>`), but keeps the mode
    of a file whose mode a commit of the run changed, or that it added as executable, since
    'since' (a mode set through the index only leaves the working file at the old mode). Any
    other staged mode change of a committed file is logged."""
    invoke_git(['add'] + _strings(add_args), worktree)
    committed = [change['path'].lower() for change in get_mode_changes([since, 'HEAD'], worktree)]
    for change in get_mode_changes(['--cached', '--diff-filter=M'], worktree):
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
