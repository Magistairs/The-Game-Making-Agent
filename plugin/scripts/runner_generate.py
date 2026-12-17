"""Module of the runner: runs the asset generator that an accepted PR declares in its
`## Generated assets` block (generated_assets.py), in a sandbox, and commits what it wrote.

The merge step calls it (runner_merge.merge_accepted_pr), so the human accepted this head and
this declaration. The generated commit gets no security verdict of its own before it merges:
it must hold nothing but checked asset files.
"""
import os
import stat
import sys

import block_triage
import generated_assets
import kit
import redact
import runner_merge
import runner_native
import runner_state
import runner_status
import runner_test_check
import runner_ticket_setup
import runner_update
import security_review
import sensitive_changes
import toolchain_line

# Default of generatorTimeoutMinutes.
TIMEOUT_MINUTES = 5

# The whole environment of the generator: none of the runner's variables, which may hold keys.
SANDBOX_ENV = {'PATH': '/usr/local/bin:/usr/bin:/bin', 'HOME': '/tmp', 'LANG': 'C.UTF-8'}
# All that the generator sees of the PC beside its worktree, read-only: the interpreters, their
# libraries and the fonts. Not /home, so neither key files nor the repository's git folder.
SANDBOX_FOLDERS = ('/usr', '/bin', '/lib', '/lib64', '/etc/alternatives', '/etc/ld.so.cache', '/etc/fonts')
SANDBOX_WORKTREE = '/work'
# The biggest file the generator may write, its output included, in blocks of 512 bytes (100 MB,
# the limit of GitHub).
MAX_FILE_BLOCKS = 204800


class GeneratorError(kit.KitError):
    """A generator that the human must look at. The text is one line for a comment; 'output'
    is the end of what it printed."""

    def __init__(self, message, output=''):
        super().__init__(message)
        self.output = output


def get_sandbox_command(worktree, argv):
    """The bubblewrap command that runs 'argv' in the worktree: no network, its own processes,
    only SANDBOX_FOLDERS of the PC, and an empty file instead of the worktree's .git."""
    command = ['bwrap', '--unshare-all', '--die-with-parent', '--new-session']
    for folder in SANDBOX_FOLDERS:
        command += ['--ro-bind-try', folder, folder]
    return command + ['--proc', '/proc', '--dev', '/dev', '--tmpfs', '/tmp', '--bind', worktree, SANDBOX_WORKTREE,
                      '--ro-bind', '/dev/null', SANDBOX_WORKTREE + '/.git', '--chdir', SANDBOX_WORKTREE, '--'] + argv


def check_sandbox(worktree):
    """Raises GeneratorError unless the sandbox works here and hides the git folder."""
    if not sys.platform.startswith('linux'):
        raise GeneratorError('the declared generator only runs on Linux, and this PC runs another system')
    git_dir = runner_native.invoke_git(['rev-parse', '--git-common-dir'], work_dir=worktree).out.strip()
    git_dir = os.path.realpath(os.path.join(worktree, git_dir))
    probe = kit.run(get_sandbox_command(worktree, ['sh', '-c', 'test ! -e "$1" && test ! -s .git', 'sh', git_dir]),
                    env=SANDBOX_ENV, timeout=60)
    if probe.code == kit.NOT_FOUND:
        raise GeneratorError('the declared generator needs bubblewrap (the bwrap command), which is not installed')
    if probe.code != 0:
        raise GeneratorError('the sandbox of the declared generator does not work on this PC, or does not hide the git folder',
                             probe.err)


def get_files(worktree):
    """{path: lstat fields} of every file of the worktree, ignored ones and symlinks included.
    Read from the disk, not from git, which would read what the generator wrote (a nested
    repository and its config). The change time cannot be set back by the generator."""
    def fail(error):
        raise error

    files = {}
    for folder, folders, names in os.walk(worktree, onerror=fail):
        for name in names + folders:
            path = os.path.join(folder, name)
            info = os.lstat(path)
            if not stat.S_ISDIR(info.st_mode):
                files[os.path.relpath(path, worktree)] = (info.st_mode, info.st_size, info.st_mtime_ns,
                                                          info.st_ctime_ns, info.st_ino)
    return files


def _in_output(path, output):
    return path.startswith(output) if output.endswith('/') else path == output


