"""Module of the runner: the run of one read-only periodic agent (tgma:<role>).

The agent runs unattended, with the permissions of <role>_settings.py and roles.<role>
(effort medium, maxTurns 80 by default; model opus for the gardener, sonnet for the
playtester). Used by the gardener and playtester steps.

What invoke_read_only_agent returns is a dict: 'quota', 'failed', 'blocked', 'report',
'json' (the parsed answer of Claude, or None) and 'log_path'.
"""
import os
import re
import shutil
import stat
import time

import kit
import agent_counters
import backends
import block_triage
import gardener_settings
import playtester_settings
import ps_compat
import runner_environment
import runner_native
import runner_state
import runner_status
import runner_test_check
import runner_ticket_setup

# The report of the last run of start_read_only_agent that finished, None otherwise. The
# milestone gate reads it (gate.py).
READ_ONLY_AGENT_REPORT = None

_STATUS_DONE = re.compile(r'^\s*tgma-STATUS:\s*done', re.IGNORECASE | re.MULTILINE)
# A report has a status line: a run that ends without any stopped on something else.
_STATUS_ANY = re.compile(r'^\s*tgma-STATUS:', re.IGNORECASE | re.MULTILINE)


def _local_stamp():
    """The local time as 20261210-101500, for the names of logs."""
    return kit.utc_now().astimezone().strftime('%Y%m%d-%H%M%S')


def _number(value):
    """A value of a JSON document as PowerShell prints it in a log line: 2 for 2.0 and
    1E-05 for 0.00001. The decimal separator is always a point."""
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() and abs(value) < 1e15 else repr(value).upper()
    return ps_compat.to_text(value)


def _label(role):
    return role[:1].upper() + role[1:]


def _write_settings(role):
    """The settings file of the role, written by its settings module."""
    if role.lower() == 'gardener':
        return gardener_settings.write_gardener_settings(runner_state.PROJECT_DIR)
    return playtester_settings.write_playtester_settings(runner_state.PROJECT_DIR)


