"""The data layer of the tgma tray and settings window: the actions on the runner, and the
helpers that the tray reads status.json and the open issues with. It changes nothing except
with --action.

  --project-dir  The selected project's main checkout.
  --action       pause (creates the pause flag), resume (removes it), run (starts the
                 runner's scheduled task or timer once), or interactive (resolves
                 interactiveCli and prints the command to launch --skill with optional
                 --number). Prints one JSON object: {ok, message}.
  --skill        For --action interactive: present, triage, phase, release or ambition; omitted or empty, a plain
                 session.
  --number       Optional positive integer PR or issue number.

Ported from PowerShell: the JSON keeps the values the PowerShell version printed, which
its readers expect. ConvertFrom-Json made a date of every ISO timestamp it read, so
a time copied from status.json or from gh comes out as PowerShell showed that date
('12/05/2026 09:00:00' as text). from_json, to_text and to_json below reproduce it.
"""
import kit

import argparse
import datetime
import json
import os
import re
import shutil
import subprocess
import sys

import gh_lib
import pause_flag
import project_registry
import ps_compat

ON_WINDOWS = os.name == 'nt'
ACTIONS = ('pause', 'resume', 'run', 'interactive')


# ---------------------------------------------------------------- values as PowerShell had them

_JSON_DATE = re.compile(r'([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})'
                        r'(?:\.([0-9]{1,7}))?(Z|[+-][0-9]{2}(?::?[0-9]{2})?)?')


class JsonDate:
    """The date that ConvertFrom-Json made of an ISO timestamp. 'moment' is its clock time
    without zone, 'fraction' the digits after the seconds (without the zeros at the end),
    and 'kind' what the clock time is: 'utc' (the text ended with Z), 'local' (the text had
    an offset: PowerShell moved the time to the local zone) or 'unspecified' (no zone)."""

    def __init__(self, moment, fraction, kind):
        self.moment = moment
        self.fraction = fraction
        self.kind = kind

    def __str__(self):
        # [string] of a date: month/day/year and the time, without fraction or zone.
        moment = self.moment
        return '{:02d}/{:02d}/{:04d} {:02d}:{:02d}:{:02d}'.format(
            moment.month, moment.day, moment.year, moment.hour, moment.minute, moment.second)

    def __repr__(self):
        return 'JsonDate({!r})'.format(self.json_text())

    def aware(self):
        """The moment with its zone: UTC, or the local zone for the two other kinds (.NET
        takes a time without zone for a local one)."""
        if self.kind == 'utc':
            return self.moment.replace(tzinfo=datetime.timezone.utc)
        return self.moment.astimezone()

    def json_text(self):
        """As ConvertTo-Json writes it back: the zone follows the kind."""
        moment = self.moment
        text = '{:04d}-{:02d}-{:02d}T{:02d}:{:02d}:{:02d}'.format(
            moment.year, moment.month, moment.day, moment.hour, moment.minute, moment.second)
        if self.fraction:
            text += '.' + self.fraction
        if self.kind == 'utc':
            return text + 'Z'
        if self.kind == 'local':
            offset = self.aware().strftime('%z')
            return text + offset[:3] + ':' + offset[3:5]
        return text


def _json_date(text):
    """The JsonDate of a JSON text, or None when ConvertFrom-Json left the text alone."""
    match = _JSON_DATE.fullmatch(text) if text.isascii() else None
    if not match:
        return None
    try:
        moment = datetime.datetime(*[int(part) for part in match.groups()[:6]])
        fraction = (match.group(7) or '').rstrip('0')
        offset = match.group(8)
        if not offset:
            return JsonDate(moment, fraction, 'unspecified')
        if offset == 'Z':
            return JsonDate(moment, fraction, 'utc')
        digits = offset[1:].replace(':', '')
        shift = datetime.timedelta(hours=int(digits[:2]), minutes=int(digits[2:] or 0))
        zone = datetime.timezone(-shift if offset[0] == '-' else shift)
        return JsonDate(moment.replace(tzinfo=zone).astimezone().replace(tzinfo=None), fraction, 'local')
    except (ValueError, OverflowError, OSError):
        return None


def _with_dates(value):
    if isinstance(value, str):
        return _json_date(value) or value
    if isinstance(value, list):
        return [_with_dates(item) for item in value]
    if isinstance(value, dict):
        return {key: _with_dates(item) for key, item in value.items()}
    return value


