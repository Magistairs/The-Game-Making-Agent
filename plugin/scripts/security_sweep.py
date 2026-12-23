"""The full security sweep (layer 5 of the security model, see docs/runner.md, Security
agent).
  agent_counters.test_agent_trigger('security') is due (20 merged PRs by default,
  triggers.security);
  the agent runs read-only in a detached worktree on the base branch, with MODE: sweep;
  the runner, not the agent, files one status:proposed issue per finding, skipping those
  whose title matches an open ticket of a trusted author, then resets the counters and the
  cursor of the agent.

The objects are dicts:
  parsed report  'findings' (a list) and 'skipped' (the number of malformed blocks)
  finding        'severity', 'title', 'location', 'problem', 'fix', 'criteria'
  filed          'created' (the issue numbers), 'skipped' (the titles already open) and
                 'blocking' (the findings filed as children of the milestone epic of the gate)
  run            'quota', 'failed', 'blocked', 'report', 'json', 'log_path'
"""
import agent_counters
import backends
import block_triage
import kit
import ps_compat
import run_stats_lib
import runner_environment
import runner_native
import runner_proposals
import runner_queue
import runner_state
import runner_status
import runner_ticket_setup
import security_review
import security_settings

import contextlib
import os
import re
import time

SWEEP_MARKER = '<!-- tgma:security-sweep -->'
SWEEP_SEVERITIES = ['critical', 'high', 'medium', 'low']
# The severities that block a milestone in the gate (see docs/ticket-lifecycle.md).
GATE_BLOCKING_SEVERITIES = ['critical', 'high']
SWEEP_LIMITS = {'NewPerRun': 20, 'TitleLength': 120, 'FieldLength': 4000}

# The milestone gate reads it (gate.py): the blocking findings filed by the last sweep, None
# if it did not finish or dropped a malformed finding.
SWEEP_BLOCKING = None

_LINE_ENDS = re.compile(r'\r\n?')
_BLOCK_START = re.compile(r'^(?=###[ \t]+\[)', re.MULTILINE)
_BLOCK = re.compile(r'^###[ \t]+\[')
_HEAD = re.compile(r'^###[ \t]+\[([A-Za-z]+)\][ \t]*(.*)$')
_CONTROL = re.compile(r'[\x00-\x1F\x7F]')
# The letters of the patterns below are ASCII ones: with re.ASCII, ignoring the case reads
# no other letter as one of them, as for .NET.
_FILE = re.compile(r'^File:[ \t]*(.+?)[ \t]*$', re.IGNORECASE | re.ASCII | re.MULTILINE)
_PROBLEM = re.compile(r'^Problem:[ \t]*(.*?)(?=^Fix:|\Z)', re.IGNORECASE | re.ASCII | re.MULTILINE | re.DOTALL)
_FIX = re.compile(r'^Fix:[ \t]*(.*?)(?=^Criteria:|\Z)', re.IGNORECASE | re.ASCII | re.MULTILINE | re.DOTALL)
_CRITERIA = re.compile(r'^Criteria:[ \t]*(.*)\Z', re.IGNORECASE | re.ASCII | re.MULTILINE | re.DOTALL)
_BULLET = re.compile(r'^(?:[-*][ \t]+)?(?:\[[ xX]\][ \t]*)?')
# At most this many criteria are kept, each cut to this many characters.
MAX_CRITERIA = 3
CRITERION_LENGTH = 300
_SPACES = re.compile(r'\s+')
_ISSUE_URL = re.compile(r'/issues/([0-9]+)\s*$')
_DONE = re.compile(r'^\s*tgma-STATUS:\s*done', re.IGNORECASE | re.ASCII | re.MULTILINE)


def _length(text):
    """text.Length: in UTF-16 units."""
    return len(ps_compat.utf16(text))


def _first(text, count):
    """text.Substring(0, count), in UTF-16 units. A character cut in two leaves U+FFFD."""
    units = ps_compat.utf16(text)[:count]
    return units.encode('utf-16-le', 'surrogatepass').decode('utf-16-le', 'replace')


def _lower_invariant(text):
    """text.ToLowerInvariant(): each character alone, so no final sigma, and a character
    whose lower case is several characters stays as it is."""
    return ''.join(character.lower() if len(character.lower()) == 1 else character for character in text)