def invoke_read_only_agent(role='', backend=None, worktree='', prompt=''):
    """Returns 'quota', 'failed', 'blocked' and 'report' (with 'json' and 'log_path'). Raises
    on an agy backend (no read-only guard there)."""
    if role.lower() not in ('gardener', 'playtester'):
        raise kit.KitError('Unsupported read-only agent role: {}'.format(role))
    # agy has no hooks, so the read-only command guard of these roles cannot run there.
    if runner_native.get_opt(backend, 'kind', None) == 'agy':
        raise kit.KitError('The {} never runs on the agy backend: agy has no equivalent of the read-only command guard.'.format(role))
    agent = 'tgma:{}'.format(role)
    role_config = runner_native.get_opt(runner_native.get_opt(runner_state.CONFIG, 'roles', None), role, None)
    default_model = 'sonnet'
    if role.lower() == 'gardener':
        default_model = 'opus'
    configured_model = runner_native.get_opt(role_config, 'model', default_model)
    effort = runner_ticket_setup.get_role_effort(role_config, role, 'medium')
    label = _label(role)
    log_name = '{}-{}'.format(_local_stamp(), role)
    log_base = os.path.join(runner_state.LOG_DIR, log_name)
    log_path = '.tgma/state/logs/{}.json'.format(log_name)
    settings = _write_settings(role.lower())
    model = backends.get_backend_model(backend, configured_model)
    claude_args = ['-p', backends.add_shell_rules(prompt), '--output-format', 'json', '--permission-mode', 'dontAsk',
                   '--settings', settings, '--model', model, '--effort', effort,
                   '--max-turns', str(ps_compat.to_int(runner_native.get_opt(role_config, 'maxTurns', 80))), '--agent', agent]
    claude_args += ['--plugin-dir', runner_ticket_setup.resolve_plugin_dir(
        ps_compat.to_text(runner_native.get_opt(runner_state.CONFIG, 'pluginDir', '')))]

    os.environ['TGMA_UNATTENDED'] = '1'
    try:
        res = backends.invoke_backend_claude(backend, claude_args, worktree)
    finally:
        os.environ.pop('TGMA_UNATTENDED', None)
    runner_status.write_utf8_file(log_base + '.json', res.out)
    if res.err:
        runner_status.write_utf8_file(log_base + '.stderr.txt', res.err)
    json = None
    try:
        json = ps_compat.parse_json(res.out)
    except Exception:
        pass
    report = ps_compat.to_text(runner_native.get_opt(json, 'result', ''))
    subtype = ps_compat.to_text(runner_native.get_opt(json, 'subtype', ''))
    is_error = (res.code != 0 or not ps_compat.is_true(json) or ps_compat.is_true(runner_native.get_opt(json, 'is_error', False))
                or subtype.lower().startswith('error'))
    runner_status.write_log("{} on {}: exit {}, subtype '{}', turns {}, {}".format(
        label, backends.format_backend(backend, model), res.code, subtype, _number(runner_native.get_opt(json, 'num_turns', '?')),
        backends.format_cost(backend, model, _number(runner_native.get_opt(json, 'total_cost_usd', '?')))))
    quota = False
    if is_error:
        error_text = '{} {}'.format(report, res.err)
        if not ps_compat.is_true(json):
            error_text += ' {}'.format(res.out)
        quota = backends.register_backend_failure(backend, error_text, runner_native.get_opt(json, 'api_error_status', None))
        report = runner_ticket_setup.get_excerpt(error_text)
    elif runner_native.get_opt(backend, 'kind', None) == 'subscription':
        backends.save_subscription_last_ok()
    blocked = not is_error and not _STATUS_DONE.search(report)
    return {'quota': quota, 'failed': is_error, 'blocked': blocked, 'report': report, 'json': json, 'log_path': log_path}


def _is_within(path, root):
    """True when 'path' is equal to or inside 'root'."""
    try:
        norm_root = os.path.normcase(os.path.abspath(root))
        norm_path = os.path.normcase(os.path.abspath(path))
        return os.path.commonpath([norm_root, norm_path]) == norm_root
    except ValueError:
        return False


def _keep_captures(worktree):
    """Copies the captures of a playtester run to the project's state before its worktree is
    removed. Only regular files whose resolved path stays inside the worktree's captures
    folder are copied; links (kit.is_link) are skipped. The file times stay those of the
    captures. A file or folder that fails is logged and the others are still copied. Never
    raises."""
    source = kit.project_path(worktree, 'state', 'captures')
    dest = os.path.join(runner_state.STATE_DIR, 'captures')

    def warn(error):
        runner_status.write_log('Warning: could not keep the captures of the playtester: {}'.format(error))

    try:
        if kit.is_link(source) or not os.path.isdir(source):
            return
        real_worktree = os.path.realpath(worktree)
        real_source = os.path.realpath(source)
        if real_source == real_worktree or not _is_within(real_source, real_worktree):
            return
        for dirpath, dirnames, filenames in os.walk(real_source, onerror=warn, followlinks=False):
            dirnames[:] = [
                name for name in dirnames
                if not kit.is_link(os.path.join(dirpath, name))
                and _is_within(os.path.realpath(os.path.join(dirpath, name)), real_source)
            ]
            rel_dir = os.path.relpath(dirpath, real_source)
            target_dir = dest if rel_dir == '.' else os.path.join(dest, rel_dir)
            for name in filenames:
                src_file = os.path.join(dirpath, name)
                try:
                    if (kit.is_link(src_file) or not stat.S_ISREG(os.lstat(src_file).st_mode)
                            or not _is_within(os.path.realpath(src_file), real_source)):
                        continue
                    os.makedirs(target_dir, exist_ok=True)
                    shutil.copy2(src_file, os.path.join(target_dir, name), follow_symlinks=False)
                except OSError as error:
                    warn('{}: {}'.format(os.path.relpath(src_file, real_source), error))
    except OSError as error:
        warn(error)


