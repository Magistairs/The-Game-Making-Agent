"""Durable stats ledger: .tgma/state/run-stats.jsonl. See docs/runner.md.

One JSON line per runner run (kind "run") and per interactive Claude session (kind
"session"): numbers and names only, never a message text. Never trimmed by age.

A record is a dict whose keys are those of the
line, in its order. Claude Code's folders of a project come from
memory_dirs.get_user_session_folders.
"""
import kit

import datetime
import fnmatch
import os
import re

import memory_dirs
import ps_compat
import readonly_guard

RUN_STATS_FILE = 'run-stats.jsonl'

_I = re.IGNORECASE
_UTC = datetime.timezone.utc
# The .NET ticks (100 ns since year 1) of 1970-01-01.
_EPOCH_TICKS = 621355968000000000
_SKILL_COMMAND = re.compile(r'<command-name>/?(tgma:[A-Za-z0-9_-]+)</command-name>|^\s*/(tgma:[A-Za-z0-9_-]+)', _I)
_SKILL_NAME = re.compile(r'^tgma:[A-Za-z0-9_-]+$', _I)
# The two lifetimes of the prompt cache, and Anthropic's prices as multiples of the input price.
_CACHE_SECONDS = {'5m': 300, '1h': 3600}
_CACHE_WRITE_PRICE = {'5m': 1.25, '1h': 2}
_CACHE_READ_PRICE = 0.1
_OUTPUT_PRICE = 5


def get_run_stats_path(project_dir):
    return kit.project_path(project_dir, 'state', RUN_STATS_FILE)


def get_project_name(project_dir):
    """The name of the project in the ledger: the last folder of its path."""
    return os.path.basename(project_dir.rstrip('\\/'))


def read_shared_text(path):
    """Reads a file that another process, such as Claude or the runner, may hold open.
    UTF-8: a byte order mark is dropped and a wrong byte is replaced."""
    with open(path, 'r', encoding='utf-8-sig', errors='replace', newline='') as handle:
        return handle.read()


def get_stat_field(obj, name):
    """The value of a key of a parsed JSON object (case ignored), or None."""
    return ps_compat.get_member(obj, name)


def get_sweep_role(roles):
    """The model and effort of the security sweep: each from roles.securitySweep, else from
    roles.security (the PR review), else opus and high."""
    role = {}
    for key, default in (('model', 'opus'), ('effort', 'high')):
        values = (get_stat_field(get_stat_field(roles, name), key) for name in ('securitySweep', 'security'))
        role[key] = next((value for value in values if value is not None), default)
    return role


def read_session_head(path):
    """(start time, entrypoint) of a transcript, from its first lines: texts, or None for what
    they do not hold. 'claude -p' and the Agent SDK write an entrypoint sdk-*."""
    start = entrypoint = None
    with open(path, 'r', encoding='utf-8-sig', errors='replace') as handle:
        for _ in range(50):
            line = handle.readline()
            if not line or (start and entrypoint):
                break
            # Quotes inside a message are escaped, so only real fields match.
            start = start or re.search(r'"timestamp":"([^"\\]+)"', line, _I)
            entrypoint = entrypoint or re.search(r'"entrypoint":"([^"\\]+)"', line, _I)
    return start and start.group(1), entrypoint and entrypoint.group(1)


def get_interactive_session_start(path):
    """The start time (text) of a transcript. None for a headless session (entrypoint sdk-*),
    or without any timestamp."""
    start, entrypoint = read_session_head(path)
    return None if entrypoint and entrypoint.lower().startswith('sdk-') else start


def _json_number(value):
    """A number as ConvertTo-Json writes it: the shortest text that reads back the same,
    with an exponent from 1E+17 (Python starts at 1e+16) and below 0.0001."""
    text = repr(value)
    if 'e' not in text:
        return text
    mantissa, _, exponent = text.partition('e')
    if int(exponent) != 16:
        return text.upper()
    sign = '-' if mantissa.startswith('-') else ''
    digits = mantissa.lstrip('-').replace('.', '')
    return sign + digits + '0' * (17 - len(digits)) + '.0'


