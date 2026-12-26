"""Module of the runner: the test check (tgma/test and tgma/scan commit statuses), the check of
the PRs that no ticket lane tests, and the step that sends a PR with a failed check back.

The check that invoke_test_check returns is a dict: sha, state, description, output,
signature, scan (the dict of invoke_scan_check: state, description, findings, person_only),
worktree and passed_on_rerun. The findings keep the keys of diff_scan (Rule, File, Line,
Reason), and the entries of test-failures.json the keys of that file.
"""
import decimal
import errno
import hashlib
import math
import os
import re
import tempfile
import time

import block_triage
import cross_review
import diff_scan
import generated_assets
import gh_lib
import health_metrics
import kit
import ps_compat
import redact
import runner_merge
import runner_native
import runner_queue
import runner_state
import runner_status
import runner_ticket_setup
import runner_update
import security_review
import toolchain_files
import toolchain_line


class Stopwatch:
    """The time that passed between its starts and its stops, added up, as the .NET
    Stopwatch of the PowerShell runner."""

    def __init__(self):
        self._total = 0.0
        self._since = None

    @classmethod
    def start_new(cls):
        watch = cls()
        watch.start()
        return watch

    def start(self):
        if self._since is None:
            self._since = time.monotonic()

    def stop(self):
        if self._since is not None:
            self._total += time.monotonic() - self._since
            self._since = None

    @property
    def seconds(self):
        running = time.monotonic() - self._since if self._since is not None else 0.0
        return self._total + running

    @property
    def minutes(self):
        return self.seconds / 60


# How invoke_full_suite says that toolchain.build ended with an exit code.
BUILD_FAILED = 'build failed (exit code {})'
# Time limit of the runner's own test run, in minutes.
TEST_TIMEOUT_MINUTES = 15
# A test run whose failures are all timeouts is rerun this many times, each time after waiting
# for the machine load to drop, before anyone is asked.
TEST_TIMEOUT_RETRIES = 2
# The most one tgma/test of a ticket waits for the load, in all its reruns. The update and
# PR-check steps share one such budget (MERGE_LOAD_WAIT) for the whole main run.
LOAD_WAIT_MAX_MINUTES = 15
MERGE_LOAD_WAIT = Stopwatch()
# How test tools say that one test or hook timed out (vitest, node --test, Playwright, mocha,
# jest). Their own wording only: an application's 'timeout of 1000ms exceeded' is a failure.
TEST_TIMEOUT_PATTERN = (
    r'\b(test|hook) timed out (in|after) \d+ ?ms|\b(test|hook) timeout of \d+ ?ms exceeded'
    r'|\btimeout of \d+ ?ms exceeded\. For async tests|\bExceeded timeout of \d+ ?ms for a (test|hook)'
    r'|testTimeoutFailure')
# A line of test output that reports a failure which is not a timeout, or a failure that the
# failed-test counts leave out (a whole suite, an unhandled error) or repeat (a retry).
OTHER_FAILURE_PATTERN = (
    r'AssertionError|ERR_ASSERTION|^\s*([-+]\s+)?(Expected|Received)\b|\bexpected\b.+\b(to|but)\b'
    r'|^\s*(' + '→' + r'|[\w.]*Error\b[^:]*:|error:)(?!.*subtests? failed)|Failed Suites \d'
    r'|^\s*Errors\s+\d+ errors?\b|Unhandled (Error|Rejection)|Test suite failed to run|Retry #\d')
# The failed tests a test tool reports: vitest and jest 'Tests  N failed', mocha 'N failing',
# Playwright 'N failed', node --test 'fail N' and 'cancelled N' (where its timeouts count).
# The count is in the group n1, n2 or n3: Python takes one name once.
FAILED_COUNT_PATTERN = (
    r'^\s*(?:Tests:?\s+(?P<n1>\d+) failed\b|(?P<n2>\d+) (?:failing|failed)\s*$'
    r'|(?:#|' + 'ℹ' + r') (?:fail|cancelled) (?P<n3>\d+)\s*$)')

# The rules of diff_scan that a person decides (size, and a deleted test, which the ticket may
# ask for): they never send the issue back. Their status keeps the PR out of the auto lane. A
# deleted test also needs the human's confirmation at Accept (sensitive_changes).
SCAN_PERSON_RULES = ['large-diff', 'large-file', 'deleted-test']
SCAN_SIZE_CONTEXT = 'tgma/scan-size'
# tgma/test stays pending with this description when a scan status could not be posted: nothing
# merges or goes back to the implementer, and get_untested_pr takes the head again.
SCAN_NOT_POSTED = 'Tests passed, but the diff scan status could not be posted'
# The pending tgma/test of a head that passed on a timeout rerun while merge:when-green could
# not be removed: invoke_pr_check_step takes such a head again.
ACCEPT_HELD_DESCRIPTION = 'Passed only on a timeout rerun, but merge:when-green could not be removed: tried again later'
# Failed heads of a PR in review that the runner sends back to the implementer in a row,
# before it asks the human (needs:human).
TEST_FAILURE_MAX_ITERATIONS = 2

_TEST_TIMEOUT = re.compile(TEST_TIMEOUT_PATTERN, re.IGNORECASE)
_OTHER_FAILURE = re.compile(OTHER_FAILURE_PATTERN, re.IGNORECASE)
_FAILED_COUNT = re.compile(FAILED_COUNT_PATTERN, re.IGNORECASE)
_REPRINT = re.compile('^\\s*✖ failing tests:|Summary of all failing tests', re.IGNORECASE)
_FAILURE_HEAD = re.compile('^\\s*(\\d+\\)|●)\\s', re.IGNORECASE)
_ARROW = re.compile('^\\s*→')
_COLOR_CODE = re.compile('\x1b\\[[0-9;?]*[A-Za-z]')
_PESTER_FAILED = re.compile(r'^\s*\[-\]\s+(.+?)(\s+\d+(\.\d+)?\s*m?s\b.*)?$', re.IGNORECASE)
_NODE_FAILED = re.compile(r'^\s*not ok\s+\d+\s+-\s+(.+?)(\s+#.*)?$', re.IGNORECASE)
# unittest 'FAIL: test_a (file.Class...)', pytest 'FAILED file::test_a', vitest and jest
# 'FAIL  file > test a' (or the file alone), and the jest heading of a failure ('suite › test a',
# 'test a' or 'Test suite failed to run'; 'Console' only heads the printed lines of a file).
_OTHER_FAILED = re.compile(r'^\s*(?:(?:FAIL|ERROR): (\w+ \([\w.]+\))|(?:FAILED|ERROR) (\S+::\S+)'
                           r'|FAIL\s+(\S+\.\w+\b.*?)(?:\s+\([^()]*\))?\s*$|●\s+(?!Console\s*$)(\S.*?)\s*$)')
_HASH = re.compile(r'\b[0-9a-f]{7,64}\b', re.IGNORECASE)
_PATH = re.compile(r'([A-Za-z]:)?[\\/][^\s\'"]*')
_NUMBER = re.compile(r'\d+(\.\d+)*')
_SPACES = re.compile(r'\s+')
_SCAN_SPACES = re.compile(r'[\x00-\x1F\x7F\s]+')
_INT_MAX = 2147483647


def metric_command(config):
    """One trusted command for milestone metrics. Existing balance tools keep their contract."""
    tools = runner_native.get_opt(config, 'toolchain')
    for key in ('metrics', 'balance'):
        command = runner_native.get_opt(tools, key)
        if isinstance(command, str) and command.strip():
            return key, command
    return '', ''


def _list(value):
    """@($value): nothing gives an empty list, one item a list of one."""
    if value is None:
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


def _starts(text, prefix):
    """-like 'prefix*': case ignored."""
    return ps_compat.to_text(text).lower().startswith(prefix.lower())


def _text(data, name, default=''):
    """[string](Get-Opt $data name default)."""
    return ps_compat.to_text(runner_native.get_opt(data, name, default))


def _base_branch():
    return _text(runner_state.CONFIG, 'baseBranch', 'main')


def _sleep(seconds):
    time.sleep(seconds)


def _processor_count():
    """The CPUs this process may use, as [Environment]::ProcessorCount."""
    try:
        return len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        return os.cpu_count() or 1


def _remove_file(path):
    try:
        os.remove(path)
    except OSError:
        pass


def invoke_test_command(command='', work_dir='', log_path='', timeout_minutes=0):
    """Runs a toolchain line in 'work_dir' (toolchain_line.run: the program is started
    without a shell and reads no input), with stdout and stderr in 'log_path'. The process
    tree is killed on timeout. Returns {'timed_out', 'code'}. A line that is refused, or
    whose program is not found or cannot start, has its reason in the log and the code
    kit.NOT_FOUND, like a command that fails at once."""
    try:
        return toolchain_line.run(command, work_dir, log_path, round(timeout_minutes * 60000) / 1000)
    except kit.KitError as error:
        with open(log_path, 'w', encoding='utf-8') as log:
            log.write('{}\n'.format(error))
        return {'timed_out': False, 'code': kit.NOT_FOUND}


def _local_data_dir():
    """[Environment]::GetFolderPath('LocalApplicationData'): '' when the folder is missing."""
    if os.name == 'nt':
        folder = os.environ.get('LOCALAPPDATA', '')
    else:
        folder = os.environ.get('XDG_DATA_HOME', '')
        if not folder.startswith('/'):
            folder = os.path.join(os.path.expanduser('~'), '.local', 'share')
    return folder if folder and os.path.isdir(folder) else ''


