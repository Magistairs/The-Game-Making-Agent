"""Module of the runner: files the next balance pass while an exit criterion fails in the latest
balance measure (see docs/runner.md, Balance loop).

One pass at a time. The designer (MODE: balance) names the numeric levers that may move the
failing value, the best first, in a JSON file. The runner, not the agent, proves them: in a
worktree on the measured commit it changes one number, runs toolchain.balance, and puts the
number back. The first lever that moves the value toward its target becomes a type:tweak status:ready issue with
these figures. When none does, a status:discuss question is filed instead. A criterion that
still fails after MAX_PASSES passes in a row stops the loop with one status:discuss question.

.tgma/state/balance-loop.json holds 'passes' (criterion -> measured passes in a row that left it
failing), 'pending' (the pass not measured yet: 'key' of its criterion, and 'measuredAt' of the
measure it was filed on) and 'question' ('number' and 'key' of the question that stops the loop).
A criterion is identified by balance_measure.format_criterion.
"""
import json
import math
import os
import re
import shutil
import time

import kit
import agent_counters
import balance_measure
import designer_run
import ps_compat
import runner_native
import runner_queue
import runner_state
import runner_status
import runner_test_check
import runner_ticket_setup
import toolchain_files

MAX_PASSES = 5
# How many levers of one designer run are tried: each one is a run of toolchain.balance.
MAX_LEVERS = 5

# Set when a pass failed before it filed anything: no new try before the next runner start.
PASS_FAILED_THIS_START = False

# A number of a source line: not a part of a name, a version, a hexadecimal or 1_000 or 1e5.
_NUMBER = re.compile(r'(?<![\w.])\d+(?:\.\d+)?(?![\d_xX]|\.\d|[eE][-+]?\d)')

BALANCE_PROMPT = '''MODE: balance
You run no gh command. The runner wrote the open issues of trusted authors to
.tgma/state/designer/issues-open.json (number, title, labels, body) and the refused ones to
.tgma/state/designer/issues-refused.json (number, title, start of the body).
This exit criterion of the milestone (#{epic}) fails in the balance measure of this commit:
METRIC: {metric}
TARGET: {target}
VALUES: {values}
PASSES ALREADY MERGED FOR IT: {passes}
Name the numeric levers that may move this value, the best first, at most {most}, in
.tgma/state/designer/proposals/levers.json:
{{"levers": [{{"title": "...", "file": "...", "line": 12, "from": 10, "to": 13, "why": "..."}}], "note": "..."}}
"line" is the line number in "file", "from" the number as it is there without its sign, and "to" the
value to try. The runner changes that number alone, runs the balance tool and files the first
lever that moves the value toward its target. With no numeric lever, write an empty list and say in "note" why.'''


def _state_file():
    return os.path.join(runner_state.STATE_DIR, 'balance-loop.json')


def _one_line(text='', most=600):
    """Text of the agent for an issue: one line, so that it adds no heading, checkbox or
    'Depends on' line to the ticket, and no HTML comment."""
    line = re.sub(r'[\s\x00-\x1f\x7f]+', ' ', ps_compat.to_text(text)).replace('<!--', '').strip()
    return runner_ticket_setup.get_excerpt(line, most)


def count_passes(state=None, record=None):
    """The state after the measure 'record', once no pass is open. A pass counts when a newer
    measure still has its criterion failing; a criterion that is met, or gone, starts again at 0."""
    rows = {balance_measure.format_criterion(row): row['status'] for row in record['criteria'] if not row.get('fun')}
    passes = {key: count for key, count in (state.get('passes') or {}).items() if rows.get(key, 'met') != 'met'}
    pending = state.get('pending')
    if pending and pending['measuredAt'] != record['measuredAt']:
        if rows.get(pending['key']) == 'failing':
            passes[pending['key']] = passes.get(pending['key'], 0) + 1
        pending = None
    return dict(state, passes=passes, pending=pending)


# ---------------------------------------------------------------- the ablation