def _json_string(text):
    text = kit.to_json(text, None)
    for char in '\u0085  ':
        text = text.replace(char, '\\u{:04x}'.format(ord(char)))
    return text


def _to_json(value, depth=4, _level=0):
    """ConvertTo-Json -Compress -Depth depth: one line, characters kept as they are, and
    what lies deeper than 'depth' written as its text."""
    if value is None:
        return 'null'
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return _json_number(value)
    if isinstance(value, str):
        return _json_string(value)
    if _level > depth:
        return _json_string(ps_compat.to_text(value))
    if isinstance(value, dict):
        return '{' + ','.join(_json_string(str(key)) + ':' + _to_json(item, depth, _level + 1)
                              for key, item in value.items()) + '}'
    return '[' + ','.join(_to_json(item, depth, _level + 1) for item in value) + ']'


def _utf8(text):
    """The text as .NET writes it in UTF-8: half of a surrogate pair becomes U+FFFD."""
    return text.encode('utf-16-le', 'surrogatepass').decode('utf-16-le', 'replace')


def set_run_stat(project_dir, record, keep_existing=False):
    """Writes the line of a record. An id that is already in the ledger is replaced, or
    kept with keep_existing. Never raises: a ledger must not break the run it records."""
    try:
        path = get_run_stats_path(project_dir)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        line = _utf8(_to_json(record))
        marker = _utf8('"id":' + _to_json(record.get('id')))
        lines = []
        if os.path.isfile(path):
            lines = [item for item in re.split(r'\r?\n', read_shared_text(path)) if item]
        at = -1
        for index, item in enumerate(lines):
            if marker in item:
                at = index
                break
        if at < 0:
            with open(path, 'a', encoding='utf-8', newline='') as handle:
                handle.write(line + '\n')
            return
        if keep_existing:
            return
        lines[at] = line
        with open(path, 'w', encoding='utf-8', newline='') as handle:
            handle.write('\n'.join(lines) + '\n')
    except Exception:
        pass


def get_run_result_event(lines):
    """The last 'result' event of a run log (a stream of JSON lines, or one JSON line), or
    None."""
    for line in reversed(list(lines)):
        if line.startswith('{') and re.search(r'"type"\s*:\s*"result"', line, _I):
            try:
                return ps_compat.parse_json(line)
            except ValueError:
                pass
    return None


def get_run_stat_role(slug):
    """The role and the issue ('' for none) of a run log, from the slug of its file name
    (after the timestamp)."""
    match = re.search(r'^issue-(\d+)(-merge)?$', slug, _I)
    if match:
        return ('implementer', match.group(1))
    match = re.search(r'^review-(\d+)$', slug, _I)
    if match:
        return ('cross-review', match.group(1))
    match = re.search(r'^final-(\d+)$', slug, _I)
    if match:
        return ('final-review', match.group(1))
    match = re.search(r'^security-(\d+)$', slug, _I)
    if match:
        return ('security', match.group(1))
    if re.search(r'^security-sweep$', slug, _I):
        return ('security', '')
    if re.search(r'^designer-', slug, _I):
        return ('designer', '')
    return (slug, '')


def _double(value):
    """[double]$value inside a Sort-Object key: nothing, or what is no number, counts as 0."""
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(ps_compat.trim(ps_compat.to_text(value)) or 0)
    except ValueError:
        return 0.0