def _open_lane_lock(path):
    """Opens the lock file for this process alone, as the PowerShell runner does with a file
    share of None. Returns the descriptor, or None while another process holds the file."""
    try:
        descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o666)
    except OSError as error:
        # PowerShell holds the file: a sharing violation, on Windows only.
        if os.name == 'nt' and getattr(error, 'winerror', 0) in (32, 33):
            return None
        raise
    try:
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
        else:
            # .NET holds a file opened with a share of None under flock.
            import fcntl
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as error:
        os.close(descriptor)
        if os.name == 'nt' or error.errno in (errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES):
            return None
        raise
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def use_test_lane(body=None, on_wait=None, on_start=None, lock_path='', max_wait_minutes=0):
    """The test lane: runs 'body' while holding an exclusive file handle, so at most one
    runner test command runs at a time in the lane's scope, set by toolchain.testLane:
    'project' (default, the lock is in the project's state folder), 'machine' (a per-user
    directory, shared by every project) or 'none' (no lock). The OS closes the handle if the
    process dies. 'on_wait' runs once, when the lane is taken by someone else; 'on_start'
    runs once the lock is held."""
    scope = _text(runner_native.get_opt(runner_state.CONFIG, 'toolchain', None), 'testLane')
    if ps_compat.same_text(scope, 'none'):
        if on_start:
            on_start()
        return body()
    # TGMA_TEST_LANE_LOCK moves the lock (tests set it to a temp file, never the real lock).
    if not lock_path:
        lock_path = kit.getenv('TEST_LANE_LOCK', '')
    if not lock_path:
        if ps_compat.same_text(scope, 'machine'):
            base = _local_data_dir() or tempfile.gettempdir()
            lock_path = os.path.join(base, kit.NAME, 'test-lane.lock')
        else:
            lock_path = os.path.join(runner_state.STATE_DIR, 'test-lane.lock')
    os.makedirs(os.path.dirname(lock_path) or '.', exist_ok=True)
    waited = False
    watch = Stopwatch.start_new()
    while True:
        lock = _open_lane_lock(lock_path)
        if lock is not None:
            break
        if max_wait_minutes > 0 and watch.minutes >= max_wait_minutes:
            raise kit.KitError('Test lane busy for {} min'.format(math.ceil(max_wait_minutes)))
        if not waited and on_wait:
            on_wait()
        waited = True
        _sleep(0.5)
    try:
        if on_start:
            on_start()
        return body()
    finally:
        os.close(lock)


def get_log_tail(path='', lines=40, max=5000):
    """Last lines of a log, without terminal color codes."""
    if not os.path.exists(path):
        return ''
    # A process left behind by the tests may still hold the file open.
    text = ps_compat.read_all_text(path)
    # Before the cut below, which could leave a part of a secret.
    text = redact.hide_credentials(_COLOR_CODE.sub('', text)).rstrip(ps_compat.DOTNET_WHITE_SPACE)
    text = '\n'.join(re.split('\r?\n', text)[-lines:] if lines > 0 else [])
    if len(text) > max:
        text = '[...] ' + text[len(text) - max:]
    return text


def get_failure_signature(output='', fallback=''):
    """A short signature of a failed test run, to see that two failed heads fail the same
    way: the sorted names of the failing tests when the output lets us read them (Pester
    '[-]' lines, node --test 'not ok' lines, _OTHER_FAILED), otherwise a fingerprint of the output with
    numbers, hashes and paths removed. Falls back to 'fallback' (the status description)
    when there is no output."""
    output = ps_compat.to_text(output)
    names = []
    for line in re.split('\r?\n', output):
        match = _PESTER_FAILED.search(line) or _NODE_FAILED.search(line)
        if match and match.group(1):
            names.append(ps_compat.trim(match.group(1)))
            continue
        match = _OTHER_FAILED.search(line)
        if match:
            names.append(ps_compat.trim(match.group(match.lastindex)))
    if names:
        # Sort-Object -Unique: case ignored, the first of two names that only differ in case.
        kept = []
        for name in sorted(names, key=lambda name: ps_compat.sort_key(name)[:2]):
            if not kept or ps_compat.sort_key(kept[-1])[:2] != ps_compat.sort_key(name)[:2]:
                kept.append(name)
        return 'tests: ' + '; '.join(kept)
    text = output if ps_compat.trim(output) else ps_compat.to_text(fallback)
    text = _NUMBER.sub('#', _PATH.sub('<path>', _HASH.sub('#', text)))
    lines = [ps_compat.trim(_SPACES.sub(' ', line)) for line in re.split('\r?\n', text)]
    text = '\n'.join(line for line in lines if line)
    return 'output: ' + hashlib.sha256(text.encode('utf-8')).hexdigest()[:16]


def test_timeout_only_failure(output=''):
    """True when the failed tests the output reports are all timeouts. False when the counts
    cannot be read. A tool may print one timeout several times, which must not make up for
    another failure: vitest and node use different forms (arrow line, failureType, error
    line), counted apart, the largest count being the number of timeouts; Playwright, mocha
    and jest head each failure ('1) ', or a black circle, U+25CF), and one such block counts
    once; node's spec reporter and jest print the failures again under a last heading, which
    counts for nothing."""
    failed = 0
    forms = {'arrow': 0, 'type': 0, 'message': 0}
    reprint = False
    counted = None
    for line in re.split('\r?\n', ps_compat.to_text(output)):
        if _REPRINT.search(line):
            reprint = True
        if _FAILURE_HEAD.search(line):
            counted = False
        count = _FAILED_COUNT.search(line)
        if count:
            failed += int(count.group('n1') or count.group('n2') or count.group('n3'))
        elif _TEST_TIMEOUT.search(line):
            if reprint or counted:
                continue
            if counted is not None:
                counted = True
            if _ARROW.search(line):
                form = 'arrow'
            elif 'testtimeoutfailure' in line.lower():
                form = 'type'
            else:
                form = 'message'
            forms[form] += 1
        elif _OTHER_FAILURE.search(line):
            return False
    return failed > 0 and failed == max(forms.values())


def get_machine_load():
    """The 1 minute load average (on Windows, the busy CPUs), or None when it cannot be
    read."""
    try:
        if os.path.exists('/proc/loadavg'):
            with open('/proc/loadavg', encoding='utf-8') as stream:
                return float(stream.read().split(' ')[0])
        if os.name != 'nt':
            return os.getloadavg()[0]
        # A question to Windows, not a toolchain line: its built-in PowerShell answers it.
        # Windows PowerShell 5.1 is part of Windows: this system call needs nothing installed.
        result = kit.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command',
                          '(Get-CimInstance Win32_Processor -ErrorAction Stop | Measure-Object LoadPercentage -Average).Average'])
        if not result.ok:
            return None
        return float(result.text.replace(',', '.')) * _processor_count() / 100
    except Exception:
        return None


def wait_lower_load(waited=None):
    """Waits, outside the test lane, until the other runs leave CPUs free, reading the load
    every minute. 'waited' (a Stopwatch) adds up the time spent waiting: never past
    LOAD_WAIT_MAX_MINUTES. The pause flag ends the wait: the running work is then finished
    without waiting."""
    waited.start()
    tick = 1
    while not runner_status.test_paused() and waited.minutes < LOAD_WAIT_MAX_MINUTES:
        _sleep(5)
        if tick % 12 == 0:
            load = get_machine_load()
            if load is None or load <= 0.75 * _processor_count():
                break
        tick += 1
    waited.stop()


def get_load_timeout_reason(number=0, head=''):
    """The description of the tgma/test of 'head' when it still timed out under load after
    the reruns, else ''."""
    entry = read_test_failures().get(str(number))
    if entry and ps_compat.same_text(entry['checkHead'], head) and _starts(entry['checkSignature'], 'load-timeout: '):
        return entry['checkSignature'][len('load-timeout: '):]
    return ''


def get_toolchain_status(sha=''):
    """The description of the newest tgma/test of 'sha' when it says that a toolchain file
    changed, else ''. Read from the statuses: the rollup of 'gh pr view' has no description.
    A failure only warns."""
    try:
        tests = [status for status in runner_native.invoke_gh_list('repos/{owner}/{repo}/commits/' + sha + '/statuses')
                 if kit.is_check(_text(status, 'context'), 'test')]
    except Exception as error:
        runner_status.write_log('Warning: could not read the statuses of {}: {}'.format(sha, error))
        return ''
    # The newest status comes first.
    description = _text(tests[0], 'description') if tests else ''
    return description if block_triage.get_toolchain_status_files(description) else ''


def set_test_status(sha='', state='', description='', context='tgma/test'):
    """Description: 140 characters at most (GitHub limit), without double quotes."""
    runner_native.invoke_gh(['api', 'repos/{owner}/{repo}/statuses/' + sha, '-f', 'state=' + state,
                             '-f', 'context=' + context, '-f', 'description=' + description])


