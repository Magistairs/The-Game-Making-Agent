"""Prevention and repair of the empty git objects that an abrupt stop of the machine leaves
(see docs/runner/updates.md#empty-git-objects).

The runner calls invoke_start_step before its first fetch, and stop_on_missing at each pass.
kit.run calls repair_reported when git names an empty object. Nothing here deletes an object or
moves a local branch: the empty files go to a dated folder under .tgma/state/empty-git-objects.
The file .tgma/state/git-missing-objects exists from the first move until git fsck is clean. Its
text, once origin answered and the check still fails, is what stops the runner.
"""
import contextlib
import os
import re
import shutil
import sys
import time

import kit
import runner_health
import runner_state
import runner_status

# How long a repair waits for the other git processes of the repository, and between two looks.
WAIT_SECONDS = 120
WAIT_STEP_SECONDS = 5
# The most objects that the stop names.
MAX_NAMED = 20

_EMPTY_OBJECT = re.compile(r'object file \S.* is empty')
_MISSING = re.compile(r'(?:missing \w+|invalid sha1 pointer|invalid reflog entry) ([0-9a-f]{40,64})\b'
                      r'|\b([0-9a-f]{40,64}): (?:object corrupt or missing|invalid sha1 pointer)')
# The only failure of a fetch that origin answered in full: git then checks the local branches
# too, and one whose commit is lost makes that check fail.
_RECEIVED = 'did not send all necessary objects'
# The text of the marker when git fsck fails without naming an object: a timeout, another damage.
_UNNAMED = 'git fsck --connectivity-only fails, see .tgma/state/runner.log'
# The values of core.fsync that flush all the objects.
_FLUSH_OBJECTS = {'objects', 'committed', 'added', 'all'}
# True while the git commands of a repair, and the command made again after it, run: they start
# no repair of their own.
_active = False


@contextlib.contextmanager
def no_repair():
    global _active
    previous, _active = _active, True
    try:
        yield
    finally:
        _active = previous


def _log(message):
    """runner.log in a run, stderr in the other kit scripts."""
    if runner_state.STATE_DIR:
        runner_status.write_log(message)
    else:
        sys.stderr.write(message + '\n')


def _git(arguments, cwd):
    # LC_ALL: the output of fsck is translated.
    return kit.run(['git'] + arguments, cwd=cwd, env=dict(os.environ, LC_ALL='C'))


def _marker(root):
    return os.path.join(kit.state_dir(root), 'git-missing-objects')


def _find_repository(cwd):
    """(git folder, project folder) of 'cwd': the common git folder of a worktree, and for a
    submodule the project that holds it. None outside such a repository."""
    found = _git(['rev-parse', '--git-common-dir'], cwd)
    if not found.ok or not found.text:
        return None
    folder = os.path.realpath(os.path.join(cwd or '', found.text))
    match = re.match(r'(.+?)[\\/]\.git([\\/]modules[\\/].+)?$', folder)
    return (folder, match.group(1)) if match else None


def _list_empty_objects(folder):
    """The empty loose objects of a git folder, as (two first digits, the others)."""
    objects = os.path.join(folder, 'objects')
    found = []
    for prefix in sorted(os.listdir(objects)):
        if not re.fullmatch('[0-9a-f]{2}', prefix):
            continue
        with os.scandir(os.path.join(objects, prefix)) as entries:
            for entry in entries:
                try:
                    if re.fullmatch('[0-9a-f]{38,62}', entry.name) and not entry.stat().st_size:
                        found.append((prefix, entry.name))
                except FileNotFoundError:
                    pass  # git packed it meanwhile
    return found


def _works_elsewhere(pid, root):
    """Whether the process 'pid' has ended or works in another repository. Only Linux tells:
    elsewhere, any git process may work in this one."""
    try:
        cwd = os.readlink('/proc/{}/cwd'.format(pid))
    except FileNotFoundError:
        return os.path.isdir('/proc/self')
    except OSError:
        return False
    repository = _find_repository(cwd)
    return not repository or repository[1] != root