def read_cache_use(path, start, end):
    """The prompt cache use of a transcript between two times, subagents left out (they have
    their own conversation): 'model', the tokens written for 5 minutes and for 1 hour, 'expired'
    (the caches that expired during a wait) and the tokens rewritten after them, by lifetime."""
    use = {'model': '', 'expired': 0, 'written': {'5m': 0, '1h': 0}, 'rewritten': {'5m': 0, '1h': 0}}
    seen = set()
    lifetime = '5m'
    # What the previous call left in the cache (None: no call to compare with), when it was
    # sent, and the time of the last tool result: the next call is sent then.
    left = sent = asked = None
    for line in re.split(r'\r?\n', read_shared_text(path)):
        try:
            event = ps_compat.parse_json(line) if line.startswith('{') else None
        except ValueError:
            continue
        kind = get_stat_field(event, 'type')
        if kind == 'system' and get_stat_field(event, 'subtype') == 'compact_boundary':
            left = None
        time = kit.parse_time(get_stat_field(event, 'timestamp'))
        if kind not in ('user', 'assistant') or get_stat_field(event, 'isSidechain') is True or not time or not start <= time <= end:
            continue
        if kind == 'user':
            asked = time
            continue
        message = get_stat_field(event, 'message')
        usage = get_stat_field(message, 'usage')
        read = _long(get_stat_field(usage, 'cache_read_input_tokens'))
        written = _long(get_stat_field(usage, 'cache_creation_input_tokens'))
        # One message can span several lines that repeat its usage; an API error has none.
        id = get_stat_field(message, 'id')
        if id in seen or not read + written:
            continue
        seen.add(id)
        now = asked or time
        asked = None
        # A cache that is read keeps the lifetime it was written with.
        wait_limit = _CACHE_SECONDS[lifetime]
        hour = _long(get_stat_field(get_stat_field(usage, 'cache_creation'), 'ephemeral_1h_input_tokens'))
        if written:
            lifetime = '1h' if hour else '5m'
        use['written']['1h'] += hour
        use['written']['5m'] += written - hour
        if left and (now - sent).total_seconds() > wait_limit and read < left / 2:
            use['expired'] += 1
            use['rewritten'][lifetime] += min(left - read, written)
        left = read + written
        sent = now
        use['model'] = get_stat_field(message, 'model') or use['model']
    return use


def _input_token_price(model_usage, model, hour_tokens):
    """The price in dollars of one input token of a model, from the cost that Claude Code
    reports for it, so that no price list has to follow the models. None without a cost."""
    entry = next((item for name, item in model_usage.items() if model and name.startswith(model)), None)
    written = _long(get_stat_field(entry, 'cacheCreationInputTokens'))
    hour = min(hour_tokens, written)
    units = (_long(get_stat_field(entry, 'inputTokens')) + _OUTPUT_PRICE * _long(get_stat_field(entry, 'outputTokens'))
             + _CACHE_READ_PRICE * _long(get_stat_field(entry, 'cacheReadInputTokens'))
             + _CACHE_WRITE_PRICE['5m'] * (written - hour) + _CACHE_WRITE_PRICE['1h'] * hour)
    return _double(get_stat_field(entry, 'costUSD')) / units if units else None


def _cache_figures(session_id, model_usage, end_text, seconds):
    """The cache fields of a run that has just ended, all None when they cannot be measured."""
    figures = {'expiredCaches': None, 'expiredCacheCostUsd': None, 'cacheSavingUsd': None}
    try:
        path = memory_dirs.find_transcript(session_id)
        end = kit.parse_time(end_text)
        # The stored end has whole seconds. A resumed session also holds the calls of earlier runs.
        use = read_cache_use(path, end - datetime.timedelta(seconds=seconds + 1), end + datetime.timedelta(seconds=1))
        figures['expiredCaches'] = use['expired']
        price = _input_token_price(model_usage, use['model'], use['written']['1h'])
        if price is not None:
            cost = sum(count * (_CACHE_WRITE_PRICE[life] - _CACHE_READ_PRICE) for life, count in use['rewritten'].items())
            # With 1 hour, the rewritten tokens would have been read: they save nothing.
            saved = (use['written']['5m'] - use['rewritten']['5m']) * (_CACHE_WRITE_PRICE['1h'] - _CACHE_WRITE_PRICE['5m'])
            figures.update(expiredCacheCostUsd=round(cost * price, 4), cacheSavingUsd=round(saved * price, 4))
    except Exception:
        # No transcript, or one that cannot be read: the run is still recorded.
        pass
    return figures


