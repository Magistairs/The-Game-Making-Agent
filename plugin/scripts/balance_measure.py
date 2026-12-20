"""Measure the trusted milestone's exit criteria using the project's own tool.
toolchain.metrics writes .tgma/state/metrics/<set>.json and runs once per changed
base commit with numeric criteria. Existing toolchain.balance retains its own
directory and type:tweak trigger. The runner reserves criteria.json in either folder.

A numeric criterion is a backticked comparison of a metric with a number (`runMinutes >= 9`)
anywhere in a bullet of the exit criteria, whatever the language of the prose around it.
The metric is looked up in the configured output folder (one JSON of named metrics per
sample): the criterion is met when every set that has the metric satisfies all its
comparisons of the bullet. The proxies of the design docs' "Fun pillars" section written the
same way are measured with them, as rows marked 'fun'; alone, they start no measure.
"""
import os
import re

import kit
import agent_counters
import designer_run
import ps_compat
import runner_environment
import runner_native
import runner_queue
import runner_state
import runner_status
import runner_test_check

MEASURE_FILE = 'criteria.json'

_BULLET = re.compile(r'^\s*[-*]\s*(?:\[[ xX]\]\s*)?(.+)$')
_COMPARE = re.compile(r'`\s*([^`\s<>=≤≥]+)\s*(<=|>=|≤|≥|<|>)\s*(-?\d+(?:\.\d+)?)\s*`')
_HEADING = re.compile(r'^(#{1,6})\s+(.*)$')
_FUN_HEADING = re.compile(r'\bFun pillars\b', re.IGNORECASE)
_PR_BRANCH =re.compile(r'^tgma/issue-(\d+)$')
_OPERATORS = {'<': lambda v, t: v < t, '<=': lambda v, t: v <= t, '≤': lambda v, t: v <= t,
              '>': lambda v, t: v > t, '>=': lambda v, t: v >= t, '≥': lambda v, t: v >= t}


def parse_criteria(text=''):
    """The numeric criteria of an "## Exit criteria" text: dicts with 'text' (the bullet),
    'metric' and 'bounds' (a list of (operator, number)). A comparison is a backticked
    `metric >= 9` anywhere in a bullet, whatever its language; one criterion per metric and
    bullet. A bullet with no such comparison is not numeric."""
    found = []
    for line in (text or '').splitlines():
        bullet = _BULLET.match(line)
        if not bullet:
            continue
        body = bullet.group(1).strip()
        bounds = {}
        for metric, op, number in _COMPARE.findall(body):
            bounds.setdefault(metric, []).append((op, float(number)))
        found.extend({'text': body, 'metric': metric, 'bounds': items} for metric, items in bounds.items())
    return found


def parse_fun_criteria(text=''):
    """The criteria of the "Fun pillars" section of a design doc, its sub-headings included,
    marked 'fun'."""
    level = 0
    lines = []
    for line in (text or '').splitlines():
        heading = _HEADING.match(line)
        if heading and (not level or len(heading.group(1)) <= level):
            level = len(heading.group(1)) if _FUN_HEADING.search(heading.group(2)) else 0
        elif level:
            lines.append(line)
    return [dict(item, fun=True) for item in parse_criteria('\n'.join(lines))]


def get_fun_criteria():
    """The fun proxies of the project's design docs (Markdown files), [] without any."""
    found = []
    for doc in designer_run.get_design_docs():
        path = os.path.join(runner_state.PROJECT_DIR, doc)
        files = [path] if os.path.isfile(path) else sorted(
            os.path.join(root, name) for root, _, names in os.walk(path) for name in names)
        for file in files:
            if file.lower().endswith('.md'):
                found.extend(parse_fun_criteria(kit.read_text(file)))
    return found


def _format_target(bounds):
    return ' and '.join('{} {:g}'.format(op, number) for op, number in bounds)


def read_metrics(folder=''):
    """set name -> {metric: number} of the balance files of 'folder' (not the measure file)."""
    sets = {}
    for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        if not name.endswith('.json') or name == MEASURE_FILE or kit.is_link(os.path.join(folder, name)):
            continue
        data = kit.read_json(os.path.join(folder, name), None)
        if isinstance(data, dict):
            sets[name[:-5]] = {key: value for key, value in data.items()
                               if isinstance(value, (int, float)) and not isinstance(value, bool)}
    return sets


def get_gaps(metrics=None):
    """metric -> {option: gap} of the `<option>.<metric>` keys of one set: (its value - the
    average of the options) / that average. A metric without two options or with no usable
    average is left out."""
    values = {}
    for key, value in (metrics or {}).items():
        option, _, metric = key.rpartition('.')
        if option:
            values.setdefault(metric, {})[option] = value
    gaps = {}
    for metric, options in values.items():
        try:
            average = sum(options.values()) / len(options)
            if len(options) > 1:
                gaps[metric] = {option: (value - average) / average for option, value in options.items()}
        except ArithmeticError:
            continue
    return gaps


def keep_pr_balance(worktree='', pr='', replace=True):
    """Keeps the balance numbers an implementer run measured in its worktree, which is removed
    when the run ends, in .tgma/state/present/pr-<n>/balance.json (set -> metrics), which
    present_brief.py compares with the project's. A run that measured nothing removes those of
    an earlier run, unless 'replace' is False. Never raises."""
    try:
        kept = os.path.join(runner_state.STATE_DIR, 'present', 'pr-{}'.format(pr), 'balance.json')
        sets = read_metrics(kit.project_path(worktree, 'state', 'balance'))
        if sets:
            kit.write_json_atomic(kept, sets)
        elif replace and os.path.exists(kept):
            os.remove(kept)
    except Exception as error:
        runner_status.write_log('Warning: could not keep the balance numbers of PR #{}: {}'.format(pr, error))