def run_measure(worktree='', log_path=''):
    """Runs toolchain.balance in the worktree. Returns its metrics per set, None on a failure."""
    folder = kit.project_path(worktree, 'state', 'balance')
    shutil.rmtree(folder, ignore_errors=True)
    os.makedirs(folder)
    command = ps_compat.to_text(runner_state.CONFIG['toolchain']['balance'])
    result = runner_test_check.invoke_test_command(command, worktree, log_path, designer_run.BALANCE_TIMEOUT_MINUTES)
    if result['timed_out'] or result['code'] != 0:
        return None
    return balance_measure.read_metrics(folder)


def get_metric_values(sets=None, metric=''):
    return {name: metrics[metric] for name, metrics in (sets or {}).items() if metric in metrics}


def change_number(text='', lever=None):
    """'text' with the number 'from' of line 'line' replaced by 'to', or None when the lever
    does not name exactly one number. Only a number can change: the agent never chooses code
    that the runner then runs."""
    old, new, number = lever.get('from'), lever.get('to'), lever.get('line')
    for value in (old, new):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
            return None
    lines = text.split('\n')
    if old == new or isinstance(number, bool) or not isinstance(number, int) or not 1 <= number <= len(lines):
        return None
    line = lines[number - 1]
    found = [match for match in _NUMBER.finditer(line) if float(match.group(0)) == old]
    if len(found) != 1:
        return None
    shown = repr(new)
    if '.' in found[0].group(0) and isinstance(new, int):
        shown += '.0'
    lines[number - 1] = line[:found[0].start()] + shown + line[found[0].end():]
    return '\n'.join(lines)


def test_lever_file(file=None, tracked=None):
    """True for a tracked file that holds the product: not a toolchain file (the balance tool
    must not be tuned to the target), a manifest or a file of a dot folder."""
    toolchain = [name.lower() for name in toolchain_files.get_toolchain_file(json.dumps(runner_state.CONFIG), runner_state.PROJECT_DIR)]
    return (isinstance(file, str) and file in tracked and file.lower() not in toolchain
            and not toolchain_files.MANIFEST.search(file) and not file.startswith('.'))


def try_lever(worktree='', lever=None, tracked=None, log_path=''):
    """The metrics per set with this one number changed, None when the lever cannot be tried or
    the tool fails with it. The file is put back."""
    if not test_lever_file(lever.get('file'), tracked):
        return None
    path = os.path.join(worktree, *lever['file'].split('/'))
    if kit.is_link(path):
        return None
    with open(path, 'rb') as stream:
        original = stream.read()
    try:
        changed = change_number(original.decode('utf-8'), lever)
    except UnicodeDecodeError:
        return None
    if changed is None:
        return None
    try:
        with open(path, 'wb') as stream:
            stream.write(changed.encode('utf-8'))
        return run_measure(worktree, log_path)
    finally:
        with open(path, 'wb') as stream:
            stream.write(original)


def get_failing_sets(criterion=None, values=None):
    return [name for name, value in values.items()
            if balance_measure.get_criteria_table([criterion], {name: {criterion['metric']: value}})[0]['status'] == 'failing']


def get_gap(value=0, bounds=None):
    """How far 'value' is from the bounds of a criterion: 0 inside them."""
    return sum(max(0.0, value - number) if op in ('<', '<=', '≤') else max(0.0, number - value) for op, number in bounds)


def test_moved(criterion=None, failing=None, recorded=None, before=None, after=None):
    """True when the lever moves a failing value toward its target: by more than the gap between
    the two measures without any change ('recorded' by the runner, and 'before' in the worktree).
    A value that only moves away from the target proves nothing."""
    for name in failing:
        if name not in after:
            continue
        noise = abs(before[name] - recorded.get(name, before[name])) + 1e-9
        closer = get_gap(before[name], criterion['bounds']) - get_gap(after[name], criterion['bounds'])
        # A strict bound reached exactly has no gap: a value that now meets it is closer too.
        met = not get_failing_sets(criterion, {name: after[name]})
        if closer > noise or (met and abs(after[name] - before[name]) > noise):
            return True
    return False


# ---------------------------------------------------------------- the issues

def format_values(values=None):
    # The tool chooses the names of its sets.
    return ', '.join('{} {:g}'.format(re.sub(r'[^\w.-]', '_', name), value) for name, value in values.items()) or 'none'


def format_lever(lever=None):
    return '`{}` line {}: {} to {}'.format(lever['file'], lever['line'], lever['from'], lever['to'])


