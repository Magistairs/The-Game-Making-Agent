"""One ticket run, from the worktree to the PR.

A session record is the JSON object of .tgma/state/sessions/issue-<n>.json, with the keys of
that file (sessionId, backend, kind, base, baseTip, remote, started, resumed, mode,
localAhead, startSha, agentSha, mergeSha, baseSha, conflicts, review, extraRound).
"""
import datetime
import os
import re
import uuid

import backends
import block_triage
import cross_review
import kit
import process_plugins
import ps_compat
import run_progress
import runner_merge
import runner_native
import runner_queue
import runner_quota_sleep
import runner_review
import runner_state
import runner_status
import runner_test_check
import runner_ticket_setup
import runner_update
import security_review
import sensitive_changes
import smart_app_control

# The stub rule violations found by the last runner_ticket_setup.new_ticket_worktree.
STUB_VIOLATIONS = None

_SESSION_MAX_HOURS = 48
_RESUME_MAX_BASE_COMMITS = 50
# The hold of a ticket stopped by a tool quota with an unknown reset.
_TOOL_QUOTA_DEFAULT_HOURS = 5
# Tool quota holds in a row of one ticket: the next such report blocks it.
_TOOL_QUOTA_MAX_HOLDS = 3
_FOLLOW_UP_SECOND_ROUND = (
    'The runner checked your transcript: tgma:reviewer answered changes-requested and you did not call it a '
    'second time. Call tgma:reviewer now in the foreground (run_in_background: false) on the current diff, as '
    'the Review section asks. Address its remarks, test, commit, and end with your full final message again, '
    'TGMA-STATUS line included.')
_FOLLOW_UP_CHANGED_AFTER = (
    'The runner checked your transcript: you changed files after the last approval of tgma:reviewer, so it '
    'does not cover them. Write the current diff to .tgma/state/review.diff and call tgma:reviewer once more in '
    'the foreground (run_in_background: false) on it, as the Review section asks, even if you already called '
    'it twice. It must approve, and you must change no file after it. Test, commit, and end with your full '
    'final message again, TGMA-STATUS line included.')
_FOLLOW_UP_NEVER_CALLED = (
    'The runner checked your transcript: you never called tgma:reviewer, and no earlier approval covers this '
    'run. Every run that changes a file calls it, a conflict resolution included. Write the current diff to '
    '.tgma/state/review.diff, call tgma:reviewer now in the foreground (run_in_background: false) on it, as the '
    'Review section asks. Address its remarks, test, commit, and end with your full final message again, '
    'TGMA-STATUS line included.')


def _keep_pr_balance(worktree, pr, replace=True):
    previous = os.path.join(runner_state.STATE_DIR, 'present', 'pr-{}'.format(pr), 'balance.json')
    if os.path.isdir(kit.project_path(worktree, 'state', 'balance')) or (replace and os.path.isfile(previous)):
        import balance_measure
        balance_measure.keep_pr_balance(worktree, pr, replace)


def _match(pattern, text):
    """text -match pattern: the pattern searched, case ignored."""
    return re.search(pattern, ps_compat.to_text(text), re.IGNORECASE)


def _format_file_list(files):
    """Names chosen by the agent: one line each, in a code span, no mention, at most 20."""
    names = ['- `{}`'.format(sensitive_changes.safe_file_name(name)) for name in files[:20]]
    if len(files) > 20:
        names.append('- ... and {} more.'.format(len(files) - 20))
    return '\n'.join(names)


def _number_text(value):
    """A JSON number in a log line: 1.0 is written 1, as PowerShell does."""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return ps_compat.to_text(value)


def _git_text(arguments, work_dir=None, allow_fail=False):
    return ps_compat.trim(ps_compat.to_text(
        runner_native.invoke_git(arguments, work_dir=work_dir, allow_fail=allow_fail).out))


def _git_count(arguments, work_dir=None):
    return ps_compat.to_int(runner_native.invoke_git(arguments, work_dir=work_dir).out)


def get_ticket_end_reason(number=0, open_pr=None):
    """Why a run has nothing left to deliver, or None: its PR was merged or its issue closed
    while the implementer worked. A failed gh call answers nothing."""
    if open_pr:
        pr = ps_compat.to_text(ps_compat.get_member(open_pr, 'number'))
        state = runner_native.invoke_gh(['pr', 'view', pr, '--json', 'state', '--jq', '.state'], allow_fail=True).out
        if ps_compat.same_text(ps_compat.trim(ps_compat.to_text(state)), 'MERGED'):
            return 'PR #{} was merged'.format(pr)
    state = runner_native.invoke_gh(['issue', 'view', str(number), '--json', 'state', '--jq', '.state'],
                                    allow_fail=True).out
    if ps_compat.same_text(ps_compat.trim(ps_compat.to_text(state)), 'CLOSED'):
        return 'the issue was closed'
    return None


def _agy_http_error(stderr, stdout):
    """The CLI's structured HTTP error, rather than an error mentioned in an agent report."""
    for line in (stderr + '\n' + stdout).splitlines():
        if not line.startswith('AGY_ERROR:'):
            continue
        try:
            error = ps_compat.parse_json(line[len('AGY_ERROR:'):].strip())
        except ValueError:
            continue
        if ps_compat.get_member(error, 'code_kind') == 'http':
            message = ps_compat.to_text(ps_compat.get_member(error, 'short_error'))
            return block_triage.format_safe_reason(block_triage.mask_published_text(message), 300) or 'HTTP error'
    return ''


def _agy_denial_reason(result, stderr):
    """A reported denied action, even when agy returns SUCCESS with no response."""
    actions = []
    for denial in ps_compat.as_list(ps_compat.get_member(result, 'denied_actions')):
        name = ps_compat.to_text(ps_compat.get_member(denial, 'display_name'))
        action = ps_compat.to_text(ps_compat.get_member(denial, 'action'))
        command = ps_compat.to_text(ps_compat.get_member(denial, 'command'))
        details = ' '.join(value for value in (name, action, command) if value)
        if details:
            actions.append(block_triage.format_safe_reason(block_triage.mask_published_text(details), 150))
    if not actions:
        for line in stderr.splitlines():
            if re.search(r'auto[- ]denied|automatically denied', line, re.IGNORECASE):
                if re.search(r'permission|command|headless', line, re.IGNORECASE):
                    actions.append(block_triage.format_safe_reason(block_triage.mask_published_text(line), 150))
    if actions:
        return 'Antigravity denied a permission: ' + ', '.join(ps_compat.unique(actions))
    return ''


def _previous_agy_failure(number, error, kind):
    """Record a first failure; another result resets the consecutive-error sequence."""
    path = os.path.join(runner_state.STATE_DIR, 'agy-{}-retries'.format(kind), 'issue-{}.txt'.format(number))
    try:
        previous = ps_compat.read_all_text(path)
    except FileNotFoundError:
        previous = ''
    if error and not previous:
        kit.write_text_atomic(path, error)
    elif previous:
        os.remove(path)
    return previous


def get_session_record_path(number=0):
    """The record of the implementer session of a ticket run, written before the agent starts
    and removed when the run ends: one left behind says that the run was killed."""
    return os.path.join(runner_state.STATE_DIR, 'sessions', 'issue-{}.json'.format(number))


def save_session_record(number=0, record=None):
    path = get_session_record_path(number)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    runner_status.write_atomic_file(path, kit.to_json(record))


def read_session_record(number=0):
    try:
        return ps_compat.parse_json(ps_compat.read_all_text(get_session_record_path(number)))
    except (OSError, ValueError):
        return None