def from_json(text):
    """A JSON text as ConvertFrom-Json read it: ps_compat.parse_json, and every text that
    is an ISO timestamp with seconds becomes a JsonDate. ValueError for a text that is not
    JSON."""
    return _with_dates(ps_compat.parse_json(text))


def to_text(value):
    """[string]$value for a value read by from_json."""
    if isinstance(value, JsonDate):
        return str(value)
    if isinstance(value, float):
        text = repr(value)
        if text.endswith('.0'):
            return text[:-2]
        return text.upper()
    if isinstance(value, (list, tuple)):
        return ' '.join(to_text(item) for item in value)
    if isinstance(value, dict):
        return '@{' + '; '.join('{}={}'.format(key, to_text(item)) for key, item in value.items()) + '}'
    return ps_compat.to_text(value)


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
    text = json.dumps(text, ensure_ascii=False)
    for char in '\u0085  ':
        text = text.replace(char, '\\u{:04x}'.format(ord(char)))
    return text


def to_json(value, depth=2, _level=0):
    """ConvertTo-Json -Depth depth -Compress: one line, characters kept as they are, a date
    written back with its zone, and what lies deeper than 'depth' written as its text."""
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
    if isinstance(value, JsonDate):
        return _json_string(value.json_text())
    if _level > depth:
        return _json_string(to_text(value))
    if isinstance(value, dict):
        return '{' + ','.join(_json_string(str(key)) + ':' + to_json(item, depth, _level + 1)
                              for key, item in value.items()) + '}'
    return '[' + ','.join(to_json(item, depth, _level + 1) for item in value) + ']'


class Table(dict):
    """A PowerShell hashtable: a text key is found whatever its case, and keeps the
    spelling it was first set with. (PowerShell lists the keys in no fixed order; here
    they come in the order they were set.)"""

    def _key(self, key):
        if dict.__contains__(self, key) or not isinstance(key, str):
            return key
        lowered = key.lower()
        for known in dict.keys(self):
            if isinstance(known, str) and known.lower() == lowered:
                return known
        return key

    def __contains__(self, key):
        return dict.__contains__(self, self._key(key))

    def __getitem__(self, key):
        return dict.__getitem__(self, self._key(key))

    def __setitem__(self, key, value):
        dict.__setitem__(self, self._key(key), value)

    def get(self, key, default=None):
        return dict.get(self, self._key(key), default)


def _true(value):
    """Whether PowerShell takes the value for true."""
    return ps_compat.is_true(value)


def as_array(value):
    """@($value): an array stays, and anything else is one element, null too."""
    return list(value) if isinstance(value, (list, tuple)) else [value]


def _member(data, name):
    """$data.name."""
    return ps_compat.get_property(data, name)


def equals(value, text):
    """$value -eq 'text' for a text: the case is ignored, and only a text is equal."""
    return isinstance(value, str) and value.lower() == text.lower()


def _first(values, default=None):
    for value in values:
        return value
    return default


def utf16_length(text):
    """text.Length: .NET counts UTF-16 units."""
    return len(ps_compat.utf16(text))


def utf16_cut(text, count):
    """text.Substring(0, count), counted in UTF-16 units. Half a character that the cut
    leaves is replaced."""
    units = ps_compat.utf16(text)
    if units is text:
        return text[:count]
    data = b''.join(ord(unit).to_bytes(2, 'little') for unit in units[:count])
    return data.decode('utf-16-le', errors='replace')


_ISO_TIME = re.compile(r'(\d{4})-(\d{1,2})-(\d{1,2})(?:[T ]\s*(\d{1,2}):(\d{2})(?::(\d{2})(?:[.,](\d+))?)?)?'
                       r'\s*(Z|[+-]\d{1,2}(?::?\d{2})?)?', re.IGNORECASE)
_US_TIME = re.compile(r'(\d{1,2})/(\d{1,2})/(\d{4})(?:\s+(\d{1,2}):(\d{2})(?::(\d{2})(?:[.,](\d+))?)?)?'
                      r'\s*(Z|[+-]\d{1,2}(?::?\d{2})?)?', re.IGNORECASE)