def invoke_scan_check(number=0, worktree='', base='', sha=''):
    """Scans the diff of the worktree (diff_scan) and posts the result as the tgma/scan commit
    status of 'sha': success, failure (with the number of findings) or error (the scan cannot
    run). Returns the state, the description and the findings (Rule, File, Line, Reason)."""
    if not base:
        base = _base_branch()
    findings = []
    try:
        code, findings = diff_scan.scan(worktree, 'origin/' + base)
        findings = [finding for finding in findings if finding]
    except Exception:
        code = 2
    person = []
    if code == 0:
        state, description, findings = 'success', 'The diff scan found nothing', []
    elif code == 1 and findings:
        # The implementer cannot fix these without undoing the ticket. They go to tgma/scan-size.
        person = [finding for finding in findings if _text(finding, 'Rule').lower() in SCAN_PERSON_RULES]
        fixable = [finding for finding in findings if _text(finding, 'Rule').lower() not in SCAN_PERSON_RULES]
        if fixable:
            state, description = 'failure', 'The diff scan found {} finding(s)'.format(len(findings))
        else:
            state, description = 'success', 'The diff scan found {} finding(s) for a person, see tgma/scan-size'.format(len(person))
    else:
        state, description, findings = 'error', 'The runner could not scan the diff', []
    runner_status.write_log('Issue #{}: tgma/scan {} on {}. {}.'.format(number, state, sha, description))
    # tgma/scan-size first: a green tgma/scan must never be seen without it.
    if person:
        set_test_status(sha, 'failure', '{} finding(s) for a person to confirm, not for the auto lane'.format(len(person)), SCAN_SIZE_CONTEXT)
    set_test_status(sha, state, description, 'tgma/scan')
    return {'state': state, 'description': description, 'findings': findings,
            'person_only': state == 'success' and len(person) > 0}


def get_changed_toolchain_file(worktree='', base=''):
    """The toolchain files (see toolchain_files.get_toolchain_file, from the main checkout's
    config) that the branch changes against origin/'base'. A changed submodule pin shows as
    the submodule folder alone: it counts for every toolchain file under it."""
    if not base:
        base = _base_branch()
    files = ps_compat.unique(toolchain_files.get_toolchain_file(kit.to_json(runner_state.CONFIG), worktree))
    if not files:
        return []
    diff = runner_native.invoke_git(['-c', 'core.quotepath=false', 'diff', '--name-only', '--no-renames', '--no-ext-diff',
                                     '--ignore-submodules=none', 'origin/{}...HEAD'.format(base)], work_dir=worktree).out
    changed = [line for line in re.split('\r?\n', diff or '') if line]
    return [path for path in changed
            if any(ps_compat.same_text(file, path) or file.lower().startswith(path.lower() + '/') for file in files)]


def get_pr_test_command():
    """The command of the runner's tgma/test on a PR: toolchain.testChanged (only the tests
    related to the change) when set, otherwise toolchain.test. The full suite runs with the
    playtester (invoke_full_suite)."""
    toolchain = runner_native.get_opt(runner_state.CONFIG, 'toolchain', None)
    command = ps_compat.trim(_text(toolchain, 'testChanged'))
    if not command:
        command = ps_compat.trim(_text(toolchain, 'test'))
    return command


def test_full_suite_command(command=''):
    """True when 'command' is the full suite (toolchain.test), whose duration health-metrics
    reads. A toolchain.testChanged run is partial: its duration is not recorded."""
    full = health_metrics.full_suite_command(runner_state.CONFIG)
    return bool(full) and ps_compat.same_text(command, full)


def record_test_duration(seconds, sha):
    """Keeps the duration of a passing run of the full suite in .tgma/state/test-duration.json,
    read by health-metrics. A failure here must not fail the run."""
    try:
        runner_status.write_utf8_file(os.path.join(runner_state.STATE_DIR, 'test-duration.json'), kit.to_json(
            {'command': health_metrics.full_suite_command(runner_state.CONFIG), 'seconds': seconds, 'sha': sha,
             'time': kit.utc_now().strftime('%Y-%m-%dT%H:%M:%SZ')}, None))
    except Exception:
        pass


def invoke_full_suite(worktree='', log_path=''):
    """Runs toolchain.build, when set, then toolchain.test in the test lane on the worktree,
    and records the duration of a passing test run (the build not counted). Returns how it
    ended, None when there is no toolchain.test or it could not run."""
    command = health_metrics.full_suite_command(runner_state.CONFIG)
    if not command:
        return None
    build = ps_compat.trim(_text(runner_native.get_opt(runner_state.CONFIG, 'toolchain', None), 'build'))
    lane = {}

    def body():
        if build:
            built = invoke_test_command(build, worktree, log_path, TEST_TIMEOUT_MINUTES)
            if built != {'timed_out': False, 'code': 0}:
                return built
        lane['watch'] = Stopwatch.start_new()
        return invoke_test_command(command, worktree, log_path, TEST_TIMEOUT_MINUTES)

    try:
        sha = runner_native.invoke_git(['rev-parse', 'HEAD'], work_dir=worktree).out.strip()
        run = use_test_lane(body=body, max_wait_minutes=2 * TEST_TIMEOUT_MINUTES)
    except Exception as error:
        runner_status.write_log('Warning: could not run the full test suite: {}'.format(error))
        return None
    if 'watch' not in lane:
        # A build that failed on its own (exit code): a verdict. One stopped at its time limit, or
        # that could not start, gives none.
        if run['timed_out'] or run['code'] == kit.NOT_FOUND:
            return 'was not run, toolchain.build failed'
        return BUILD_FAILED.format(run['code'])
    seconds = round(lane['watch'].seconds)
    if run['timed_out']:
        return 'timed out after {} min'.format(TEST_TIMEOUT_MINUTES)
    if run['code'] != 0:
        return 'failed (exit code {}) after {}s'.format(run['code'], seconds)
    record_test_duration(seconds, sha)
    return 'passed in {}s'.format(seconds)


def _format_load(load):
    """'{0:0.0}' of .NET: one decimal, a half rounded away from zero."""
    return str(decimal.Decimal(repr(float(load))).quantize(decimal.Decimal('0.1'), rounding=decimal.ROUND_HALF_UP))


SCAFFOLD_WAIT = 'Waiting for the project scaffold before building or testing'


def missing_scaffold(build, worktree):
    """Only infer missing inputs for known root-level build commands."""
    if not worktree or not build.strip() or not os.path.isdir(worktree):
        return False
    try:
        words = toolchain_line.split(build)
    except kit.KitError:
        return False  # Let the normal command validation report it.
    program = os.path.basename(words[0]).lower()
    if program in ('python', 'python3', 'node', 'sh', 'bash') and len(words) > 1:
        script = words[1]
        if not script.startswith('-') and script.endswith(('.py', '.js', '.mjs', '.sh')):
            return not os.path.exists(os.path.join(worktree, script))
    manifests = {'npm': 'package.json', 'pnpm': 'package.json', 'yarn': 'package.json',
                 'cargo': 'Cargo.toml', 'godot': 'project.godot', 'godot4': 'project.godot'}
    if program not in manifests or re.search(r'--(?:path|prefix|cwd|manifest-path|dir)\b| -C ', build):
        return False
    return not os.path.exists(os.path.join(worktree, manifests[program]))