def format_pass_body(epic=0, row=None, commit='', lever=None, before=None, after=None, failing=None, still=None):
    table = ['| Set | Before | After |', '|---|---|---|']
    for name, value in before.items():
        shown = '{:g}'.format(after[name]) if name in after else 'none'
        table.append('| {} | {:g} | {} |'.format(re.sub(r'[^\w.-]', '_', name), value, shown))
    tried = ''
    if still:
        tried = '\n\nTried the same way, without moving the value toward its target: {}.'.format('; '.join(format_lever(item) for item in still))
    return '''Part of #{epic}.

Balance pass filed by the runner: one lever, then a new measure.

## Why
The exit criterion `{metric}` {target} fails on commit {commit}: {values}. {why}

One-lever headless ablation, run by the runner on that commit (toolchain.balance, only this number changed, {lever}), `{metric}` per set:

{table}{tried}

## Change
In `{file}` line {line}, change {old}. The value tried, {new}, is a starting point: the table shows which way it moves the metric.

## Acceptance criteria
- [ ] Only this lever changes.
- [ ] The balance measure (toolchain.balance) gives `{metric}` closer to its target ({target}) than *Before* in the table, for: {failing}. The target itself may take more passes.

## Out of scope
Any other lever, and the effects of this one on other values: the next measure decides the next pass.
'''.format(epic=epic, metric=row['metric'], target=row['target'], commit=commit[:12], values=format_values(row['values']),
           why=_one_line(lever.get('why')), lever=format_lever(lever), table='\n'.join(table), tried=tried, file=lever['file'],
           line=lever['line'], old=lever['from'], new=lever['to'],
           failing=', '.join(re.sub(r'[^\w.-]', '_', name) for name in failing))


def format_question_body(epic=0, row=None, commit='', fact='', detail=''):
    return '''Part of #{epic}.

## Why
The exit criterion `{metric}` {target} fails on commit {commit}: {values}. {fact}
{detail}
## Question
What is wrong: the metric (it does not measure what you want), the lever (a rule has to change, not a number) or the target?

To change the metric or the target, edit the exit criterion of #{epic}: the runner then measures again. A rule change is a ticket of its own. The balance loop goes on with this criterion once this issue is closed, unless it is met by then.
'''.format(epic=epic, metric=row['metric'], target=row['target'], commit=commit[:12], values=format_values(row['values']),
           fact=fact, detail=detail)


def file_issue(title='', status='', body=''):
    """Creates the type:tweak issue and returns its number."""
    body_file = os.path.join(runner_state.STATE_DIR, 'balance-loop-body.md')
    title = _one_line(title, designer_run.PROPOSAL_LIMITS['TitleLength']).replace('"', "'").rstrip('\\')
    try:
        runner_status.write_utf8_file(body_file, body)
        url = ps_compat.to_text(runner_native.invoke_gh(
            ['issue', 'create', '--title', title, '--label', '{},type:tweak'.format(status), '--body-file', body_file]).out)
    finally:
        if os.path.exists(body_file):
            os.remove(body_file)
    match = re.search(r'/issues/(\d+)\s*$', url)
    if not match:
        raise kit.KitError("no issue number in '{}'".format(url))
    runner_status.write_log('Balance loop: filed {} ({}).'.format(url.strip(), status))
    return int(match.group(1))


# ---------------------------------------------------------------- the pass

def read_levers(path=''):
    """The 'levers' and the 'note' of the agent's file, None when it cannot be used."""
    if not os.path.isfile(path) or os.path.getsize(path) > designer_run.PROPOSAL_LIMITS['FileBytes']:
        return None
    data = kit.read_json(path, None)
    levers = data.get('levers') if isinstance(data, dict) else None
    if not isinstance(levers, list) or not all(isinstance(lever, dict) for lever in levers):
        return None
    return {'levers': levers[:MAX_LEVERS], 'note': _one_line(data.get('note'))}