def get_changed_outputs(before, after, generator):
    """The files that differ between two get_files. Raises GeneratorError when one of them is
    no declared asset file, or when a declared output does not exist."""
    changed = sorted(path for path in set(before) | set(after) if before.get(path) != after.get(path))
    refused = set(generated_assets.get_disallowed_output(changed, generator['SensitivePaths']))
    for path in changed:
        mode = after[path][0] if path in after else stat.S_IFREG
        if (not generated_assets.test_safe_output(path) or not stat.S_ISREG(mode) or mode & 0o111
                or not any(_in_output(path, output) for output in generator['Paths'])):
            refused.add(path)
    if refused:
        shown = ', '.join(runner_test_check.format_scan_text(os.fsencode(path).decode('utf-8', 'replace'), 100)
                          for path in sorted(refused)[:10])
        raise GeneratorError('the declared generator changed {} file(s) that are no declared asset: {}'.format(len(refused), shown))
    missing = [output for output in generator['Paths'] if not any(_in_output(path, output) for path in after)]
    if missing:
        raise GeneratorError('the declared generator did not write: ' + ', '.join(missing[:10]))
    return changed


def get_timeout_minutes():
    value = runner_native.get_opt(runner_state.CONFIG, 'generatorTimeoutMinutes', TIMEOUT_MINUTES)
    valid = isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0
    return value if valid else TIMEOUT_MINUTES


def run_generator(worktree, generator, log_path):
    """Runs the declared command in the sandbox and returns the outputs it changed. Raises
    GeneratorError on any other end."""
    check_sandbox(worktree)
    interpreter = generator['Command'].split()[0]
    # Many Linux systems have no 'python' command.
    argv = ['python3' if interpreter == 'python' else interpreter, generator['Script']]
    before = get_files(worktree)
    minutes = get_timeout_minutes()
    limited = ['sh', '-c', 'ulimit -f {} && exec "$@"'.format(MAX_FILE_BLOCKS), 'sh'] + argv
    run = toolchain_line.run_command(get_sandbox_command(worktree, limited), worktree, log_path, minutes * 60, SANDBOX_ENV)
    if run['timed_out']:
        raise GeneratorError('the declared generator was stopped after {} min'.format(minutes),
                             runner_test_check.get_log_tail(log_path))
    if run['code'] != 0:
        raise GeneratorError('the declared generator failed (exit code {})'.format(run['code']),
                             runner_test_check.get_log_tail(log_path))
    try:
        after = get_files(worktree)
    except OSError as error:
        raise GeneratorError('the files of the declared generator cannot be read: {}'.format(error.strerror))
    return get_changed_outputs(before, after, generator)


def commit_outputs(worktree, generator, paths):
    """Commits these files alone, without the hooks of the branch. Returns the new head, or
    the old one when their content did not change."""
    if paths:
        # -f: the project may ignore its generated files.
        runner_native.invoke_git(['add', '-f', '--'] + [':(literal)' + path for path in paths], work_dir=worktree)
        if runner_native.invoke_git(['diff', '--cached', '--quiet'], work_dir=worktree, allow_fail=True).code != 0:
            runner_native.invoke_git(['-c', 'core.hooksPath=/dev/null', 'commit', '--quiet', '-m',
                                      'Generate assets: ' + generator['Command']], work_dir=worktree)
    return runner_native.invoke_git(['rev-parse', 'HEAD'], work_dir=worktree).out.strip()


def save_generated(pr, head, generator):
    """Records that the generator ran, and moves the Accept to 'head': the accepted head plus
    the checked outputs."""
    folder = os.path.join(runner_state.STATE_DIR, 'accepted')
    os.makedirs(folder, exist_ok=True)
    runner_status.write_atomic_file(os.path.join(folder, 'pr-{}.json'.format(pr)), kit.to_json({'head': head}, None))
    record = runner_merge.get_accepted_sensitive(pr)
    if record:
        record['head'] = head
        runner_status.write_atomic_file(os.path.join(runner_state.STATE_DIR, 'accepted-sensitive', 'pr-{}.json'.format(pr)),
                                        kit.to_json(record, None))
    path = generated_assets.get_generated_file(runner_state.PROJECT_DIR, pr)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    runner_status.write_atomic_file(path, kit.to_json(
        {'declaration': generator['Hash'], 'script': generator['ScriptId'], 'head': head}, None))