def convert_from_sweep_report(report=''):
    """The findings of the agent's final message, from its '### [severity] title' blocks,
    each with 'File:', 'Problem:', 'Fix:' and 'Criteria:'. A block with an unknown severity or no title
    is dropped ('skipped' counts them). Text from the agent is never trusted: each field is
    masked then limited in size here, and publish_sweep_findings puts it in code blocks."""
    # Field by field: in the whole report, a private key without its END line would hide the
    # findings after it.
    mask = block_triage.mask_published_text
    result = {'findings': [], 'skipped': 0}
    text = _LINE_ENDS.sub('\n', ps_compat.to_text(report))
    for block in _BLOCK_START.split(text):
        if not _BLOCK.search(block):
            continue
        head = block.split('\n', 1)
        match = _HEAD.search(head[0])
        if not match:
            result['skipped'] += 1
            continue
        severity = _lower_invariant(match.group(1))
        # Arguments must not contain double quotes (Windows PowerShell 5.1), nor a trailing
        # backslash, which would escape the closing quote.
        title = ps_compat.trim(_CONTROL.sub(' ', mask(match.group(2)).replace('"', "'")).rstrip('\\'))
        if severity not in SWEEP_SEVERITIES or not title:
            result['skipped'] += 1
            continue
        if _length(title) > SWEEP_LIMITS['TitleLength']:
            title = _first(title, SWEEP_LIMITS['TitleLength'] - 3).rstrip(ps_compat.DOTNET_WHITE_SPACE) + '...'
        rest = head[1] if len(head) > 1 else ''
        fields = {'location': '', 'problem': '', 'fix': ''}
        match = _FILE.search(rest)
        if match:
            fields['location'] = mask(match.group(1))
        match = _PROBLEM.search(rest)
        if match:
            fields['problem'] = ps_compat.trim(mask(match.group(1)))
        match = _FIX.search(rest)
        if match:
            fields['fix'] = ps_compat.trim(mask(match.group(1)))
        for name in ('location', 'problem', 'fix'):
            if _length(fields[name]) > SWEEP_LIMITS['FieldLength']:
                fields[name] = _first(fields[name], SWEEP_LIMITS['FieldLength']) + ' [...]'
        criteria = []
        match = _CRITERIA.search(rest)
        if match:
            for line in mask(match.group(1)).split('\n'):
                line = ps_compat.trim(line)
                item = ps_compat.trim(_CONTROL.sub(' ', _BULLET.sub('', line)))
                if not item:
                    continue
                # A line without a bullet continues the previous criterion.
                if criteria and not _BULLET.match(line).group(0):
                    criteria[-1] += ' ' + item
                else:
                    criteria.append(item)
        for index, item in enumerate(criteria):
            if _length(item) > CRITERION_LENGTH:
                criteria[index] = _first(item, CRITERION_LENGTH) + ' [...]'
        result['findings'].append({'severity': severity, 'title': title, 'location': fields['location'],
                                   'problem': fields['problem'], 'fix': fields['fix'],
                                   'criteria': criteria[:MAX_CRITERIA]})
    return result


def convert_to_sweep_key(title=''):
    return ps_compat.trim(_SPACES.sub(' ', _lower_invariant(ps_compat.to_text(title))))


def format_criteria(criteria=None):
    """The '## Acceptance criteria' checklist of a finding, or '' without criteria. Each item
    is an inline code span, so that agent text mentions no one and renders no markdown."""
    items = [ps_compat.to_text(item).replace('`', "'") for item in ps_compat.as_list(criteria)]
    items = [item for item in items if item.strip()]
    if not items:
        return ''
    return '## Acceptance criteria\n{}\n\n'.format('\n'.join('- [ ] `{}`'.format(item) for item in items))


def _is_tracked(issue):
    """True if an open issue is a ticket of the project: a status: or type: label and a
    trusted author."""
    labels = ps_compat.as_list(runner_native.get_opt(issue, 'labels', None))
    names = [ps_compat.to_text(runner_native.get_opt(label, 'name', '')) for label in labels]
    if not any(name.startswith(('status:', 'type:')) for name in names):
        return False
    # gh issue list has no authorAssociation field: read it through the REST API.
    return runner_queue.test_trusted_author(runner_queue.get_issue_data(int(issue['number'])))


