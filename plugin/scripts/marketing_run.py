"""Module of the runner: starts the tgma:marketing agent at a phase change and before a
release, never on a counter (see docs/runner.md, Marketing).

    phase change: `phase` of .tgma/config.json differs from the phase of the last marketing
                  check (marketing.json); the check that first sees a project only records it;
    release:      the tgma:release skill wrote the request file <state>/marketing-request.
Only in the phases where the agent is active (agent_counters.test_agent_active_in_phase), never
for a project whose `distribution` is ["none"], and not while its last pull request is open. The agent works in a worktree on a local branch that
is never pushed: the runner writes the pushed commit and opens the issue and the PR.

Public function: invoke_marketing_step.

What the functions return to each other are dicts: the state ('phase', 'issue', as in
marketing.json), the trigger ('due', 'reason') and the diff ('files', 'refused').
"""
import os
import re
import shutil
import tempfile
import time
import uuid

import kit
import agent_counters
import backends
import block_triage
import designer_run
import improver
import ps_compat
import read_only_agent
import runner_environment
import runner_native
import runner_queue
import runner_state
import runner_status
import runner_ticket_setup
import security_review

MARKETING_BRANCH = 'tgma/marketing'
MARKETING_REQUEST_NAME = 'marketing-request'

_KIT_URL = re.compile(r'^https?://[^\s`"<>]+$', re.IGNORECASE)
_ISSUE_URL = re.compile(r'/issues/(\d+)\s*$', re.IGNORECASE)
_PULL_URL = re.compile(r'/pull/(\d+)\s*$', re.IGNORECASE)


def get_marketing_file():
    return os.path.join(runner_state.STATE_DIR, 'marketing.json')


def get_marketing_request_file():
    return os.path.join(runner_state.STATE_DIR, MARKETING_REQUEST_NAME)


def read_marketing_state():
    """marketing.json: the phase of the last check ('' when none) and the issue of the last
    marketing pull request (0 when none). A missing or unreadable file holds neither."""
    state = {'phase': '', 'issue': 0}
    try:
        json = ps_compat.parse_json(ps_compat.read_all_text(get_marketing_file()))
        state['phase'] = ps_compat.to_text(runner_native.get_opt(json, 'phase', ''))
        state['issue'] = ps_compat.to_int(runner_native.get_opt(json, 'issue', 0))
    except Exception:
        pass
    return state


def save_marketing_state(changes=None):
    state = read_marketing_state()
    for key in changes:
        state[key] = changes[key]
    runner_status.write_utf8_file(get_marketing_file(), kit.to_json(state))


def get_current_phase():
    phase = ps_compat.to_text(runner_native.get_opt(runner_state.CONFIG, 'phase', 'production'))
    if not phase:
        phase = 'production'
    return phase


def test_unpublished():
    """True when `distribution` is ["none"]: the project is never published."""
    targets = ps_compat.as_list(runner_native.get_opt(runner_state.CONFIG, 'distribution', None))
    return [ps_compat.to_text(target).lower() for target in targets] == ['none']


def test_marketing_trigger():
    """Returns 'due' and 'reason' ('before a release' or 'phase change from <old> to <new>').
    Records the phase when it changed into a phase where the agent is not active, or when none
    was recorded. A project never published (test_unpublished) is never due: its phase is
    recorded and its release request dropped."""
    phase = get_current_phase()
    recorded = read_marketing_state()['phase']
    changed = bool(recorded) and not ps_compat.equals_ignore_case(recorded, phase)
    if not recorded and not runner_state.DRY_RUN:
        save_marketing_state({'phase': phase})
    if test_unpublished():
        if not runner_state.DRY_RUN:
            if changed:
                save_marketing_state({'phase': phase})
            try:
                os.remove(get_marketing_request_file())
            except OSError:
                pass
        return {'due': False, 'reason': 'the project is not published (distribution none)'}
    if not agent_counters.test_agent_active_in_phase('marketing'):
        if changed and not runner_state.DRY_RUN:
            save_marketing_state({'phase': phase})
        return {'due': False, 'reason': 'the marketing agent is not active in the {} phase'.format(phase)}
    if os.path.isfile(get_marketing_request_file()):
        return {'due': True, 'reason': 'before a release'}
    if changed:
        return {'due': True, 'reason': 'phase change from {} to {}'.format(recorded, phase)}
    return {'due': False, 'reason': 'no phase change and no release request'}


def get_marketing_kit_url():
    """The `repository` of the kit's plugin.json, passed in the prompt because a game project
    has no copy of the kit. '' when unreadable or not an http(s) URL."""
    try:
        url = ps_compat.trim(improver.get_kit_repository())
    except Exception:
        return ''
    if _KIT_URL.search(url):
        return url
    return ''


def get_marketing_captures_dir():
    """The captures are in the project's .tgma/state, which the agent's worktree does not have."""
    return os.path.join(runner_state.STATE_DIR, 'captures').replace('\\', '/')