def parse_time(text, universal=False):
    """[DateTimeOffset]::Parse(text, InvariantCulture) for the forms the kit writes: an ISO
    timestamp, or month/day/year and a time (a date as PowerShell shows it). Returns an
    aware datetime that keeps the offset of the text, or None. A text without zone is a
    local time, or UTC with universal=True (DateTimeStyles.AssumeUniversal)."""
    text = ps_compat.trim(to_text(text))
    match = _ISO_TIME.fullmatch(text)
    if match:
        year, month, day = match.group(1, 2, 3)
    else:
        match = _US_TIME.fullmatch(text)
        if not match:
            return None
        month, day, year = match.group(1, 2, 3)
    hour, minute, second, fraction, offset = match.group(4, 5, 6, 7, 8)
    try:
        moment = datetime.datetime(int(year), int(month), int(day), int(hour or 0), int(minute or 0),
                                   int(second or 0), int(((fraction or '') + '000000')[:6]))
        if not offset:
            return moment.replace(tzinfo=datetime.timezone.utc) if universal else moment.astimezone()
        if offset in ('Z', 'z'):
            return moment.replace(tzinfo=datetime.timezone.utc)
        digits = offset[1:].replace(':', '')
        if len(digits) in (1, 3):
            digits = '0' + digits
        shift = datetime.timedelta(hours=int(digits[:2]), minutes=int(digits[2:] or 0))
        return moment.replace(tzinfo=datetime.timezone(-shift if offset[0] == '-' else shift))
    except (ValueError, OverflowError, OSError):
        return None


def round_trip(moment, fraction=None):
    """An aware moment in the round-trip form of .NET ('o') with its offset:
    '2026-12-10T19:48:00.0000000+01:00'. 'fraction' gives the digits after the seconds when
    the moment has more than Python keeps."""
    offset = moment.strftime('%z')
    if fraction is None:
        fraction = '{:06d}'.format(moment.microsecond)
    return '{:04d}-{:02d}-{:02d}T{:02d}:{:02d}:{:02d}.{}{}:{}'.format(
        moment.year, moment.month, moment.day, moment.hour, moment.minute, moment.second,
        (fraction + '0000000')[:7], offset[:3], offset[3:5])


def date_time_offset(value):
    """([DateTimeOffset]$value).ToString('o') for a value read by from_json: a date keeps
    its clock time and takes the offset of its kind, a text is parsed. ValueError for
    anything else."""
    if isinstance(value, JsonDate):
        return round_trip(value.aware(), value.fraction)
    moment = parse_time(value) if isinstance(value, str) else None
    if moment is None:
        raise ValueError('Cannot convert value "{}" to type "System.DateTimeOffset".'.format(to_text(value)))
    return round_trip(moment)


def local_minute(moment):
    """yyyy-MM-dd HH:mm in local time."""
    return moment.astimezone().strftime('%Y-%m-%d %H:%M')


# ---------------------------------------------------------------- files

def read_shared_text(path):
    return ps_compat.read_all_text(path)


def read_status(dir):
    path = kit.project_path(dir, 'state', 'status.json')
    try:
        if not os.path.isfile(path):
            return None
        return from_json(read_shared_text(path))
    except Exception:
        return None


def get_prop(object, name, default=None):
    if not isinstance(object, dict):
        return default
    value = ps_compat.get_member(object, name)
    return default if value is None else value


def get_opt(object, name, default=None):
    return get_prop(object, name, default)


def read_project_config(dir):
    path = kit.config_path(dir)
    if not os.path.isfile(path):
        return None
    try:
        return from_json(read_shared_text(path))
    except Exception as error:
        raise kit.KitError('Could not read .tgma/config.json: {}'.format(error))


# ---------------------------------------------------------------- interactive command

def find_cli_executable(name):
    return shutil.which(name)


def is_rooted(path):
    """[IO.Path]::IsPathRooted."""
    if ON_WINDOWS:
        return path[:1] in ('\\', '/') or path[1:2] == ':'
    return path.startswith('/')


def resolve_interactive_plugin_dir(dir, path):
    if is_rooted(path):
        return path
    return os.path.abspath(os.path.join(dir, path))