def invoke_test_check(number=0, worktree='', log_base='', role='implementer', base='', issue=None, accept_pr=0,
                      toolchain_confirmed=False, pr=0, read_body=None):
    """Runs the PR test command (get_pr_test_command) on the committed state of the worktree
    and posts the result as the tgma/test commit status of HEAD, which must already be pushed.
    The command comes from the main checkout's config, not from the branch. Returns None if
    there is no command.
    issue: given when 'number' is a PR: its issue, which keeps the failure signature for the
    review step (0: none).
    accept_pr: the PR that loses merge:when-green before a pass on a timeout rerun turns
    success.
    toolchain_confirmed: the human confirmed the toolchain files the branch changes
    (runner_merge.test_toolchain_confirmed), so the tests run with them.
    read_body: given for a ticket PR, returns its description, whose number is 'pr' (0 before it
    exists). Tests or a build that fail while its declared generator did not run yet give
    generated_assets.PENDING_STATUS, not a failure."""
    command = get_pr_test_command()
    if not command:
        # No number: the same line is logged once, not per PR per pass.
        runner_status.write_skip_log('no-toolchain-test', 'Warning: no toolchain.test in .tgma/config.json, so no PR gets a tgma/test status.')
        return None
    timeout = TEST_TIMEOUT_MINUTES
    merge_test = ps_compat.same_text(role, 'merge')
    status_role = runner_status.get_merge_status_role() if merge_test else role
    activity_prefix = 'Merge: ' if merge_test else ''
    build = ps_compat.trim(_text(runner_native.get_opt(runner_state.CONFIG, 'toolchain', None), 'build'))
    sha = runner_native.invoke_git(['rev-parse', 'HEAD'], work_dir=worktree).out.strip()
    if missing_scaffold(build or command, worktree) and missing_scaffold(build or command, runner_state.PROJECT_DIR):
        runner_status.write_skip_log('scaffold-{}'.format(number), '#{}: {}'.format(number, SCAFFOLD_WAIT))
        set_test_status(sha, 'pending', SCAFFOLD_WAIT)
        return dict(sha=sha, state='pending', description=SCAFFOLD_WAIT, output='', signature='',
                    scan=None, worktree=worktree, passed_on_rerun=False)
    runner_status.set_agent_status(status_role, 'working', activity_prefix + 'Testing #{}'.format(number))
    # Pending first: nothing merges while the tests run.
    set_test_status(sha, 'pending', 'The tgma runner is running the tests')

    state = 'failure'
    description = ''
    output = ''
    signature = ''
    passed_on_rerun = False
    # The tests or the build ended with an exit code that is a failure (no timeout).
    failed_run = False
    log_path = log_base + '.test.log'
    try:
        dirty = runner_native.invoke_git(['status', '--porcelain'], work_dir=worktree).out
        changed_toolchain = [] if dirty or toolchain_confirmed else get_changed_toolchain_file(worktree, base)
        if dirty:
            description = 'Not tested: the worktree has uncommitted files'
        elif changed_toolchain:
            # The branch could run its own code through the test command: a human must look first.
            runner_status.write_log('Issue #{}: not running toolchain.test, the branch changes toolchain file(s): {}.'.format(
                number, ', '.join(changed_toolchain)))
            # 140 characters at most: a long list of names is cut, never the words around it.
            names = re.sub('["\r\n]', '', ', '.join(changed_toolchain))
            room = 140 - len(block_triage.TOOLCHAIN_STATUS.format(''))
            if len(names) > room:
                names = names[:room - 3] + '...'
            description = block_triage.TOOLCHAIN_STATUS.format(names)
        else:
            load_wait = MERGE_LOAD_WAIT if merge_test else Stopwatch()
            attempt = 1
            while True:
                # One test command at a time in the test lane; the timeout and the duration
                # count from the moment the lock is held.
                lane = {'watch': None}
                run = None

                def on_wait():
                    runner_status.set_agent_status(status_role, 'working', activity_prefix + 'Waiting to test #{}'.format(number))

                def on_start():
                    runner_status.set_agent_status(status_role, 'working', activity_prefix + 'Testing #{}'.format(number))
                    lane['watch'] = Stopwatch.start_new()

                def run_pr():
                    if build:
                        built = invoke_test_command(build, worktree, log_path, timeout)
                        if built != {'timed_out': False, 'code': 0}:
                            return dict(built, build=True)
                        # The duration of the tests does not count the build.
                        lane['watch'] = Stopwatch.start_new()
                    return invoke_test_command(command, worktree, log_path, timeout)

                try:
                    run = use_test_lane(body=run_pr, on_wait=on_wait, on_start=on_start, max_wait_minutes=2 * timeout)
                except Exception as error:
                    # A rerun that cannot run ('Test lane busy') is one more sign of the load.
                    if attempt == 1:
                        raise
                    runner_status.write_log('Issue #{}: the rerun could not run: {}'.format(number, error))
                if run:
                    seconds = round(lane['watch'].seconds)
                    if run.get('build'):
                        description = ('Build timed out after {} min'.format(timeout) if run['timed_out']
                                       else 'Build failed (exit code {}) after {}s'.format(run['code'], seconds))
                        output = get_log_tail(log_path)
                        signature = get_failure_signature(get_log_tail(log_path, 5000, 200000), description)
                        failed_run = not run['timed_out']
                        break
                    if run['timed_out']:
                        description = 'Tests timed out after {} min'.format(timeout)
                    elif run['code'] != 0:
                        description = 'Tests failed (exit code {}) after {}s'.format(run['code'], seconds)
                    else:
                        state = 'success'
                        description = 'Tests passed in {}s'.format(seconds)
                        passed_on_rerun = attempt > 1
                        if passed_on_rerun:
                            description += ', only on a timeout rerun: not auto merged'
                        if test_full_suite_command(command):
                            record_test_duration(seconds, sha)
                        output = ''
                        signature = ''
                        break
                    output = get_log_tail(log_path)
                    # The whole log: a failure cut off its start must not be rerun to green.
                    full = get_log_tail(log_path, _INT_MAX, _INT_MAX)
                    signature = get_failure_signature(get_log_tail(log_path, 5000, 200000), description)
                    # A run killed at its time limit may be a hang of the branch: not retried.
                    if run['timed_out'] or not test_timeout_only_failure(full):
                        failed_run = not run['timed_out']
                        break
                load = get_machine_load()
                shown_load = 'load unknown' if load is None else 'load {} on {} CPUs'.format(_format_load(load), _processor_count())
                if attempt > TEST_TIMEOUT_RETRIES:
                    description = 'Tests time out under machine load ({}), after {} runs'.format(shown_load, attempt)
                    signature = 'load-timeout: ' + description
                    break
                runner_status.write_log('Issue #{}: only test timeouts ({}): rerun {} of {} once the load is lower.'.format(
                    number, shown_load, attempt, TEST_TIMEOUT_RETRIES))
                runner_status.set_agent_status(status_role, 'working', activity_prefix + 'Waiting for a lower load to retest #{}'.format(number))
                wait_lower_load(load_wait)
                attempt += 1
    except Exception as error:
        if _starts(str(error), 'Test lane busy for'):
            # No test ran, so no verdict: pending, no failure signature. invoke_pr_check_step tests the head again.
            state = 'pending'
            description = '{}, tested again later'.format(error)
        else:
            description = 'The runner could not run the tests'
        output = str(error)
    if failed_run and read_body:
        try:
            if generated_assets.test_pending(runner_state.PROJECT_DIR, pr, sha, read_body(), kit.to_json(runner_state.CONFIG)):
                runner_status.write_log('Issue #{}: {}, but its declared generator did not run yet.'.format(number, description))
                state, description, signature = 'pending', generated_assets.PENDING_STATUS, ''
        except Exception as error:
            runner_status.write_log('Warning: could not read the declared generator of #{}: {}'.format(number, error))
    if issue is None:
        issue = number
    if state == 'failure' and issue:
        if not signature:
            signature = get_failure_signature(output, description)
        # Read by invoke_test_failure_step. A failure here must not fail the check.
        try:
            failures = read_test_failures()
            entry = failures.get(str(issue)) or _new_failure_entry()
            entry['checkHead'] = sha
            entry['checkSignature'] = signature
            failures[str(issue)] = entry
            save_test_failures(failures)
        except Exception as error:
            runner_status.write_log('Warning: could not save the failure signature of #{}: {}'.format(issue, error))
    # The scan is posted before the final tgma/test status: while that one is pending, nothing merges.
    scan = None
    try:
        scan = invoke_scan_check(number, worktree, base, sha)
    except Exception as error:
        runner_status.write_log('Warning: could not post tgma/scan for #{}: {}'.format(number, error))
        # Never green, nor given to the final review, without the scan statuses.
        if state == 'success' or description == generated_assets.PENDING_STATUS:
            state = 'pending'
            description = SCAN_NOT_POSTED
    runner_status.write_log('Issue #{}: tgma/test {} on {}. {}.'.format(number, state, sha, description))
    # An intermittent hang of the branch can pass a rerun: a person decides. Labelled before the
    # success status, so the auto lane never sees one without the other.
    if passed_on_rerun and issue:
        runner_merge.require_presentation(issue)
    if passed_on_rerun and accept_pr and not runner_update.remove_accept_after_rerun(accept_pr, sha):
        state = 'pending'
        description = ACCEPT_HELD_DESCRIPTION
    set_test_status(sha, state, description)
    return {'sha': sha, 'state': state, 'description': description, 'output': output, 'signature': signature,
            'scan': scan, 'worktree': worktree, 'passed_on_rerun': passed_on_rerun}


def format_scan_text(text='', max=0, worktree=''):
    """Text of a PR diff (a file name, a reason) for a code span of a comment: one line, no
    backtick, no '@', capped, without the local path of the PC."""
    text = ps_compat.to_text(text)
    if worktree:
        text = text.replace(worktree, '<worktree>')
    text = ps_compat.trim(_SCAN_SPACES.sub(' ', text).replace('`', "'").replace('@', ''))
    if len(text) > max:
        text = text[:max - 3] + '...'
    return text


def format_scan_finding(finding=None, worktree=''):
    """A finding as a comment line (rule, file, line, reason)."""
    return '- `{}` `{}:{}`: `{}`'.format(
        format_scan_text(runner_native.get_opt(finding, 'Rule', ''), 40, worktree),
        format_scan_text(runner_native.get_opt(finding, 'File', ''), 200, worktree),
        ps_compat.to_int(runner_native.get_opt(finding, 'Line', 0)),
        format_scan_text(runner_native.get_opt(finding, 'Reason', ''), 200, worktree))


