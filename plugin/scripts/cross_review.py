"""The Claude cross-review of the PRs made on a backend below the top tier
(docs/backends.md). Their in-session reviewer ran on the same weaker model, so a top backend
reviews the diff again before the PR can merge in the auto lane.

The objects are dicts:
  run of the agent  'quota' (bool), 'verdict' ('approve', 'changes-requested', '' or None),
                    'report', 'failure', 'log_name', 'json' (the parsed result of claude, or
                    None), 'type_mismatch' (text), 'type_label_missing' (bool), and 'reused'
                    (True) for a verdict read from a comment already posted
  stored review     .tgma/state/reviews/issue-<n>.json, to which 'typeMismatch' and
                    'typeLabelMissing' are added
"""
import backends
import block_triage
import kit
import ps_compat
import runner_environment
import runner_merge
import runner_native
import runner_queue
import runner_review
import runner_state
import runner_status
import runner_ticket_setup
import runner_update
import security_review
import security_settings

import os
import re
import shutil
import time
import urllib.parse

CROSS_REVIEW_LABEL = 'review:claude-pending'
# Marks the runner's cross-review comments on a PR, so that rounds can be counted.
CROSS_REVIEW_MARKER = '<!-- tgma:cross-review -->'
# After this many changes-requested verdicts on a PR, the issue is blocked for the human.
CROSS_REVIEW_MAX_ROUNDS = 3

CROSS_REVIEW_LABEL_READY = False

_FILE_LINE_END = re.compile(r'\r\n|\n|\r')
# -cmatch: the case counts.
_TYPE_LABEL_LINE = re.compile(r'^Type label:.*type:')


def _same(a, b):
    """a -eq b for two texts: case ignored."""
    return ps_compat.equals_ignore_case(ps_compat.to_text(a), ps_compat.to_text(b))


def _number_text(value):
    """A JSON number in a log line: 1.0 is written 1, as PowerShell does."""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return ps_compat.to_text(value)


def _label_endpoint(pr):
    return 'repos/{{owner}}/{{repo}}/issues/{}/labels/{}'.format(pr, urllib.parse.quote(CROSS_REVIEW_LABEL, safe=''))


def _comments(pr):
    return ps_compat.as_list(runner_native.invoke_gh_list('repos/{{owner}}/{{repo}}/issues/{}/comments'.format(pr)))


def _body(comment):
    return ps_compat.to_text(runner_native.get_opt(comment, 'body', None))


def test_cross_review_needed(backend=None):
    """True if work of this backend needs the cross-review: its tier is below top or it uses
    agy (which skips the Claude-only in-session tgma:reviewer check). A backend without a
    rank needs it too."""
    rank = runner_native.get_opt(backend, 'rank', None)
    if isinstance(rank, bool) or not isinstance(rank, (int, float)):
        return True
    return rank < backends.get_tier_rank('top') or _same(runner_native.get_opt(backend, 'kind', None), 'agy')


def initialize_cross_review_label():
    """Creates the label once per run, for a project set up before it existed. Raises on
    failure: a PR without the label could merge unreviewed."""
    global CROSS_REVIEW_LABEL_READY
    if CROSS_REVIEW_LABEL_READY:
        return
    runner_native.invoke_gh(['label', 'create', CROSS_REVIEW_LABEL, '--color', 'fbca04', '--force',
                             '--description', 'Made by a model below the top tier: waits for the Claude cross-review'])
    CROSS_REVIEW_LABEL_READY = True


def update_cross_review_label(pr=0, backend=None):
    """After an iteration delivered to PR 'pr': a backend below the top tier asks for the
    cross-review (a failure raises, so that the ticket stops); a top backend's own reviewer
    is enough, so the label goes."""
    if test_cross_review_needed(backend):
        initialize_cross_review_label()
        # REST, not 'gh pr edit': gh 2.46 reads Projects (classic) there, which GitHub rejects.
        runner_native.invoke_gh(['api', '-X', 'POST', 'repos/{{owner}}/{{repo}}/issues/{}/labels'.format(pr),
                                 '-f', 'labels[]={}'.format(CROSS_REVIEW_LABEL)])
    elif not ps_compat.is_true(runner_native.get_opt(backend, 'default', None)):
        runner_native.invoke_gh(['api', '-X', 'DELETE', _label_endpoint(pr)], allow_fail=True)