def stop_generation(pr, issue, error, worktree):
    """Takes the Accept back and asks the human. The issue stays in review, so that the PR can
    be accepted again once the cause is fixed."""
    runner_status.write_log('PR #{}: {}. Nothing was committed, issue #{} needs:human.'.format(pr, error, issue))
    runner_native.remove_accept_label(pr)
    body = 'tgma runner: {}. Nothing was committed or pushed. Fix it, then accept the PR again.'.format(error)
    output = redact.protect_log_text(error.output, [worktree]).strip()
    if output:
        fence = redact.get_safe_fence(output)
        body += '\n\nLast lines of the output:\n\n{0}text\n{1}\n{0}'.format(fence, output)
    try:
        runner_update.add_pr_comment(pr, body)
    finally:
        reason = 'PR #{}: {}'.format(pr, error)
        block_triage.invoke_block_triage('runner', issue, reason, None, 'human', reason)


def invoke_generator(pr, generator, head):
    """Runs the generator of an accepted PR (an item of the merge step) if it did not run yet
    for this declaration and script. Returns '' when nothing is left to run, 'updated' when
    the outputs were pushed and tested (the PR has a new head), or 'skipped' when the PR cannot
    go on now."""
    number = pr['number']
    if not generator or generated_assets.test_generated(runner_state.PROJECT_DIR, number, head, generator):
        return ''
    branch = runner_native.get_opt(pr, 'headRefName', '')
    base = runner_native.get_opt(pr, 'baseRefName', '')
    issue = runner_merge.get_issue_number_from_branch(branch)
    key = 'generator-{}'.format(number)
    if sensitive_changes.test_security_agent(runner_state.PROJECT_DIR):
        if not security_review.test_security_verdict(issue, number, head, 'ok', declaration=generator['Hash']):
            runner_status.write_skip_log(key, 'PR #{}: its declared generator does not run: no security verdict ok for this '
                                              'head and declaration.'.format(number))
            return 'skipped'
    else:
        # With the agent off, the human's Accept of this very declaration stands in for the verdict.
        problem = ''
        if any(security_review.test_security_verdict(issue, number, head, verdict) for verdict in ('fix', 'blocking')):
            problem = 'a stored security finding is about this head: its declared generator does not run'
        elif runner_native.get_opt(runner_merge.get_accepted_sensitive(number), 'declaration', '') != generator['Hash']:
            problem = 'its declared generator is not the one you accepted'
        if problem:
            stop_generation(number, issue, GeneratorError(problem), '')
            return 'skipped'

    def accepted():
        current = runner_update.get_current_review_pr(number)
        if current and runner_merge._has_label(current, 'merge:when-green'):
            return current
        runner_status.write_skip_log(key, 'PR #{}: its declared generator does not run: the PR is no longer accepted and '
                                          'in review.'.format(number))
        return None

    if not accepted():
        return 'skipped'
    runner_status.set_agent_status('merge', 'working', 'Generating the assets of PR #{}'.format(number))
    log_base = os.path.join(runner_state.LOG_DIR, '{}-issue-{}-generate'.format(
        kit.utc_now().astimezone().strftime('%Y%m%d-%H%M%S'), issue))
    # Not the folder of a ticket, which an interactive session may be using.
    worktree = os.path.join(runner_state.WORKTREES_ROOT, 'generate-{}'.format(issue))
    os.makedirs(runner_state.WORKTREES_ROOT, exist_ok=True)
    runner_ticket_setup.remove_worktree(worktree)
    try:
        # No submodule: the generator could write to the git file of one.
        runner_native.invoke_git(['worktree', 'add', '--detach', worktree, head])
        try:
            paths = run_generator(worktree, generator, log_base + '.log')
        except GeneratorError as error:
            stop_generation(number, issue, error, worktree)
            return 'skipped'
        new_head = commit_outputs(worktree, generator, paths)
        runner_status.write_skip_log(key, '')
        if new_head == head:
            runner_status.write_log('PR #{}: its generator ran and changed nothing.'.format(number))
            save_generated(number, head, generator)
            return ''
        # The tests run in a fresh checkout, with the dependencies and the submodules.
        runner_ticket_setup.remove_worktree(worktree)
        if not runner_ticket_setup.new_ticket_worktree(worktree, '', base, new_head, log_base):
            runner_status.write_log('Warning: toolchain.install failed for PR #{}. Log: {}.install.log'.format(number, log_base))
        current = accepted()
        if not current:
            return 'skipped'

        def on_pushed():
            save_generated(number, new_head, generator)
            runner_status.write_log('PR #{}: {} generated file(s) committed and pushed ({}).'.format(
                number, len(paths), generator['Command']))

        runner_update.push_and_test(current, branch, base, worktree, log_base, 'the generated assets',
                                    'the generated assets are committed to this branch and pushed', on_pushed)
        return 'updated'
    finally:
        runner_ticket_setup.remove_worktree(worktree)
