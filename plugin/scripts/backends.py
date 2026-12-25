"""Model backends: which model provider runs each headless Claude Code session, with a
quality floor per task (docs/backends.md).

API keys are read by backend_key.py only: the child process gets them through its apiKeyHelper, never in its environment.

The objects are dicts:
  backend       'name', 'kind', 'tier', 'rank', 'base_url', 'key_env', 'models' (alias to
                model id), 'timeout_seconds' (not in the default backend), 'default'
  usage         'at', 'percent', 'reset'
  reserve gate  'line', 'reset' (the values of QUOTA_RESERVE_GATED)
  agy quota     'exhausted', 'reset', 'remaining', 'remaining_reset'
  agy run       'code', 'out', 'err', 'json', 'report', 'is_error', 'turns'
A reset is an aware datetime. invoke_backend_claude returns the kit.Result of
runner_native.invoke_native.
"""
import contextlib
import datetime
import os
import re
import sys

import kit
import backend_key
import project_registry
import ps_compat
import run_progress
import runner_environment
import runner_merge
import runner_native
import runner_notifications
import runner_quota_sleep
import runner_state
import runner_status

TIER_RANKS = {'basic': 1, 'standard': 2, 'top': 3}
# The floor of each task.
DEFAULT_FLOORS = {'implementer': 'standard', 'designer': 'top', 'security': 'top', 'reviewer': 'top',
                  'playtester': 'standard', 'gardener': 'standard', 'improver': 'standard'}
# The variables that route Claude Code to a model provider. The child of an API backend gets
# them; the child of the subscription backend gets none of them.
BACKEND_VARIABLES = ['ANTHROPIC_BASE_URL', 'ANTHROPIC_AUTH_TOKEN', 'ANTHROPIC_API_KEY', 'ANTHROPIC_MODEL',
                     'ANTHROPIC_DEFAULT_OPUS_MODEL', 'ANTHROPIC_DEFAULT_SONNET_MODEL', 'ANTHROPIC_DEFAULT_HAIKU_MODEL',
                     'ANTHROPIC_SMALL_FAST_MODEL', 'CLAUDE_CODE_SUBAGENT_MODEL', 'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC',
                     'API_TIMEOUT_MS']
# Backends whose quota ran out during this run, even without a known reset. Cleared after a
# quota wait.
EXHAUSTED_BACKENDS = {}
# What was already logged once in this run.
LOGGED_BACKENDS = {}
FLOOR_CACHE = {}

# How long a read of a backend's usage is reused before asking again.
QUOTA_RESERVE_CHECK_SECONDS = 300
# The last usage read of each backend: 'at', 'percent', 'reset'.
QUOTA_RESERVE_USAGE = {}
# The last 'quota window:' line key logged per backend.
QUOTA_WINDOW_LOGGED = {}
# The backends gated by the reserve now, with their 'quota reserve: <backend> at N %' line
# (status.json shows them).
QUOTA_RESERVE_GATED = {}
# How long an API backend rests after a provider error (register_provider_error): doubled with
# each failure in a row, PROVIDER_REST_DOUBLINGS times at most (160 minutes).
PROVIDER_REST_FIRST = datetime.timedelta(minutes=5)
PROVIDER_REST_DOUBLINGS = 5

# What every unattended `claude -p` session of the runner shares: it loads only the project,
# the plugin passed by --plugin-dir and the --settings of the run, never the human's
# interactive setup. No MCP server (claude.ai connectors included), no user-level settings,
# skills or plugins (project and local sources only), no auto memory. Its prompt cache lives
# 5 minutes: on a subscription the default is 1 hour, whose writes cost 1.6 times more, and
# these sessions rarely wait that long.
UNATTENDED_CLAUDE_ENV = {'CLAUDE_CODE_DISABLE_AUTO_MEMORY': '1', 'CLAUDE_CODE_PROMPT_CACHE_TTL': '5m'}

# The name of the backend of the last claude or agy run: the stats ledger takes it for a run
# whose stats name none (runner_status.set_agent_last_run).
LAST_RUN_BACKEND = ''

# The effort suffix of an agy model id: agy refuses such an id together with --effort.
AGY_EFFORT_SUFFIX_PATTERN = '(?i)-(minimal|low|medium|high|xhigh|max)$'

_UTC = datetime.timezone.utc


def _kind(backend):
    return ps_compat.to_text(backend.get('kind')).lower()


def _now():
    """Now with the offset of the local time, as [DateTimeOffset]::Now."""
    return kit.utc_now().astimezone()


def _round_trip(time):
    """An aware moment in the round-trip form of .NET ('o'): 7 decimals and the offset."""
    offset = time.strftime('%z')
    return '{}.{:06d}0{}:{}'.format(time.strftime('%Y-%m-%dT%H:%M:%S'), time.microsecond, offset[:3], offset[3:5])


def _local_minute(time):
    return time.astimezone().strftime('%Y-%m-%d %H:%M')


def _in_future(reset):
    return bool(reset) and reset > kit.utc_now()