def start_read_only_agent(role='', backend=None, reason='', activity='', new_prompt=None, install=False):
    """Runs the agent in a detached worktree (named after the role) on origin/<baseBranch>,
    then resets its counters and moves its cursor to where the run started, whatever the
    outcome except a quota stop or a run without its report that agentFailures retries
    (block_triage). new_prompt gets the previous cursor SHA ('' if none) and the
    reason. With install, the worktree gets toolchain.install (new_ticket_worktree), and a
    failed install is logged and told to the agent. Returns 'quota' or 'ran'."""
    global READ_ONLY_AGENT_REPORT
    base = runner_native.get_opt(runner_state.CONFIG, 'baseBranch', 'main')
    label = _label(role)
    runner_status.write_log('{}: starting ({}).'.format(label, reason))
    working = '{} on {}'.format(activity, ps_compat.to_text(runner_native.get_opt(backend, 'name', None)))
    runner_status.set_agent_status(role, 'working', working)
    prev_sha = ''
    last_run = None
    READ_ONLY_AGENT_REPORT = None
    started = time.monotonic()
    run_outcome = 'error'
    run_log = ''
    keep_window = False
    try:
        counters = agent_counters.read_agent_counters()
        if role in counters:
            previous = runner_native.get_opt(counters[role], 'cursor', None)
            prev_sha = ps_compat.to_text(runner_native.get_opt(previous, 'gitSha', None))
            # eventTime is the start of the last run whose window was not kept. Before the first
            # run it is only when the runner began to count.
            if runner_native.get_opt(previous, 'lastRunAt', None):
                last_run = kit.parse_time(runner_native.get_opt(previous, 'eventTime', None))
    except Exception:
        pass
    cursor = agent_counters.new_agent_cursor()
    worktree = os.path.join(runner_state.WORKTREES_ROOT, role)
    os.makedirs(runner_state.WORKTREES_ROOT, exist_ok=True)
    runner_ticket_setup.remove_worktree(worktree)
    try:
        installed = True
        log_name = ''
        if install:
            # Same setup as the implementer: toolchain.install, if any, runs in the worktree.
            log_name = '{}-{}'.format(_local_stamp(), role)
            installed = runner_ticket_setup.new_ticket_worktree(
                worktree, '', base, 'origin/{}'.format(base), os.path.join(runner_state.LOG_DIR, log_name))
        else:
            runner_native.add_worktree(['--detach', worktree, 'origin/{}'.format(base)])
        prompt = new_prompt(prev_sha, reason)
        if role == 'playtester':
            prompt += runner_ticket_setup.play_evidence(last_run)
        if role == 'playtester' and installed:
            # The runner runs the playtest's full suite itself, to measure its duration.
            test_log = os.path.join(runner_state.LOG_DIR, '{}-{}.test.log'.format(_local_stamp(), role))
            runner_status.set_agent_status(role, 'working', 'Running the full test suite')
            outcome = runner_test_check.invoke_full_suite(worktree, test_log)
            runner_status.set_agent_status(role, 'working', working)
            if outcome:
                prompt += '\nFULL TEST RUN: the runner ran toolchain.test on this commit: it {}. Log: {}.'.format(outcome, test_log)
        if not installed:
            runner_status.write_log('Warning: toolchain.install failed for the {}. Log: .tgma/state/logs/{}.install.log'.format(role, log_name))
            # The gardener's other checks need no dependencies.
            advice = ('do not run toolchain.test, and carry on with the other checks.' if role == 'gardener' else
                      'report the environment as broken (TGMA-STATUS: blocked) instead of filing bugs about the product.')
            prompt += ('\nThe runner could not install the dependencies (toolchain.install failed). Do not install them: '
                       + advice)
        run = invoke_read_only_agent(role, backend, worktree, prompt)
        run_log = ps_compat.to_text(runner_native.get_opt(run, 'log_path', ''))
        if run['quota']:
            run_outcome = 'quota'
            return 'quota'
        run_outcome = 'done'
        # The milestone gate reads it (gate.py): only the report of a run that finished.
        if not (run['failed'] or run['blocked']):
            READ_ONLY_AGENT_REPORT = ps_compat.to_text(run['report'])
        if run['failed'] or run['blocked']:
            run_outcome = 'blocked'
            forced, forced_reason = '', ''
            if not _STATUS_ANY.search(ps_compat.to_text(run['report'])):
                # A progress line or a failed run, no report: the kit's problem, never a bug of the project.
                forced = block_triage.NO_REPORT
                forced_reason = 'Runner or kit problem: the {} ended without its report.'.format(role)
            try:
                keep_window = block_triage.invoke_block_triage(
                    role, 0, run['report'], runner_native.get_opt(run, 'json', None), forced, forced_reason,
                    runner_native.get_opt(run, 'log_path', '')) == 'retry'
            except Exception as failure:
                runner_status.write_log('Warning: could not classify the failed {} run: {}'.format(role, failure))
            runner_status.write_log('Warning: {} did not finish, {}: {}'.format(
                role, 'its window is kept for a later run' if keep_window else 'not retried until the next threshold',
                runner_ticket_setup.get_excerpt(run['report'], 500)))
        else:
            runner_status.write_log('{}: done ({}).'.format(
                label, runner_ticket_setup.get_excerpt(re.sub(r'\r?\n', ' ', ps_compat.to_text(run['report'])), 300)))
    except Exception as error:
        runner_status.write_log('Warning: {} failed, not retried until the next threshold: {}'.format(role, error))
        try:
            block_triage.invoke_block_triage(role, 0, str(error))
        except Exception as failure:
            runner_status.write_log('Warning: could not classify the failed {} run: {}'.format(role, failure))
    finally:
        if role == 'playtester':
            _keep_captures(worktree)
        runner_ticket_setup.remove_worktree(worktree)
        runner_status.set_agent_last_run(role, 0, run_outcome, None, time.monotonic() - started, run_log)
    if not keep_window:
        agent_counters.reset_agent_counters(role, cursor)
    return 'ran'