def add_test_failure_comment(pr='', check=None):
    """'pr' is a PR number or URL. Does nothing unless a check failed."""
    if not check:
        return
    pr = str(pr)
    scan = check.get('scan')
    if scan and (ps_compat.same_text(scan.get('state'), 'failure') or scan.get('person_only')):
        most = 50
        # Every deleted test is listed, as the human confirms each by name; the cap is for the rest.
        findings = _list(scan.get('findings'))
        deleted = [finding for finding in findings if ps_compat.same_text(_text(finding, 'Rule'), 'deleted-test')]
        others = [finding for finding in findings if not ps_compat.same_text(_text(finding, 'Rule'), 'deleted-test')]
        lines = [format_scan_finding(finding, check.get('worktree') or '') for finding in deleted + others[:most]]
        if len(others) > most:
            lines.append('- ... and {} more.'.format(len(others) - most))
        if ps_compat.same_text(scan.get('state'), 'failure'):
            intro = ('`tgma/scan` failed on commit {}. {}. The next run must fix each one, except large-diff, large-file and'
                     ' deleted-test: a person decides those').format(check.get('sha'), scan.get('description'))
        else:
            intro = '`tgma/scan` found only findings that a person decides on commit {}. They keep the PR out of the auto lane'.format(
                check.get('sha'))
        body = 'tgma runner: {}:\n\n'.format(intro) + '\n'.join(lines)
        if deleted:
            body += ('\n\nTo the human: Confirm that the ticket asks for each `deleted-test` file above to be deleted or moved.'
                     ' If it does, accept the PR in `/tgma:present`, which asks you to confirm these files for this commit;'
                     ' if not, send it back with feedback.')
        file = os.path.join(runner_state.STATE_DIR, 'scan-comment-{}.md'.format(os.getpid()))
        runner_status.write_utf8_file(file, body)
        runner_native.invoke_gh(['pr', 'comment', pr, '--body-file', file])
        _remove_file(file)
    if check.get('description') == generated_assets.PENDING_STATUS:
        body = ('tgma runner: `tgma/test` on commit {}: {}. The tests or the build fail, but the declared generator did not run '
                'yet: the runner runs it after **Accept**, then tests the PR again.').format(check.get('sha'), check.get('description'))
    elif ps_compat.same_text(check.get('state'), 'failure'):
        body = 'tgma runner: `tgma/test` failed on commit {}. {}.'.format(check.get('sha'), check.get('description'))
    else:
        return
    if check.get('output'):
        # The output comes from the branch's test code: redacted, and the fence outgrows its backtick runs.
        output = redact.protect_log_text(ps_compat.to_text(check.get('output')), [ps_compat.to_text(check.get('worktree'))])
        fence = redact.get_safe_fence(output)
        body += '\n\nLast lines of the output:\n\n{0}text\n{1}\n{0}'.format(fence, output)
    # One file per process: two lanes can comment at the same moment.
    file = os.path.join(runner_state.STATE_DIR, 'test-comment-{}.md'.format(os.getpid()))
    runner_status.write_utf8_file(file, body)
    # Informative only: the tgma/test status holds the result, so a failed post never blocks.
    try:
        runner_native.invoke_gh(['pr', 'comment', pr, '--body-file', file])
    except Exception as error:
        runner_status.write_log('Warning: could not post the tgma/test failure comment on {}: {}'.format(pr, error))
    _remove_file(file)


# ---------------------------------------------------------------- tgma/test on every PR

def read_pr_body(pr=0):
    return _text(runner_native.invoke_gh_json(['pr', 'view', str(pr), '--json', 'body']), 'body')


def split_assets_pending(rollup=None, sha=''):
    """generated_assets.split_pending for the head 'sha'. A failed read only warns: its tgma/test
    then counts as a test in progress."""
    try:
        return generated_assets.split_pending(
            rollup, lambda: runner_native.invoke_gh_list('repos/{owner}/{repo}/commits/' + sha + '/statuses'))
    except Exception as error:
        runner_status.write_log('Warning: could not read the statuses of {}: {}'.format(sha, error))
        return _list(rollup), False


def test_accept_held(statuses=None):
    """'statuses': the tgma/test statuses of a head, newest first as GitHub lists them."""
    newest = (_list(statuses) or [None])[0]
    return bool(newest and _text(newest, 'description') == ACCEPT_HELD_DESCRIPTION)


def test_lane_busy(statuses=None):
    """True when the newest tgma/test status of a head says the lane was busy: no test ran, so
    the head is tested again (get_untested_pr)."""
    newest = (_list(statuses) or [None])[0]
    return bool(newest and _starts(_text(newest, 'description'), 'Test lane busy'))


def get_untested_pr(base='', owed_only=False, only=None):
    """The open PRs into 'base' that the check covers and that have no tgma/test status on
    their head yet, plus those into 'base' or proto/* whose status was left at
    SCAN_NOT_POSTED or at generated_assets.PENDING_STATUS while no generator is pending any more
    (it ran and changed nothing, or its declaration went) (retry), or at
    ACCEPT_HELD_DESCRIPTION (accept_held): same repository (not a
    fork), author is the account gh runs as (as in the self update gate). The self update
    needs a green tgma/test on the newest merge, whatever its branch. A PR into either whose status
    is the toolchain marker is taken too once the human confirmed its toolchain files
    (runner_merge.test_toolchain_confirmed). A failed status read of one PR only warns and
    skips that PR. With 'owed_only', only the heads whose status says a test is still owed
    (those, and a busy lane), and those whose statuses cannot be read.
    Returns a list of {'number', 'branch', 'base', 'sha', 'retry', 'accept_held'}."""
    found = []
    me = runner_native.invoke_gh(['api', 'user', '--jq', '.login']).out.strip()
    if not me:
        runner_status.write_log('Warning: could not resolve the gh account: no PR is checked.')
        return found
    res = runner_native.invoke_gh(['api', '--paginate', 'repos/{owner}/{repo}/pulls?state=open&per_page=100', '--jq', '.[] | @json'])
    for line in re.split('\r?\n', res.out or ''):
        if not line:
            continue
        pr = ps_compat.parse_json(line)
        pr_base = runner_native.get_opt(pr, 'base', None)
        pr_head = runner_native.get_opt(pr, 'head', None)
        into = _text(pr_base, 'ref', base)
        if not ps_compat.same_text(into, base) and not _starts(into, 'proto/'):
            continue
        if not ps_compat.same_text(_text(runner_native.get_opt(pr, 'user', None), 'login'), me):
            continue
        head_repo = _text(runner_native.get_opt(pr_head, 'repo', None), 'full_name')
        if not head_repo or not ps_compat.same_text(head_repo, _text(runner_native.get_opt(pr_base, 'repo', None), 'full_name')):
            continue
        sha = _text(pr_head, 'sha')
        number = runner_native.get_opt(pr, 'number', None)
        branch = _text(pr_head, 'ref')
        if only is not None and str(number) != str(only):
            continue
        try:
            tested = [status for status in runner_native.invoke_gh_list('repos/{owner}/{repo}/commits/' + sha + '/statuses')
                      if kit.is_check(_text(status, 'context'), 'test')]
        except Exception as error:
            runner_status.write_log('Warning: could not read the statuses of PR #{}: {}'.format(number, error))
            # Unknown: a caller that asks what is still owed must not read it as nothing.
            if not owed_only:
                continue
            tested = None
        # The newest status comes first.
        retry = bool(tested) and ps_compat.same_text(_text(tested[0], 'description'), SCAN_NOT_POSTED)
        # A completed drain has no running test worker. Recover an interrupted test.
        if only is not None and runner_state.DRAIN_ACCEPT and tested:
            retry = retry or _text(tested[0], 'description') == 'The tgma runner is running the tests'
        scaffold = bool(tested) and _text(tested[0], 'description') == SCAFFOLD_WAIT
        session = branch and not runner_merge.get_issue_number_from_branch(branch)
        if scaffold or (session and into == base):
            eligible = (kit.updatable_branch(branch, into) and not pr.get('draft') and
                        not ps_compat.has_text(ps_compat.label_names(pr), block_triage.NEEDS_HUMAN_LABEL))
            if eligible and not owed_only and not runner_state.DRY_RUN and not runner_status.test_paused():
                try:
                    behind = runner_native.invoke_gh(['api', 'repos/{{owner}}/{{repo}}/compare/{}...{}'.format(into, sha),
                                                      '--jq', '.behind_by']).out.strip()
                    if int(behind) > 0:
                        runner_native.invoke_git(['fetch', 'origin', '--prune'])
                        if runner_native.invoke_git(['rev-parse', 'origin/' + branch]).out.strip() == sha:
                            runner_update.update_review_pr(dict(number=number, headRefName=branch, headRefOid=sha), into)
                        continue
                except Exception as error:
                    runner_status.write_log('Could not refresh PR #{}: {}'.format(number, error))
                    continue
            # Never rerun the old head. A successful update tests the new head itself.
            if scaffold:
                continue
        held = test_accept_held(tested)
        if generated_assets.test_pending_status(tested):
            try:
                retry = not generated_assets.test_pending(runner_state.PROJECT_DIR, number, sha, _text(pr, 'body'),
                                                          kit.to_json(runner_state.CONFIG))
            except Exception as error:
                runner_status.write_log('Warning: could not read the declared generator of PR #{}: {}'.format(number, error))
                continue
        try:
            confirmed = bool(tested) and bool(toolchain_files.get_marker_file(tested)) and \
                runner_merge.test_toolchain_confirmed(number, into, sha)
        except Exception as error:
            runner_status.write_log('Warning: could not check the confirmed toolchain of PR #{}: {}'.format(number, error))
            continue
        if tested is not None and not (retry or held or confirmed or test_lane_busy(tested)) and (
                owed_only or tested or not ps_compat.same_text(into, base)):
            continue
        found.append({'number': ps_compat.to_int(number), 'branch': _text(pr_head, 'ref'), 'base': into, 'sha': sha,
                      'retry': retry, 'accept_held': held})
    return found