def get_session_refusal(record=None, floor=''):
    """Why the record (and the floor of the ticket) alone rule out a resume, or None."""
    if not ps_compat.is_true(record):
        return 'its session record cannot be read'
    if ps_compat.same_text(ps_compat.get_member(record, 'kind'), 'agy'):
        return 'it ran on agy, which cannot resume'
    if ps_compat.is_true(ps_compat.get_member(record, 'resumed')):
        return 'the resumed run died too'
    started = kit.parse_time(ps_compat.to_text(ps_compat.get_member(record, 'started')))
    if started is None:
        raise kit.KitError("The start of the session record is not a time: '{}'.".format(
            ps_compat.to_text(ps_compat.get_member(record, 'started'))))
    if (kit.utc_now() - started).total_seconds() / 3600 > _SESSION_MAX_HOURS:
        return 'the session is more than {} hours old'.format(_SESSION_MAX_HOURS)
    backend = ps_compat.get_member(record, 'backend')
    found = backends.get_backend(backend)
    if not found:
        return 'its backend {} is not configured any more'.format(ps_compat.to_text(backend))
    if floor and found['rank'] < backends.get_tier_rank(floor):
        # A floor:top added after the run (or a run that ran out of turns) must not resume below it.
        return 'its backend {} is below the tier {} of the ticket'.format(found['name'], floor)
    return None


def get_resume_backend(number=0, floor=''):
    """The backend a ticket with a session to resume runs on, and waits for while it is busy,
    or None: the worktree and the transcript must still exist, else the ticket gets a fresh
    run. A backend below the floor of the ticket is never resumed on."""
    record = read_session_record(number)
    if get_session_refusal(record, floor):
        return None
    if (not os.path.exists(os.path.join(runner_state.WORKTREES_ROOT, 'issue-{}'.format(number)))
            or not runner_review.find_transcript(ps_compat.get_member(record, 'sessionId'))):
        return None
    return backends.get_backend(ps_compat.get_member(record, 'backend'))


def get_resumable_session(number=0, worktree='', branch='', base='', remote='', floor=''):
    """The record of a killed run whose session can be resumed in its worktree, or None: then
    the reason is logged and the record removed, so that the ticket gets a fresh run.
    'remote' is the ls-remote line of the ticket branch now."""
    path = get_session_record_path(number)
    if not os.path.exists(path):
        return None
    record = read_session_record(number)
    reason = get_session_refusal(record, floor)
    if not reason:
        if not os.path.exists(worktree) or not ps_compat.same_text(
                _git_text(['rev-parse', '--abbrev-ref', 'HEAD'], work_dir=worktree, allow_fail=True), branch):
            reason = 'its worktree is gone'
        elif not runner_review.find_transcript(ps_compat.get_member(record, 'sessionId')):
            reason = 'its transcript is gone'
        elif ps_compat.get_member(record, 'remote') != remote:
            reason = '{} changed on origin since'.format(branch)
        else:
            moved = runner_native.invoke_git(
                ['rev-list', '--count', '{}..origin/{}'.format(ps_compat.to_text(ps_compat.get_member(record, 'baseTip')), base)],
                allow_fail=True)
            if (not ps_compat.same_text(ps_compat.get_member(record, 'base'), base) or moved.code != 0
                    or ps_compat.to_int(moved.out) > _RESUME_MAX_BASE_COMMITS):
                reason = 'the base branch changed or moved more than {} commits'.format(_RESUME_MAX_BASE_COMMITS)
    if not reason:
        return record
    runner_status.write_log('Issue #{}: the interrupted session is not resumed: {}. Fresh run.'.format(number, reason))
    os.remove(path)
    return None


def _run_failed(res, json):
    return (res.code != 0 or not json or ps_compat.is_true(runner_native.get_opt(json, 'is_error', False))
            or ps_compat.to_text(runner_native.get_opt(json, 'subtype', '')).lower().startswith('error'))


def _run_stats(json, progress, backend):
    return {'turns': runner_native.get_opt(json, 'num_turns', progress['turns']),
            'cost': runner_native.get_opt(json, 'total_cost_usd', None), 'backend': backend['name']}


def _run_unattended(body):
    """Runs 'body' with TGMA_UNATTENDED set, which tells the plugin's SessionStart hook that no
    human is there. Cleared afterwards, so that the test run does not inherit it."""
    os.environ['TGMA_UNATTENDED'] = '1'
    try:
        return body()
    finally:
        os.environ.pop('TGMA_UNATTENDED', None)