def start_balance_pass(epic=0, criterion=None, row=None, commit='', passes=0):
    """One designer run and the ablation of its levers, in a worktree on the measured commit.
    Files the pass, or the question when no numeric lever moves the value toward its target. Returns 'pass',
    'question', or '' when nothing was filed."""
    global PASS_FAILED_THIS_START
    base = runner_native.get_opt(runner_state.CONFIG, 'baseBranch', 'main')
    metric = criterion['metric']
    worktree = os.path.join(runner_state.WORKTREES_ROOT, 'designer-balance')
    log_base = os.path.join(runner_state.LOG_DIR, 'balance-pass-{}'.format(kit.utc_now().strftime('%Y%m%d-%H%M%S')))
    os.makedirs(runner_state.WORKTREES_ROOT, exist_ok=True)
    runner_ticket_setup.remove_worktree(worktree)
    runner_status.write_log('Balance loop: `{}` {} fails, looking for a lever.'.format(metric, row['target']))
    runner_status.set_agent_status('designer', 'working', 'Balance pass')
    run = None
    timer = time.monotonic()
    PASS_FAILED_THIS_START = True
    try:
        if not runner_ticket_setup.new_ticket_worktree(worktree, '', base, commit, log_base):
            runner_status.write_log('Warning: balance loop: toolchain.install failed. Log: {}.install.log'.format(log_base))
            return ''
        before = get_metric_values(run_measure(worktree, log_base + '-before.log'), metric)
        failing = get_failing_sets(criterion, before)
        if not failing:
            runner_status.write_log('Warning: balance loop: toolchain.balance does not give the failing value again in a '
                                    'worktree. Log: {}-before.log'.format(log_base))
            return ''
        folder = kit.project_path(worktree, 'state', 'designer')
        designer_run.write_designer_issues(folder)
        os.makedirs(os.path.join(folder, 'proposals'), exist_ok=True)
        agent_counters.log_agent_start('designer', 'balance loop')
        # The rights of propose mode, like the gate: read the worktree, write proposals only.
        run = designer_run.invoke_designer_agent('propose', BALANCE_PROMPT.format(
            epic=epic, metric=metric, target=row['target'], values=format_values(before), passes=passes, most=MAX_LEVERS), worktree)
        if run['quota']:
            PASS_FAILED_THIS_START = False
            return ''
        if run['failed'] or run['blocked']:
            designer_run.invoke_designer_block_triage('balance', run['report'], runner_native.get_opt(run, 'json', None),
                                                      runner_native.get_opt(run, 'log_path', ''))
            return ''
        answer = read_levers(os.path.join(folder, 'proposals', 'levers.json'))
        if answer is None:
            runner_status.write_log('Warning: balance loop: the designer wrote no usable levers.json.')
            return ''
        tracked = ps_compat.to_text(runner_native.invoke_git(['ls-files', '-z'], work_dir=worktree).out).split('\0')
        still = []
        for index, lever in enumerate(answer['levers'], 1):
            log_path = '{}-lever-{}.log'.format(log_base, index)
            after = get_metric_values(try_lever(worktree, lever, tracked, log_path), metric)
            if not any(name in after for name in failing):
                runner_status.write_log('Balance loop: lever {} ({}) could not be tried. Log, if it ran: {}'.format(
                    index, _one_line(lever.get('file'), 200), log_path))
            elif test_moved(criterion, failing, row['values'], before, after):
                title = lever.get('title') or 'Balance: {} of {}'.format(metric, lever['file'])
                file_issue(title, 'status:ready', format_pass_body(epic, row, commit, lever, before, after, failing, still))
                PASS_FAILED_THIS_START = False
                return 'pass'
            else:
                still.append(lever)
        if answer['levers'] and not still:
            runner_status.write_log('Warning: balance loop: no lever of the designer could be tried.')
            return ''
        detail = ''.join('- {}: the value does not move toward its target.\n'.format(format_lever(lever)) for lever in still)
        if answer['note']:
            detail += '\nThe designer says: {}\n'.format(answer['note'])
        file_issue('Balance: no numeric lever moves {} toward its target'.format(metric), 'status:discuss', format_question_body(
            epic, row, commit, 'No numeric lever moves it toward its target in a one-lever headless ablation.',
            '\n' + detail if detail else ''))
        PASS_FAILED_THIS_START = False
        return 'question'
    finally:
        runner_ticket_setup.remove_worktree(worktree)
        if run:
            designer_run.save_designer_last_run(run, timer)
        runner_status.set_agent_status('designer', 'idle', 'Waiting for the queue to need it')