def get_agy_interactive_quota(exe, dir, timeout_ms=10000):
    """The agy quota of its default model group (Gemini), from 'agy usage --json': a local
    call that runs no model turn. Returns {exhausted, reset}; unknown (agy fails, times out
    or prints something else) counts as not exhausted."""
    result = {'exhausted': False, 'reset': None}
    try:
        done = kit.run([exe, 'usage', '--json'], cwd=dir, timeout=timeout_ms / 1000)
        if done.code != 0:
            return result
        doc = from_json(done.out)
        now = kit.utc_now()
        for group in as_array(_member(_member(_member(doc, 'command'), 'data'), 'groups')):
            if to_text(_member(group, 'name')).lower() != 'gemini models':
                continue
            for bucket in as_array(_member(group, 'buckets')):
                fraction = _member(bucket, 'remaining_fraction')
                if _true(_member(bucket, 'disabled')) or fraction is None or to_double(fraction) > 0:
                    continue
                reset_time = _member(bucket, 'reset_time')
                reset = parse_time(reset_time, universal=True) if _true(reset_time) else None
                if reset is not None and reset > now:
                    if not result['exhausted'] or reset > result['reset']:
                        result['reset'] = reset
                    result['exhausted'] = True
    except Exception:
        pass
    return result


def to_double(value):
    """[double]$value."""
    if value is None:
        return 0.0
    if isinstance(value, (bool, int, float)):
        return float(value)
    if isinstance(value, str):
        text = ps_compat.trim(value)
        return float(text) if text else 0.0
    raise ValueError('Cannot convert value "{}" to type "System.Double".'.format(to_text(value)))


def get_claude_quota_reset(dir):
    """The Claude subscription reset the runners saved (quota-reset.txt of the registered
    projects and of dir), ignoring one older than the last successful Claude run; nothing
    when Claude has quota as far as tgma knows."""
    last_ok = None
    ok_file = os.path.join(os.path.dirname(project_registry.get_tgma_registry_path()), 'claude-last-ok.txt')
    try:
        if os.path.isfile(ok_file):
            last_ok = parse_time(ps_compat.trim(ps_compat.read_all_text(ok_file)))
    except Exception:
        pass
    latest = None
    now = kit.utc_now()
    for project in ps_compat.unique([dir] + list(project_registry.read_tgma_registry())):
        file = kit.project_path(project, 'state', 'quota-reset.txt')
        try:
            if not os.path.isfile(file):
                continue
            written = datetime.datetime.fromtimestamp(os.stat(file).st_mtime, datetime.timezone.utc)
            if last_ok is not None and last_ok > written + datetime.timedelta(seconds=2):
                continue
            reset = parse_time(ps_compat.trim(ps_compat.read_all_text(file)))
            if reset is not None and reset > now:
                if latest is None or reset > latest:
                    latest = reset
        except Exception:
            pass
    return latest


def format_quota_reset(reset):
    return local_minute(reset)


def _positive_number(text):
    """The number of a text made of ASCII digits only, when it is a positive 32-bit integer;
    else None. Anything else (a sign, a space, a second line) is refused: the number ends up
    on a command line."""
    if not re.match(r'\A[0-9]+\Z', text):
        return None
    number = int(text)
    if number <= 0 or number > 2147483647:
        return None
    return number


# The skills a session can start with, and what follows the slash. 'ambition' has no skill of its
# own: the decide skill discusses it and opens the PR (.tgma/config.json is tracked).
INTERACTIVE_PROMPTS = {
    '': '', 'present': 'present', 'pr-review': 'pr-review', 'triage': 'triage', 'decide': 'decide', 'tech': 'tech',
    'phase': 'phase', 'release': 'release',
    'ambition': 'decide Discuss changing the designer ambition (the ambition key of .tgma/config.json: '
                'essential, beneficial or optional) with me, then open the PR that sets it.',
}