def new_marketing_prompt(reason=''):
    url = get_marketing_kit_url()
    if not url:
        url = 'none'
    return 'REASON: {}\nPHASE: {}\nKIT REPOSITORY: {}\nCAPTURES: {}'.format(reason, get_current_phase(), url, get_marketing_captures_dir())


def test_marketing_path(path=''):
    p = ps_compat.to_text(path).replace('\\', '/')
    if not p.startswith('docs/marketing/'):
        return False
    for segment in p.split('/'):
        if segment == '..' or segment == '.' or segment == '':
            return False
    return True


def read_marketing_diff(raw=''):
    """Reads 'git diff --raw --no-renames': the changed 'files', and the 'refused' ones
    (outside docs/marketing/, or a symlink or submodule, which could point anywhere)."""
    files = []
    refused = []
    for line in re.split(r'\r?\n', ps_compat.to_text(raw)):
        if not line:
            continue
        parts = line.split('\t', 1)
        meta = parts[0]
        path = parts[1] if len(parts) > 1 else None
        files.append(path)
        modes = meta.split(' ')
        if (len(modes) > 1 and modes[1] in ('120000', '160000')) or not test_marketing_path(path):
            refused.append(path)
    return {'files': files, 'refused': refused}


def invoke_marketing_agent(backend=None, worktree='', prompt=''):
    """Runs the agent with git hooks off: its worktree shares the project's .git/hooks. The
    GIT_CONFIG_* variables act as 'git -c core.hooksPath=<empty dir>' on every git it starts."""
    hooks = os.path.join(tempfile.gettempdir(), 'tgma-nohooks-{}'.format(uuid.uuid4().hex))
    os.mkdir(hooks)
    i = ps_compat.to_int(os.environ.get('GIT_CONFIG_COUNT'))
    values = {'GIT_CONFIG_COUNT': str(i + 1), 'GIT_CONFIG_KEY_{}'.format(i): 'core.hooksPath', 'GIT_CONFIG_VALUE_{}'.format(i): hooks}
    saved = {}
    try:
        for name in values:
            saved[name] = os.environ.get(name)
            os.environ[name] = values[name]
        return read_only_agent.invoke_read_only_agent('marketing', backend, worktree, prompt)
    finally:
        for name in saved:
            if saved[name] is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = saved[name]
        shutil.rmtree(hooks, ignore_errors=True)


def publish_marketing_branch(worktree='', base='', base_sha='', head='', report='', files=None, reason=''):
    """Pushes one commit written by the runner, with the checked tree of 'head' on 'base_sha':
    the agent's own commits and messages never leave the PC."""
    file = os.path.join(runner_state.STATE_DIR, 'marketing-body.md')
    title = 'Marketing material ({})'.format(reason)
    changed = 'Changed files:\n\n{}'.format(designer_run.format_fenced_text('\n'.join(ps_compat.to_text(name) for name in files or [])))
    runner_status.write_utf8_file(file, 'Marketing material, {} (opened by the runner, written by the marketing agent). '
                                        'Nothing is posted: the human publishes.\n\n{}'.format(reason, changed))
    url = runner_native.invoke_gh(['issue', 'create', '--title', title, '--label', 'type:chore,status:in-review,priority:normal',
                                   '--body-file', file]).out
    match = _ISSUE_URL.search(url)
    if not match:
        raise kit.KitError("Could not read the number of the marketing issue from '{}'.".format(url))
    n = int(match.group(1))
    save_marketing_state({'issue': n})
    commit = ps_compat.trim(runner_native.invoke_git(['commit-tree', '{}^{{tree}}'.format(head), '-p', base_sha, '-m', title],
                                                     work_dir=worktree).out)
    runner_native.invoke_git(['push', 'origin', '{}:refs/heads/tgma/issue-{}'.format(commit, n)], work_dir=worktree)
    runner_status.write_utf8_file(file, 'Marketing material, {}, written by the marketing agent and opened by the runner. '
                                        'Nothing was posted: the human publishes.\n\n{}\n\n{}\n\nCloses #{}'.format(
                                            reason, changed, designer_run.format_designer_summary(report, 'marketing agent'), n))
    pr = runner_native.invoke_gh(['pr', 'create', '--base', base, '--head', 'tgma/issue-{}'.format(n), '--title', title,
                                  '--body-file', file]).out
    try:
        os.remove(file)
    except OSError:
        pass
    runner_status.write_log('Marketing: PR opened for #{}: {}'.format(n, pr))
    match = _PULL_URL.search(pr)
    if match:
        security_review.invoke_security_review(n, int(match.group(1)), commit)