def publish_sweep_findings(findings=None, gate_epic=0):
    """One status:proposed issue per finding, most severe first as the agent ordered them,
    unless its title matches an open issue (same text, ignoring case and spacing). Only a
    tracked issue of a trusted author can match, since a match drops the finding. In the
    milestone gate (gate_epic > 0), a critical or high finding is a child of that epic.
    A finding that fails does not stop the others (runner_proposals.Batch). Returns the numbers
    created, the titles skipped and the blocking findings filed or kept for a later pass."""
    get_opt = runner_native.get_opt
    done = {'created': [], 'skipped': [], 'blocking': 0}
    findings = ps_compat.as_list(findings)
    if not findings:
        return done
    batch = runner_proposals.Batch('Security sweep')
    list_error = None
    open_issues = []
    try:
        open_issues = [issue for issue in ps_compat.as_list(runner_native.invoke_gh_json(
            ['issue', 'list', '--state', 'open', '--limit', kit.GH_LIST_LIMIT, '--json', 'number,title,labels']))
            if ps_compat.is_true(issue)]
    except kit.KitError as error:
        if not runner_proposals.test_temporary_error(error):
            raise
        # Every finding is kept: the later pass compares the titles.
        list_error = error
    wanted = {convert_to_sweep_key(ps_compat.to_text(get_opt(finding, 'title', ''))) for finding in findings}
    known = {}
    for issue in open_issues:
        key = convert_to_sweep_key(ps_compat.to_text(get_opt(issue, 'title', None)))
        # The trust check reads the issue: only for a title that matches a finding.
        if key not in wanted:
            continue
        number = get_opt(issue, 'number', None)
        try:
            if not _is_tracked(issue):
                continue
        except Exception as error:
            # Rather a duplicate than a lost finding.
            runner_status.write_log('Warning: security sweep: could not read issue #{}, not counted: {}'.format(
                ps_compat.number_text(number), error))
            continue
        known[key] = number
    body_file = os.path.join(runner_state.STATE_DIR, 'security-sweep-body.md')
    try:
        for finding in findings:
            title = ps_compat.to_text(get_opt(finding, 'title', ''))
            severity = ps_compat.to_text(get_opt(finding, 'severity', ''))
            key = convert_to_sweep_key(title)
            if key in known:
                done['skipped'].append(title)
                runner_status.write_log("Security sweep: '{}' skipped, open issue #{} has that title.".format(
                    title, ps_compat.number_text(known[key])))
                continue
            if len(done['created']) + batch.kept >= SWEEP_LIMITS['NewPerRun']:
                runner_status.write_log("Security sweep: '{}' skipped, at most {} new issues per run.".format(
                    title, SWEEP_LIMITS['NewPerRun']))
                continue
            location = get_opt(finding, 'location', '') or 'not given'
            body = (
                'Found by the security sweep of the whole repository (opened by the runner, written by the security agent). '
                "The agent's text is shown in code blocks, with secrets masked.\n\n"
                '**Severity:** {}\n\n**Location:**\n{}\n\n'
                '**Problem:**\n{}\n\n**Fix:**\n{}\n\n{}').format(
                    severity, security_review.format_security_text(location),
                    security_review.format_security_text(get_opt(finding, 'problem', '')),
                    security_review.format_security_text(get_opt(finding, 'fix', '')),
                    format_criteria(get_opt(finding, 'criteria', None)) + SWEEP_MARKER)
            # In the milestone gate, a critical or high finding blocks the milestone: a child of its epic.
            blocking = gate_epic > 0 and severity.lower() in GATE_BLOCKING_SEVERITIES
            if blocking:
                body = 'Part of #{}.\n\n{}'.format(gate_epic, body)
            runner_status.write_utf8_file(body_file, body)
            labels = 'status:proposed,type:chore'
            if list_error:
                url = batch.keep(title, labels, body_file, list_error)
            else:
                url = batch.create(title, labels, body_file)
            if blocking:
                done['blocking'] += 1
            known[key] = 0
            if not url:
                continue
            match = _ISSUE_URL.search(url)
            if match:
                done['created'].append(int(match.group(1)))
            runner_status.write_log('Security sweep: filed [{}] {}: {}'.format(severity, title, url))
    finally:
        try:
            os.remove(body_file)
        except OSError:
            pass
    batch.finish()
    return done