def invoke_balance_pass_step():
    """Files what the latest measure asks for: one pass, one question, or nothing. Returns True
    when an issue was filed. Never raises."""
    try:
        command = ps_compat.to_text(runner_native.get_opt(runner_native.get_opt(runner_state.CONFIG, 'toolchain', None), 'balance', ''))
        if not command.strip() or runner_state.DRY_RUN or PASS_FAILED_THIS_START:
            return False
        rows = {balance_measure.format_criterion(row): row for row in runner_queue.get_failing_criteria()}
        record = kit.read_json(kit.project_path(runner_state.PROJECT_DIR, 'state', 'balance', balance_measure.MEASURE_FILE), None) or {}
        unmet = {balance_measure.format_criterion(row) for row in record.get('criteria') or []
                 if not row.get('fun') and row['status'] != 'met'}
        if record and not unmet and os.path.exists(_state_file()):
            runner_status.write_log('Balance loop: every criterion is met on commit {}.'.format(record['commit'][:12]))
            os.remove(_state_file())
        if not rows:
            return False
        epic, criteria = balance_measure.get_milestone_criteria()
        # An edited epic, or a tweak merged since: the next measure decides.
        if (not criteria or not balance_measure.test_same_criteria(record, criteria)
                or balance_measure.test_tweak_merged_since(agent_counters.convert_to_utc_time(record['measuredAt']))):
            return False
        open_items = runner_queue.get_open_items()
        state = kit.read_json(_state_file(), None) or {}
        question = state.get('question')
        if question:
            if question['number'] in open_items and question['key'] in unmet:
                runner_status.write_skip_log('balance-loop', 'Balance loop: stopped, #{} waits for you.'.format(question['number']))
                return False
            # Answered, or met since: the criterion gets MAX_PASSES new passes.
            state['passes'].pop(question['key'], None)
            state['question'] = None
        tickets = [item for item in open_items.values() if runner_queue.test_trusted_author(item)
                   and not runner_native.get_opt(item, 'pull_request', None)]
        discussed = [item for item in tickets if 'status:discuss' in ps_compat.label_names(item)]
        held = [item['number'] for item in tickets if item not in discussed and runner_queue.test_balance_ticket(item, list(rows.values()))]
        if held:
            runner_status.write_skip_log('balance-loop', 'Balance loop: waits for #{}.'.format(', #'.join(str(n) for n in held)))
            return False
        state = count_passes(state, record)
        kit.write_json_atomic(_state_file(), state)
        for key, row in rows.items():
            if state['passes'].get(key, 0) >= MAX_PASSES:
                number = file_issue('Balance: {} still fails after {} passes'.format(row['metric'], MAX_PASSES), 'status:discuss',
                                    format_question_body(epic, row, record['commit'],
                                                         '{} passes in a row did not meet it, so the balance loop stopped.'.format(MAX_PASSES)))
                state['question'] = {'number': number, 'key': key}
                kit.write_json_atomic(_state_file(), state)
                return True
        # A criterion with an open question waits for its answer, the others go on.
        todo = [key for key, row in rows.items() if not any(runner_queue.test_balance_ticket(item, [row]) for item in discussed)]
        if not todo:
            runner_status.write_skip_log('balance-loop', 'Balance loop: the failing criteria wait for your answer to their question.')
            return False
        runner_status.write_skip_log('balance-loop', '')
        if designer_run.test_designer_held() or not runner_queue.new_issue_claim('agent-designer'):
            return False
        try:
            key = todo[0]
            criterion = next(item for item, row in zip(criteria, balance_measure.get_criteria_table(criteria))
                             if balance_measure.format_criterion(row) == key)
            filed = start_balance_pass(epic, criterion, rows[key], record['commit'], state['passes'].get(key, 0))
            if filed == 'pass':
                state['pending'] = {'key': key, 'measuredAt': record['measuredAt']}
                kit.write_json_atomic(_state_file(), state)
            return bool(filed)
        finally:
            runner_queue.remove_issue_claim('agent-designer')
    except Exception as error:
        runner_status.write_log('Warning: balance loop failed: {}'.format(error))
        return False


def invoke_balance_step():
    """The measure, when due, then the next pass."""
    balance_measure.invoke_balance_measure_step()
    if runner_test_check.metric_command(runner_state.CONFIG)[0] == 'balance':
        invoke_balance_pass_step()