def _other_git_works(root):
    """Whether another git process works in the repository, or may: the processes that cannot be
    read count. The daemons that git leaves running do not."""
    processes = runner_health.list_processes()
    return not processes or any(
        re.fullmatch('git(-.+)?', runner_health._program(process['args']))
        and not re.search(r'(fsmonitor|credential-cache)--daemon', process['args'])
        and not _works_elsewhere(process['pid'], root) for process in processes)


def _wait_other_git(root):
    """Waits for the other git processes. False when one still works after WAIT_SECONDS."""
    for _ in range(WAIT_SECONDS // WAIT_STEP_SECONDS):
        if not _other_git_works(root):
            return True
        time.sleep(WAIT_STEP_SECONDS)
    return not _other_git_works(root)


def _move(folder, root, empty):
    """Moves the 'empty' objects to a dated folder of the project's state, and logs them."""
    target = os.path.join(kit.state_dir(root), 'empty-git-objects', kit.utc_now().strftime('%Y-%m-%dT%H%M%SZ'))
    moved = []
    for prefix, name in empty:
        os.makedirs(os.path.join(target, prefix), exist_ok=True)
        try:
            shutil.move(os.path.join(folder, 'objects', prefix, name), os.path.join(target, prefix, name))
            moved.append(prefix + name)
        except OSError as error:
            _log('Warning: could not move the empty git object {}{}: {}'.format(prefix, name, error))
    if moved:
        _log('Moved {} empty git object(s) to {}: {}.'.format(
            len(moved), os.path.relpath(target, root).replace(os.sep, '/'), ', '.join(moved)))


def _check(cwd):
    """The ids of the objects that git fsck misses: empty when it is clean, [''] when it fails
    without naming one."""
    done = _git(['fsck', '--connectivity-only', '--no-dangling', '--no-progress'], cwd)
    if done.ok:
        return []
    text = '{}\n{}'.format(done.out, done.err)
    missing = sorted({found.group(1) or found.group(2) for found in _MISSING.finditer(text)})
    if not missing:
        _log('git fsck failed with exit code {}: {}'.format(done.code, ' '.join(text.split())[:1000]))
    return missing or ['']


def _describe(missing, cwd):
    """One line per missing object, with the local branches that need it."""
    if missing == ['']:
        return [_UNNAMED]
    needed = {}
    for line in _git(['for-each-ref', '--format=%(objectname) %(refname)', 'refs/heads'], cwd).lines:
        tip, ref = line.split(' ', 1)
        # What origin has is complete after the fetch: only the commits it lacks are read.
        read = _git(['rev-list', '--objects', '--missing=print', '--ignore-missing', ref, '--not', '--remotes'], cwd)
        for object_id in missing:
            if object_id == tip or object_id in read.out + read.err:
                needed.setdefault(object_id, []).append(ref[len('refs/heads/'):])
    lines = ['{} (needed by {})'.format(object_id, ', '.join(needed[object_id]) if object_id in needed
                                        else 'no branch, only a reflog, an index or a detached worktree')
             for object_id in missing[:MAX_NAMED]]
    if len(missing) > MAX_NAMED:
        lines.append('and {} more'.format(len(missing) - MAX_NAMED))
    return lines


def _get_reason(lines):
    """Why the runner stops, for the text of the marker."""
    if lines == [_UNNAMED]:
        return 'The check of the git repository fails, and names no missing object'
    return 'Git objects are missing, and origin does not have them'


def _get_stop_message(lines):
    return '{}: {}.'.format(_get_reason(lines), '; '.join(lines))


def _repair(cwd):
    repository = _find_repository(cwd)
    if not repository or not os.path.isdir(kit.project_folder(repository[1])):
        return False
    folder, root = repository
    marker = _marker(root)
    if not _list_empty_objects(folder) and not os.path.exists(marker):
        return True
    if not _wait_other_git(root):
        _log('Warning: git objects need a repair, but another git process works in the repository: '
             'the next start of the runner tries again.')
        return False
    empty = _list_empty_objects(folder)
    # A plain fetch does not download again an object of a commit it already has: --refetch
    # downloads everything, so once for the same missing objects, not at each start.
    known = not empty and kit.read_text(marker)
    if not known:
        # Before the first move: a repair that is cut short is made in full at the next start.
        kit.write_text_atomic(marker, '')
    _move(folder, root, empty)
    for options in ([],) if known else ([], ['--refetch']):
        fetched = _git(['fetch', '--quiet', '--prune', '--no-recurse-submodules'] + options + ['origin'], cwd)
        missing = _check(cwd)
        if not missing:
            os.remove(marker)
            _log('Git objects repaired: git fsck is clean.')
            return True
    if not fetched.ok and _RECEIVED not in fetched.err:
        # Whatever the error, nothing proves that origin lacks the objects: the marker stays as it is.
        _log('Warning: git fsck is not clean and origin could not be reached: the next start of the runner '
             'tries again. {}'.format(' '.join(fetched.err.split())[:1000]))
        return False
    lines = _describe(missing, cwd)
    kit.write_text_atomic(marker, '\n'.join(lines))
    _log(_get_stop_message(lines))
    return False


def repair(cwd=None):
    """Moves the empty objects of the repository of 'cwd' away, downloads them from origin and
    checks the result. Does nothing in a healthy repository. True when no object is missing."""
    if _active:
        return False
    with no_repair():
        try:
            return _repair(cwd)
        except (OSError, kit.KitError) as error:
            _log('Warning: could not repair the git objects: {}'.format(error))
            return False


def repair_reported(argv, error, cwd=None):
    """repair() after the git command 'argv', when its stderr 'error' names an empty object."""
    if not _EMPTY_OBJECT.search(error):
        return False
    if argv[1:2] == ['-C']:
        cwd = os.path.join(cwd or '', argv[2])
    return repair(cwd)


def stop_on_missing():
    """Raises KitError when the marker has a text, and asks the human in a needs:human issue (the
    main run, once while it is open)."""
    lines = (kit.read_text(_marker(runner_state.PROJECT_DIR)) or '').splitlines()
    if not lines:
        return
    if not runner_state.WORKER_RUN and not runner_state.DRY_RUN:
        import block_triage  # here: only the runner needs it, not every script that runs git
        reason = _get_reason(lines) + '.'
        if lines == [_UNNAMED]:
            advice = 'Run `git fsck --connectivity-only` in the repository of the runner, and repair what it reports'
        else:
            advice = ('Restore each object from another copy of the repository, or delete or rebuild the branches '
                      'that need it')
        note = ('Found in the repository of the runner after an abrupt stop of the machine:\n\n{}\n\nThe runner is stopped, and '
                'changed no local branch. {}: the next start checks again. To go on without a repair, delete '
                '`.tgma/state/git-missing-objects`.').format('\n'.join('- ' + line for line in lines), advice)
        try:
            block_triage.add_needs_human('runner', 0, block_triage.get_block_cause_key('runner', reason),
                                         {'reason': reason, 'note': note})
        except Exception as error:
            _log('Warning: could not file the issue of the missing git objects: {}'.format(error))
    raise kit.KitError(_get_stop_message(lines))


def _flushes_objects(value):
    """Whether this value of core.fsync flushes at least what 'committed' does."""
    names = set(re.split(r'[,\s]+', value))
    if 'none' not in names:
        names.add('pack')  # part of git's default, which the value extends
    return (bool(names & _FLUSH_OBJECTS) or {'loose-object', 'pack'} <= names) and not names & {
        '-' + name for name in _FLUSH_OBJECTS | {'loose-object', 'pack'}}


def _set_fsync(project_dir):
    """By default git does not flush loose objects to disk: a machine that stops leaves them empty."""
    if _git(['config', '--local', '--get', 'core.fsync'], project_dir).code != 1:
        return  # 0: the project sets a value. Above 1: no repository.
    if _flushes_objects(_git(['config', '--get', 'core.fsync'], project_dir).text):
        return  # The user's global value is as strict, or stricter.
    done = _git(['config', '--local', 'core.fsync', 'committed'], project_dir)
    if not done.ok:
        _log('Warning: could not set core.fsync: {}'.format(done.err.strip()))


def invoke_start_step():
    """Before the first fetch of the main run: core.fsync, then the repair, unless the runner is
    paused. Raises KitError when objects are missing for good (stop_on_missing)."""
    _set_fsync(runner_state.PROJECT_DIR)
    if runner_status.test_paused():
        return
    repair(runner_state.PROJECT_DIR)
    stop_on_missing()