def get_cross_review_rounds(pr=0):
    """The changes-requested cross-reviews already posted on the PR, by a trusted author."""
    comments = [comment for comment in _comments(pr)
                if runner_queue.test_trusted_author(comment) and kit.has_marker(_body(comment), CROSS_REVIEW_MARKER)
                and '**changes-requested**' in _body(comment)]
    return len(comments)


def get_cross_review_verdict_for(pr=0, head=''):
    """The verdict of the runner's cross-review comment already posted for commit 'head', or
    None. A comment without a verdict is not reused: setting the issue back to in-review
    asks for a new run."""
    prefix = ' runner: Claude cross-review of commit {}: **'.format(head)
    pattern = re.compile(kit.names_pattern() + re.escape(prefix) + r'(approve|changes-requested)\*\*')
    for comment in _comments(pr):
        body = _body(comment)
        if not runner_queue.test_trusted_author(comment) or not kit.has_marker(body, CROSS_REVIEW_MARKER):
            continue
        match = pattern.search(body)
        if match:
            return match.group(1)
    return None


def invoke_cross_review_agent(number=0, pr=0, head='', backend=None, pr_base=''):
    """Runs tgma:reviewer headless on 'backend', read-only, in a worktree on the base branch,
    so that it never loads the settings, hooks or CLAUDE.md of the PR branch. It reads the
    ticket file and the diff of the PR against its own base 'pr_base' (default baseBranch; a
    proto/* branch for a prototype child), which the runner writes into the worktree."""
    get_opt = runner_native.get_opt
    config = runner_state.CONFIG
    base = get_opt(config, 'baseBranch', 'main')
    if not pr_base:
        pr_base = base
    log_name = '{}-review-{}'.format(kit.utc_now().astimezone().strftime('%Y%m%d-%H%M%S'), number)
    log_base = os.path.join(runner_state.LOG_DIR, log_name)
    started = time.monotonic()
    role = get_opt(get_opt(config, 'roles', None), 'reviewer', None)
    model = backends.get_backend_model(backend, 'sonnet')
    settings = security_settings.write_security_settings(runner_state.PROJECT_DIR, mode='pr')

    worktree = os.path.join(runner_state.WORKTREES_ROOT, 'review-{}'.format(number))
    os.makedirs(runner_state.WORKTREES_ROOT, exist_ok=True)
    runner_ticket_setup.remove_worktree(worktree)
    try:
        # A ticket started before the kit's rename has its branch under the old name.
        branches = kit.ticket_branches(number)
        for branch in branches:
            fetched = runner_native.invoke_git(['fetch', 'origin'] + ps_compat.unique(
                [ps_compat.to_text(base), pr_base, branch]), allow_fail=branch != branches[-1])
            if fetched.code == 0:
                break
        diff = runner_native.invoke_git(['diff', 'origin/{}...{}'.format(pr_base, head)]).out
        runner_native.invoke_git(['worktree', 'add', '--detach', worktree, 'origin/{}'.format(base)])
        runner_ticket_setup.new_review_folder(worktree)
        diff_file = kit.project_path(worktree, 'state', 'review.diff')
        ticket_file = kit.project_path(worktree, 'state', 'ticket.md')
        runner_status.write_utf8_file(diff_file, diff)
        shutil.copyfile(runner_queue.write_ticket_file(number, {'number': pr}), ticket_file)
        # The type check needs the ticket's 'Type label:' line in the prompt, as for the in-session reviewer.
        label_line = ''
        for line in _FILE_LINE_END.split(ps_compat.read_all_text(ticket_file)):
            if _TYPE_LABEL_LINE.search(line):
                label_line = ps_compat.trim(line)
                break
        label_missing = not label_line
        prompt = ('Unattended cross-review of pull request #{} (issue #{}), made by another model. '
                  'The ticket text is in {} (in an iteration, the latest feedback counts). The diff is in {}. '
                  '{} Follow the tgma reviewer instructions.').format(pr, number, ticket_file, diff_file, label_line)
        claude_args = ['-p', prompt, '--output-format', 'json', '--permission-mode', 'dontAsk',
                       '--settings', settings, '--model', model,
                       '--effort', runner_ticket_setup.get_role_effort(role, 'reviewer', 'medium'),
                       '--max-turns', '40', '--agent', 'tgma:reviewer']
        claude_args += ['--plugin-dir', runner_ticket_setup.resolve_plugin_dir(ps_compat.to_text(get_opt(config, 'pluginDir', '')))]
        os.environ['TGMA_UNATTENDED'] = '1'
        try:
            res = backends.invoke_backend_claude(backend, claude_args, worktree)
        finally:
            os.environ.pop('TGMA_UNATTENDED', None)
    finally:
        runner_ticket_setup.remove_worktree(worktree)
    runner_status.write_utf8_file(log_base + '.json', res.out)
    if res.err:
        runner_status.write_utf8_file(log_base + '.stderr.txt', res.err)

    json = None
    try:
        json = ps_compat.parse_json(res.out)
    except Exception:
        pass
    has_json = ps_compat.is_true(json)
    report = ps_compat.to_text(get_opt(json, 'result', ''))
    subtype = ps_compat.to_text(get_opt(json, 'subtype', ''))
    is_error = (res.code != 0 or not has_json or ps_compat.is_true(get_opt(json, 'is_error', False))
                or ps_compat.starts_with_ignore_case(subtype, 'error'))
    runner_status.write_log("PR #{}: cross-review on {}: exit {}, subtype '{}', turns {}".format(
        pr, backends.format_backend(backend, model), res.code, subtype, _number_text(get_opt(json, 'num_turns', '?'))))

    verdict = None
    failure = ''
    quota = False
    runner_status.add_run_ledger_entry('cross-review', number, 'error' if is_error else 'done', time.monotonic() - started,
                                       kit.project_relative(runner_state.PROJECT_DIR, 'state', 'logs', '{}.json'.format(log_name)), ps_compat.to_text(get_opt(backend, 'name', '')))
    mismatch = ''
    if is_error:
        error_text = '{} {}'.format(report, res.err)
        if not has_json:
            error_text += ' {}'.format(res.out)
        quota = backends.register_backend_failure(backend, error_text, get_opt(json, 'api_error_status', None))
        failure = 'the run failed: exit code {}, {}'.format(res.code, subtype)
        report = runner_ticket_setup.get_excerpt(error_text)
    else:
        if _same(get_opt(backend, 'kind', ''), 'subscription'):
            backends.save_subscription_last_ok()
        verdict = ps_compat.to_text(get_opt(runner_review.get_review_verdict(report), 'verdict', ''))
        if not verdict:
            failure = 'the review does not end with a VERDICT line'
        mismatch = runner_review.get_type_mismatch(report)
    return {'quota': quota, 'verdict': verdict, 'report': report, 'failure': failure, 'log_name': log_name, 'json': json,
            'type_mismatch': mismatch, 'type_label_missing': label_missing}