def invoke_sweep_agent(backend=None, worktree=''):
    """Runs the security agent in sweep mode in 'worktree', with the read-only sweep
    settings. Returns 'quota', 'failed', 'blocked' and 'report'."""
    get_opt = runner_native.get_opt
    config = runner_state.CONFIG
    roles = get_opt(config, 'roles', None)
    role = run_stats_lib.get_sweep_role(roles)
    model = backends.get_backend_model(backend, role['model'])
    max_turns = ps_compat.to_int(get_opt(get_opt(roles, 'security', None), 'maxTurns', 80))
    # A file of its own: the guard reads it at each command, while a PR check may be running.
    settings = security_settings.write_security_settings(
        runner_state.PROJECT_DIR, os.path.join(runner_state.STATE_DIR, 'security-settings-sweep.json'), mode='sweep')
    claude_args = ['-p', backends.add_shell_rules('MODE: sweep'), '--output-format', 'json', '--permission-mode', 'dontAsk',
                   '--settings', settings, '--model', model,
                   '--effort', runner_ticket_setup.get_role_effort(role, 'securitySweep', 'high'),
                   '--max-turns', str(max_turns), '--agent', 'tgma:security']
    claude_args += ['--plugin-dir', runner_ticket_setup.resolve_plugin_dir(ps_compat.to_text(get_opt(config, 'pluginDir', '')))]

    log_name = '{}-security-sweep'.format(kit.utc_now().astimezone().strftime('%Y%m%d-%H%M%S'))
    log_base = os.path.join(runner_state.LOG_DIR, log_name)
    log_path = '.tgma/state/logs/{}.json'.format(log_name)
    os.environ['TGMA_UNATTENDED'] = '1'
    try:
        res = backends.invoke_backend_claude(backend, claude_args, worktree)
    finally:
        os.environ.pop('TGMA_UNATTENDED', None)
        with contextlib.suppress(OSError):
            os.remove(settings)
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
    runner_status.write_log("Security sweep on {}: exit {}, subtype '{}', turns {}, {}".format(
        backends.format_backend(backend, model), res.code, subtype, ps_compat.number_text(get_opt(json, 'num_turns', '?')),
        backends.format_cost(backend, model, ps_compat.number_text(get_opt(json, 'total_cost_usd', '?')))))
    quota = False
    if is_error:
        error_text = backends.join_error_text(report, res.err, '' if has_json else res.out)
        quota = (backends.register_backend_failure(backend, error_text, get_opt(json, 'api_error_status', None))
                 or backends.register_provider_error(backend, error_text, json))
        report = runner_ticket_setup.get_excerpt(error_text)
    blocked = not is_error and not _DONE.search(report)
    return {'quota': quota, 'failed': is_error, 'blocked': blocked, 'report': report, 'json': json, 'log_path': log_path}


def _classify(report, json=None, log_path=''):
    """Hands a sweep that did not finish to the block triage. A failure only warns."""
    try:
        block_triage.invoke_block_triage('security-sweep', 0, report, json, '', '', log_path)
    except Exception as error:
        runner_status.write_log('Warning: could not classify the failed security sweep: {}'.format(error))