def invoke_pr_check_step(only=None):
    """Posts tgma/test on the heads of the PRs that get none from a ticket lane: phase,
    prototype, design and hand-made branches, when the gh account opened them. This runs
    toolchain.install and toolchain.test on the head before any review. The result is only a
    status: nothing is merged or sent back because of it. Only two cases do more: a pass on a
    timeout rerun (merge:present for a ticket PR, and runner_update.remove_accept_after_rerun,
    tried again here for a head it failed on), and a retry of SCAN_NOT_POSTED, which posts
    the comment its first run could not. A PR that changes a toolchain file is tested only
    once the human confirmed it (runner_merge.test_toolchain_confirmed): its result is
    commented, and the merge step or the auto lane reads it."""
    if runner_state.DRY_RUN:
        return
    if not get_pr_test_command():
        return
    base = _base_branch()
    prs = get_untested_pr(base, only=only) if only is not None else get_untested_pr(base)
    if not prs:
        return
    runner_native.invoke_git(['fetch', 'origin', '--prune'])
    for pr in prs:
        if runner_status.test_paused():
            break
        worktree = os.path.join(runner_state.WORKTREES_ROOT, 'check-{}'.format(pr['number']))
        try:
            if pr['accept_held']:
                # The tests passed already: only the removal is left.
                if runner_update.remove_accept_after_rerun(pr['number'], pr['sha']):
                    # Never green without the scan statuses: a head without tgma/scan is tested again.
                    statuses = runner_native.invoke_gh_list('repos/{owner}/{repo}/commits/' + pr['sha'] + '/statuses')
                    if any(kit.is_check(_text(status, 'context'), 'scan') for status in statuses):
                        set_test_status(pr['sha'], 'success', 'Tests passed, only on a timeout rerun: not auto merged')
                    else:
                        set_test_status(pr['sha'], 'pending', SCAN_NOT_POSTED)
                continue
            os.makedirs(runner_state.WORKTREES_ROOT, exist_ok=True)
            runner_ticket_setup.remove_worktree(worktree)
            # Before any install: a PR that changes a toolchain file is left to a human.
            # Only read for this check: no submodules.
            runner_native.invoke_git(['worktree', 'add', '--detach', worktree, pr['sha']])
            changed_toolchain = get_changed_toolchain_file(worktree, pr['base'])
            runner_ticket_setup.remove_worktree(worktree)
            confirmed = bool(changed_toolchain) and runner_merge.test_toolchain_confirmed(pr['number'], pr['base'], pr['sha'])
            if changed_toolchain and not confirmed:
                runner_status.write_log(
                    'Warning: PR #{} changes toolchain file(s) ({}): neither toolchain.install nor toolchain.test runs, no tgma/test status.'.format(
                        pr['number'], ', '.join(changed_toolchain)))
                continue
            log_base = os.path.join(runner_state.LOG_DIR, '{}-pr-{}-check'.format(
                kit.utc_now().astimezone().strftime('%Y%m%d-%H%M%S'), pr['number']))
            # A confirmed head installs with its own toolchain, not with the base branch's.
            if not runner_ticket_setup.new_ticket_worktree(worktree, '', pr['base'], pr['sha'], log_base,
                                                           install_on_start=confirmed):
                runner_status.write_log('Warning: toolchain.install failed for PR #{}. Log: {}.install.log'.format(pr['number'], log_base))
            # A retry tests the same head: it was reported then.
            if not pr['retry']:
                runner_update.add_submodule_comment(pr['number'], worktree)
            issue = runner_merge.get_issue_number_from_branch(pr['branch'])
            # The runner runs the generator of a ticket PR only.
            check = invoke_test_check(pr['number'], worktree, log_base, 'merge', pr['base'], issue=issue, accept_pr=pr['number'],
                                      toolchain_confirmed=confirmed, pr=pr['number'],
                                      read_body=(lambda number=pr['number']: read_pr_body(number)) if issue else None)
            if pr['retry'] or confirmed:
                add_test_failure_comment(str(pr['number']), check)
        except Exception as error:
            runner_status.write_log('Warning: could not test PR #{}: {}'.format(pr['number'], error))
        finally:
            runner_ticket_setup.remove_worktree(worktree)
    runner_status.set_merge_status('idle', 'Looking for a ticket or final review')


# ---------------------------------------------------------------- failing tgma/test in review

def _new_failure_entry():
    return {'iterations': 0, 'head': '', 'at': '', 'signature': '', 'checkHead': '', 'checkSignature': ''}


def read_test_failures():
    """.tgma/state/test-failures.json: per issue, the iterations already sent back in a row,
    the last failed head handled, when, and its failure signature; checkHead and
    checkSignature are the signature of the head invoke_test_check tested last; heldBy, only
    on a PR held because the base branch is red, is the red-base issue. Returns a dict
    keyed by issue number (as text)."""
    result = {}
    path = os.path.join(runner_state.STATE_DIR, 'test-failures.json')
    if not os.path.exists(path):
        return result
    try:
        doc = ps_compat.parse_json(ps_compat.read_all_text(path))
        for name, value in (doc.items() if isinstance(doc, dict) else ()):
            result[name] = {
                'iterations': ps_compat.to_int(runner_native.get_opt(value, 'iterations', 0)),
                'head': _text(value, 'head'), 'at': runner_native.get_opt(value, 'at', ''),
                'signature': _text(value, 'signature'), 'checkHead': _text(value, 'checkHead'),
                'checkSignature': _text(value, 'checkSignature')}
            held_by = ps_compat.to_int(runner_native.get_opt(value, 'heldBy', 0))
            if held_by:
                result[name]['heldBy'] = held_by
    except Exception as error:
        runner_status.write_log('Warning: could not read test-failures.json, starting over: {}'.format(error))
    return result


def save_test_failures(failures=None):
    runner_status.write_atomic_file(os.path.join(runner_state.STATE_DIR, 'test-failures.json'), kit.to_json(failures or {}))


def convert_to_failure_time(value=None):
    """A date of a JSON document, as an aware moment."""
    if hasattr(value, 'astimezone'):
        return value.astimezone()
    moment = kit.parse_time(ps_compat.to_text(value))
    if moment is None:
        raise ValueError("String '{}' was not recognized as a valid DateTime.".format(ps_compat.to_text(value)))
    return moment


def test_human_feedback_since(pr=0, since=None):
    """True if a trusted human wrote on the PR (comment or review with text) after 'since'.
    The runner's own comments start with 'tgma runner:'."""
    if not since:
        return False
    after = convert_to_failure_time(since)
    items = (_list(runner_native.invoke_gh_list('repos/{{owner}}/{{repo}}/issues/{}/comments'.format(pr)))
             + _list(runner_native.invoke_gh_list('repos/{{owner}}/{{repo}}/pulls/{}/reviews'.format(pr)))
             + _list(runner_native.invoke_gh_list('repos/{{owner}}/{{repo}}/pulls/{}/comments'.format(pr))))
    for item in items:
        if not item or not runner_queue.test_trusted_author(item):
            continue
        body = ps_compat.trim(_text(item, 'body'))
        if not body or kit.starts_with_marker(body, 'tgma runner:'):
            continue
        date = runner_native.get_opt(item, 'created_at', runner_native.get_opt(item, 'submitted_at', ''))
        if date and convert_to_failure_time(date) > after:
            return True
    return False


# The state of the base branch's own test run, for its last tested commit: 'sha', 'state'
# (green, red, or unknown when the run gave no verdict), and for a red one 'signature',
# 'output' (redacted) and 'issue' (the red-base issue, 0 while it could not be filed).
BASE_TEST_FILE = 'base-test.json'


def read_base_test():
    """.tgma/state/base-test.json, or {} without a readable one."""
    record = kit.read_json(os.path.join(runner_state.STATE_DIR, BASE_TEST_FILE))
    return record if isinstance(record, dict) else {}


def _save_base_test(record):
    runner_status.write_atomic_file(os.path.join(runner_state.STATE_DIR, BASE_TEST_FILE), kit.to_json(record))


def _base_red_key():
    """The cause key of the one red-base issue: the one block_triage gives to an agent that
    reports a red base branch."""
    return block_triage.get_block_cause_key('runner', 'base branch red')


def _run_base_test(base, sha):
    """Runs the full suite on commit 'sha' of the base branch, in a temporary worktree. Returns
    the new record. A run that fails is run once more, and only two failures in a row are red:
    a run that could not run, was stopped at its time limit or failed on test timeouts alone
    gives no verdict, and is not tried again."""
    record = {'sha': sha, 'state': 'unknown'}
    if not health_metrics.full_suite_command(runner_state.CONFIG):
        return record
    runner_status.set_merge_status('working', 'Testing {}'.format(base))
    log_base = os.path.join(runner_state.LOG_DIR, '{}-base-check'.format(kit.utc_now().astimezone().strftime('%Y%m%d-%H%M%S')))
    log_path = log_base + '.test.log'
    worktree = os.path.join(runner_state.WORKTREES_ROOT, 'check-base')
    outcome = None
    first = ''
    try:
        os.makedirs(runner_state.WORKTREES_ROOT, exist_ok=True)
        runner_ticket_setup.remove_worktree(worktree)
        if runner_ticket_setup.new_ticket_worktree(worktree, '', base, sha, log_base):
            build = _text(runner_native.get_opt(runner_state.CONFIG, 'toolchain', None), 'build')
            if missing_scaffold(build or get_pr_test_command(), worktree):
                runner_status.write_skip_log('base-scaffold', SCAFFOLD_WAIT)
                return dict(record, state='scaffold')
            outcome = invoke_full_suite(worktree, log_path)
            if _starts(outcome, 'build failed') or (
                    _starts(outcome, 'failed') and not test_timeout_only_failure(get_log_tail(log_path, _INT_MAX, _INT_MAX))):
                # A flaky test must not stop every merge. The log of the first run is kept.
                first, outcome = outcome, None
                log_path = log_base + '-rerun.test.log'
                outcome = invoke_full_suite(worktree, log_path)
        else:
            outcome = 'was not run, toolchain.install failed'
    except Exception as error:
        runner_status.write_log('Warning: could not test {}: {}'.format(base, error))
    finally:
        runner_ticket_setup.remove_worktree(worktree)
    if _starts(outcome, 'passed'):
        record['state'] = 'green'
    elif _starts(outcome, 'failed') or _starts(outcome, 'build failed'):
        full = get_log_tail(log_path, _INT_MAX, _INT_MAX)
        build = _starts(outcome, 'build failed')
        if not build and test_timeout_only_failure(full):
            outcome = 'only had test timeouts'
        else:
            record.update(state='red', signature=get_failure_signature(full, outcome), issue=0,
                          output=redact.protect_log_text(get_log_tail(log_path), [worktree]))
            if build:
                record['build'] = True
    runner_status.write_log('{} ({}): its own test run {}{}. {}'.format(
        base, sha, 'first {}, then '.format(first) if first else '', outcome or 'could not run',
        {'green': 'Base green.', 'red': 'Base red: no PR merges into it until it is fixed.'}.get(record['state'], 'No verdict.')))
    return record