def resolve_interactive_command(dir, skill_name, item_number=''):
    """Resolves interactiveCli from <dir>/.tgma/config.json (auto -> claude, or agy when
    claude is missing or out of quota; explicit agy or claude) and builds an argv command (exe + args array) for
    a skill of INTERACTIVE_PROMPTS, or with no skill at all."""
    clean_skill = ps_compat.trim(to_text(skill_name)).lower()
    # An empty skill opens a plain session (the tray's Chat with Claude).
    if clean_skill not in INTERACTIVE_PROMPTS:
        return {'ok': False, 'message': "Unknown interactive skill '{}': expected {} or none.".format(
            skill_name, ', '.join(name for name in INTERACTIVE_PROMPTS if name))}
    prompt_text = INTERACTIVE_PROMPTS[clean_skill]
    clean_number = None
    if item_number is not None and item_number != '':
        clean_number = _positive_number(item_number)
        if clean_number is None:
            return {'ok': False, 'message': "Invalid item number '{}': expected a positive integer.".format(item_number)}
    try:
        config = read_project_config(dir)
    except Exception as error:
        return {'ok': False, 'message': str(error)}
    configured = ps_compat.trim(to_text(get_opt(config, 'interactiveCli', 'auto'))).lower()
    if configured not in ('auto', 'agy', 'claude'):
        return {'ok': False, 'message': "Invalid interactiveCli '{}' in .tgma/config.json (expected auto, agy or claude).".format(configured)}

    # auto prefers claude: agy is for images, and for sessions only when claude is missing
    # or out of quota (the reset files the runners keep, checked without any model turn).
    note = ''
    if configured == 'auto':
        claude_exe = find_cli_executable('claude')
        agy_exe = find_cli_executable('agy')
        if not claude_exe and not agy_exe:
            return {'ok': False, 'message': "Neither 'agy' nor 'claude' was found on PATH. Install one or set interactiveCli in .tgma/config.json."}
        claude_reset = get_claude_quota_reset(dir) if claude_exe else None
        if claude_exe and (not claude_reset or not agy_exe):
            cli, exe = 'claude', claude_exe
            if claude_reset:
                note = ' (claude is out of quota until {})'.format(format_quota_reset(claude_reset))
        else:
            cli, exe = 'agy', agy_exe
            if claude_reset:
                agy_quota = get_agy_interactive_quota(agy_exe, dir)
                if agy_quota['exhausted']:
                    return {'ok': False, 'message': 'No quota left: claude until {}, agy until {}.'.format(
                        format_quota_reset(claude_reset), format_quota_reset(agy_quota['reset']))}
                note = ' (claude is out of quota until {})'.format(format_quota_reset(claude_reset))
    else:
        exe = find_cli_executable(configured)
        if not exe:
            return {'ok': False, 'message': "Configured interactiveCli '{}' was not found on PATH.".format(configured)}
        cli = configured
        # An explicit agy stays on agy, with a note when it is out of quota.
        if cli == 'agy':
            agy_quota = get_agy_interactive_quota(exe, dir)
            if agy_quota['exhausted']:
                note = ' (agy is out of quota until {})'.format(format_quota_reset(agy_quota['reset']))

    cli_args = []
    if cli == 'agy':
        if clean_skill:
            prompt = '/' + prompt_text
            if clean_number is not None:
                prompt = '{} {}'.format(prompt, clean_number)
            cli_args.append('-i')
            cli_args.append(prompt)
    else:
        plugin_dir = ps_compat.trim(to_text(get_opt(config, 'pluginDir', '')))
        if plugin_dir:
            cli_args.append('--plugin-dir')
            cli_args.append(resolve_interactive_plugin_dir(dir, plugin_dir))
        if clean_skill:
            prompt = '/tgma:' + prompt_text
            if clean_number is not None:
                prompt = '{} {}'.format(prompt, clean_number)
            cli_args.append(prompt)

    return {
        'ok': True,
        'cli': cli,
        'exe': exe,
        'args': cli_args,
        'cwd': dir,
        'message': 'Launching {} with {}{}.'.format(clean_skill or 'a session', cli, note),
    }


# ---------------------------------------------------------------- projects and agents

_REMOTE = re.compile(
    r'^(?:(?:https?|ssh|git)://(?:[^/@]+@)?|[\w.-]+@)(?P<host>[\w-]+(?:\.[\w-]+)+)(?::\d+)?[:/]+'
    r'(?P<owner>[\w.-]+)/(?P<repo>[\w.-]+?)(?:\.git)?/?$', re.IGNORECASE)


def convert_to_web_url(remote):
    """Web address of the repository behind a remote, or '' when it is not one."""
    match = _REMOTE.search(ps_compat.trim(to_text(remote)))
    if not match:
        return ''
    host_name = re.sub(r'^ssh\.github\.com$', 'github.com', match.group('host'), flags=re.IGNORECASE)
    return 'https://{}/{}/{}'.format(host_name, match.group('owner'), match.group('repo'))


def get_web_url(dir):
    """Web address of the repository behind the "origin" remote, or ''."""
    try:
        done = kit.run(['git', '-C', dir, 'remote', 'get-url', 'origin'])
        if done.code != 0:
            return ''
        return convert_to_web_url(_first(ps_compat.output_lines(done.out), ''))
    except Exception:
        return ''