def new_run_stat_record(log_file, meta, state_dir=None):
    """The record of one run. log_file is its run log (may be missing: no tokens then). meta
    holds id, time, project, role, issue, backend, effort, outcome and durationSeconds, and
    for a review run its verdict: without that key, the record has none either. state_dir, given when the run has just ended, is where the command guard counted its
    refusals: without it, or without a session in the log, guardRefusals and the cache fields
    are None."""
    result = None
    if log_file and os.path.isfile(log_file):
        result = get_run_result_event(re.split(r'\r?\n', read_shared_text(log_file)))
    usage = get_stat_field(result, 'usage')
    # The run's model is the costliest entry (the first can be a subagent's model).
    model = ''
    model_usage = get_stat_field(result, 'modelUsage')
    if isinstance(model_usage, dict) and model_usage:
        ranked = sorted(model_usage.items(), key=lambda item: (-_double(get_stat_field(item[1], 'costUSD')),
                                                               -_double(get_stat_field(item[1], 'outputTokens'))))
        model = str(ranked[0][0])
    session_id = ps_compat.to_text(get_stat_field(result, 'session_id'))
    refusals = readonly_guard.take_refusal_count(state_dir, session_id) if state_dir and session_id else None
    seconds = meta.get('durationSeconds')
    if seconds is None and get_stat_field(result, 'duration_ms') is not None:
        seconds = round(float(get_stat_field(result, 'duration_ms')) / 1000)
    record = {
        'time': meta.get('time'), 'kind': 'run', 'id': meta.get('id'), 'project': meta.get('project'),
        'role': meta.get('role'), 'issue': meta.get('issue'), 'backend': meta.get('backend'), 'model': model,
        'effort': meta.get('effort'), 'outcome': meta.get('outcome'),
        'turns': get_stat_field(result, 'num_turns'), 'durationSeconds': seconds,
        'inputTokens': get_stat_field(usage, 'input_tokens'), 'outputTokens': get_stat_field(usage, 'output_tokens'),
        'cacheReadTokens': get_stat_field(usage, 'cache_read_input_tokens'),
        'cacheCreationTokens': get_stat_field(usage, 'cache_creation_input_tokens'),
        'costUsd': get_stat_field(result, 'total_cost_usd'), 'free': bool(re.search(r':free$', model, _I)),
        'guardRefusals': refusals,
    }
    record.update(_cache_figures(session_id if state_dir else '', model_usage, meta.get('time'), seconds))
    if 'verdict' in meta:
        record['verdict'] = meta['verdict']
    return record


def _long(value):
    """[long]$value for a parsed JSON value. ValueError for what PowerShell cannot convert."""
    if value is None:
        return 0
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return round(value)
    if isinstance(value, str):
        return round(float(ps_compat.trim(value) or 0))
    raise ValueError('Cannot convert the "{}" value to type "System.Int64".'.format(ps_compat.to_text(value)))


def _session_time(value):
    """The time of a transcript event in UTC, to the second. ValueError for what is no date."""
    text = ps_compat.to_text(value)
    time = kit.parse_time(text)
    if time is None:
        raise ValueError("The string '{}' was not recognized as a valid DateTime.".format(text))
    return time.strftime('%Y-%m-%dT%H:%M:%SZ')