def start_marketing_run(backend=None, reason=''):
    """Runs the agent in a worktree on origin/<baseBranch>. Returns 'quota' or 'ran'. The phase
    is recorded and the request file removed whatever the outcome but a quota stop: a failed
    run is logged and sent to block triage, not retried."""
    base = runner_native.get_opt(runner_state.CONFIG, 'baseBranch', 'main')
    runner_status.write_log('Marketing: starting ({}).'.format(reason))
    runner_status.set_agent_status('marketing', 'working', 'Writing marketing material on {}'.format(
        ps_compat.to_text(runner_native.get_opt(backend, 'name', None))))
    worktree = os.path.join(runner_state.WORKTREES_ROOT, 'marketing')
    os.makedirs(runner_state.WORKTREES_ROOT, exist_ok=True)
    runner_ticket_setup.remove_worktree(worktree)
    started = time.monotonic()
    outcome = 'error'
    run = None
    try:
        # Read before the agent runs: the check and the pushed commit both start from it.
        base_sha = ps_compat.trim(runner_native.invoke_git(['rev-parse', 'origin/{}'.format(base)]).out)
        runner_native.add_worktree(['-B', MARKETING_BRANCH, worktree, base_sha])
        run = invoke_marketing_agent(backend, worktree, new_marketing_prompt(reason))
        if run['quota']:
            outcome = 'quota'
            return 'quota'
        head = ps_compat.trim(runner_native.invoke_git(['rev-parse', 'HEAD'], work_dir=worktree).out)
        diff = read_marketing_diff(runner_native.invoke_git(
            ['diff', '--raw', '--no-renames', '--ignore-submodules=none', base_sha, head], work_dir=worktree).out)
        if run['failed'] or run['blocked']:
            outcome = 'blocked'
            runner_status.write_log('Warning: marketing did not finish, not retried: {}'.format(
                runner_ticket_setup.get_excerpt(run['report'], 500)))
            block_triage.invoke_block_triage('marketing', 0, run['report'], runner_native.get_opt(run, 'json', None), '', '',
                                             runner_native.get_opt(run, 'log_path', ''))
        elif len(diff['refused']) > 0:
            outcome = 'blocked'
            what = 'files outside docs/marketing/, symlinks or submodules'
            refused = ', '.join(ps_compat.to_text(name) for name in diff['refused'])
            runner_status.write_log('Warning: marketing changed {}, nothing pushed: {}'.format(what, refused))
            block_triage.invoke_block_triage(
                'marketing', 0, 'It changed {}, so nothing was pushed: {}\n\n{}'.format(what, refused, run['report']),
                runner_native.get_opt(run, 'json', None), '', '', runner_native.get_opt(run, 'log_path', ''))
        elif len(diff['files']) > 0:
            publish_marketing_branch(worktree, base, base_sha, head, run['report'], diff['files'], reason)
            outcome = 'done'
        else:
            outcome = 'done'
            runner_status.write_log('Marketing: no change to the marketing files.')
    except Exception as error:
        runner_status.write_log('Warning: marketing failed, not retried: {}'.format(error))
        try:
            block_triage.invoke_block_triage('marketing', 0, str(error))
        except Exception:
            pass
    finally:
        runner_ticket_setup.remove_worktree(worktree)
        runner_status.set_agent_last_run('marketing', 0, outcome, None, time.monotonic() - started,
                                         ps_compat.to_text(runner_native.get_opt(run, 'log_path', '')))
    save_marketing_state({'phase': get_current_phase()})
    try:
        os.remove(get_marketing_request_file())
    except OSError:
        pass
    return 'ran'


def invoke_marketing_step():
    """Called by the runner when the queue is done, and in a dry run. Returns True when a
    session ran, False otherwise. Never raises."""
    try:
        runner_status.set_agent_status('marketing', 'idle', 'Waiting for a phase change or a release')
        trigger = test_marketing_trigger()
        # The cause is kept: the run starts once the last marketing pull request is closed.
        issue = read_marketing_state()['issue']
        if trigger['due'] and issue:
            open_pr = runner_queue.get_ticket_pr(issue)
            if open_pr:
                runner_status.write_log('Marketing: due ({}), but put off while its pull request is open: {}'.format(
                    trigger['reason'], ps_compat.to_text(runner_native.get_opt(open_pr, 'url', None))))
                return False
        if runner_state.DRY_RUN:
            if trigger['due']:
                runner_status.write_log('Dry run: would start the marketing agent ({}).'.format(trigger['reason']))
            else:
                runner_status.write_log('Dry run: marketing not due ({}).'.format(trigger['reason']))
            return False
        if not trigger['due']:
            return False
        backend = None
        if not runner_status.test_paused() and runner_environment.test_in_window():
            # Claude backends only: agy has no equivalent of the command guard and write rules.
            backend = backends.select_backend(backends.get_role_floor('marketing'))
        if not backend:
            runner_status.write_log('Marketing: due, but put off (paused, outside the time window, you use Claude, or no backend '
                                    'at its floor is free).')
            return False
        return start_marketing_run(backend, trigger['reason']) == 'ran'
    except Exception as error:
        runner_status.write_log('Warning: marketing step failed: {}'.format(error))
        return False
    finally:
        runner_status.set_agent_status('marketing', 'idle', 'Waiting for a phase change or a release')