def save_cross_review_type(number=0, head='', run=None):
    """Adds the type check of the cross-review to the stored review of the issue, which the
    auto merge reads: a mismatch or a missing label line keeps the PR out of the auto lane.
    What the in-session reviewer already stored stays. A file of another head is left
    alone."""
    get_opt = runner_native.get_opt
    path = os.path.join(runner_state.STATE_DIR, 'reviews', 'issue-{}.json'.format(number))
    if not os.path.exists(path):
        return
    doc = ps_compat.parse_json(ps_compat.read_all_text(path))
    if not isinstance(doc, dict) or ps_compat.to_text(get_opt(doc, 'head', '')) != head:
        return
    mismatch = ps_compat.to_text(get_opt(run, 'type_mismatch', ''))
    if mismatch and not ps_compat.is_true(get_opt(doc, 'typeMismatch', '')):
        doc['typeMismatch'] = mismatch
    if ps_compat.is_true(get_opt(run, 'type_label_missing', False)):
        doc['typeLabelMissing'] = True
    runner_status.write_atomic_file(path, kit.to_json(doc))


def publish_cross_review(number=0, pr=0, head='', run=None):
    """Posts the verdict on the PR, then: approve removes the label; changes-requested sends
    the issue back to ready, where the next run iterates on it, until the round limit blocks
    it; no verdict blocks the issue."""
    get_opt = runner_native.get_opt
    verdict = get_opt(run, 'verdict', None)
    run_report = ps_compat.to_text(get_opt(run, 'report', ''))
    failure = ps_compat.to_text(get_opt(run, 'failure', ''))
    log_name = ps_compat.to_text(get_opt(run, 'log_name', ''))
    # A reused run already has its comment on the PR (and in the round count).
    reused = ps_compat.is_true(get_opt(run, 'reused', False))
    rounds = 0
    if verdict and _same(verdict, 'changes-requested'):
        rounds = get_cross_review_rounds(pr) + (0 if reused else 1)
    report = ''
    if ps_compat.trim(run_report):
        report = '\n\n{}'.format(security_review.format_security_text(run_report))
    # Stored before the comment, so that a retry of a reused verdict finds it already there.
    if not reused:
        save_cross_review_type(number, head, run)
    if reused:
        pass
    elif verdict:
        runner_update.add_pr_comment(pr, 'tgma runner: Claude cross-review of commit {}: **{}**.{}\n\n{}'.format(
            head, verdict, report, CROSS_REVIEW_MARKER))
    else:
        runner_update.add_pr_comment(pr, 'tgma runner: the Claude cross-review of commit {} gave no verdict ({}).{}\n\n{}'.format(
            head, failure, report, CROSS_REVIEW_MARKER))

    if verdict and _same(verdict, 'approve'):
        runner_native.invoke_gh(['api', '-X', 'DELETE', _label_endpoint(pr)], allow_fail=True)
        return 'approve'
    runner_native.remove_accept_label(pr)
    if verdict and _same(verdict, 'changes-requested') and rounds < CROSS_REVIEW_MAX_ROUNDS:
        runner_native.set_issue_status(number, 'status:ready')
        return 'changes-requested'
    runner_native.set_issue_status(number, 'status:blocked')
    if verdict:
        # A round limit is a decision for you: needs:human at once, so the orphan triage of
        # block_triage never classifies it.
        runner_native.invoke_gh(['issue', 'edit', str(number), '--add-label', 'needs:human'])
        reason = ('the Claude cross-review requested changes on PR #{0} {1} times. Run `/tgma:present {0}` to decide, '
                  'or add `floor:top` and set the issue to `status:ready` so that Claude iterates.').format(pr, rounds)
    else:
        reason = ('the Claude cross-review of PR #{}, commit {}, gave no verdict ({}). Log: `.tgma/state/logs/{}.json`. '
                  'Set the issue to `status:in-review` to try again.').format(pr, head, failure, log_name)
    try:
        runner_native.add_issue_comment(number, 'tgma runner: blocked, {}'.format(reason))
    except Exception as error:
        runner_status.write_log('Warning: could not comment on #{}: {}'.format(number, error))
    # No verdict is a failure of the agent or the kit: classify it (a bug issue, or
    # needs:human). A round limit is a decision for you, in /tgma:present. Keep the wording of
    # the comment above: block_triage (DECISION_BLOCK_PATTERN) recognizes it.
    if not verdict:
        try:
            log_path = ''
            if log_name:
                log_path = kit.project_relative(runner_state.PROJECT_DIR, 'state', 'logs', '{}.json'.format(log_name))
            block_triage.invoke_block_triage('cross-review', number, '{}\n\n{}'.format(reason, run_report),
                                             get_opt(run, 'json', None), '', '', log_path)
        except Exception as error:
            runner_status.write_log('Warning: could not classify the failed cross-review of #{}: {}'.format(number, error))
    return 'blocked'