def invoke_read_only_agent_step(role='', activity='', format_reason=None, new_prompt=None, install=False):
    """Called by the scheduler (invoke_scheduler_step) or in a dry run: starts the agent when
    test_agent_trigger says it is due and a backend at its floor is free. A dry run only logs.
    format_reason gets the trigger and returns why the agent runs. Returns True when a session
    ran, False otherwise. Never raises."""
    ran = False
    try:
        trigger = agent_counters.test_agent_trigger(role)
        if runner_state.DRY_RUN:
            if trigger['due']:
                runner_status.write_log('Dry run: would start the {} ({}).'.format(role, format_reason(trigger)))
            else:
                runner_status.write_log('Dry run: {} not due (missing {}).'.format(role, ps_compat.to_text(trigger['missing'])))
            return False
        if not trigger['due']:
            return False
        backend = None
        if not runner_status.test_paused() and runner_environment.test_in_window():
            backend = backends.select_backend(backends.get_role_floor(role))
        if not backend:
            runner_status.write_log('{}: due, but put off (paused, outside the time window, you use Claude, or no backend at its floor '
                                    'is free; agy is never used for this role: no read-only guard there).'.format(_label(role)))
            return False
        ran = start_read_only_agent(role, backend, format_reason(trigger), activity, new_prompt, install) == 'ran'
    except Exception as error:
        runner_status.write_log('Warning: {} step failed: {}'.format(role, error))
    finally:
        runner_status.set_agent_status(role, 'idle', 'Waiting for next check')
    return ran