def get_session_stat(path, project):
    """The stats of one interactive Claude transcript: model (the most used), turns, token
    totals, peak context (the largest prompt, cache included) and the /tgma:* skills used.
    No text."""
    seen = set()
    models = {}
    names = {}
    skills = set()
    stat = {
        'time': '', 'kind': 'session', 'id': os.path.splitext(os.path.basename(path))[0], 'project': project,
        'model': '', 'turns': 0, 'inputTokens': 0, 'outputTokens': 0, 'cacheReadTokens': 0,
        'cacheCreationTokens': 0, 'peakContext': 0, 'skills': [],
    }
    for line in re.split(r'\r?\n', read_shared_text(path)):
        if not line.startswith('{'):
            continue
        try:
            event = ps_compat.parse_json(line)
        except ValueError:
            continue
        if not stat['time'] and ps_compat.is_true(get_stat_field(event, 'timestamp')):
            stat['time'] = _session_time(get_stat_field(event, 'timestamp'))
        kind = ps_compat.to_text(get_stat_field(event, 'type')).lower()
        sidechain = get_stat_field(event, 'isSidechain')
        if kind not in ('user', 'assistant') or sidechain is True or ps_compat.to_text(sidechain).lower() == 'true':
            continue
        message = get_stat_field(event, 'message')
        content = get_stat_field(message, 'content')
        if kind == 'user':
            texts = [content] if isinstance(content, str) else [get_stat_field(block, 'text')
                                                                for block in ps_compat.as_list(content)]
            for text in texts:
                found = _SKILL_COMMAND.search(text) if isinstance(text, str) else None
                if found:
                    skills.add(found.group(1) or found.group(2))
            continue
        for block in ps_compat.as_list(content):
            if (ps_compat.to_text(get_stat_field(block, 'type')).lower() == 'tool_use'
                    and ps_compat.to_text(get_stat_field(block, 'name')).lower() == 'skill'):
                skill = ps_compat.to_text(get_stat_field(get_stat_field(block, 'input'), 'skill'))
                if _SKILL_NAME.search(skill):
                    skills.add(skill)
        # One message can span several lines that repeat its usage: count it once.
        id = ps_compat.to_text(get_stat_field(message, 'id')) or ps_compat.to_text(get_stat_field(event, 'uuid'))
        usage = get_stat_field(message, 'usage')
        if not ps_compat.is_true(usage) or id.lower() in seen:
            continue
        seen.add(id.lower())
        stat['turns'] += 1
        prompt = (_long(get_stat_field(usage, 'input_tokens')), _long(get_stat_field(usage, 'cache_read_input_tokens')),
                  _long(get_stat_field(usage, 'cache_creation_input_tokens')))
        stat['inputTokens'] += prompt[0]
        stat['outputTokens'] += _long(get_stat_field(usage, 'output_tokens'))
        stat['cacheReadTokens'] += prompt[1]
        stat['cacheCreationTokens'] += prompt[2]
        stat['peakContext'] = max(stat['peakContext'], sum(prompt))
        model = ps_compat.to_text(get_stat_field(message, 'model'))
        if model and not model.startswith('<'):
            names.setdefault(model.lower(), model)
            models[model.lower()] = models.get(model.lower(), 0) + 1
    if models:
        stat['model'] = names[sorted(models, key=lambda name: (-models[name], ps_compat.sort_key(names[name])))[0]]
    stat['skills'] = sorted(skills, key=ps_compat.sort_key)
    return stat


def _transcripts(folder, since):
    """The *.jsonl files of a folder changed after 'since' (.NET ticks), by name. Hidden
    files and subagents (agent-*) are left out."""
    found = []
    for entry in os.scandir(folder):
        name = entry.name.lower()
        if kit.is_hidden(entry.path) or not entry.is_file() or not fnmatch.fnmatchcase(name, '*.jsonl') or name.startswith('agent-'):
            continue
        if since is not None and entry.stat().st_mtime_ns // 100 + _EPOCH_TICKS <= since:
            continue
        found.append(entry.path)
    return sorted(found, key=lambda path: ps_compat.sort_key(os.path.basename(path)))


def add_session_stats(project_dir, claude_dir, since=None, keep_existing=False):
    """Writes the stats of the interactive sessions of a project (and of its non-runner
    worktrees) that changed after 'since': a datetime (one without zone is local time), the
    .NET ticks of a UTC time (an int, as improver_inputs has its cursor, exact to 100 ns), or
    None for every session. Returns the number of sessions written."""
    if isinstance(since, datetime.datetime):
        moment = since.astimezone(_UTC) - datetime.datetime(1970, 1, 1, tzinfo=_UTC)
        since = _EPOCH_TICKS + ((moment.days * 86400 + moment.seconds) * 1000000 + moment.microseconds) * 10
    count = 0
    for folder in memory_dirs.get_user_session_folders(project_dir, claude_dir):
        for path in _transcripts(folder, since):
            try:
                if not get_interactive_session_start(path):
                    continue
                set_run_stat(project_dir, get_session_stat(path, get_project_name(project_dir)), keep_existing)
                count += 1
            except Exception:
                pass
    return count