_ISO_DATE = re.compile(r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(Z|[+-]\d{2}(?::?\d{2})?)?$')


def _json_time(value):
    """The moment PowerShell reads in a time of a JSON document, taken as UTC when it has no
    zone, or None. ConvertFrom-Json makes a date of an ISO text and the PowerShell code
    reads it back from its text, which has whole seconds and no zone: a time written with
    an offset is then the local time of that moment, taken as UTC."""
    text = ps_compat.trim(ps_compat.to_text(value))
    match = _ISO_DATE.match(text)
    if not match:
        return kit.parse_time(text + 'Z') or kit.parse_time(text)
    zone = match.group(1)
    moment = kit.parse_time(text if zone else text + 'Z')
    if moment is None:
        return None
    if zone and zone != 'Z':
        moment = moment.astimezone()
    return moment.replace(microsecond=0, tzinfo=_UTC)


def write_backend_log_once(key='', message=''):
    if key in LOGGED_BACKENDS:
        return
    LOGGED_BACKENDS[key] = True
    runner_status.write_log(message)


def get_tier_rank(tier=''):
    return TIER_RANKS.get(ps_compat.to_text(tier).lower(), 0)


def get_backends():
    """The backends of the config, in config order. Without a valid one, the Claude
    subscription alone ('default' is True): the runner then leaves the environment as it
    is, as before backends."""
    backends = []
    section = runner_native.get_opt(runner_state.CONFIG, 'backends', None)
    if isinstance(section, dict):
        for name, value in section.items():
            problem = ''
            kind = ps_compat.to_text(runner_native.get_opt(value, 'kind', ''))
            tier = ps_compat.to_text(runner_native.get_opt(value, 'tier', ''))
            if not re.search('^[a-z0-9][a-z0-9-]{0,30}$', name, re.IGNORECASE):
                problem = 'its name must be lowercase letters, digits and dashes'
            elif not ps_compat.has_text(['subscription', 'anthropic-api', 'agy'], kind):
                problem = "kind '{}' is not subscription, anthropic-api or agy".format(kind)
            elif get_tier_rank(tier) == 0:
                problem = "tier '{}' is not top, standard or basic".format(tier)
            for secret in ('key', 'apiKey', 'token', 'authToken'):
                if runner_native.get_opt(value, secret, None) is not None:
                    problem = ('it holds a key ({}): put the key in an environment variable named by keyEnv, '
                               'or in ~/.tgma/secrets.json').format(secret)
            base_url = ps_compat.to_text(runner_native.get_opt(value, 'baseUrl', ''))
            key_env = ps_compat.to_text(runner_native.get_opt(value, 'keyEnv', ''))
            if not problem and ps_compat.same_text(kind, 'anthropic-api'):
                if not re.search(r'^https://[^\s"]+$', base_url, re.IGNORECASE):
                    problem = 'baseUrl must be an https URL'
                elif not re.search('^[A-Za-z_][A-Za-z0-9_]{0,63}$', key_env):
                    problem = 'keyEnv must name an environment variable'
            if problem:
                write_backend_log_once('invalid-{}'.format(name), "Warning: backend '{}' is ignored: {}.".format(name, problem))
                continue
            models = {}
            model_section = runner_native.get_opt(value, 'models', None)
            for alias in ('opus', 'sonnet', 'haiku'):
                model = ps_compat.to_text(runner_native.get_opt(model_section, alias, ''))
                if re.search(r'^[A-Za-z0-9._:/\[\]-]{1,100}$', model):
                    models[alias] = model
            timeout_seconds = 600
            raw_timeout = runner_native.get_opt(value, 'timeoutSeconds', None)
            if raw_timeout is not None and re.search(r'^\d+$', ps_compat.number_text(raw_timeout)):
                timeout_seconds = max(30, int(ps_compat.number_text(raw_timeout)))
            backends.append({'name': name, 'kind': kind, 'tier': tier, 'rank': get_tier_rank(tier),
                             'base_url': base_url, 'key_env': key_env, 'models': models,
                             'timeout_seconds': timeout_seconds, 'default': False})
    if not backends:
        backends = [{'name': 'claude', 'kind': 'subscription', 'tier': 'top', 'rank': 3,
                     'base_url': '', 'key_env': '', 'models': {}, 'default': True}]
    return backends


def get_backend(name=''):
    for backend in get_backends():
        if ps_compat.same_text(backend['name'], name):
            return backend
    return None


def get_backend_key(backend=None):
    """The key of an API backend, from the sources of its apiKeyHelper (backend_key.py), so
    that the runner never picks a backend whose child cannot authenticate. Never logged,
    never written."""
    return backend_key.read_backend_key(backend['key_env'])


def get_backend_quota_file(backend=None):
    """The subscription keeps the quota file of the runner (quota-reset.txt)."""
    if _kind(backend) == 'subscription':
        return runner_state.QUOTA_FILE
    return os.path.join(runner_state.STATE_DIR, 'quota-{}.txt'.format(backend['name']))


def get_subscription_last_ok_file():
    """Shared timestamp of the last successful Claude subscription run across registered
    projects, so that a stale per-project quota-reset.txt clears once another project
    succeeds on Claude."""
    return os.path.join(os.path.dirname(project_registry.get_tgma_registry_path()), 'claude-last-ok.txt')


def save_subscription_last_ok():
    try:
        if not kit.getenv('REGISTRY_DIR'):
            if not runner_state.PROJECT_DIR:
                return
            folder = project_registry.convert_to_registry_path(runner_state.PROJECT_DIR)
            if not any(project_registry.test_same_path(entry, folder) for entry in project_registry.read_tgma_registry()):
                return
        path = get_subscription_last_ok_file()
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        runner_status.write_utf8_file(path, _round_trip(kit.utc_now().astimezone(_UTC)))
    except Exception:
        pass


def read_backend_reset(backend=None):
    """The saved reset of a backend, past or future, or None."""
    if _kind(backend) == 'subscription':
        reset = runner_quota_sleep.read_quota_reset()
        quota_file = runner_state.QUOTA_FILE
        if _in_future(reset) and quota_file and os.path.isfile(quota_file):
            ok_file = get_subscription_last_ok_file()
            if os.path.isfile(ok_file):
                last_ok = kit.parse_time(ps_compat.trim(ps_compat.read_all_text(ok_file)))
                if last_ok is not None:
                    changed = datetime.datetime.fromtimestamp(os.path.getmtime(quota_file), _UTC)
                    if last_ok > changed + datetime.timedelta(seconds=2):
                        runner_quota_sleep.save_quota_reset(None)
                        write_backend_log_once('sub-reset-cleared', (
                            'Claude subscription reset cleared: a newer Claude run succeeded at {}.').format(_local_minute(last_ok)))
                        return None
        return reset
    file = get_backend_quota_file(backend)
    if not os.path.exists(file):
        return None
    return kit.parse_time(ps_compat.trim(ps_compat.read_all_text(file)))


def get_disabled_file(backend=None):
    return os.path.join(runner_state.STATE_DIR, 'disabled-{}'.format(backend['name']))


def test_backend_disabled(backend=None):
    """A disabled backend stays out until the human deletes .tgma/state/disabled-<name>."""
    return os.path.exists(get_disabled_file(backend))


def disable_backend(backend=None, reason=''):
    runner_status.write_utf8_file(get_disabled_file(backend), '{} {}\n'.format(_round_trip(_now()), reason))
    runner_status.write_log('Backend {0} disabled: {1}. Delete .tgma/state/disabled-{0} to use it again.'.format(
        backend['name'], reason))
    runner_notifications.send_notification('backend', 'backend {} disabled: {}'.format(backend['name'], reason))


def set_backend_exhausted(name=''):
    EXHAUSTED_BACKENDS[name] = True


# ---------------------------------------------------------------- quota reserve

_FLOAT_TEXT = re.compile(r'^\s*[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?\s*$')


def get_quota_reserve_min():
    """quotaReserve.minRemainingPercent: no task starts on a backend with less of its window
    left. 0 turns the reserve off."""
    value = runner_native.get_opt(runner_native.get_opt(runner_state.CONFIG, 'quotaReserve', None), 'minRemainingPercent', 10)
    text = ps_compat.number_text(value)
    if isinstance(value, (list, dict)) or not _FLOAT_TEXT.match(text):
        return 10
    minimum = float(text)
    if abs(minimum) < 2 ** 31 - 1:
        # PowerShell compares it with the integer 0, which makes it a whole number
        # (7.5 is 8, 6.5 is 6): the same here, so both versions gate on the same value.
        minimum = round(minimum)
    return max(0, minimum)


def get_backend_usage(backend=None):
    """The usage a backend reports: 'percent' (left in its window, 0 to 100) and 'reset',
    or None. Only agy reports it ('agy usage --json'); the Claude subscription and API
    backends report nothing (docs/backends.md#quota-reserve)."""
    if _kind(backend) != 'agy':
        return None
    cached = QUOTA_RESERVE_USAGE.get(backend['name'])
    if cached and (kit.utc_now() - cached['at']).total_seconds() < QUOTA_RESERVE_CHECK_SECONDS:
        return cached
    usage = {'at': kit.utc_now(), 'percent': None, 'reset': None}
    work = runner_state.PROJECT_DIR or '.'
    res = runner_native.invoke_native('agy', ['usage', '--json'], work, allow_fail=True)
    if res.code == 0 and res.out:
        # Every model group the backend maps to: the lowest one counts.
        models = list(backend['models'].values()) or ['']
        for model in models:
            parsed = parse_agy_usage_quota(res.out, model)
            if parsed['remaining'] is not None and (usage['percent'] is None or 100 * parsed['remaining'] < usage['percent']):
                usage['percent'] = 100 * parsed['remaining']
                usage['reset'] = parsed['remaining_reset']
    QUOTA_RESERVE_USAGE[backend['name']] = usage
    # One line per change of the whole percent: the improver reads the last one of each window
    # (the percent left when it reset) to see windows that end far from the quota.
    if usage['percent'] is not None and usage['reset']:
        whole = int(usage['percent'] // 1)
        key = '{} {} {}'.format(backend['name'], whole, usage['reset'].timestamp())
        if QUOTA_WINDOW_LOGGED.get(backend['name']) != key:
            QUOTA_WINDOW_LOGGED[backend['name']] = key
            runner_status.write_log('quota window: {} at {} % (resets {})'.format(
                backend['name'], whole, _local_minute(usage['reset'])))
    return usage


def test_quota_reserve(backend=None):
    """True if the reserve keeps new tasks off this backend: it reports less than
    quotaReserve.minRemainingPercent left. A backend that reports nothing is never gated. A
    session already running is never stopped: this is only asked before a start."""
    minimum = get_quota_reserve_min()
    usage = None
    if minimum > 0:
        usage = get_backend_usage(backend)
    if not usage or usage['percent'] is None or usage['percent'] >= minimum:
        QUOTA_RESERVE_GATED.pop(backend['name'], None)
        return False
    line = 'quota reserve: {} at {} %'.format(backend['name'], int(usage['percent'] // 1))
    previous = QUOTA_RESERVE_GATED.get(backend['name'])
    QUOTA_RESERVE_GATED[backend['name']] = {'line': line, 'reset': usage['reset']}
    if not previous or previous['line'] != line:
        runner_status.write_log('{} (under {} %): no new session starts on it before its window resets.'.format(
            line, ps_compat.number_text(minimum)))
    return True


def get_quota_reserve_reset(backend=None):
    """The reset of a backend's window while the reserve gates it, or None."""
    gated = QUOTA_RESERVE_GATED.get(backend['name'])
    if gated:
        return gated['reset']
    return None


def test_backend_free(backend=None, ignore_user=False):
    """True if a task may start on this backend now. The user's own Claude sessions hold
    only the subscription, unless 'ignore_user'."""
    if backend['name'] in EXHAUSTED_BACKENDS:
        return False
    if _in_future(read_backend_reset(backend)):
        return False
    if _kind(backend) == 'subscription':
        if test_quota_reserve(backend):
            return False
        return not (not ignore_user and runner_environment.test_user_active())
    if test_backend_disabled(backend):
        return False
    if test_quota_reserve(backend):
        return False
    if _kind(backend) == 'agy':
        return True
    if not get_backend_key(backend):
        write_backend_log_once('key-{}'.format(backend['name']), '{}: key missing ({}), backend skipped.'.format(
            backend['name'], backend['key_env']))
        return False
    return True


def test_any_backend_free(ignore_user=False):
    for backend in get_backends():
        if test_backend_free(backend, ignore_user):
            return True
    return False


def test_agy_declared():
    """True when the config declares an agy backend."""
    return any(_kind(backend) == 'agy' for backend in get_backends())


def test_agy_ticket(issue=None):
    """True for a ticket the human labelled backend:agy: it runs on agy only."""
    names = [runner_native.get_opt(label, 'name', None) for label in ps_compat.as_list(runner_native.get_opt(issue, 'labels', None))]
    return ps_compat.has_text(names, 'backend:agy')


def select_backend(floor='', ignore_user=False, allow_agy=False, exclude_backends=None, agy_only=False):
    """The backend for a task of this floor, or None. routing.mode 'volume' (the default)
    takes the lowest tier first, to keep the top tier for the tasks that need it; 'quality'
    takes the highest first. Ties keep the config order. agy backends are selected only
    when 'allow_agy' is set. 'agy_only' (a ticket labelled backend:agy) selects only agy
    backends, whatever the floor: the human chose the backend."""
    minimum = get_tier_rank(floor)
    excluded = ps_compat.as_list(exclude_backends)
    backends = [backend for backend in get_backends() if not ps_compat.has_text(excluded, backend['name'])]
    mode = ps_compat.to_text(runner_native.get_opt(runner_native.get_opt(runner_state.CONFIG, 'routing', None), 'mode', 'volume'))
    quality = ps_compat.same_text(mode, 'quality')
    for backend in sorted(backends, key=lambda entry: -entry['rank'] if quality else entry['rank']):
        if agy_only:
            if _kind(backend) != 'agy':
                continue
        elif _kind(backend) == 'agy' and not allow_agy:
            continue
        if not agy_only and backend['rank'] < minimum:
            continue
        if test_backend_free(backend, ignore_user):
            return backend
    return None


def get_role_floor(role=''):
    """The floor of a role: a constant (only a ticket's floor:* label changes it)."""
    return DEFAULT_FLOORS.get(ps_compat.to_text(role).lower())


def get_ticket_floor(issue=None):
    """The floor of a ticket: floor:top raises it whoever set it. floor:basic lowers it only
    when someone with write access set it."""
    names = [runner_native.get_opt(label, 'name', None) for label in ps_compat.as_list(runner_native.get_opt(issue, 'labels', None))]
    if ps_compat.has_text(names, 'floor:top'):
        return 'top'
    floor = get_role_floor('implementer')
    if ps_compat.has_text(names, 'floor:basic'):
        number = ps_compat.to_int(issue['number'])
        if number not in FLOOR_CACHE:
            FLOOR_CACHE[number] = bool(runner_merge.test_trusted_label(number, 'floor:basic'))
        if FLOOR_CACHE[number]:
            return 'basic'
        write_backend_log_once('floor-label-{}'.format(number), (
            'Issue #{}: floor:basic was not set by someone with write access, ignored.').format(number))
    return floor


def get_model_alias(model=''):
    """The model alias of a role model: an API backend maps aliases only."""
    if re.search('(?i)opus', model or ''):
        return 'opus'
    if re.search('(?i)haiku', model or ''):
        return 'haiku'
    return 'sonnet'


def get_backend_model(backend=None, model=''):
    """The model to pass with --model on this backend."""
    if _kind(backend) == 'subscription':
        return model
    if _kind(backend) == 'agy':
        return backend['models'].get(get_model_alias(model), model)
    return get_model_alias(model)


def format_backend(backend=None, model=''):
    """"openrouter (google/gemma-4-31b-it:free)", for logs, status and PR bodies."""
    alias = get_model_alias(model)
    if _kind(backend) != 'subscription' and alias in backend['models']:
        return '{} ({})'.format(backend['name'], backend['models'][alias])
    return '{} ({})'.format(backend['name'], model)


def test_nominal_cost(kind, model):
    """True if the cost a run reports is a list price that nobody pays: a free OpenRouter
    model on an API backend ('' is a backend that is not known)."""
    return ps_compat.to_text(kind).lower() in ('anthropic-api', '') and ps_compat.to_text(model).lower().endswith(':free')


def format_cost(backend, model, cost):
    """"cost 0.5" for runner.log, or "nominal 0.5" for a price that is never paid."""
    mapped = (backend.get('models') or {}).get(get_model_alias(model), model)
    return '{} {}'.format('nominal' if test_nominal_cost(_kind(backend), mapped) else 'cost', cost)


def _save_limit(backend, reset, limit=''):
    """'limit' is the kind of limit the backend reported, which improver_inputs.py reads."""
    runner_status.write_utf8_file(get_backend_quota_file(backend), _round_trip(reset))
    runner_status.write_log('Backend {}: limit reached{}, not used before {}.'.format(
        backend['name'], ' ({})'.format(limit) if limit else '', _local_minute(reset)))


def save_agy_quota_reset():
    """quota-agy.txt for an implementer that reports the quota of agy, used as a tool, as
    exhausted: the agy backend shares that quota. The report is agent output, which never
    disables a backend: only the reset 'agy usage' gives for an exhausted quota is saved, and
    it never shortens a saved one. Returns that confirmed reset, or None."""
    backend = {'name': 'agy', 'kind': 'agy'}
    res = runner_native.invoke_native('agy', ['usage', '--json'], runner_state.PROJECT_DIR or '.', allow_fail=True)
    reset = parse_agy_usage_quota(res.out)['reset'] if res.code == 0 else None
    saved = read_backend_reset(backend)
    if reset and not (saved and saved >= reset):
        _save_limit(backend, reset)
    return reset


def _error_code(text, status):
    """The HTTP status of a failed run on an API backend, or 0 (see register_backend_failure)."""
    status_text = ps_compat.number_text(status)
    if re.search(r'^\d{3}$', status_text):
        return int(status_text)
    match = re.search(r'(?im)^\s*API Error:?\s*(\d{3})\b', text or '')
    return int(match.group(1)) if match else 0


def join_error_text(*parts):
    """What a failed run wrote (its report, its error output, its raw output), one under the
    other. Never on one line: block_triage.remove_noise_lines drops the whole line of a known
    notice, and the error beside it with it."""
    return '\n'.join(text for text in (ps_compat.to_text(part) for part in parts) if text.strip())


def register_backend_failure(backend=None, text='', status=None):
    """Records a failed run. Returns True when the backend has no capacity now (quota, rate
    limit, balance, key, model gone), so that the task waits instead of failing. A provider
    that is down is not one of these: see register_provider_error. 'status'
    is the api_error_status of the result JSON. Without it, only a line that starts with
    "API Error: <status>" counts (how Claude Code prints provider errors): the model's own
    output must never disable a backend. Texts and limits are OpenRouter's
    (openrouter.ai/docs/api-reference/errors and /limits)."""
    text = text or ''
    if _kind(backend) == 'subscription':
        if not runner_quota_sleep.test_quota_message(text):
            return False
        runner_quota_sleep.save_quota_reset(runner_quota_sleep.get_quota_reset(text))
        set_backend_exhausted(backend['name'])
        return True
    if _kind(backend) == 'agy':
        if not re.search('(?i)(quota|rate.?limit|429|limit reached|exhausted|too many requests)', text):
            return False
        reset = _now() + datetime.timedelta(minutes=15)
        match = re.search(r'(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z?)', text)
        if match:
            parsed = kit.parse_time(match.group(1) if match.group(1).endswith('Z') else match.group(1) + 'Z')
            if _in_future(parsed):
                reset = parsed
        _save_limit(backend, reset)
        set_backend_exhausted(backend['name'])
        return True
    code = _error_code(text, status)
    reset = None
    limit = ''
    if code == 402:
        disable_backend(backend, 'the balance is empty or negative')
    elif code == 401:
        disable_backend(backend, 'the key was refused')
    elif code == 404:
        disable_backend(backend, 'a mapped model is not served any more: check its models')
    elif code == 429 and re.search('(?i)free-models-per-day', text):
        # The daily limit of free models resets at midnight UTC.
        today = kit.utc_now().astimezone(_UTC)
        reset = datetime.datetime(today.year, today.month, today.day, tzinfo=_UTC) + datetime.timedelta(days=1)
        limit = 'daily request limit of free models'
    elif code == 429:
        reset = _now() + datetime.timedelta(minutes=15)
        limit = 'rate limit'
    else:
        return False
    if reset:
        _save_limit(backend, reset, limit)
    set_backend_exhausted(backend['name'])
    return True


def _provider_failures_file(backend):
    return os.path.join(runner_state.STATE_DIR, 'provider-failures-{}.txt'.format(backend['name']))


def _read_provider_failures(backend):
    """The provider errors in a row of a backend and the reset that the last one saved, as
    text: (0, '') without one."""
    file = _provider_failures_file(backend)
    match = re.search(r'^(\d+) (\S+)', ps_compat.read_all_text(file)) if os.path.isfile(file) else None
    return (int(match.group(1)), match.group(2)) if match else (0, '')


# How an 'API Error' line without a status tells of an empty or malformed answer or a lost connection.
_OUTAGE_WORDS = r'(?i)empty|malformed|usable|stream|connect|network|terminated|time[d-]? ?out'


def register_provider_error(backend=None, text='', json=None, changed=False, client_errors=False):
    """After register_backend_failure saw no known limit: a failed run whose provider was down is
    a fault neither of the ticket nor of the model. 'json' is the result of the run. On an API
    backend, that is a 502, 503 or 529, or another 5xx, an empty or malformed answer or a lost
    connection in one turn at most, before any file changed. With 'client_errors' (a ticket run),
    a 4xx too: a free model whose only provider is gone answers 400. The backend rests, longer
    after each failure in a row, and the task waits for the next backend of its floor. Returns
    True then."""
    if _kind(backend) != 'anthropic-api':
        return False
    code = _error_code(text, runner_native.get_opt(json, 'api_error_status', None))
    match = re.search(r'(?im)^\s*(API Error\b.*)$', text or '')
    if code not in (502, 503, 529):
        if code:
            outage = code >= 500 or code == 200 or (client_errors and code >= 400)
        elif match:
            # Not a refusal or an input too long, which the same task would meet again.
            outage = re.search(_OUTAGE_WORDS, match.group(1))
        else:
            outage = (not ps_compat.trim(text or '')
                      and ps_compat.same_text(runner_native.get_opt(json, 'terminal_reason', ''), 'api_error'))
        if changed or not outage or ps_compat.to_int(runner_native.get_opt(json, 'num_turns', 0)) > 1:
            return False
    cause = ps_compat.trim(match.group(1)) if match else 'API Error: {}'.format(code or 'no usable answer')
    failures = _read_provider_failures(backend)[0] + 1
    reset = _now() + PROVIDER_REST_FIRST * 2 ** min(failures - 1, PROVIDER_REST_DOUBLINGS)
    runner_status.write_utf8_file(get_backend_quota_file(backend), _round_trip(reset))
    runner_status.write_utf8_file(_provider_failures_file(backend), '{} {}\n'.format(failures, _round_trip(reset)))
    runner_status.write_log('Backend {}: provider error ({} in a row), not used before {}: {}'.format(
        backend['name'], failures, _local_minute(reset), cause[:300]))
    return True


def _test_provider_rest(backend):
    """True when the saved reset of a backend comes from a provider error, not from a limit."""
    reset = _read_provider_failures(backend)[1]
    file = get_backend_quota_file(backend)
    return bool(reset) and os.path.isfile(file) and ps_compat.trim(ps_compat.read_all_text(file)) == reset


def _end_provider_rest(backend):
    """Before a run on a backend: logs once that it is used again after a provider error."""
    if _kind(backend) != 'anthropic-api' or _in_future(read_backend_reset(backend)) or not _test_provider_rest(backend):
        return
    try:
        os.remove(get_backend_quota_file(backend))
    except FileNotFoundError:
        return  # Another lane did it.
    runner_status.write_log('Backend {}: used again after its rest.'.format(backend['name']))


def _clear_provider_failures(backend, res):
    """After a run on a backend: a successful one sets its provider errors in a row to 0. The reset
    stays, for a rest that another lane started meanwhile."""
    file = _provider_failures_file(backend) if _kind(backend) == 'anthropic-api' else ''
    if not os.path.isfile(file):
        return
    json = run_progress.get_stream_result(res.out)
    if (res.code == 0 and isinstance(json, dict) and not ps_compat.is_true(json.get('is_error'))
            and not ps_compat.to_text(json.get('subtype')).lower().startswith('error')):
        runner_status.write_utf8_file(file, '0 {}\n'.format(_read_provider_failures(backend)[1]))


def _earliest_wait():
    """The reset of get_backend_wait and the name of its backend, or (None, '')."""
    earliest = None
    name = ''
    for backend in get_backends():
        if _kind(backend) != 'subscription' and test_backend_disabled(backend):
            continue
        if test_backend_free(backend, True):
            continue
        reset = read_backend_reset(backend)
        if not _in_future(reset):
            reserve_reset = get_quota_reserve_reset(backend)
            if reserve_reset:
                reset = reserve_reset
        if reset and (not earliest or reset < earliest):
            earliest = reset
            name = backend['name']
    return earliest, name


def get_backend_wait():
    """The earliest saved reset of the backends that cannot take a task now (user activity
    aside) and are not disabled, past or future, or None."""
    return _earliest_wait()[0]


def get_wait_note():
    """" (backend claude)" for the log line of a quota stop or wait, which improver_inputs.py
    counts per backend: the backend of get_backend_wait, else the subscription whose reset
    could not be read, else ''. " (backend openrouter, provider error)" is no quota stop."""
    name = _earliest_wait()[1] or next((backend['name'] for backend in get_backends()
                                        if _kind(backend) == 'subscription' and backend['name'] in EXHAUSTED_BACKENDS), '')
    if not name:
        return ''
    return ' (backend {}{})'.format(name, ', provider error' if _test_provider_rest(get_backend(name)) else '')


def test_backend_reset_pending():
    """True if a backend waits for a known reset: a later start goes on with the work."""
    for backend in get_backends():
        if _kind(backend) != 'subscription' and test_backend_disabled(backend):
            continue
        if _in_future(read_backend_reset(backend)):
            return True
        if _in_future(get_quota_reserve_reset(backend)):
            return True
    return False


def get_key_deny_rules(security_agent=False):
    """The settings that keep the keys away from the agent's own commands. The deny rules
    only stop the obvious reads (docs/backends.md#the-key-and-the-agent). The key helper
    has two names: backend-key (the PowerShell script) and backend_key (this port, which
    the apiKeyHelper of add_backend_settings runs). The security agent, whose guard hook only
    lets it read, must see a PR that changes backend_key.py: only running it is refused
    ('--k' is the shortest form of --key-name that argparse takes)."""
    helper = '*backend_key*--k*' if security_agent else '*backend_key*'
    rules = ['{}(~/.tgma/secrets.json)'.format(tool) for tool in ('Read', 'Edit', 'Write')]
    for pattern in ('*secrets.json*', '*backend-key*', helper, '*show-environment*', '*GetEnvironmentVariable*',
                    '*environment.d*'):
        rules += ['Bash({})'.format(pattern), 'PowerShell({})'.format(pattern)]
    return rules


def _json_text(data):
    """ConvertTo-Json: two spaces, the line end of the system, no line end after it."""
    return kit.to_json(data).replace('\n', os.linesep)


def _set_member(data, name, value):
    """Add-Member -Force: a key that is replaced goes last (the files of both versions keep
    the same key order)."""
    data.pop(name, None)
    data[name] = value


def add_backend_settings(backend=None, arguments=None):
    """Copies the --settings file of a call with the backend's additions: the apiKeyHelper
    of an API backend, and the deny rules. Returns the new arguments."""
    arguments = [str(argument) for argument in ps_compat.as_list(arguments)]
    index = arguments.index('--settings') if '--settings' in arguments else -1
    given = index >= 0 and index + 1 < len(arguments)
    settings = {}
    source = os.path.join(runner_state.STATE_DIR, 'backend-settings.json')
    if given:
        source = arguments[index + 1]
        if os.path.exists(source):
            settings = ps_compat.parse_json(ps_compat.read_all_text(source))
            if not isinstance(settings, dict):
                settings = {}
    permissions = runner_native.get_opt(settings, 'permissions', None)
    if not isinstance(permissions, dict):
        permissions = {}
        _set_member(settings, 'permissions', permissions)
    deny = (ps_compat.as_list(runner_native.get_opt(permissions, 'deny', []))
            + get_key_deny_rules(security_agent='tgma:security' in arguments))
    _set_member(permissions, 'deny', deny)
    if _kind(backend) == 'anthropic-api':
        helper = os.path.join(kit.SCRIPTS_DIR, 'backend_key.py')
        _set_member(settings, 'apiKeyHelper', '"{}" "{}" --key-name {}'.format(sys.executable, helper, backend['key_env']))
    path = os.path.join(os.path.dirname(source), '{}.{}.json'.format(
        os.path.splitext(os.path.basename(source))[0], backend['name']))
    runner_status.write_utf8_file(path, _json_text(settings))
    if given:
        arguments[index + 1] = path
    else:
        arguments += ['--settings', path]
    return arguments


def remove_settings_copy(arguments=None, routed=None):
    """After a call: removes the copy add_backend_settings wrote of the call's own --settings
    file ('routed' is what it returned for 'arguments'). Nothing reads the copy once claude
    has ended, and a caller that deletes its own file (one per ticket for a review) would
    leave the copy in the state folder. The copy of a call without --settings stays: such
    calls share it. A failure only warns."""
    arguments = [str(argument) for argument in ps_compat.as_list(arguments)]
    index = arguments.index('--settings') + 1 if '--settings' in arguments else 0
    if not 0 < index < len(arguments):
        return
    try:
        os.remove(routed[index])
    except FileNotFoundError:
        pass
    except OSError as error:
        runner_status.write_log('Warning: could not remove the settings copy {}: {}'.format(routed[index], error))


def _set_env(name, value):
    if value is None:
        os.environ.pop(name, None)
    else:
        os.environ[name] = value


def get_secret_variables():
    """The variables of the runner's own secrets, which no agent needs, on any backend."""
    telemetry = runner_native.get_opt(runner_state.CONFIG, 'telemetry', None)
    name = ps_compat.to_text(runner_native.get_opt(telemetry, 'keyEnv', ''))
    return [name] if name else []


def invoke_without_backend_env(body=None):
    """Runs a function that starts an agent, without the routing variables, the variable
    named by each backend's keyEnv and the runner's other secrets, so no key goes in the
    child's environment. All of them are restored afterwards, with any the function has
    set."""
    names = list(BACKEND_VARIABLES) + [backend['key_env'] for backend in get_backends() if backend['key_env']]
    names += get_secret_variables()
    saved = {}
    for name in names:
        saved[name] = os.environ.get(name)
        _set_env(name, None)
    try:
        return body()
    finally:
        for name in names:
            _set_env(name, saved[name])


def _backend_name(backend):
    """[string]$Backend.Name: '' without a backend or a name."""
    return ps_compat.to_text(backend.get('name')) if isinstance(backend, dict) else ''


def invoke_backend_claude(backend=None, arguments=None, work_dir='', on_line=None):
    """Runs claude on a backend: runner_native.invoke_native, with the routing variables set
    for this call only. An API backend gets its key from apiKeyHelper. With no backends in
    the config, the routing and key variables are left as they are."""
    global LAST_RUN_BACKEND
    LAST_RUN_BACKEND = _backend_name(backend)
    _end_provider_rest(backend)
    with unattended_claude_environment():
        res = invoke_backend_claude_routed(backend, get_unattended_claude_arguments(arguments), work_dir, on_line)
    _clear_provider_failures(backend, res)
    return res


def run_claude_agent(backend, model, claude_args, worktree, log_base, label):
    """Runs one headless agent that answers in JSON, saves its output in <log_base>.json (and
    .stderr.txt), logs the run as 'label' and records a failure of the backend. Returns 'code',
    'json' (the parsed answer, or None), 'subtype', 'report', 'is_error', 'error_text' ('' when
    the run succeeded) and 'quota'."""
    get_opt = runner_native.get_opt
    os.environ['TGMA_UNATTENDED'] = '1'
    try:
        res = invoke_backend_claude(backend, claude_args, worktree)
    finally:
        os.environ.pop('TGMA_UNATTENDED', None)
    runner_status.write_utf8_file(log_base + '.json', res.out)
    if res.err:
        runner_status.write_utf8_file(log_base + '.stderr.txt', res.err)
    json = None
    with contextlib.suppress(Exception):
        json = ps_compat.parse_json(res.out)
    has_json = ps_compat.is_true(json)
    report = ps_compat.to_text(get_opt(json, 'result', ''))
    subtype = ps_compat.to_text(get_opt(json, 'subtype', ''))
    is_error = (res.code != 0 or not has_json or ps_compat.is_true(get_opt(json, 'is_error', False))
                or subtype.lower().startswith('error'))
    # improver_inputs.py reads this line.
    runner_status.write_log("{} on {}: exit {}, subtype '{}', turns {}, {}".format(
        label, format_backend(backend, model), res.code, subtype, ps_compat.number_text(get_opt(json, 'num_turns', '?')),
        format_cost(backend, model, ps_compat.number_text(get_opt(json, 'total_cost_usd', '?')))))
    error_text = ''
    quota = False
    if is_error:
        error_text = join_error_text(report, res.err, '' if has_json else res.out)
        quota = (register_backend_failure(backend, error_text, get_opt(json, 'api_error_status', None))
                 or register_provider_error(backend, error_text, json))
    return {'code': res.code, 'json': json, 'subtype': subtype, 'report': report, 'is_error': is_error,
            'error_text': error_text, 'quota': quota}


@contextlib.contextmanager
def unattended_claude_environment():
    """The environment of an unattended `claude -p` session: UNATTENDED_CLAUDE_ENV, without the
    runner's secrets. Restored afterwards."""
    saved = {}
    for name, value in dict(UNATTENDED_CLAUDE_ENV, **dict.fromkeys(get_secret_variables())).items():
        saved[name] = os.environ.get(name)
        _set_env(name, value)
    try:
        yield
    finally:
        for name, value in saved.items():
            _set_env(name, value)


def get_unattended_claude_arguments(arguments=None):
    return [str(argument) for argument in ps_compat.as_list(arguments)] + ['--strict-mcp-config', '--setting-sources', 'project,local']


def invoke_backend_claude_routed(backend=None, arguments=None, work_dir='', on_line=None):
    if backend.get('default'):
        return runner_native.invoke_native('claude', arguments, work_dir, allow_fail=True, on_line=on_line)

    def routed():
        if _kind(backend) == 'anthropic-api':
            values = {'ANTHROPIC_BASE_URL': backend['base_url'], 'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC': '1',
                      'API_TIMEOUT_MS': '600000'}
            for alias in ('opus', 'sonnet', 'haiku'):
                if alias in backend['models']:
                    values['ANTHROPIC_DEFAULT_{}_MODEL'.format(alias.upper())] = backend['models'][alias]
            for name, value in values.items():
                _set_env(name, value)
        routed_arguments = add_backend_settings(backend, arguments)
        try:
            return runner_native.invoke_native('claude', routed_arguments, work_dir, allow_fail=True, on_line=on_line)
        finally:
            remove_settings_copy(arguments, routed_arguments)
    return invoke_without_backend_env(routed)


# ---------------------------------------------------------------- Antigravity CLI (agy)

_DOTNET_ESCAPES = {'\t': '\\t', '\n': '\\n', '\r': '\\r', '\f': '\\f'}


def _regex_escape(text):
    """[regex]::Escape: fewer characters than re.escape (not ']', '}' or '-')."""
    return ''.join(_DOTNET_ESCAPES.get(character, '\\' + character if character in '\\*+?|{[()^$.# ' else character)
                   for character in text)


def convert_to_agy_command_rule(command='', is_windows_shell=None):
    """Translates a Claude Bash/PowerShell rule command to an agy command(...) permission
    rule. On Windows shells or when wildcards are present, agy requires command(regex:...)."""
    if is_windows_shell is None:
        is_windows_shell = os.name == 'nt'
    cmd = ps_compat.trim(ps_compat.to_text(command))
    if not cmd:
        return None
    if is_windows_shell or '*' in cmd:
        return 'command(regex:{})'.format(_regex_escape(cmd).replace('\\ ', ' ').replace('\\*', '.*'))
    return 'command({})'.format(cmd)


def format_agy_file_target(target=''):
    path = ps_compat.trim(ps_compat.to_text(target)).replace('\\', '/')
    # Claude's absolute form: //c/a is C:/a on Windows, //home/me is /home/me.
    if os.name == 'nt':
        path = re.sub('^//([A-Za-z])/', r'\1:/', path)
    path = re.sub('^//', '/', path)
    path = re.sub(r'^\./', '', path)
    path = re.sub(r'(^|/)\*\*$', '', path)
    return path or '.'


def convert_to_agy_settings(claude_settings_path='', out_path='', is_windows_shell=None, dropped_hooks=None):
    """Translates a Claude --settings file into an agy --settings file, respecting
    Deny > Ask > Allow and keeping secrets out of reach. Returns 'out_path'.

    Uses agentMode='' ('default' mode per https://antigravity.google/docs/cli/reference.md;
    omitting it falls back to 'auto' and agy 1.5.23 rejects 'default') +
    toolPermission=request-review (honours permissions.allow/deny and auto-denies unallowed
    commands in headless mode, whereas 'strict' prompts even when an allow rule matches).
    Because agy auto-allows workspace writes unless denied, write_file(*) is added whenever
    no write allow rule exists, and sensitive paths are denied whenever only narrow relative
    write allow rules exist.

    agy has no hooks: when the source has a non-empty `hooks` section (the read-only command
    guard), it is dropped and dropped_hooks['value'] is set to True so the caller can tell
    ('dropped_hooks' is a dict that the caller gives; [ref] in the PowerShell)."""
    if is_windows_shell is None:
        is_windows_shell = os.name == 'nt'
    if dropped_hooks is None:
        dropped_hooks = {}
    dropped_hooks['value'] = False
    allow_list = []
    deny_list = []
    write_allow_targets = []

    def add_unique(rules, value):
        # A PowerShell table tells its keys apart without their case.
        if value and value.lower() not in [rule.lower() for rule in rules]:
            rules.append(value)

    def rule_match(pattern, rule):
        return re.search(pattern, rule, re.IGNORECASE)

    if claude_settings_path and os.path.isfile(claude_settings_path):
        src = ps_compat.parse_json(ps_compat.read_all_text(claude_settings_path))
        perms = runner_native.get_opt(src, 'permissions', None)
        hooks = runner_native.get_opt(src, 'hooks', None)
        if isinstance(hooks, dict) and hooks:
            dropped_hooks['value'] = True
        if ps_compat.is_true(perms):
            for rule in ps_compat.as_list(runner_native.get_opt(perms, 'allow', None)):
                text = ps_compat.to_text(rule)
                if text.lower() == 'read':
                    add_unique(allow_list, 'read_file(*)')
                    continue
                if text.lower() in ('edit', 'write'):
                    add_unique(allow_list, 'write_file(.)')
                    write_allow_targets.append('.')
                    continue
                match = rule_match(r'^Read\((.+)\)$', text)
                if match:
                    add_unique(allow_list, 'read_file({})'.format(format_agy_file_target(match.group(1))))
                    continue
                match = rule_match(r'^(Edit|Write)\((.+)\)$', text)
                if match:
                    target = format_agy_file_target(match.group(2))
                    add_unique(allow_list, 'write_file({})'.format(target))
                    write_allow_targets.append(target)
                    continue
                match = rule_match(r'^(Bash|PowerShell)\((.+)\)$', text)
                if match:
                    add_unique(allow_list, convert_to_agy_command_rule(match.group(2), is_windows_shell))
            for rule in ps_compat.as_list(runner_native.get_opt(perms, 'deny', None)):
                text = ps_compat.to_text(rule)
                if text.lower() in ('edit', 'write'):
                    # Handled below: write_file(*) is always added when no write_file(...) allow exists.
                    continue
                match = rule_match(r'^Read\((.+)\)$', text)
                if match:
                    add_unique(deny_list, 'read_file({})'.format(format_agy_file_target(match.group(1))))
                    continue
                match = rule_match(r'^(Edit|Write)\((.+)\)$', text)
                if match:
                    add_unique(deny_list, 'write_file({})'.format(format_agy_file_target(match.group(2))))
                    continue
                match = rule_match(r'^(Bash|PowerShell)\((.+)\)$', text)
                if match:
                    add_unique(deny_list, convert_to_agy_command_rule(match.group(2), is_windows_shell))

    # agy auto-allows workspace writes unless denied: always deny write_file(*) when no write
    # allow rule exists (even if Claude settings relied on dontAsk without an Edit/Write deny).
    # For narrow relative write allows (e.g. designer), deny every non-overlapping sensitive path.
    if not write_allow_targets:
        add_unique(deny_list, 'write_file(*)')
    elif not any(target in ('.', '*') or target.startswith('/') or re.search('^[A-Za-z]:/', target)
                 for target in write_allow_targets):
        sensitive_file = os.path.join(kit.PLUGIN_ROOT, 'config', 'sensitive-paths.json')
        if os.path.isfile(sensitive_file):
            sensitive_doc = ps_compat.parse_json(ps_compat.read_all_text(sensitive_file))
            for sensitive in ps_compat.as_list(runner_native.get_opt(sensitive_doc, 'paths', None)):
                target = format_agy_file_target(ps_compat.to_text(sensitive))
                if not target or target == '.':
                    continue
                lowered = target.lower()
                overlaps = any(lowered == allowed.lower() or allowed.lower().startswith(lowered + '/')
                               or lowered.startswith(allowed.lower() + '/') for allowed in write_allow_targets)
                if not overlaps:
                    add_unique(deny_list, 'write_file({})'.format(target))

    secret_files = ['{}(~/.tgma/secrets.json)'.format(tool) for tool in ('read_file', 'write_file')]
    for secret_rule in tuple(secret_files) + (
                        r'command(regex:.*secrets\.json.*)',
                        'command(regex:.*backend-key.*)',
                        'command(regex:.*backend_key.*)',
                        'command(regex:.*show-environment.*)',
                        'command(regex:.*GetEnvironmentVariable.*)',
                        r'command(regex:.*environment\.d.*)'):
        add_unique(deny_list, secret_rule)

    agy_settings = {'agentMode': '', 'toolPermission': 'request-review',
                    'permissions': {'allow': allow_list, 'deny': deny_list}}
    parent = os.path.dirname(out_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    runner_status.write_utf8_file(out_path, _json_text(agy_settings))
    return out_path


def parse_agy_usage_quota(json_text='', model=''):
    """Parses 'agy usage --json' output. Returns 'exhausted', 'reset', 'remaining' and
    'remaining_reset': 'remaining' is the lowest remaining_fraction (0 to 1) of the model's
    enabled buckets, or None when none reports one, and 'remaining_reset' the reset of that
    bucket."""
    result = {'exhausted': False, 'reset': None, 'remaining': None, 'remaining_reset': None}
    if not json_text:
        return result
    try:
        doc = ps_compat.parse_json(json_text)
    except ValueError:
        return result
    groups = runner_native.get_opt(runner_native.get_opt(runner_native.get_opt(doc, 'command', None), 'data', None), 'groups', None)
    if not ps_compat.is_true(groups):
        return result
    target_group = 'Gemini Models'
    if re.search('(?i)^claude-', model or ''):
        target_group = 'Claude and GPT models'
    for group in ps_compat.as_list(groups):
        if not ps_compat.same_text(runner_native.get_opt(group, 'name', None), target_group):
            continue
        for bucket in ps_compat.as_list(runner_native.get_opt(group, 'buckets', None)):
            fraction = runner_native.get_opt(bucket, 'remaining_fraction', None)
            reset_time = runner_native.get_opt(bucket, 'reset_time', None)
            if (not ps_compat.is_true(runner_native.get_opt(bucket, 'disabled', None)) and fraction is not None
                    and (result['remaining'] is None or float(fraction) < result['remaining'])):
                result['remaining'] = float(fraction)
                result['remaining_reset'] = _json_time(reset_time) if ps_compat.is_true(reset_time) else None
            if fraction is not None and float(fraction) <= 0:
                reset = _json_time(reset_time) if ps_compat.is_true(reset_time) else None
                if _in_future(reset):
                    result['exhausted'] = True
                    result['reset'] = reset
                    return result
    return result


def test_agy_quota(backend=None, model=''):
    work = runner_state.PROJECT_DIR or '.'
    res = runner_native.invoke_native('agy', ['usage', '--json'], work, allow_fail=True)
    if res.code == 0 and res.out:
        quota = parse_agy_usage_quota(res.out, model)
        if quota['exhausted'] and quota['reset']:
            runner_status.write_utf8_file(get_backend_quota_file(backend), _round_trip(quota['reset']))
            runner_status.write_log('Backend {}: quota exhausted, not used before {}.'.format(
                backend['name'], _local_minute(quota['reset'])))
            set_backend_exhausted(backend['name'])
            return False
    return True


def get_agent_prompt_body(agent_name=''):
    """Reads plugin/agents/<agent_name>.md without its YAML frontmatter."""
    path = os.path.join(kit.PLUGIN_ROOT, 'agents', '{}.md'.format(agent_name))
    if not os.path.isfile(path):
        raise kit.KitError('Agent definition not found: {}'.format(path))
    text = ps_compat.read_all_text(path)
    # Claude Code fills in the plugin root itself: agy gets the body as plain text.
    body = re.sub(r'(?s)^---\r?\n.*?\r?\n---\r?\n*', '', text, count=1)
    return ps_compat.trim(body).replace('${CLAUDE_PLUGIN_ROOT}', kit.PLUGIN_ROOT)


def add_shell_rules(prompt=''):
    """The shell rules every unattended agent with a shell gets (plugin/config/shell-rules.md),
    put after the prompt of its launcher."""
    path = os.path.join(kit.PLUGIN_ROOT, 'config', 'shell-rules.md')
    return '{}\n\n{}'.format(prompt, ps_compat.trim(ps_compat.read_all_text(path)))


def invoke_backend_agy(backend=None, agent_name='', prompt='', work_dir='', model='', effort='', claude_settings_path='',
                       on_line=None, add_dirs=None):
    """Runs agy headless for a role. Returns 'code', 'out', 'err', 'json', 'report',
    'is_error' and 'turns'."""
    global LAST_RUN_BACKEND
    LAST_RUN_BACKEND = _backend_name(backend)
    agy_settings = os.path.join(runner_state.STATE_DIR, '{}-{}-agy-settings.json'.format(agent_name, backend['name']))
    if claude_settings_path:
        settings_dir = os.path.dirname(claude_settings_path) or runner_state.STATE_DIR
        agy_settings = os.path.join(settings_dir, os.path.splitext(os.path.basename(claude_settings_path))[0] + '.agy.json')
    dropped_hooks = {'value': False}
    convert_to_agy_settings(claude_settings_path, agy_settings, None, dropped_hooks)
    if dropped_hooks['value']:
        runner_status.write_log(('Warning: {} on agy runs without the hooks of its settings (agy has none): '
                                 'only the allow and deny rules limit it.').format(agent_name))

    full_prompt = '{}\n\n{}'.format(get_agent_prompt_body(agent_name), prompt)
    timeout = ps_compat.to_int(backend['timeout_seconds']) if backend.get('timeout_seconds') else 600
    agy_args = ['-p', full_prompt, '--output-format', 'json', '--sandbox', '--settings', agy_settings,
                '--print-timeout', '{}s'.format(timeout)]
    for folder in ps_compat.as_list(add_dirs):
        if folder:
            agy_args += ['--add-dir', folder]
    mapped_model = get_backend_model(backend, model)
    if mapped_model and not ps_compat.has_text(['opus', 'sonnet', 'haiku'], mapped_model):
        agy_args += ['--model', mapped_model]
    # A model id that already carries an effort ('gemini-4-neon-medium') conflicts with --effort.
    if effort and not re.search(AGY_EFFORT_SUFFIX_PATTERN, mapped_model or ''):
        agy_args += ['--effort', effort]

    res = invoke_without_backend_env(
        lambda: runner_native.invoke_native('agy', agy_args, work_dir, allow_fail=True, on_line=on_line))
    json = None
    try:
        json = ps_compat.parse_json(res.out)
    except ValueError:
        pass
    report = ps_compat.to_text(runner_native.get_opt(json, 'response', ''))
    status = ps_compat.to_text(runner_native.get_opt(json, 'status', ''))
    return {
        'code': res.code,
        'out': res.out,
        'err': ps_compat.to_text(res.err),
        'json': json,
        'report': report,
        'is_error': res.code != 0 or not ps_compat.is_true(json) or not ps_compat.same_text(status, 'SUCCESS'),
        'turns': runner_native.get_opt(json, 'num_turns', '?'),
    }