def _windows_process_alive(id):
    import ctypes
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    # PROCESS_QUERY_LIMITED_INFORMATION. A process of another user that refuses it exists.
    handle = kernel32.OpenProcess(0x1000, 0, id)
    if not handle:
        return ctypes.get_last_error() == 5
    try:
        code = ctypes.c_uint32()
        # STILL_ACTIVE.
        return bool(kernel32.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259
    finally:
        kernel32.CloseHandle(handle)


def process_exists(id):
    """Whether a process has this id, as Get-Process -Id tells."""
    if id <= 0:
        return False
    if ON_WINDOWS:
        return _windows_process_alive(id)
    try:
        os.kill(id, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except (OverflowError, OSError):
        return False
    return True


def test_process_alive(id):
    if not _true(id):
        return False
    return process_exists(ps_compat.to_int(id))


def get_runner_state(info, status):
    """running, idle, paused, quota wait, not registered or folder missing. 'info' is a
    dict of project_registry.get_project_info (exists, registered, paused)."""
    if not _true(info.get('exists')):
        return 'folder missing'
    if not _true(info.get('registered')):
        return 'not registered'
    if _true(info.get('paused')):
        return 'paused'
    agents = []
    implementer = None
    if _true(status) and isinstance(get_prop(status, 'agents'), dict):
        agents = list(get_prop(status, 'agents').values())
        implementer = get_prop(get_prop(status, 'agents'), 'implementer')
    # A lane's entry has its own pid (docs/runner.md#ticket-lanes).
    working = [agent for agent in agents
               if equals(_member(agent, 'state'), 'working') and test_process_alive(get_prop(agent, 'pid'))]
    if working:
        return 'running'
    if _true(status) and test_process_alive(get_prop(status, 'runnerPid')):
        if [agent for agent in agents if equals(_member(agent, 'state'), 'working') and not _true(get_prop(agent, 'pid'))]:
            return 'running'
        if (_true(implementer) and equals(_member(implementer, 'state'), 'paused')
                and re.search('quota', to_text(_member(implementer, 'activity')), re.IGNORECASE)):
            return 'quota wait'
    return 'idle'


QUEUE_RANKS = {'next': 1, 'queued': 2, 'waiting': 3, 'idle': 4, 'unknown': 5}


def get_queue_by_role(status):
    """The best queue entry of each role, as a Table: role -> {state, reason, order, step,
    rank}."""
    by_role = Table()
    if not _true(status) or get_prop(status, 'queue') is None:
        return by_role
    for entry in as_array(_member(status, 'queue')):
        if not _true(entry):
            continue
        step = to_text(get_prop(entry, 'step', ''))
        role = to_text(get_prop(entry, 'agent', ''))
        if not role:
            lowered = step.lower()
            if lowered == 'merge':
                role = 'merge'
            elif lowered == 'security':
                role = 'security'
            elif lowered in ('designer-propose', 'designer-ux'):
                role = 'designer'
            elif lowered in ('iteration', 'bug', 'ticket'):
                role = 'implementer'
            else:
                continue
        q_state = to_text(get_prop(entry, 'state', ''))
        rank = QUEUE_RANKS.get(q_state.lower(), 6)
        order = 9999
        raw_order = get_prop(entry, 'order')
        if raw_order is not None:
            order = ps_compat.to_int(raw_order)
        take = False
        if role not in by_role:
            take = True
        else:
            prev = by_role[role]
            if rank < prev['rank'] or (rank == prev['rank'] and order < prev['order']):
                take = True
        if take:
            by_role[role] = {'state': q_state, 'reason': to_text(get_prop(entry, 'reason', '')),
                             'order': order, 'step': step, 'rank': rank}
    return by_role


# ---------------------------------------------------------------- GitHub

def get_open_issues(project_dir='.'):
    """The open issues, without pull requests, as the REST API gives them (with their author
    association): what the tray reads. Raises on failure."""
    return [issue for issue in gh_lib.read_list(
                ['api', '--paginate', 'repos/{owner}/{repo}/issues?state=open&per_page=100', '--jq', '@json'],
                project_dir, from_json)
            if _true(issue) and get_prop(issue, 'pull_request') is None]


# ---------------------------------------------------------------- actions

def kit_script_command(name, project_dir, *switches):
    """The command of a kit script that takes the project folder: <name>.py (its dashes as
    underscores) with the interpreter of this process. A switch is written as on its command
    line, without the dashes ('ignore-user-activity')."""
    return kit.script_command(name.replace('-', '_'), '--project-dir', project_dir,
                              *['--' + switch for switch in switches])


def start_runner_command(project_dir):
    """The command that starts the runner once, for a project without a scheduled task or
    timer: the runner's entry script (start_runner.py)."""
    return kit_script_command('start-runner', project_dir, 'ignore-user-activity')


def start_scheduled_runner(project_dir):
    """Starts the runner's scheduled task (Windows) or the service of its timer (systemd)
    once. Returns '' when it started, else what the scheduler answered."""
    name = project_registry.get_runner_schedule_name(project_dir)
    if ON_WINDOWS:
        # The name is a wildcard pattern: a folder such as game[1] must still match.
        # Windows PowerShell 5.1 is part of Windows: this system call needs nothing installed.
        done = kit.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command',
                        "$ErrorActionPreference = 'Stop'; Start-ScheduledTask -TaskName "
                        '([WildcardPattern]::Escape($env:TGMA_TASK_NAME))'],
                       env=dict(os.environ, TGMA_TASK_NAME=name))
        return '' if done.code == 0 else (done.err + done.out).strip() or 'Start-ScheduledTask failed.'
    unit = re.sub(r'\.timer$', '.service', name, flags=re.IGNORECASE)
    done = kit.run(['systemctl', '--user', 'start', '--no-block', unit])
    if done.code != 0:
        return 'systemctl failed: {}'.format((done.out + done.err).strip())
    return ''


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