def invoke_cross_review_step():
    """Cross-reviews the open PRs of in-review issues that carry the label, on a free top
    backend, inside the time window and never while you use Claude. Returns 'quota' if the
    review hit a quota, else None. A failure only warns."""
    get_opt = runner_native.get_opt
    try:
        prs = ps_compat.as_list(runner_native.invoke_gh_json(
            ['pr', 'list', '--state', 'open', '--label', CROSS_REVIEW_LABEL, '--limit', '100',
             '--json', 'number,headRefName,headRefOid,baseRefName,isCrossRepository']))
        prs = [pr for pr in prs if ps_compat.is_true(pr) and not ps_compat.is_true(get_opt(pr, 'isCrossRepository', None))
               and runner_merge.get_issue_number_from_branch(get_opt(pr, 'headRefName', '')) > 0]
        if not prs:
            return None
        issues = ps_compat.as_list(runner_native.invoke_gh_json(
            ['issue', 'list', '--state', 'open', '--label', 'status:in-review', '--limit', '100', '--json', 'number']))
        in_review = [ps_compat.to_int(get_opt(issue, 'number', None)) for issue in issues]
    except Exception as error:
        runner_status.write_log('Warning: could not list the PRs waiting for the Claude cross-review: {}'.format(error))
        return None
    for pr in prs:
        if runner_status.test_paused():
            return None
        number = runner_merge.get_issue_number_from_branch(get_opt(pr, 'headRefName', ''))
        if number not in in_review:
            continue
        pr_number = get_opt(pr, 'number', 0)
        pr_text = _number_text(pr_number)
        head = ps_compat.to_text(get_opt(pr, 'headRefOid', ''))
        if runner_state.DRY_RUN:
            runner_status.write_log('Dry run: would cross-review PR #{} (#{}).'.format(pr_text, number))
            continue
        # One cross-review per head: a comment already posted for it gives the verdict, and
        # only the rest of the outcome (the label) is retried. No agent, no backend needed.
        try:
            known = get_cross_review_verdict_for(pr_number, head)
            if known:
                run = {'verdict': known, 'report': '', 'failure': '', 'log_name': '', 'reused': True}
                outcome = publish_cross_review(number, pr_number, head, run)
                runner_status.write_log('PR #{}: reused the Claude cross-review of {}: {}.'.format(pr_text, head, outcome))
                continue
        except Exception as error:
            runner_status.write_log('Warning: PR #{}: could not finish the reused cross-review, a later start tries again: {}'.format(
                pr_text, error))
            continue
        # No agent session without the GitHub quota to record its verdict. Before the checks
        # below: the wait may be long.
        if not runner_native.wait_gh_quota('reviewer'):
            return None
        backend = None
        if runner_environment.test_in_window():
            backend = backends.select_backend(backends.get_role_floor('reviewer'))
        if not backend:
            runner_status.write_log('PR #{}: Claude cross-review put off (outside the time window, you are using Claude, '
                                    'or no top backend is free).'.format(pr_text))
            return None
        backend_name = ps_compat.to_text(get_opt(backend, 'name', None))
        runner_status.write_log('PR #{}: starting the Claude cross-review on {}.'.format(pr_text, backend_name))
        runner_status.set_agent_status('reviewer', 'working', 'Cross-reviewing #{} (PR #{}) on {}'.format(number, pr_text, backend_name))
        try:
            run = invoke_cross_review_agent(number, pr_number, head, backend, ps_compat.to_text(get_opt(pr, 'baseRefName', '')))
            if ps_compat.is_true(get_opt(run, 'quota', None)):
                runner_status.write_log('PR #{}: quota reached during the cross-review.'.format(pr_text))
                return 'quota'
            view = runner_native.invoke_gh_json(['pr', 'view', pr_text, '--json', 'headRefOid'])
            if not _same(get_opt(view, 'headRefOid', None), head):
                runner_status.write_log('PR #{}: head moved during the cross-review, will review again later.'.format(pr_text))
                continue
            outcome = publish_cross_review(number, pr_number, head, run)
            runner_status.write_log('PR #{}: Claude cross-review {}.'.format(pr_text, outcome))
        except Exception as error:
            runner_status.write_log('Warning: PR #{}: cross-review failed, a later start tries again: {}'.format(pr_text, error))
        finally:
            runner_status.set_agent_status('reviewer', 'idle', 'Waiting for PRs from other backends')
    return None