def invoke_ticket(issue=None, backend=None, base=''):
    """Runs the ticket on 'backend' (see backends), by default the first backend of the
    config, from and into 'base' (runner_queue.resolve_ticket_base), by default baseBranch.
    Returns 'done', 'blocked', 'error', 'quota' (the backend, or the security review's, has
    no capacity now), 'auth' (Claude is signed out, see runner_quota_sleep.test_auth_failure),
    'escalated' (back to ready for another run, possibly after a tool quota hold) or 'dropped' (see get_ticket_end_reason). A
    killed run's session is resumed once, on its backend, when get_resumable_session allows
    it."""
    global STUB_VIOLATIONS
    config = runner_state.CONFIG
    slot = runner_state.SLOT
    get_opt = runner_native.get_opt
    log = runner_status.write_log
    if not backend:
        backend = backends.get_backends()[0]
    n = ps_compat.to_int(ps_compat.get_member(issue, 'number'))
    issue_title = ps_compat.to_text(ps_compat.get_member(issue, 'title'))
    title = issue_title.replace('"', "'")
    branch = kit.ticket_branch(n)
    config_base = get_opt(config, 'baseBranch', 'main')
    if not base:
        base = config_base
    run_start = kit.utc_now()
    log_name = '{}-issue-{}'.format(run_start.astimezone().strftime('%Y%m%d-%H%M%S'), n)
    log_base = os.path.join(runner_state.LOG_DIR, log_name)
    log_path = '.tgma/state/logs/{}.json'.format(log_name)
    log('Issue #{}: {}'.format(n, title))
    slot['stats'] = None
    slot['log_path'] = log_path
    runner_status.set_agent_status(slot['role'], 'working', 'Preparing #{}: {}'.format(n, title))

    runner_native.set_issue_status(n, 'status:in-progress')
    runner_native.invoke_git(['fetch', 'origin', '--prune'])
    # Before anything of a prototype branch is installed or run. 'checked' is the reviewed SHA:
    # every checkout, install and merge of it uses that, as a later fetch can move the branch.
    checked = ''
    if base.startswith('proto/'):
        checked = runner_queue.get_reviewed_proto_tip(n, base)
        if not checked:
            return 'blocked'
    base_ref = checked or 'origin/{}'.format(base)
    remote_head = _git_text(['ls-remote', '--heads', 'origin', branch])
    remote_branch = bool(remote_head)
    open_pr = runner_queue.get_open_pr(branch)
    pr_number = ps_compat.to_text(ps_compat.get_member(open_pr, 'number')) if open_pr else ''
    start_point = base_ref
    if remote_branch:
        start_point = 'origin/{}'.format(branch)
    remote_ref = start_point
    # Commits of an earlier run that never reached origin (a failed push) are kept: the branch
    # starts from them, not from origin.
    local_ahead = False
    worktree = os.path.join(runner_state.WORKTREES_ROOT, 'issue-{}'.format(n))
    # Decided before anything touches the worktree of a killed run.
    resume = get_resumable_session(n, worktree, branch, base, remote_head, backends.get_ticket_floor(issue))
    if resume:
        log('Issue #{}: resuming the interrupted session {}.'.format(n, ps_compat.to_text(resume.get('sessionId'))))
        backend = backends.get_backend(resume.get('backend'))
        local_ahead = ps_compat.is_true(resume.get('localAhead'))
    elif (_git_text(['branch', '--list', branch])
          and _git_count(['rev-list', '--count', '{}..{}'.format(remote_ref, branch)]) > 0):
        # A branch that never reached origin is kept even when it is behind its base: the merge
        # below brings it up to date. 'push -u' makes a branch track its own name, so one that
        # does and has no remote branch any more holds dropped or already merged work.
        never_pushed = not remote_branch and _git_text(
            ['config', '--get', 'branch.{}.merge'.format(branch)], allow_fail=True) != 'refs/heads/{}'.format(branch)
        if never_pushed or runner_native.invoke_git(
                ['merge-base', '--is-ancestor', remote_ref, branch], allow_fail=True).code == 0:
            local_ahead = True
            start_point = branch
            log('Issue #{}: local branch {} has commits that are not pushed yet: keeping them.'.format(n, branch))
        else:
            backup = 'tgma/backup/issue-{}-{}'.format(n, _git_text(['rev-parse', '--short', branch]))
            runner_native.invoke_git(['branch', '-f', backup, branch])
            log('Issue #{}: local branch {} and {} have diverged: the local commits are kept on {}.'.format(
                n, branch, remote_ref, backup))
    os.makedirs(runner_state.WORKTREES_ROOT, exist_ok=True)
    if not resume:
        runner_ticket_setup.remove_worktree(worktree)

    slot['sac_since'] = kit.utc_now()
    sac_report = None
    stored_review = None
    # True while the agent may have written the stored review and it is not put back yet.
    restore_pending = False
    # Set once the agent is about to start: an error before it keeps a resumed run's worktree and record.
    agent_started = False
    try:
        STUB_VIOLATIONS = []
        installed = True
        if not resume:
            installed = runner_ticket_setup.new_ticket_worktree(worktree, branch, base, start_point, log_base, checked)
        if STUB_VIOLATIONS:
            violations = '; '.join(STUB_VIOLATIONS)
            log('Issue #{}: the stub rule is violated, nothing installed: {}'.format(n, violations))
            runner_native.set_issue_status(n, 'status:blocked')
            runner_native.add_issue_comment(n, (
                'tgma runner: `origin/{}` breaks the stub rule (`stubs/<name>/` holds only a `package.json` with '
                'the fields `name`, `version` and `private`), so nothing was installed, the implementer did not '
                'run and nothing was pushed. A human must fix it on the base branch:\n\n{}').format(
                    base, '\n'.join('- {}'.format(violation) for violation in STUB_VIOLATIONS)))
            block_triage.invoke_block_triage('runner', n, 'The stub rule is violated on origin/{}: {}'.format(
                base, violations))
            return 'blocked'
        if not installed:
            log('Warning: toolchain.install failed for #{}. Log: .tgma/state/logs/{}.install.log'.format(n, log_name))
        runner_ticket_setup.new_review_folder(worktree)
        start_sha = _git_text(['rev-parse', 'HEAD'], work_dir=worktree)
        role = get_opt(get_opt(config, 'roles', None), 'implementer', None)
        configured_model = get_opt(role, 'model', 'sonnet')
        # floor:top selects the backend tier only: the Claude subscription would keep the role model.
        if ps_compat.same_text(backends.get_ticket_floor(issue), 'top') and ps_compat.same_text(backend['kind'], 'subscription'):
            configured_model = get_opt(role, 'topModel', 'opus')
        model = backends.get_backend_model(backend, configured_model)
        on_backend = backends.format_backend(backend, configured_model)
        log('Issue #{}: runs on {}.'.format(n, on_backend))
        max_turns = ps_compat.to_int(get_opt(role, 'maxTurns', 150))
        effort = runner_ticket_setup.get_role_effort(role, 'implementer', 'medium')
        ticket_file = runner_queue.write_ticket_file(n, open_pr)
        prompt = (
            'Unattended run. Implement GitHub issue #{0} of this repository. You are on branch {1} in a '
            'dedicated git worktree. Follow the tgma implementer instructions. The ticket file is {2} Your '
            'worktree is {3} : every Read, Edit, Write and shell command stays inside it (use absolute paths '
            'that start with it, except in git commands, whose paths are relative). Exceptions: read the ticket '
            'file, kit and enabled plugin references and call only permitted scripts. Never write the main '
            'checkout. A call denied on a path outside the worktree is your '
            'mistake: do not retry or probe other paths.').format(n, branch, ticket_file, worktree)
        if not ps_compat.same_text(base, config_base):
            prompt += (' The base branch of this ticket is the prototype branch {0}, not baseBranch: use '
                       'origin/{0} wherever the instructions name the base branch.').format(base)
        mode = 'fresh'
        # The commit the implementer starts from, and the files it has to resolve.
        agent_sha = start_sha
        # The runner's own merge commit and the base commit it merged, for the review check.
        merge_sha = ''
        base_sha = ''
        conflicts = []
        if open_pr:
            mode = 'iteration'
            # Before any push: an accept never covers what an iteration brings.
            runner_native.remove_accept_label(ps_compat.get_member(open_pr, 'number'))
            prompt += (' ITERATION: pull request #{} is open for this branch. Its conversation is in the ticket '
                       "file. Address the latest feedback: the human's, a newer Claude cross-review, a newer "
                       'final review, reviewer changes-requested report, or security fix report.').format(pr_number)
        elif remote_branch or local_ahead:
            mode = 'resume'
            prompt += ' RESUME: an earlier run left commits on this branch. Read git log and the ticket file, then continue.'
        # An iteration or a resume starts from an old branch: bring it up to date first. A
        # prototype merge ticket (New-PrototypeMergeTicket) does so in every mode, and merges the
        # baseBranch into its prototype branch: that merge is its whole job.
        merge_from = base
        is_proto_merge = (not ps_compat.same_text(base, config_base)
                          and runner_update.is_prototype_merge_title(issue_title, ps_compat.to_text(config_base), base))
        if is_proto_merge:
            merge_from = config_base
        if not resume and (mode != 'fresh' or is_proto_merge):
            # A prototype merge ticket merges baseBranch, which needs no checked SHA.
            merge_ref = '' if is_proto_merge else checked
            try:
                conflicts = list(runner_ticket_setup.merge_base_branch(worktree, merge_from, '', log_base, merge_ref) or [])
            except Exception as error:
                # Blocks this ticket only, not the whole runner.
                log('Issue #{}: merging origin/{} failed. {}'.format(n, merge_from, error))
                runner_native.set_issue_status(n, 'status:blocked')
                runner_native.add_issue_comment(n, (
                    'tgma runner: merging `origin/{}` into `{}` failed, so the implementer '
                    'did not run and nothing was pushed.\n\n```text\n{}\n```').format(
                        merge_from, branch, runner_ticket_setup.get_excerpt(str(error))))
                block_triage.invoke_block_triage(
                    'runner', n, 'Merging origin/{} into {} failed: {}'.format(merge_from, branch, error))
                return 'blocked'
            agent_sha = _git_text(['rev-parse', 'HEAD'], work_dir=worktree)
            if conflicts:
                log('Issue #{}: merging origin/{} gave conflicts: {}'.format(n, merge_from, ', '.join(conflicts)))
                prompt += (' MERGE CONFLICTS: the runner started to merge origin/{} into this branch, and the '
                           'worktree is in the middle of that merge. Resolve the conflicts first, then do the '
                           'iteration feedback. Conflicted files: {}').format(
                               merge_from, ', '.join(conflicts).replace('"', "'"))
            elif not ps_compat.same_text(agent_sha, start_sha):
                merge_sha = agent_sha
                base_sha = _git_text(['rev-parse', merge_ref or 'origin/{}'.format(merge_from)], work_dir=worktree)
                log('Issue #{}: merged origin/{} into {}.'.format(n, merge_from, branch))
                prompt += ' The runner has already merged origin/{} into this branch.'.format(merge_from)
        # The implementer tests what the runner's tgma/test will: toolchain.testChanged when set.
        prompt_test = runner_test_check.get_pr_test_command()
        if prompt_test:
            prompt += (" Run the project's test command exactly as written, from the worktree root: {} "
                       '(no absolute path, no shell wrapper).').format(prompt_test)
        # Only the files that exist: the deny rules also name the variants a shell could run.
        protected = [file for file in block_triage.get_protected_toolchain_file(worktree)
                     if os.path.isfile(os.path.join(worktree, file))]
        if protected:
            prompt += ' You may not edit these toolchain files: {}.'.format(', '.join(protected))
        prompt += ' Write the diff for the review with exactly this command: `{}`.'.format(
            runner_ticket_setup.get_review_diff_command(base))
        if not installed:
            prompt += (' The runner could not install the dependencies (toolchain.install failed). Do not install '
                       'them: if the ticket needs them, stop as blocked.')
        runner_status.set_agent_status(slot['role'], 'working', 'Implementing #{} on {}: {}'.format(
            n, on_backend, title))
        test_command = ps_compat.to_text(get_opt(get_opt(config, 'toolchain', None), 'test', ''))
        progress = run_progress.new_run_progress(n, max_turns, test_command)
        progress['backend'] = on_backend
        runner_status.set_agent_progress(slot['role'], progress, force=True)
        slot['progress'] = progress
        auth = False
        extra_round = False
        # Read before the agent starts: only this snapshot can be carried over.
        stored_review = runner_review.read_stored_review(n)
        if resume:
            # The state the killed run started from.
            mode = resume.get('mode')
            start_sha = resume.get('startSha')
            agent_sha = resume.get('agentSha')
            merge_sha = resume.get('mergeSha')
            base_sha = resume.get('baseSha')
            conflicts = ps_compat.as_list(resume.get('conflicts'))
            stored_review = resume.get('review')
            prompt = (
                'The runner was stopped while you worked (reboot or killed process). Check the worktree state '
                '(git status, git log, git diff), then finish the ticket as before, newer feedback in the ticket '
                'file included, and end with your full final message, TGMA-STATUS line included. The ticket file '
                '{} was written again just now.').format(ticket_file)
            extra_round = ps_compat.is_true(resume.get('extraRound'))
            session_record = resume
        else:
            session_record = {
                'sessionId': str(uuid.uuid4()), 'backend': backend['name'], 'kind': backend['kind'], 'base': base,
                'baseTip': _git_text(['rev-parse', base_ref], work_dir=worktree), 'remote': remote_head,
                'started': runner_status.format_local_time(), 'resumed': False, 'mode': mode,
                'localAhead': local_ahead, 'startSha': start_sha, 'agentSha': agent_sha, 'mergeSha': merge_sha,
                'baseSha': base_sha, 'conflicts': list(conflicts), 'review': None, 'extraRound': False}
            if stored_review is not None:
                session_record['review'] = stored_review
            save_session_record(n, session_record)
        restore_pending = True
        plugin_dir = runner_ticket_setup.resolve_plugin_dir(
            ps_compat.to_text(get_opt(config, 'pluginDir', '')))
        guidance = list(process_plugins.guidance_files(runner_state.PROJECT_DIR, plugin_dir))
        if guidance:
            prompt += '\nOPTIONAL PROJECT GUIDES (read only those that apply):'
            for name, entry, _ in guidance:
                prompt += '\n{} {}'.format(name, entry.replace('\\', '/'))
        # The stream-json output of a Claude run, for the block triage.
        stream = ''
        agy_http_error = ''
        agy_denial = ''
        if ps_compat.same_text(backend['kind'], 'agy'):
            if not backends.test_agy_quota(backend, model):
                log('Issue #{}: quota reached on {}. Back to ready.'.format(n, backend['name']))
                runner_native.set_issue_status(n, 'status:ready')
                return 'quota'
            prompt += (" Running on Antigravity (agy) backend: do not invoke the Claude-only tgma:reviewer subagent. "
                       "Do a thorough self-review of your diff instead and write 'VERDICT: approve' (with any open "
                       'remarks) in the ## Review section; the runner schedules a Claude cross-review on the PR.')
            agy_settings = runner_ticket_setup.new_implementer_settings(model, worktree, ticket_file, base)
            res = _run_unattended(lambda: backends.invoke_backend_agy(
                backend, 'implementer', backends.add_shell_rules(prompt), worktree, configured_model, effort, agy_settings,
                add_dirs=[os.path.dirname(ticket_file)]))
            exit_code = get_opt(res, 'code', None)
            run_out = ps_compat.to_text(get_opt(res, 'out', ''))
            run_err = ps_compat.to_text(get_opt(res, 'err', ''))
            runner_status.write_utf8_file(log_base + '.json', run_out)
            if run_err:
                runner_status.write_utf8_file(log_base + '.stderr.txt', run_err)
            json = get_opt(res, 'json', None)
            agy_turns = progress['turns']
            reported_turns = ps_compat.to_text(get_opt(res, 'turns', ''))
            if re.search('^[0-9]+$', reported_turns):
                agy_turns = int(reported_turns)
            slot['stats'] = {'turns': agy_turns, 'cost': None, 'backend': backend['name']}
            result_text = ps_compat.to_text(get_opt(res, 'report', ''))
            subtype = ps_compat.to_text(get_opt(json, 'status', ''))
            is_error = ps_compat.is_true(get_opt(res, 'is_error', False))
            error_text = '{} {}'.format(result_text, run_err)
            if not json or is_error:
                error_text += ' {}'.format(run_out)
            log("Issue #{}: agy exit {}, status '{}', turns {}".format(
                n, ps_compat.to_text(exit_code), subtype, reported_turns))
            quota = is_error and bool(backends.register_backend_failure(backend, error_text, None))
            if is_error:
                agy_http_error = _agy_http_error(run_err, run_out)
            agy_denial = _agy_denial_reason(json, run_err)
        else:
            # The agent file sets sonnet, which only the model of the call overrides.
            reviewer_model = runner_ticket_setup.get_reviewer_model(config)
            if reviewer_model != 'sonnet':
                prompt += " Pass model: '{}' in every call of the tgma:reviewer subagent.".format(reviewer_model)
            claude_args = [
                '-p', backends.add_shell_rules(prompt), '--output-format', 'stream-json', '--verbose', '--permission-mode', 'dontAsk',
                '--settings', runner_ticket_setup.new_implementer_settings(model, worktree, ticket_file, base),
                '--model', model, '--effort', effort, '--max-turns', str(max_turns), '--agent', 'tgma:implementer']
            claude_args += ['--plugin-dir', plugin_dir]

            def first_run():
                nonlocal agent_started
                # Not in claude_args, which the follow-up below reuses with its own --resume.
                session_flag = '--session-id'
                if resume:
                    session_flag = '--resume'
                    # Saved only now: a death from here on is the resumed run's own.
                    session_record['resumed'] = True
                    save_session_record(n, session_record)
                agent_started = True
                return backends.invoke_backend_claude(
                    backend, claude_args + [session_flag, session_record.get('sessionId')], worktree,
                    runner_status.send_run_progress_line)

            res = _run_unattended(first_run)
            exit_code = res.code
            run_err = ps_compat.to_text(res.err)
            runner_status.write_utf8_file(log_base + '.json', ps_compat.to_text(res.out))
            if run_err:
                runner_status.write_utf8_file(log_base + '.stderr.txt', run_err)

            # The stream ends with the result event, which has the fields of the old json output.
            json = run_progress.get_stream_result(res.out)
            stream = res.out
            slot['stats'] = _run_stats(json, progress, backend)
            result_text = ps_compat.to_text(get_opt(json, 'result', ''))
            subtype = ps_compat.to_text(get_opt(json, 'subtype', ''))
            is_error = _run_failed(res, json)
            error_text = '{} {}'.format(result_text, run_err)
            if not json:
                error_text += ' {}'.format(ps_compat.to_text(res.out))
            log("Issue #{}: claude exit {}, subtype '{}', turns {}, {}".format(
                n, res.code, subtype, _number_text(get_opt(json, 'num_turns', '?')),
                backends.format_cost(backend, model, _number_text(get_opt(json, 'total_cost_usd', '?')))))
            # The reset is saved at once: a failure below must not lose it.
            quota = is_error and bool(backends.register_backend_failure(
                backend, error_text, get_opt(json, 'api_error_status', None)))
            subscription = ps_compat.same_text(backend['kind'], 'subscription')
            auth = (is_error and not quota and subscription
                    and bool(runner_quota_sleep.test_auth_failure('{} {}'.format(result_text, run_err), json)))
            if subscription and not is_error and not quota:
                backends.save_subscription_last_ok()

            # The implementer sometimes ends done without a review that covers its work (see
            # runner_review.test_second_round_missing). Resume the same session once to run it.
            if not (is_error or quota or auth) and _match(r'(?m)^\s*tgma-STATUS:\s*(done|load-timeout)\s*$', result_text):
                session_id = ps_compat.to_text(get_opt(json, 'session_id', ''))
                early = runner_review.get_run_review_check(session_id, n, worktree, merge_sha, base_sha, stored_review, base)
                if runner_review.test_second_round_missing(early) and not get_ticket_end_reason(n, open_pr):
                    log('Issue #{}: the review round is missing. Resuming the session once.'.format(n))
                    follow_up = _FOLLOW_UP_SECOND_ROUND
                    if ps_compat.is_true(get_opt(early, 'changed_after', False)):
                        extra_round = True
                        # A kill during this follow-up must not lose the stricter rule.
                        session_record['extraRound'] = True
                        save_session_record(n, session_record)
                        follow_up = _FOLLOW_UP_CHANGED_AFTER
                    elif get_opt(early, 'calls', None) == 0:
                        follow_up = _FOLLOW_UP_NEVER_CALLED
                    resume_args = ['-p', follow_up, '--resume', session_id] + claude_args[2:]
                    res2 = _run_unattended(lambda: backends.invoke_backend_claude(
                        backend, resume_args, worktree, runner_status.send_run_progress_line))
                    runner_status.write_utf8_file(log_base + '.followup.json', ps_compat.to_text(res2.out))
                    json2 = run_progress.get_stream_result(res2.out)
                    if _run_failed(res2, json2):
                        log("Issue #{}: the follow-up run failed. The first run's result stands.".format(n))
                    else:
                        json = json2
                        stream = '{}\n{}'.format(res.out, res2.out)
                        result_text = ps_compat.to_text(get_opt(json, 'result', ''))
                        subtype = ps_compat.to_text(get_opt(json, 'subtype', ''))
                        slot['stats'] = _run_stats(json, progress, backend)

        runner_review.restore_stored_review(n, stored_review)
        restore_pending = False
        # Checked before anything reads the worktree (it may be gone) or pushes the branch again.
        ended = get_ticket_end_reason(n, open_pr)
        if ended:
            log('Issue #{}: {} during the run: the run is dropped, nothing pushed.'.format(n, ended))
            return 'dropped'

        agy = ps_compat.same_text(backend['kind'], 'agy')
        runner_status.set_agent_status(slot['role'], 'working', 'Pushing #{}'.format(n))
        progress['phase'] = 'pushing'
        progress['turns'] = ps_compat.to_int(slot['stats']['turns'])
        runner_status.set_agent_progress(slot['role'], progress, force=True)
        # A report without any status line (free backends forget it) is not a block by itself
        # when the transcript review check below really runs: its delivery and that check
        # decide. On agy that check is a stand-in, so a missing line still blocks. An explicit
        # 'blocked' is a block.
        blocked = not _match(r'(?m)^\s*tgma-STATUS:\s*done\s*$', result_text)
        status_missing = False
        if blocked and not is_error and not agy and not _match(r'(?m)^\s*tgma-STATUS:', result_text):
            blocked = False
            status_missing = True
            log('Issue #{}: the report has no TGMA-STATUS line. Its commits and review check decide.'.format(n))
        unresolved = []
        if conflicts:
            unresolved = list(runner_ticket_setup.get_unresolved_files(worktree, merge_from, conflicts))
        new_commits = 0
        leftover_note = ''
        if unresolved:
            # Conflict markers must never reach the PR. The next run merges again.
            log('Issue #{}: unresolved conflicts, nothing pushed: {}'.format(n, ', '.join(unresolved)))
            blocked = True
        else:
            # Never lose work: commit what the agent left in tracked or added files (untracked
            # ones are kept aside), and push every new commit. A resolved merge may still need
            # its commit, even without any changed file.
            merging = bool(conflicts) and runner_native.invoke_git(
                ['rev-parse', '-q', '--verify', 'MERGE_HEAD'], work_dir=worktree, allow_fail=True).code == 0
            scratch = list(runner_ticket_setup.move_scratch_files(
                worktree, os.path.join(runner_state.STATE_DIR, 'leftovers', log_name)))
            if scratch:
                log('Issue #{}: untracked files not committed, moved to .tgma/state/leftovers/{}: {}'.format(
                    n, log_name, ', '.join(scratch)))
                leftover_note = (
                    '\n\n**Not committed:** the run left untracked files it never added to git. They are not on '
                    "the branch, and are kept in `.tgma/state/leftovers/{}/` on the runner's PC:\n\n{}").format(
                        log_name, _format_file_list(scratch))
            runner_native.add_leftover_changes(worktree, agent_sha, ['-u'])
            changed = [name for name in runner_native.invoke_git(
                ['diff', '--cached', '--name-only', '--no-renames', '-z'], work_dir=worktree).out.split('\0') if name]
            if merging or changed:
                runner_native.invoke_git(['commit', '-m', runner_native.LEFTOVER_SUBJECT.format(n)], work_dir=worktree)
            if changed and not merging:
                log('Issue #{}: the runner committed the changes the run left: {}'.format(n, ', '.join(changed)))
                leftover_note += (
                    '\n\n**Committed after the review:** the run ended with changes it had not committed. The runner '
                    'committed these files after the review:\n\n{}').format(_format_file_list(changed))
            new_commits = _git_count(['rev-list', '--count', '{}..HEAD'.format(agent_sha)], work_dir=worktree)
            # The runner's merge alone is pushed after a successful run only. Otherwise the
            # next run merges again, and still has a commit to deliver.
            if not ps_compat.same_text(agent_sha, start_sha) and (new_commits > 0 or not (is_error or blocked)):
                new_commits = _git_count(['rev-list', '--count', '{}..HEAD'.format(start_sha)], work_dir=worktree)
            # Commits kept from an earlier failed push are delivered too.
            if local_ahead:
                new_commits = _git_count(['rev-list', '--count', '{}..HEAD'.format(remote_ref)], work_dir=worktree)
            if new_commits > 0:
                # A prototype merge ticket also brings what baseBranch has.
                if runner_ticket_setup.stop_workflow_push(
                        n, worktree, ps_compat.unique([base, merge_from]), branch,
                        note='\n\nLog: `{}`.{}'.format(log_path, leftover_note)):
                    return 'blocked'
                try:
                    runner_native.invoke_git(['push', '-u', 'origin', branch], work_dir=worktree)
                except Exception as error:
                    # The local branch stays: the next run starts from its commits and pushes them.
                    log(('Issue #{0}: push failed after retries. The finished commits are kept on the local branch '
                         '{1}. Recovery: run `git push -u origin {1}` in the repository, or let the next run resume '
                         'the ticket and push it. {2}').format(n, branch, error))
                    try:
                        runner_native.set_issue_status(n, 'status:ready')
                    except Exception as status_error:
                        log('Issue #{}: could not set status:ready either: {}'.format(n, status_error))
                    return 'error'
        # The captures and the balance numbers must match the PR head: a run that pushed nothing
        # replaces them only when it succeeded.
        if open_pr and (new_commits > 0 or not (blocked or is_error)):
            runner_ticket_setup.keep_captures(worktree, pr_number, replace=new_commits > 0)
            _keep_pr_balance(worktree, pr_number, replace=new_commits > 0)
        pushed = ''
        if new_commits > 0:
            pushed = ' The work so far is pushed to branch `{}`.'.format(branch)

        # Without merges: the runner's merge of the base branch delivers nothing by itself.
        ahead_commits = _git_count(['rev-list', '--count', 'origin/{}..HEAD'.format(base), '--no-merges'],
                                   work_dir=worktree)
        # An iteration also delivers the commits that a failed review check held back.
        held = bool(open_pr) and bool(runner_review.test_held_commits(n))
        delivers = held or runner_ticket_setup.test_has_delivery(mode, new_commits, ahead_commits)
        # A done run with nothing to add, while a verdict is not about the PR head (start_sha): an
        # earlier run pushed that work and died before it was reviewed. It goes back to review.
        unreviewed = (bool(open_pr) and not (delivers or blocked or is_error or status_missing)
                      and not runner_review.test_verdicts_cover_head(n, start_sha))

        # The review is checked in the transcript: the report of the implementer proves nothing.
        # On agy, the Claude-only tgma:reviewer subagent is skipped in favor of PR cross-review.
        review_check = None
        if not is_error:
            if agy:
                review_check = {'passed': True, 'reason': '', 'verdict': 'approve', 'answer': '', 'calls': 0}
            else:
                review_check = runner_review.get_run_review_check(
                    ps_compat.to_text(get_opt(json, 'session_id', '')), n, worktree, merge_sha, base_sha, stored_review, base)
                # The extra round after a change must approve, even if it is the 2nd call or later.
                if extra_round and get_opt(review_check, 'passed', False) and get_opt(review_check, 'verdict', None) != 'approve':
                    review_check = runner_review.new_review_check(
                        False, 'The extra round of tgma:reviewer, after files changed, did not approve.',
                        get_opt(review_check, 'verdict', ''), get_opt(review_check, 'answer', ''),
                        get_opt(review_check, 'calls', 0), True)
                if ps_compat.is_true(get_opt(review_check, 'carried', None)):
                    log('Issue #{}: no file changed and tgma:reviewer did not run. The earlier verdict, approve, is carried over.'.format(n))
                # A run reported blocked skips the review: its failed check is no news.
                if not (blocked or get_opt(review_check, 'passed', False)):
                    log('Issue #{}: review check failed. {}'.format(n, ps_compat.to_text(get_opt(review_check, 'reason', ''))))
        review_passed = ps_compat.is_true(get_opt(review_check, 'passed', False))
        review_approved = review_passed and ps_compat.same_text(get_opt(review_check, 'verdict', ''), 'approve')
        review_reason = ps_compat.to_text(get_opt(review_check, 'reason', ''))
        carried = get_opt(review_check, 'carried', None)

        # Stopped only on test timeouts under load (TGMA-STATUS: load-timeout), with an approved
        # review: not a block yet. tgma/test below reruns them, and you are asked only if they
        # still time out.
        load_report = bool(block_triage.test_load_timeout_report(result_text))
        load_blocked = bool(load_report and not is_error and not agy and delivers and not unresolved
                            and review_approved and runner_test_check.get_pr_test_command())
        if load_blocked:
            blocked = False
            log('Issue #{}: blocked on test timeouts under load with an approved review: tgma/test decides.'.format(n))

        # Check every pushed commit that a PR shows, whatever the outcome of the run.
        check = None
        opens_pr = not (open_pr or quota or is_error or blocked) and delivers and review_passed
        if opens_pr or (open_pr and new_commits > 0) or unreviewed:
            check = runner_test_check.invoke_test_check(n, worktree, log_base, slot['role'], base)
        # The agent and the tests are done: report what Smart App Control blocked meanwhile.
        sac_report = smart_app_control.invoke_sac_report(slot['sac_since'])
        sac_section = ''
        if sac_report:
            sac_section = '\n\n{}'.format(sac_report)
        # Goes wherever the run is reported.
        sac_section += leftover_note
        if open_pr:
            runner_test_check.add_test_failure_comment(pr_number, check)
            if new_commits > 0:
                runner_update.add_submodule_comment(pr_number, worktree)

        # A new head, a new PR, or held commits that now pass the check get the verdict of
        # this run. A failed run has none.
        reported_done = not (blocked or is_error)
        reviewed = reported_done and review_passed
        review_section = ''
        presentation_section = ''
        head = ''
        # The agent's report, masked whole before any section of it is parsed for GitHub (summary,
        # presentation, tuned constants, design questions, generator declaration). The status and
        # verdict lines are still read from the raw text.
        published_text = block_triage.mask_published_text(result_text)
        # Constants tuned to a measured target: a large drift is the human's call. Labelled before
        # any early return below: the commits may already be on an open PR.
        tuned = None if is_error else runner_ticket_setup.get_tuned_constants(published_text)
        if tuned:
            runner_merge.require_presentation(n)
        tuned_section = None if tuned is None else runner_review.format_tuned_section(tuned)
        if new_commits > 0 or opens_pr or (held and reviewed) or unreviewed:
            review = None
            # agy has no transcript: its stand-in approval says nothing about work it did not do.
            if not (is_error or (unreviewed and agy)):
                review = runner_review.get_checked_review(review_check, result_text, ticket_file)
                # A carried review keeps the value of the backend that made it.
                if review and not ps_compat.is_true(carried):
                    review['cross_review'] = cross_review.test_cross_review_needed(backend)
            # Held until a run reported done passes the check.
            still_held = bool(open_pr) and not reviewed and (held or reported_done)
            head = _git_text(['rev-parse', 'HEAD'], work_dir=worktree)
            runner_review.save_review_verdict(n, review, head, still_held)

            review_section = runner_review.format_review_section(review)
            # A failed run has no presentation either: missing, never guessed.
            presentation = None
            design_questions = ''
            if not is_error:
                presentation = runner_review.get_presentation(published_text)
                design_questions = runner_ticket_setup.get_design_questions(published_text)
            if presentation:
                runner_review.set_sensitive_files(presentation, head, base)
            runner_review.save_presentation(n, presentation, head, design_questions)
            presentation_section = runner_review.format_presentation_section(presentation)
            if open_pr:
                runner_review.update_pr_review(ps_compat.get_member(open_pr, 'number'), n, review_section,
                                               presentation_section, tuned_section)

        # Also without a new commit: an iteration may only fix the block. Before the security review reads it.
        if open_pr and reviewed:
            runner_review.update_pr_declaration(ps_compat.get_member(open_pr, 'number'), n, published_text)

        # An updated PR gets its security verdict, whatever the outcome of the run. Not in a
        # slot or a lane: the security step of the main run reviews the PR, so that only one
        # security run at a time writes .tgma/state/security-settings.json.
        security = ''
        if open_pr and new_commits > 0 and not (quota or auth) and not runner_state.WORKER_RUN:
            security = security_review.invoke_security_review(n, ps_compat.get_member(open_pr, 'number'), head)

        previous_http_error = _previous_agy_failure(n, agy_http_error, 'http')
        # A denied tool in a successful run, or alongside another named stop, is incidental.
        denial_stop = ''
        if agy_denial and blocked and not (unresolved or quota or agy_http_error or load_report):
            report_summary = re.sub(r'(?m)^\s*tgma-STATUS:.*$', '', result_text, flags=re.IGNORECASE).strip()
            named_stop = (block_triage.test_named_cause_report(result_text)
                          or block_triage.get_tool_quota_report(result_text)
                          or _match(r'(?m)^\s*tgma-STATUS:\s*already-satisfied', result_text))
            if not named_stop and (not report_summary or _match(block_triage.DENIAL_CAUSE_PATTERN, report_summary)):
                denial_stop = agy_denial
        previous_denial = _previous_agy_failure(n, denial_stop, 'denial')
        if denial_stop:
            reason = denial_stop + ('. Repeated after one retry.' if previous_denial else '. Back to `status:ready` for one retry.')
            runner_native.add_issue_comment(n, 'tgma runner: {}{} Log: `{}`.'.format(reason, pushed, log_path) + sac_section)
            runner_native.set_issue_status(n, 'status:blocked' if previous_denial else 'status:ready')
            if previous_denial:
                block_triage.invoke_block_triage('implementer', n, reason, json, 'human', reason, log_path,
                                                 worktree, backend['name'], run_start, stream)
                return 'blocked'
            return 'escalated'

        if agy_http_error:
            if not previous_http_error:
                runner_native.add_issue_comment(n, 'tgma runner: agy HTTP error: {}. Back to `status:ready` for one retry.{} Log: `{}`.'.format(
                    agy_http_error, pushed, log_path) + sac_section)
                runner_native.set_issue_status(n, 'status:ready')
                return 'quota' if quota else 'escalated'
            # A second consecutive error follows the normal failure/block path, even for a quota error.
            error_text = 'Two consecutive agy HTTP errors:\nFirst: {}\nSecond: {}\n{}'.format(
                previous_http_error, agy_http_error, error_text)
            quota = False

        if quota:
            log('Issue #{}: quota reached on {}. Back to ready.'.format(n, backend['name']))
            runner_native.set_issue_status(n, 'status:ready')
            return 'quota'
        if auth:
            log('Issue #{}: Claude could not authenticate. Back to ready.'.format(n))
            runner_native.set_issue_status(n, 'status:ready')
            return 'auth'
        # Only an external tool's quota stopped the work (TGMA-STATUS: tool-quota). Only holds
        # in a row are counted: any other end of a run starts the count again.
        tool_quota = None if is_error or unresolved else block_triage.get_tool_quota_report(result_text)
        if not tool_quota:
            runner_queue.clear_tool_hold_count(n)
        if resume and is_error:
            log('Issue #{}: the resumed session failed. Back to ready for a fresh run.'.format(n))
            runner_native.set_issue_status(n, 'status:ready')
            runner_native.add_issue_comment(n, (
                'tgma runner: the resumed session of an interrupted run failed. Back to `status:ready` for a fresh '
                'run.{} Log: `{}`.{}').format(pushed, log_path, leftover_note))
            if ps_compat.same_text(security, 'quota'):
                return 'quota'
            return 'escalated'
        if is_error and ps_compat.same_text(subtype, 'error_max_turns'):
            turns = _number_text(get_opt(json, 'num_turns', '?'))
            if backend['rank'] < backends.get_tier_rank('top'):
                # A weaker backend ran out of turns: floor:top sends the next run to a higher one.
                log('Issue #{}: turn limit reached on {}. Back to ready on a higher backend.'.format(n, backend['name']))
                runner_native.invoke_gh(['issue', 'edit', str(n), '--add-label', 'floor:top'])
                runner_native.set_issue_status(n, 'status:ready')
                runner_native.add_issue_comment(n, (
                    'tgma runner: the run reached its turn limit (`error_max_turns`, {} turns) on the {} backend. '
                    'The ticket goes back to `status:ready` with `floor:top`, so that the next run uses a higher '
                    'backend.{} Log: `{}`.{}').format(turns, backend['name'], pushed, log_path, leftover_note))
                return 'escalated'
            limit_reason = 'The run reached its turn limit (error_max_turns, {} turns) on the {} backend.'.format(
                turns, backend['name'])
            log('Issue #{}: {}'.format(n, limit_reason))
            runner_native.set_issue_status(n, 'status:blocked')
            runner_native.add_issue_comment(n, 'tgma runner: {} Log: `{}`.{}{}'.format(
                limit_reason, log_path, pushed, leftover_note))
            block_triage.invoke_block_triage('implementer', n, limit_reason, json, 'human', limit_reason, log_path,
                                             worktree, backend['name'])
            if ps_compat.same_text(security, 'quota'):
                return 'quota'
            return 'error'
        if is_error:
            log('Issue #{}: run failed.'.format(n))
            runner_native.set_issue_status(n, 'status:blocked')
            if unresolved:
                pushed = ' Nothing was pushed: unresolved merge conflicts in {}.'.format(', '.join(unresolved))
            runner_native.add_issue_comment(n, (
                'tgma runner: the unattended run failed (exit code {}, {}).{} Log: `.tgma/state/logs/{}.json`.'
                '\n\n```text\n{}\n```').format(ps_compat.to_text(exit_code), subtype, pushed, log_name,
                                               runner_ticket_setup.get_excerpt(
                                                   block_triage.mask_published_text(error_text))) + sac_section)
            block_triage.invoke_block_triage('implementer', n, error_text, json, '', '', log_path, worktree,
                                             backend['name'], run_start, stream)
            # 'quota' stops the runner, here reached during the security review.
            if ps_compat.same_text(security, 'quota'):
                return 'quota'
            return 'error'

        # Published below on the issue or the PR: the masked report without its status lines.
        summary = ps_compat.trim(re.sub(r'(?m)^\s*tgma-STATUS:.*$', '', published_text, flags=re.IGNORECASE))
        if not summary:
            summary = '(no summary)'

        # The ticket waits for the reset, ready, and nothing is asked of you.
        if tool_quota:
            tool, reset = tool_quota['tool'], tool_quota['reset']
            if tool == 'agy':
                confirmed = backends.save_agy_quota_reset()
                if confirmed:
                    reset = max(reset or confirmed, confirmed)
            capped = False
            # A failed or blocking security review of the open PR waits for you: no hold.
            if ps_compat.same_text(security, 'failed') or ps_compat.same_text(security, 'blocking'):
                next_step = ('The work is not complete. The security review waits for you, so the ticket is not on '
                             'hold.')
            elif runner_queue.count_tool_hold(n) > _TOOL_QUOTA_MAX_HOLDS:
                # The report is agent output: it must not restart its own ticket for ever.
                capped = True
                runner_queue.clear_tool_hold_count(n)
                next_step = ('The ticket was already held {} times in a row for a tool quota, so it is blocked for '
                             'you instead of being held again.').format(_TOOL_QUOTA_MAX_HOLDS)
                runner_native.set_issue_status(n, 'status:blocked')
            else:
                until = reset or kit.utc_now() + datetime.timedelta(hours=_TOOL_QUOTA_DEFAULT_HOURS)
                held_until = until.astimezone().strftime('%Y-%m-%d %H:%M %z')
                next_step = 'The ticket is on hold until {} and starts again by itself after that.'.format(held_until)
                # Held before it is ready again, so that no lane picks it in between.
                runner_queue.add_tool_hold(n, until)
                runner_native.set_issue_status(n, 'status:ready')
            log('Issue #{}: the quota of {} is exhausted. {}'.format(n, tool, next_step))
            runner_native.add_issue_comment(n, 'tgma runner: the quota of `{}` is exhausted. {}{}\n\n{}{}'.format(
                tool, next_step, pushed, summary, sac_section))
            if capped:
                reason = 'The quota of `{}` was reported exhausted. {}'.format(tool, next_step)
                block_triage.invoke_block_triage('implementer', n, reason, json, 'human', reason, log_path, worktree,
                                                 backend['name'])
                return 'quota' if ps_compat.same_text(security, 'quota') else 'blocked'
            if ps_compat.same_text(security, 'failed'):
                return 'blocked'
            if ps_compat.same_text(security, 'blocking'):
                runner_native.set_issue_status(n, 'status:in-review')
                return 'done'
            if ps_compat.same_text(security, 'quota'):
                return 'quota'
            return 'escalated'

        if status_missing and not blocked and delivers and review_passed:
            # Never auto merged: the human always reviews a run that did not say it was done.
            runner_merge.require_presentation(n)
            summary = ('> **The report had no `TGMA-STATUS:` line.** The runner delivered the commits because the '
                       'review check passed, and kept this PR out of the auto merge lane (`merge:present`): review '
                       'it yourself.\n\n{}').format(summary)

        if load_blocked:
            runner_merge.require_presentation(n)
            summary = ('> **The implementer reported test timeouts under machine load.** The runner delivered the '
                       'commits because the review approved them, and kept this PR out of the auto merge lane '
                       '(`merge:present`): review it yourself.\n\n{}').format(summary)

        # The implementer found the ticket already satisfied on the base branch: no bug, no
        # block to classify. The human closes it in /tgma:present, with the evidence below.
        if (_match(r'(?m)^\s*tgma-STATUS:\s*already-satisfied\s*$', result_text) and not delivers and not unresolved
                and not open_pr):
            log('Issue #{}: already satisfied on {}. Waiting for you to close it.'.format(n, base))
            runner_native.set_issue_status(n, 'status:blocked')
            runner_native.add_issue_comment(n, (
                'tgma runner: the implementer reports this ticket is already satisfied on `{}`, with nothing to '
                'change (not verified by the runner: check the evidence below). Its evidence:\n\n{}{}').format(
                    base, summary, sac_section))
            satisfied = 'Already satisfied on {}, no change needed: close it as already fixed in /tgma:present.'.format(base)
            block_triage.invoke_block_triage('implementer', n, satisfied, json, 'human', satisfied, log_path, worktree,
                                             backend['name'])
            if ps_compat.same_text(security, 'quota'):
                return 'quota'
            return 'blocked'

        if not unreviewed and (blocked or not delivers or not review_passed):
            reason = 'The implementer reported it is blocked.'
            # The status line stays in the comment: the block triage reads it there.
            if blocked and load_report and not unresolved:
                reason = 'The tests time out under machine load.'
                if delivers and not review_approved:
                    reason += ' The review did not approve the commits either. {}'.format(review_reason)
                summary = 'TGMA-STATUS: load-timeout\n\n{}'.format(summary)
            if not blocked:
                reason = 'The run finished without any change.'
                if delivers:
                    reason = "The review check of the run's transcript failed. {}".format(review_reason)
                    if not open_pr:
                        reason += ' No pull request was opened.'
            if unresolved:
                reason = ('The conflicts of the merge of `origin/{}` are not resolved, so nothing was pushed. '
                          'Conflicted files:\n\n- {}').format(merge_from, '\n- '.join(unresolved))
            log('Issue #{}: blocked. {}'.format(n, reason))
            runner_native.set_issue_status(n, 'status:blocked')
            runner_native.add_issue_comment(n, 'tgma runner: {}{}{}\n\n{}{}'.format(
                reason, pushed, runner_ticket_setup.get_denial_section(json), summary, sac_section))
            # A failed review check is a fault of the agent or the kit, not a decision for you.
            forced = ''
            if not blocked and delivers and not unresolved:
                forced = block_triage.KIT_BUG
            # A missing second review round is an agent miss the follow-up did not fix: no project bug.
            if forced and runner_review.test_second_round_missing(review_check):
                forced = 'human'
            block_triage.invoke_block_triage('implementer', n, '{}\n\n{}'.format(reason, summary), json, forced, reason,
                                             log_path, worktree, backend['name'], run_start, stream)
            if ps_compat.same_text(security, 'quota'):
                return 'quota'
            return 'blocked'

        if open_pr:
            file = os.path.join(runner_state.STATE_DIR, 'pr-comment-{}.md'.format(n))
            news = 'new iteration pushed.'
            if new_commits == 0:
                news = 'the commits already pushed now pass the review check.'
            if unreviewed:
                news = 'this run changed nothing, but the branch already held unreviewed work: back to review.'
            runner_status.write_utf8_file(file, 'tgma runner: {} Model backend: {}.\n\n{}{}'.format(
                news, on_backend, summary, sac_section))
            runner_native.invoke_gh(['pr', 'comment', pr_number, '--body-file', file])
            os.remove(file)
            # A carried approval reviewed nothing: a cross-review still pending stays pending, and
            # one that its backend needed is asked for again.
            if review_passed and not ps_compat.is_true(carried):
                cross_review.update_cross_review_label(ps_compat.get_member(open_pr, 'number'), backend)
            elif ps_compat.is_true(carried) and get_opt(carried, 'cross_review', None) is True:
                cross_review.initialize_cross_review_label()
                runner_native.invoke_gh(['api', '-X', 'POST', 'repos/{owner}/{repo}/issues/' + pr_number + '/labels',
                                         '-f', 'labels[]={}'.format(cross_review.CROSS_REVIEW_LABEL)])
            log('Issue #{}: iteration delivered to PR #{}.'.format(n, pr_number))
        else:
            file = os.path.join(runner_state.STATE_DIR, 'pr-body-{}.md'.format(n))
            runner_status.write_utf8_file(file, '{}{}{}\n\nModel backend: {}.\n\n{}\n\n{}\n\nCloses #{}'.format(
                tuned_section + '\n\n' if tuned_section else '', summary, sac_section, on_backend,
                ps_compat.to_text(presentation_section),
                ps_compat.to_text(review_section), n))
            create_args = ['pr', 'create', '--base', base, '--head', branch, '--title', title, '--body-file', file]
            # Set at creation, so that no step sees the PR without it.
            if cross_review.test_cross_review_needed(backend) or ps_compat.is_true(get_opt(carried, 'cross_review', False)):
                cross_review.initialize_cross_review_label()
                create_args += ['--label', cross_review.CROSS_REVIEW_LABEL]
            url = ps_compat.to_text(runner_native.invoke_gh(create_args).out)
            os.remove(file)
            log('Issue #{}: PR opened: {}'.format(n, url))
            runner_test_check.add_test_failure_comment(url, check)
            # Without a number in the URL, or in a slot or a lane, the main run's security step reviews the PR.
            new_pr = _match(r'/pull/(\d+)\s*$', url)
            if new_pr:
                runner_ticket_setup.keep_captures(worktree, new_pr.group(1))
                _keep_pr_balance(worktree, new_pr.group(1))
                runner_update.add_submodule_comment(int(new_pr.group(1)), worktree)
            if new_pr and not runner_state.WORKER_RUN:
                security = security_review.invoke_security_review(n, int(new_pr.group(1)), head)
        # A missing verdict has already blocked the issue. A blocking one goes to review below:
        # the PR waits for /tgma:present and cannot auto merge.
        if ps_compat.same_text(security, 'failed'):
            return 'blocked'
        # A fix verdict already sent the issue back to status:ready for an automatic iteration.
        if ps_compat.same_text(security, 'fix'):
            return 'done'
        runner_native.set_issue_status(n, 'status:in-review')
        if ps_compat.same_text(security, 'quota'):
            return 'quota'
        return 'done'
    finally:
        if restore_pending:
            runner_review.restore_stored_review(n, stored_review)
        # A run that ended early (quota, merge failure, runner error) is reported too (log and issue only).
        if sac_report is None:
            smart_app_control.invoke_sac_report(slot['sac_since'])
        # A resume that failed before its agent started keeps the dead run's worktree and record for the next try.
        if not (resume and not agent_started):
            runner_ticket_setup.remove_worktree(worktree)
            try:
                os.remove(get_session_record_path(n))
            except OSError:
                pass