def get_criteria_table(criteria=None, sets=None):
    """One row per criterion: 'criterion', 'status' ('met', 'failing' or 'not measurable'),
    'target', 'values' (set name -> value, the sets that have the metric) and 'fun'."""
    rows = []
    for item in criteria or []:
        values = {name: metrics[item['metric']] for name, metrics in (sets or {}).items() if item['metric'] in metrics}
        if not values:
            status = 'not measurable'
        elif all(_OPERATORS[op](value, number) for value in values.values() for op, number in item['bounds']):
            status = 'met'
        else:
            status = 'failing'
        rows.append({'criterion': item['text'], 'metric': item['metric'], 'status': status, 'target': _format_target(item['bounds']), 'values': values,
                     'fun': item.get('fun', False)})
    return rows


def test_measure_due(record=None, head='', tweak_merged=False):
    """True without a measure, or when the commit changed and a type:tweak was merged since."""
    if not record or not record.get('commit'):
        return True
    return record['commit'] != head and bool(tweak_merged)


def format_criterion(row):
    """The short form of a criterion of get_criteria_table, such as 'spread < 15'. It
    identifies the criterion, whatever the prose around it."""
    return '{} {}'.format(row['metric'], row['target'])


def test_same_criteria(record=None, criteria=None):
    """True when a measure has exactly these exit criteria: the epic was not edited since."""
    measured = [format_criterion(row) for row in record.get('criteria') or [] if not row.get('fun')]
    return measured == [format_criterion(row) for row in get_criteria_table(criteria)]


def get_milestone_criteria():
    """(number, numeric criteria) of the lowest-numbered milestone epic, (0, []) without one."""
    issues = [issue for issue in ps_compat.as_list(runner_native.invoke_gh_json(
        ['issue', 'list', '--state', 'open', '--limit', kit.GH_LIST_LIMIT, '--json', 'number,body,labels'])) if issue]
    for issue in sorted(issues, key=lambda item: int(item['number'])):
        names = ps_compat.label_names(issue)
        text = runner_queue.get_exit_criteria(ps_compat.to_text(runner_native.get_opt(issue, 'body', '')))
        if text is None or 'status:accepted' not in names or 'type:prototype' in names:
            continue
        # The exit criteria decide what the runner measures: trusted text only.
        if runner_queue.test_trusted_text(runner_queue.get_issue_data(int(issue['number']))):
            return int(issue['number']), parse_criteria(text)
    return 0, []


def test_tweak_merged_since(since=None):
    """True when a PR of a type:tweak issue was merged on the base branch at or after 'since'."""
    base = runner_native.get_opt(runner_state.CONFIG, 'baseBranch', 'main')
    prs = ps_compat.as_list(runner_native.invoke_gh_json([
        'pr', 'list', '--state', 'merged', '--base', base, '--search', 'merged:>={}'.format(agent_counters.format_search_time(since)),
        '--limit', kit.GH_LIST_LIMIT, '--json', 'headRefName']))
    for pr in prs:
        match = _PR_BRANCH.match(ps_compat.to_text(runner_native.get_opt(pr, 'headRefName', '')))
        if match and 'type:tweak' in ps_compat.label_names(runner_native.invoke_gh_json(['issue', 'view', match.group(1), '--json', 'labels'])):
            return True
    return False


def invoke_balance_measure_step():
    """Measures the milestone's balance criteria when due. Returns True when a measure was
    written, False otherwise. Never raises."""
    try:
        key, command = runner_test_check.metric_command(runner_state.CONFIG)
        if not command.strip() or runner_state.DRY_RUN:
            return False
        if runner_status.test_paused() or not runner_environment.test_in_window():
            return False
        _, criteria = get_milestone_criteria()
        if not criteria:
            return False
        folder = kit.project_path(runner_state.PROJECT_DIR, 'state', key)
        if kit.is_link(folder):
            raise kit.KitError('Linked measurement directory')
        record = kit.read_json(os.path.join(folder, MEASURE_FILE), None)
        head = ps_compat.trim(runner_native.invoke_git(['rev-parse', 'HEAD'], work_dir=runner_state.PROJECT_DIR).out)
        since = agent_counters.convert_to_utc_time(record.get('measuredAt')) if isinstance(record, dict) else None
        if since is None or not test_same_criteria(record, criteria):
            record = None
        if record and record.get('commit'):
            if record['commit'] == head or (key == 'balance' and not test_tweak_merged_since(since)):
                return False
        for name in os.listdir(folder) if os.path.isdir(folder) else []:
            if name.endswith('.json') and name != MEASURE_FILE:
                os.remove(os.path.join(folder, name))
        os.makedirs(folder, exist_ok=True)
        log = os.path.join(runner_state.LOG_DIR, '{}-measure-{}.log'.format(key, head[:12]))
        res = runner_test_check.invoke_test_command(command, runner_state.PROJECT_DIR, log, designer_run.BALANCE_TIMEOUT_MINUTES)
        if res['timed_out'] or res['code'] != 0:
            runner_status.write_log('Warning: toolchain.{} did not finish well (timed out: {}, code {}). Log: {}'.format(key,
                res['timed_out'], res['code'], log))
        rows = get_criteria_table(criteria + get_fun_criteria(), read_metrics(folder))
        kit.write_json_atomic(os.path.join(folder, MEASURE_FILE), {'commit': head, 'measuredAt': kit.format_time(), 'criteria': rows})
        runner_status.write_log('Milestone measure on {}: {}.'.format(head[:12], ', '.join(
            '{} {}'.format(status, sum(1 for row in rows if row['status'] == status)) for status in ('met', 'failing', 'not measurable'))))
        return True
    except Exception as error:
        runner_status.write_log('Warning: milestone measure failed: {}'.format(error))
        return False