def start_security_sweep(trigger=None, backend=None, gate_epic=0):
    """The sweep proper: worktree, agent, issues, reset. The counters and the cursor are
    reset when the run ends, whatever its outcome but a quota stop: a failed sweep is logged,
    not retried before the next threshold. gate_epic: the milestone epic of the gate, 0
    outside it. Returns 'quota' or 'ran'."""
    global SWEEP_BLOCKING
    get_opt = runner_native.get_opt
    SWEEP_BLOCKING = None
    base = get_opt(runner_state.CONFIG, 'baseBranch', 'main')
    runner_status.write_log('Security sweep: starting ({} merged PR(s) since the last one).'.format(
        ps_compat.number_text(get_opt(get_opt(trigger, 'counters', None), 'mergedPrs', None))))
    agent_counters.log_agent_start('security', 'milestone gate' if gate_epic else agent_counters.get_start_reason(trigger))
    runner_status.set_agent_status('security', 'working', 'Sweeping the repository on {}'.format(
        ps_compat.to_text(get_opt(backend, 'name', None))))
    cursor = agent_counters.new_agent_cursor()
    worktree = os.path.join(runner_state.WORKTREES_ROOT, 'security-sweep')
    os.makedirs(runner_state.WORKTREES_ROOT, exist_ok=True)
    runner_ticket_setup.remove_worktree(worktree)
    run = None
    run_outcome = 'error'
    started = time.monotonic()
    try:
        try:
            runner_native.add_worktree(['--detach', worktree, 'origin/{}'.format(base)])
            run = invoke_sweep_agent(backend, worktree)
            if ps_compat.is_true(get_opt(run, 'quota', None)):
                run_outcome = 'quota'
                return 'quota'
            run_outcome = 'done'
            report = ps_compat.to_text(get_opt(run, 'report', ''))
            if ps_compat.is_true(get_opt(run, 'failed', None)) or ps_compat.is_true(get_opt(run, 'blocked', None)):
                run_outcome = 'blocked'
                runner_status.write_log(
                    'Warning: security sweep did not finish, nothing filed, not retried until the next threshold: {}'.format(
                        runner_ticket_setup.get_excerpt(report, 500)))
                _classify(report, get_opt(run, 'json', None), get_opt(run, 'log_path', ''))
            else:
                parsed = convert_from_sweep_report(report)
                if parsed['skipped'] > 0:
                    runner_status.write_log('Warning: security sweep: {} malformed finding(s) skipped.'.format(parsed['skipped']))
                done = publish_sweep_findings(parsed['findings'], gate_epic)
                # A dropped block may hide a critical finding: for the gate the sweep did not finish.
                if parsed['skipped'] == 0:
                    SWEEP_BLOCKING = done['blocking']
                runner_status.write_log('Security sweep: done, {} finding(s), {} issue(s) filed, {} already open.'.format(
                    len(parsed['findings']), len(done['created']), len(done['skipped'])))
        except Exception as error:
            runner_status.write_log('Warning: security sweep failed, not retried until the next threshold: {}'.format(error))
            _classify(str(error))
    finally:
        runner_ticket_setup.remove_worktree(worktree)
        runner_status.set_agent_last_run('security', 0, run_outcome, None, time.monotonic() - started,
                                         ps_compat.to_text(get_opt(run, 'log_path', '')))
    agent_counters.reset_agent_counters(agent='security', cursor=cursor)
    return 'ran'


def invoke_security_sweep_step():
    """Called by the scheduler (scheduler.invoke_scheduler_step). Returns True when a sweep
    session ran, False otherwise. Never raises."""
    get_opt = runner_native.get_opt
    ran = False
    try:
        trigger = agent_counters.test_agent_trigger(agent='security')
        due = ps_compat.is_true(get_opt(trigger, 'due', None))
        if runner_state.DRY_RUN:
            if due:
                runner_status.write_log('Dry run: would start the security sweep ({} merged PR(s)).'.format(
                    ps_compat.number_text(get_opt(get_opt(trigger, 'counters', None), 'mergedPrs', None))))
            else:
                runner_status.write_log('Dry run: security sweep not due (missing {}).'.format(
                    ps_compat.number_text(get_opt(trigger, 'missing', None))))
            return False
        if not due:
            return False
        backend = None
        if not runner_status.test_paused() and runner_environment.test_in_window():
            backend = backends.select_backend(backends.get_role_floor('security'))
        if not backend:
            runner_status.write_log('Security sweep: due, but put off (paused, outside the time window, you use Claude, '
                                    'or no backend at its floor is free).')
            return False
        ran = ps_compat.same_text(start_security_sweep(trigger, backend), 'ran')
    except Exception as error:
        runner_status.write_log('Warning: security sweep step failed: {}'.format(error))
    finally:
        runner_status.set_agent_status('security', 'idle', 'Waiting for sensitive changes')
    return ran