def invoke_dashboard_action(name, project_dir='.', skill='', number=''):
    """The runner actions of the tray and the window: pause, resume, run now, and interactive
    CLI command resolution. Returns {ok, message} (and the command for interactive)."""
    name = name.lower()
    if name == 'interactive':
        return resolve_interactive_command(project_dir, skill, number)
    flag = kit.project_path(project_dir, 'state', 'pause')
    if name == 'pause':
        os.makedirs(os.path.dirname(flag), exist_ok=True)
        # The human's pause is indefinite: an empty flag. An expired one is replaced.
        if not pause_flag.test_pause_flag(flag):
            with open(flag, 'w', encoding='utf-8', newline=''):
                pass
        return {'ok': True, 'message': 'Paused.'}
    if name == 'resume':
        _remove(flag)
        return {'ok': True, 'message': 'Resumed.'}
    # Never a second runner: runnerPid of status.json says whether one lives.
    status = read_status(project_dir)
    quota_file = kit.project_path(project_dir, 'state', 'quota-reset.txt')
    if _true(status) and test_process_alive(get_prop(status, 'runnerPid')):
        # A runner asleep for the Claude quota wakes on its next tick once the reset is gone.
        alive = {'exists': True, 'registered': True, 'paused': False}
        if get_runner_state(alive, status) == 'quota wait':
            _remove(quota_file)
            return {'ok': True, 'message': 'Quota wait cleared: the runner will resume shortly.'}
        return {'ok': False, 'message': 'The runner is already running.'}
    # No runner: a stale Claude reset would stop the new one at once.
    _remove(quota_file)
    schedule = project_registry.get_runner_schedule(project_dir)
    if not schedule['registered']:
        # No scheduled task or timer: start the runner script itself (it also checks its lock).
        done = kit.run(start_runner_command(project_dir))
        return {'ok': True, 'message': 'Runner started once. {}'.format((done.out + done.err).strip()).strip()}
    problem = start_scheduled_runner(project_dir)
    if problem:
        return {'ok': False, 'message': problem}
    return {'ok': True, 'message': 'Runner started once.'}


# ---------------------------------------------------------------- command

def resolve_project_dir(project_dir):
    """The project folder as the registry writes it. FileNotFoundError when it is missing."""
    return project_registry.convert_to_registry_path(ps_compat.resolve_path(project_dir))


def dashboard_data(project_dir, action, skill='', number=''):
    """The line that the command prints: the outcome of the action."""
    project_dir = resolve_project_dir(project_dir)
    try:
        outcome = invoke_dashboard_action(action, project_dir, skill, number)
    except (Exception, subprocess.TimeoutExpired) as error:
        outcome = {'ok': False, 'message': str(error)}
    return to_json(outcome, 4)


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description='The runner actions of the tgma tray and settings window.')
    parser.add_argument('--project-dir', required=True)
    parser.add_argument('--action', required=True, choices=ACTIONS)
    parser.add_argument('--skill', default='')
    parser.add_argument('--number', default='')
    options = parser.parse_args(argv)
    try:
        print(dashboard_data(options.project_dir, options.action, options.skill, options.number))
    except Exception as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