def _file_base_red(base, record):
    """Sets record['issue'] to the open red-base issue, or to a new one."""
    build = bool(record.get('build'))
    command = 'toolchain.build' if build else 'toolchain.test'
    if build:
        output = 'Last lines of the build output:\n{}'.format(record['output'])
    else:
        output = 'Failing tests:\n{}\n\nLast lines of the output:\n{}'.format(
            redact.protect_log_text(record['signature'][:1000]), record['output'])
    fence = redact.get_safe_fence(output)
    shown = '{0}text\n{1}\n{0}'.format(fence, output)
    issue = block_triage.find_cause_issue(_base_red_key(), 'type:bug')
    if issue:
        runner_native.add_issue_comment(issue, 'tgma runner: the own test run of `{}` fails on commit {}{}.\n\n{}'.format(
            base, record['sha'], ': its build (`toolchain.build`) fails, not its tests' if build else '', shown))
        # Filed from the report of a blocked agent: the runner has now seen the failure itself.
        if ps_compat.same_text(runner_queue.get_issue_status_label(issue), 'proposed'):
            runner_native.set_issue_status(issue, 'status:ready')
    else:
        title = block_triage.format_safe_reason('The base branch fails its build' if build else 'The base branch fails its tests: {}'.format(
            runner_ticket_setup.get_excerpt(record['signature'], 80)))
        issue = block_triage.new_issue_from_text(title, ['type:bug', 'priority:high', 'status:ready'], (
            'The base branch `{base}` (commit {sha}) fails its own test run: {cause}. Until it is fixed, the runner'
            ' merges no PR into it but the one of this issue, and holds the PRs that only fail the same tests: it does not send'
            ' them back and counts no iteration. They are tested again when the fixed base branch is merged into them. Closing'
            ' this issue without a fix makes the runner test the base branch again.\n\n{shown}\n\n'
            '## Acceptance criteria\n- [ ] `{command}` passes on `{base}`.\n\n<!-- {marker}: {key} -->').format(
                base=base, sha=record['sha'], shown=shown, command=command,
                cause='the build (`toolchain.build`), not the tests' if build else 'the tests (`toolchain.test`)', marker=block_triage.BLOCK_KEY_MARKER, key=_base_red_key()))
    record['issue'] = issue
    runner_status.write_log('{} is red, see #{}.'.format(base, issue))


def check_base():
    """The record of read_base_test for the current commit of the base branch, which is tested
    first when it has none, or when its red-base issue was closed without a new commit. A red
    base gets its issue. {} when the commit cannot be read. The merge worker runs this
    under the merge lock. A failure only warns."""
    record = read_base_test()
    if runner_state.DRY_RUN:
        return record
    base = _base_branch()
    try:
        runner_native.invoke_git(['fetch', '--quiet', 'origin', '--prune'], allow_fail=True)
        tip = runner_native.invoke_git(['rev-parse', 'origin/' + base], allow_fail=True)
        sha = tip.out.strip() if tip.code == 0 else ''
        if not sha:
            return {}
        issue = runner_native.get_opt(record, 'issue', 0)
        if record.get('sha') != sha or (issue and not block_triage.find_cause_issue(_base_red_key(), 'type:bug')):
            record = _run_base_test(base, sha)
            _save_base_test(record)
        if record.get('state') == 'red' and not record['issue']:
            _file_base_red(base, record)
            _save_base_test(record)
    except Exception as error:
        runner_status.write_log('Warning: could not check {}: {}'.format(base, error))
    return record


def test_merge_stopped(number=0, base=''):
    """True when the base branch is red and the PR of issue 'number' into 'base' must not
    merge: every PR into the base branch but the one of the red-base issue."""
    record = read_base_test()
    # Number 0 is a PR without an issue, and the record's issue is 0 while it could not be filed.
    fix = bool(number) and record.get('issue') == number
    return ps_compat.same_text(base, _base_branch()) and record.get('state') == 'red' and not fix


def get_only_test_signature(pr=None, failures=None):
    """The failure signature of the head of a PR into the base branch when tgma/test is its
    only failed check and the runner ran it, else ''. A timeout under load is no test failure."""
    rollup = _list(runner_native.get_opt(pr, 'statusCheckRollup', None))
    tests = _rollup(pr, ('test',))
    others = [item for item in rollup if item not in tests]
    entry = (failures or {}).get(str(runner_merge.get_issue_number_from_branch(_text(pr, 'headRefName'))))
    if (not ps_compat.same_text(_text(pr, 'baseRefName'), _base_branch())
            or not tests or _text(tests[-1], 'state').upper() not in ('FAILURE', 'ERROR') or gh_lib.checks_state(others) == 'failed'
            or not entry or not ps_compat.same_text(entry['checkHead'], _text(pr, 'headRefOid')) or _starts(entry['checkSignature'], 'load-timeout: ')):
        return ''
    return entry['checkSignature']


def _list_ticket_prs():
    """The open PRs of this repository, with what get_only_test_signature and test_base_red read."""
    prs = _list(runner_native.invoke_gh_json([
        'pr', 'list', '--state', 'open', '--limit', kit.GH_LIST_LIMIT, '--json',
        'number,headRefName,headRefOid,baseRefName,isCrossRepository,statusCheckRollup']))
    return [pr for pr in prs if pr and not runner_native.get_opt(pr, 'isCrossRepository', False)]


def test_from_base(number=0, signature='', record=None, prs=None, failures=None):
    """True when every test that fails in 'signature' also fails in the red base of 'record'.
    When the names of the tests cannot be read, the same output, or the same signature on two
    PRs that hold that base, tells it ('prs': the open PRs, listed here when not given). Never
    for the PR of the red-base issue."""
    if not signature or runner_native.get_opt(record, 'state', '') != 'red' or record['issue'] == number:
        return False
    if signature == record['signature']:
        return True
    prefix = 'tests: '
    if signature.startswith(prefix) and record['signature'].startswith(prefix):
        return set(signature[len(prefix):].split('; ')) <= set(record['signature'][len(prefix):].split('; '))
    return test_base_red(signature, _list_ticket_prs() if prs is None else prs, failures)


def hold_base_failure(pr=0, number=0, head='', record=None):
    """Links the red-base issue on a PR that fails because of the base branch, once per head.
    Nothing else changes: the PR stays where it is."""
    issue = record['issue']
    if not issue:
        return
    marker = '<!-- tgma:base-red {} {} -->'.format(issue, head)
    if any(runner_queue.test_trusted_author(comment) and kit.has_marker(_text(comment, 'body'), marker)
           for comment in _list(runner_native.invoke_gh_list('repos/{{owner}}/{{repo}}/issues/{}/comments'.format(pr))) if comment):
        return
    runner_update.add_pr_comment(pr, (
        'tgma runner: `tgma/test` failed on the head {} of this PR, but the same tests fail on `{}`: see #{}. The PR stays as it is'
        ' and no iteration is counted. It is tested again when the fixed base branch is merged into it.\n\n{}').format(
            head, _base_branch(), issue, marker))
    runner_status.write_log('Issue #{}: tgma/test failure on PR #{} comes from the base branch, held, see #{}.'.format(number, pr, issue))


def get_base_red_holds(open_numbers=None):
    """For the pick of a ticket: the open red-base issue (0 without one), and the issues whose
    PR only fails tests that fail on the red base. Reads the last record, tests nothing."""
    record = read_base_test()
    issue = runner_native.get_opt(record, 'issue', 0)
    if record.get('state') != 'red' or not issue or issue not in (open_numbers or ()):
        return 0, []
    prs = _list_ticket_prs()
    failures = read_test_failures()
    held = []
    for pr in prs:
        number = runner_merge.get_issue_number_from_branch(_text(pr, 'headRefName'))
        if number and test_from_base(number, get_only_test_signature(pr, failures), record, prs, failures):
            held.append(number)
    return issue, held


def test_base_red(signature='', prs=None, failures=None):
    """True when at least two open PRs fail tgma/test with 'signature' on heads that hold the
    current base branch: the failure then comes from the base branch, not from the diffs."""
    base = _base_branch()
    same = 0
    for pr in _list(prs):
        entry = (failures or {}).get(str(runner_merge.get_issue_number_from_branch(_text(pr, 'headRefName'))))
        head = _text(pr, 'headRefOid')
        if (not entry or runner_native.get_opt(pr, 'isCrossRepository', False) or not ps_compat.same_text(entry['checkHead'], head)
                or entry['checkSignature'] != signature):
            continue
        tests = [item for item in _list(runner_native.get_opt(pr, 'statusCheckRollup', None))
                 if item and kit.is_check(_text(item, 'context'), 'test')]
        if not tests or _text(tests[-1], 'state').upper() not in ('FAILURE', 'ERROR'):
            continue
        if runner_native.invoke_git(['merge-base', '--is-ancestor', 'origin/' + base, head], allow_fail=True).code == 0:
            same += 1
    return same >= 2


def _rollup(pr, checks):
    """The items of a PR's statusCheckRollup of one of these kit checks ('test', 'scan')."""
    return [item for item in _list(runner_native.get_opt(pr, 'statusCheckRollup', None))
            if item and any(kit.is_check(_text(item, 'context'), check) for check in checks)]


def invoke_test_failure_step():
    """The open PRs of status:in-review issues whose head has a failed tgma/test status go
    back to status:ready, so that the implementer iterates on the failure, at most
    TEST_FAILURE_MAX_ITERATIONS heads in a row; the next failed head gets needs:human. A
    green tgma/test or new feedback of a trusted human resets the count. A pending or missing
    status does nothing, and a head with a blocking security verdict stays in review. A
    failure only warns: False then, since a PR may still have to go back."""
    try:
        prs = _list(runner_native.invoke_gh_json([
            'pr', 'list', '--state', 'open', '--limit', kit.GH_LIST_LIMIT, '--json',
            'number,headRefName,headRefOid,baseRefName,isDraft,isCrossRepository,labels,statusCheckRollup']))
        prs = [pr for pr in prs if pr and _rollup(pr, ('test', 'scan'))]
        if not prs:
            return True
        issues = _list(runner_native.invoke_gh_json([
            'issue', 'list', '--state', 'open', '--label', 'status:in-review', '--limit', kit.GH_LIST_LIMIT, '--json', 'number,labels']))
    except Exception as error:
        runner_status.write_log('Warning: could not list the PRs in review for failed tests: {}'.format(error))
        return False
    failures = read_test_failures()
    changed = False
    handled = True
    released = []
    for pr in prs:
        if not pr:
            continue
        number = runner_merge.get_issue_number_from_branch(_text(pr, 'headRefName'))
        if number <= 0 or runner_native.get_opt(pr, 'isDraft', False) or runner_native.get_opt(pr, 'isCrossRepository', False):
            continue
        issue = next((item for item in issues if item and ps_compat.to_int(runner_native.get_opt(item, 'number', 0)) == number), None)
        if not issue:
            continue
        labels = [label.lower() for label in ps_compat.label_names(issue) + ps_compat.label_names(pr)]
        # A PR the human accepted is left to the merge step, which sends it back on a failure.
        if (block_triage.NEEDS_HUMAN_LABEL.lower() in labels or cross_review.CROSS_REVIEW_LABEL.lower() in labels
                or 'merge:when-green' in labels):
            continue
        # The latest status of each runner check: a failing one sends the PR back, all green resets.
        latest = [items[-1] for items in (_rollup(pr, (check,)) for check in ('test', 'scan')) if items]
        if not latest:
            continue
        key = str(number)
        pr_number = runner_native.get_opt(pr, 'number', None)
        head = _text(pr, 'headRefOid')
        try:
            # The toolchain marker sends nothing back: no test ran, and no iteration can change that.
            # invoke_pr_check_step tests the PR once the human accepted it; until then it waits in review.
            marked = bool(any(toolchain_files.is_failed_test(item) for item in latest)
                          and runner_merge.get_toolchain_marker(head))
            if marked:
                latest = [item for item in latest if not toolchain_files.is_failed_test(item)]
            # A scan that could not run (error) leaves the implementer nothing to fix: it sends nothing back.
            # A 'Test lane busy' status means no test ran: nothing to send back.
            test = next((item for item in latest if not _starts(_text(item, 'description'), 'Test lane busy')
                         and (ps_compat.same_text(_text(item, 'state'), 'FAILURE')
                              or (ps_compat.same_text(_text(item, 'state'), 'ERROR') and kit.is_check(_text(item, 'context'), 'test')))), None)
            if not test:
                # No test passed on a marked head: it resets nothing.
                if not marked and all(ps_compat.same_text(_text(item, 'state'), 'SUCCESS') for item in latest) and key in failures:
                    del failures[key]
                    changed = True
                continue
            check = _text(test, 'context', 'tgma/test')
            entry = failures.get(key) or _new_failure_entry()
            if ps_compat.same_text(entry['head'], head) and not entry.get('heldBy'):
                continue
            if entry['iterations'] > 0 and test_human_feedback_since(pr_number, entry['at']):
                entry['iterations'] = 0
                entry['signature'] = ''
            description = block_triage.format_safe_reason(_text(test, 'description', 'no description'))
            if runner_state.DRY_RUN:
                runner_status.write_log('Dry run: PR #{} fails {} ({}), {} iteration(s) sent back.'.format(
                    pr_number, check, description, entry['iterations']))
                continue
            # The signature of this head, known only if the runner tested it.
            signature = ps_compat.to_text(entry['checkSignature']) if ps_compat.same_text(entry['checkHead'], head) else ''
            repeats = bool(signature) and signature == ps_compat.to_text(entry['signature'])
            # Nothing for the implementer to fix, unless tgma/scan fails too.
            timeouts = ''
            if not any(kit.is_check(_text(item, 'context'), 'scan') and ps_compat.same_text(_text(item, 'state'), 'FAILURE') for item in latest):
                timeouts = get_load_timeout_reason(number, head)
            only = get_only_test_signature(pr, failures)
            record = check_base() if only else None
            if test_from_base(number, only, record, prs, failures):
                # The base branch itself fails: no send-back, nothing counted. The head is not
                # marked as handled: a later step looks at it again.
                entry['heldBy'] = record['issue']
                failures[key] = entry
                changed = True
                hold_base_failure(pr_number, number, head, record)
                continue
            if only and entry.get('heldBy') and runner_native.invoke_git(
                    ['merge-base', '--is-ancestor', 'origin/' + _base_branch(), head], allow_fail=True).code != 0:
                # The failure is the one of an older, red base: the merge of the current base
                # branch (below) gives the PR a new head, which is tested again.
                released.append(pr)
                continue
            entry.pop('heldBy', None)
            if security_review.test_security_verdict(number, pr_number, head, 'blocking'):
                # The verdict waits for the human, who only sees status:in-review issues: comment
                # once, count nothing.
                runner_update.add_pr_comment(pr_number, (
                    'tgma runner: `tgma/test` failed on the head {} of this PR: {}. The security verdict of this head is blocking,'
                    ' so the issue stays `status:in-review`: run `/tgma:present {}` to decide.').format(head, description, pr_number))
                runner_status.write_log('Issue #{}: tgma/test failure on PR #{}, blocking security verdict, stays in review.'.format(
                    number, pr_number))
                entry['head'] = head
                failures[key] = entry
                changed = True
                continue
            elif timeouts:
                runner_status.write_log('Issue #{}: {} on PR #{}, needs:human.'.format(number, timeouts, pr_number))
                reason = block_triage.format_safe_reason('{}, on PR #{}'.format(timeouts, pr_number))
                block_triage.invoke_block_triage('runner', number, reason, None, 'human', reason)
            elif repeats:
                shown = signature[:300] + '...' if len(signature) > 300 else signature
                reason = block_triage.format_safe_reason(
                    '{} failure repeats on PR #{} (not converging), same signature as the previous failed head: {}'.format(
                        check, pr_number, shown))
                runner_status.write_log('Issue #{}: {} failure repeats on PR #{} ({}), needs:human.'.format(number, check, pr_number, shown))
                block_triage.invoke_block_triage('runner', number, reason, None, 'human', reason)
            elif entry['iterations'] < TEST_FAILURE_MAX_ITERATIONS:
                entry['iterations'] += 1
                runner_update.add_pr_comment(pr_number, (
                    'tgma runner: `{0}` failed on the head {1} of this PR: {2}. Back to `status:ready` (iteration {3} of {4}):'
                    ' the next run must make `{0}` pass.').format(check, head, description, entry['iterations'], TEST_FAILURE_MAX_ITERATIONS))
                runner_native.set_issue_status(number, 'status:ready')
                runner_status.write_log('Issue #{}: {} failure on PR #{}, back to ready ({}/{}).'.format(
                    number, check, pr_number, entry['iterations'], TEST_FAILURE_MAX_ITERATIONS))
            else:
                reason = '{} still fails on PR #{} after {} iterations in a row: {}'.format(
                    check, pr_number, TEST_FAILURE_MAX_ITERATIONS, description)
                runner_status.write_log('Issue #{}: {} failure on PR #{}, cap reached, needs:human.'.format(number, check, pr_number))
                block_triage.invoke_block_triage('runner', number, reason, None, 'human', reason)
            entry['head'] = head
            entry['signature'] = signature
            # [DateTimeOffset]::UtcNow in the round-trip form of .NET.
            now = kit.utc_now()
            entry['at'] = '{}.{:06d}0+00:00'.format(now.strftime('%Y-%m-%dT%H:%M:%S'), now.microsecond)
            failures[key] = entry
            changed = True
        except Exception as error:
            runner_status.write_log('Warning: PR #{}: could not handle the failed tgma/test: {}'.format(pr_number, error))
            handled = False
    if changed:
        save_test_failures(failures)
    # After the save: the test of the new head writes its signature in the same file. The update
    # step leaves these PRs alone, and the human cannot accept a red one.
    for pr in released:
        if runner_status.test_paused():
            break
        pr_number = runner_native.get_opt(pr, 'number', None)
        try:
            runner_native.invoke_git(['fetch', 'origin', '--prune'])
            runner_update.update_review_pr(pr, _text(pr, 'baseRefName', _base_branch()))
        except Exception as error:
            runner_status.write_log('Warning: could not retest PR #{} on the fixed base branch: {}'.format(pr_number, error))
            handled = False
    return handled
