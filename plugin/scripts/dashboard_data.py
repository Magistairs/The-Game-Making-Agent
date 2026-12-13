"""The data layer of the tgma dashboard: prints, as one JSON document, what its tabs show.
The dashboard window only draws it.

Reads the per-user registry of projects, and for the selected project its status.json,
runner.log, pause flag and, through gh, its open PRs and tickets. It changes nothing,
except with --action (the buttons of the window).

The document has: generatedAt, selected (path), projects (one per registered project:
name, path, state, lastRun, lastOutcome, next, paused, pauseText, registered), agents
(role, state, activity, since, ticket, ticketUrl, phase, turns, maxTurns, elapsedSeconds,
lastTool, lastRun, lastRunAt, lastRunLog (full path of the newest raw .json log),
lastRunText, lastRunTip, scheduleText ('Will run in 6 PRs', 'Due (next)'...)), log (the
last 200 lines of runner.log), github (ok, error), prs, tickets, present (the cards of the
Present tab, oldest first: number, title, url, head, ticket, ticketUrl, type, lane,
laneReason (why the auto lane did not merge it), ci (state, tgmaTest, failed), mergeable,
reviewer (verdict, remarks, current), presentation, sensitive), triage (the cards of the
Triage tab: the tickets of triage_rule.get_to_triage, with
author, trusted, type, priority, lane, laneReason, bodyHead, bodyMore, body, dependsOn
(open ones) and toSplit) and yourTurn (blocked: the count, null without GitHub data).

A project state is: running, idle, paused, quota wait, not registered or folder missing.

  --project-dir  The selected project's main checkout.
  --no-github    Skip the gh calls (prs, tickets and yourTurn are null): a light refresh.
  --action       pause (creates the pause flag), resume (removes it), run (starts the
                 runner's scheduled task or timer once), set-ready (moves ticket --number to
                 status:ready), or interactive (resolves interactiveCli and prints the
                 command to launch --skill present|triage|new with optional --number).
                 Prints JSON instead of the data.
  --skill        For --action interactive: present, triage or new.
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
import math
import os
import re
import shutil
import subprocess
import sys

import auto_lane_filter
import gh_lib
import pause_flag
import pr_issue
import project_registry
import ps_compat
import request_agent
import runner_merge
import runner_status
import scheduler
import triage_rule

ON_WINDOWS = os.name == 'nt'
LOG_LINES = 200
ACTIONS = ('pause', 'resume', 'run', 'interactive', 'set-ready')
TRUSTED_ASSOCIATIONS = ('owner', 'member', 'collaborator')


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


def _table(values):
    """The Table of a mapping (None gives an empty one)."""
    if isinstance(values, Table):
        return values
    table = Table()
    for key, value in (values or {}).items():
        table[key] = value
    return table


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


def is_in(value, texts):
    """$value -in @(texts), or @(texts) -contains $value."""
    return any(equals(value, text) for text in texts)


def _contains(values, text):
    """$values -contains 'text'."""
    return any(equals(value, text) for value in values)


def _starts(text, prefix):
    """$text -like 'prefix*'."""
    return text.lower().startswith(prefix.lower())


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


def _sort_text(text):
    """The key of a text for Sort-Object: the culture's order, case ignored."""
    return ps_compat.sort_key(text)[:2]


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


def get_stored_presentation(ticket, head, project_dir='.'):
    """The presentation the runner stored for a ticket, if it describes this head: summary
    (lines), gauges (name -> value, reason) and sensitive (path, change). None when it is
    missing, malformed or about another head: the Present tab then says "no summary"."""
    if ticket is None:
        return None
    path = kit.project_path(project_dir, 'state', 'presentations', 'issue-{}.json'.format(to_text(ticket)))
    try:
        if not os.path.isfile(path):
            return None
        doc = from_json(read_shared_text(path))
        if _true(_member(doc, 'missing')) or not head or to_text(_member(doc, 'head')).lower() != head.lower():
            return None
        return {'summary': as_array(_member(doc, 'summary')), 'gauges': _member(doc, 'gauges'),
                'sensitive': as_array(_member(doc, 'sensitive'))}
    except Exception:
        return None


def get_stored_verdict(ticket, head, project_dir='.'):
    """The reviewer verdict the runner stored for a ticket: verdict (or ''), remarks, and
    whether it is about this head. Text from the file is data to show."""
    result = {'verdict': '', 'remarks': [], 'current': True}
    if ticket is None:
        return result
    path = kit.project_path(project_dir, 'state', 'reviews', 'issue-{}.json'.format(to_text(ticket)))
    try:
        if not os.path.isfile(path):
            return result
        doc = from_json(read_shared_text(path))
        if not _true(_member(doc, 'verdict')):
            return result
        result['verdict'] = to_text(_member(doc, 'verdict'))
        result['remarks'] = [to_text(remark) for remark in as_array(_member(doc, 'remarks')) if _true(remark)]
        result['current'] = (not _true(_member(doc, 'head'))) or to_text(_member(doc, 'head')).lower() == head.lower()
    except Exception:
        pass
    return result


def _check_name(check):
    return to_text(_member(check, 'name')) + to_text(_member(check, 'context'))


def _check_pending(check):
    status = to_text(_member(check, 'status'))
    return (bool(status) and status.lower() != 'completed') or to_text(_member(check, 'state')).lower() == 'pending'


def get_ci_summary(checks):
    """CI of a PR: state (failed, pending, green), the tgma/test status and the checks that
    failed."""
    checks = [check for check in as_array(checks) if _true(check)]
    failed_names = [
        _check_name(check) for check in checks
        if to_text(_member(check, 'conclusion')).lower() in ('failure', 'error', 'timed_out', 'cancelled', 'action_required')
        or to_text(_member(check, 'state')).lower() in ('failure', 'error')]
    state = 'green'
    if failed_names:
        state = 'failed'
    elif [check for check in checks if _check_pending(check)]:
        state = 'pending'
    tgma = 'none'
    own = [check for check in checks if kit.is_check(_check_name(check), 'test')][:1]
    if own:
        # As the PowerShell version answered: never 'pending' (its pending test of this one check
        # reads a variable that is not set there, so a tgma/test still running reads green).
        tgma = 'failed' if _contains(failed_names, _check_name(own[0])) else 'green'
    return {'state': state, 'tgmaTest': tgma, 'failed': failed_names}


_NOT_MERGED = re.compile(ps_compat.regex(r'PR #(\d+): not merged automatically: (.+?)\.?\s*$'), re.IGNORECASE)


def get_not_merged_reasons(project_dir='.'):
    """Why the auto lane did not merge a PR: the last "PR #n: not merged automatically:
    <reason>" line of runner.log, by PR number."""
    reasons = {}
    path = kit.project_path(project_dir, 'state', 'runner.log')
    try:
        if not os.path.isfile(path):
            return reasons
        for line in re.split('\r?\n', read_shared_text(path)):
            match = _NOT_MERGED.search(line)
            if match:
                reasons[ps_compat.to_int(match.group(1))] = match.group(2)
    except Exception:
        pass
    return reasons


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


def resolve_interactive_command(dir, skill_name, item_number=''):
    """Resolves interactiveCli from <dir>/.tgma/config.json (auto -> claude, or agy when
    claude is missing or out of quota; explicit agy or claude) and builds an argv command (exe + args array) for
    present/triage."""
    clean_skill = ps_compat.trim(to_text(skill_name)).lower()
    # 'new' opens a session with no skill (the tray's New Claude session).
    if clean_skill not in ('present', 'triage', 'new'):
        return {'ok': False, 'message': "Unknown interactive skill '{}': expected present, triage or new.".format(skill_name)}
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
        if clean_skill != 'new':
            prompt = '/' + clean_skill
            if clean_number is not None:
                prompt = '{} {}'.format(prompt, clean_number)
            cli_args.append('-i')
            cli_args.append(prompt)
    else:
        plugin_dir = ps_compat.trim(to_text(get_opt(config, 'pluginDir', '')))
        if plugin_dir:
            cli_args.append('--plugin-dir')
            cli_args.append(resolve_interactive_plugin_dir(dir, plugin_dir))
        if clean_skill != 'new':
            prompt = '/tgma:' + clean_skill
            if clean_number is not None:
                prompt = '{} {}'.format(prompt, clean_number)
            cli_args.append(prompt)

    return {
        'ok': True,
        'cli': cli,
        'exe': exe,
        'args': cli_args,
        'cwd': dir,
        'message': 'Launching {} with {}{}.'.format(clean_skill, cli, note),
    }


# ---------------------------------------------------------------- projects and agents

_REMOTE = re.compile(ps_compat.regex(
    r'^(?:(?:https?|ssh|git)://(?:[^/@]+@)?|[\w.-]+@)(?P<host>[\w-]+(?:\.[\w-]+)+)(?::\d+)?[:/]+'
    r'(?P<owner>[\w.-]+)/(?P<repo>[\w.-]+?)(?:\.git)?/?$'), re.IGNORECASE)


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


def format_time(value):
    """A moment of the registry (an aware or local datetime) as yyyy-MM-dd HH:mm."""
    if not value:
        return ''
    return local_minute(value) if value.tzinfo is not None else value.strftime('%Y-%m-%d %H:%M')


def get_project_row(dir):
    info = project_registry.get_project_info(dir)
    state = get_runner_state(info, read_status(dir))
    next = ''
    if info['next'] and info['active']:
        next = format_time(info['next'])
    return {
        'name': info['name'],
        'path': info['path'],
        'state': state,
        'lastRun': to_text(info['last_run']),
        'lastOutcome': to_text(info['last_outcome']),
        'next': next,
        'paused': bool(info['paused']),
        'pauseText': to_text(info['pause_text']),
        'registered': bool(info['registered']),
    }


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
            elif lowered == 'designer-propose':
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


def get_agent_sort_rank(state, queue_state):
    state = state.lower()
    queue_state = queue_state.lower()
    if state == 'working':
        return 0
    if state == 'stopped':
        return 1
    return {'next': 2, 'queued': 3, 'waiting': 4, 'idle': 5, 'unknown': 6}.get(queue_state, 7)


def _filter_regex(pattern):
    """A -Filter of Get-ChildItem: '*' is any text and '?' any character."""
    return ''.join('.*' if char == '*' else '.' if char == '?' else re.escape(char) for char in pattern)


def find_agent_log(dir, role):
    """The newest raw .json log of a role in .tgma/state/logs/ (full path), '' if none. The
    implementer's logs are named <time>-issue-<n>; the others <time>-<role>[-...]."""
    if role.lower() == 'merge':
        runner_log = kit.project_path(dir, 'state', 'runner.log')
        if os.path.isfile(runner_log):
            return runner_log
        return ''
    logs = kit.project_path(dir, 'state', 'logs')
    if not os.path.isdir(logs):
        return ''
    pattern = '*-{}*.json'.format(role)
    if role.lower() == 'implementer':
        pattern = '*-issue-*.json'
    matcher = re.compile(_filter_regex(pattern), re.IGNORECASE if ON_WINDOWS else 0)
    found = []
    try:
        for name in sorted(os.listdir(logs), key=str.lower):
            path = os.path.join(logs, name)
            if matcher.fullmatch(name) and os.path.isfile(path):
                found.append((os.stat(path).st_mtime_ns, path))
    except OSError:
        return ''
    if not found:
        return ''
    found.sort(key=lambda item: item[0], reverse=True)
    return os.path.abspath(found[0][1])


def _is_true_value(value):
    """$value -eq $true."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.lower() == 'true'
    if isinstance(value, (int, float)):
        return value == 1
    return False


def get_schedule_text(role, trigger, entry, propose):
    """The schedule of one agent in words, from its triggers entry (missingBy, due) and the
    queue. 'entry' is the periodic queue entry of the agent, 'propose' the designer-propose
    one."""
    text = ''
    if trigger is not None:
        if _is_true_value(get_prop(trigger, 'due')):
            how = 'waiting'
            if _true(entry) and to_text(get_prop(entry, 'state')).lower() == 'next':
                how = 'next'
            elif _true(entry) and re.search('maintenance lane', to_text(get_prop(entry, 'reason', '')), re.IGNORECASE):
                how = 'maintenance lane'
            text = 'Due ({})'.format(how)
        else:
            events = scheduler.format_missing_events(get_prop(trigger, 'missingBy'))
            if events:
                text = 'Will run in {}'.format(events)
    if role.lower() == 'designer' and _true(propose):
        propose_state = to_text(get_prop(propose, 'state', ''))
        propose_text = to_text(get_prop(propose, 'reason', ''))
        if propose_state.lower() == 'next':
            propose_text = 'Due (next)'
        elif propose_state.lower() in ('queued', 'waiting'):
            propose_text = 'Due (waiting)'
        if text:
            text = 'Sync: {}. Propose: {}'.format(text, propose_text)
        else:
            text = 'Propose: {}'.format(propose_text)
    return text


def _iso(value):
    """ConvertFrom-Json turns ISO text into a date: back to ISO text, in UTC."""
    if isinstance(value, JsonDate):
        moment = value.aware().astimezone(datetime.timezone.utc)
        return round_trip(moment, value.fraction)[:-6] + 'Z'
    return to_text(value)


def _file_time(path):
    """([DateTimeOffset]<LastWriteTimeUtc of the file>).ToString('o')."""
    stamp = os.stat(path).st_mtime_ns
    moment = datetime.datetime.fromtimestamp(stamp // 1000000000, datetime.timezone.utc)
    return round_trip(moment, '{:07d}'.format(stamp % 1000000000 // 100))


def get_agent_run_info(status, role, run, dir, last_runs):
    """lastRunAt, lastRunLog, lastRunText, lastRunTip and scheduleText of one agent row."""
    last_runs = _table(last_runs)
    trigger = None
    triggers = get_prop(status, 'triggers')
    if _true(triggers):
        trigger = get_prop(triggers, role)
    queue = [item for item in as_array(get_prop(status, 'queue', [])) if _true(item)]
    entry = _first(item for item in queue if to_text(get_prop(item, 'agent', '')).lower() == role.lower())
    propose = _first(item for item in queue if to_text(get_prop(item, 'step', '')).lower() == 'designer-propose')
    log = ''
    log_path = to_text(get_prop(run, 'logPath', ''))
    if log_path:
        full = log_path if is_rooted(log_path) else os.path.join(dir, log_path)
        if os.path.isfile(full):
            log = full
    if not log:
        log = find_agent_log(dir, role)
    at = _iso(get_prop(run, 'endedAt', ''))
    if not at:
        at = _iso(get_prop(trigger, 'lastRunAt', ''))
    if not at and role in last_runs:
        at = to_text(last_runs[role])
    if not at and log and role.lower() != 'merge':
        at = _file_time(log)
    # Last run: concise local time (exact timestamp in the tip), then the summary of the run.
    when = parse_time(at, universal=True) if at else None
    last_text = 'Last run: ' + (local_minute(when) if when else 'never')
    if _true(run):
        seconds = to_double(get_prop(run, 'durationSeconds', 0))
        if seconds >= 3600:
            duration = '{}h {:02d}m'.format(int(math.floor(seconds / 3600)), int(seconds // 60) % 60)
        else:
            duration = '{}m {:02d}s'.format(int(math.floor(seconds / 60)), int(seconds) % 60)
        last_text += ' - #{} {}, {} turns, {}'.format(
            to_text(get_prop(run, 'ticket')), to_text(get_prop(run, 'outcome')),
            to_text(get_prop(run, 'turns')), duration)
    last_tip = 'Click to open the raw .json log.' if log else 'No run log to open.'
    if at:
        last_tip = '{}\n{}'.format(at, last_tip)
    return {'lastRunAt': at, 'lastRunLog': log, 'lastRunText': last_text, 'lastRunTip': last_tip,
            'scheduleText': get_schedule_text(role, trigger, entry, propose)}


_TICKET = re.compile(ps_compat.regex(r'#(\d+)'))


def get_agent_rows(status, repo_url, now, last_runs=None, dir='.'):
    """The rows of the Agents tab: the agents of status.json, then the roles that only the
    queue names, then those that only counters.json knows (last_runs: role -> ISO text)."""
    last_runs = _table(last_runs)
    queue_by_role = get_queue_by_role(status)
    rows = []
    seen = Table()
    if _true(status) and isinstance(get_prop(status, 'agents'), dict):
        for name, agent in get_prop(status, 'agents').items():
            seen[name] = True
            ticket = get_prop(agent, 'ticket')
            if not _true(ticket):
                match = _TICKET.search(to_text(get_prop(agent, 'activity', '')))
                if match:
                    ticket = ps_compat.to_int(match.group(1))
            elapsed = None
            start_text = to_text(get_prop(agent, 'startedAt', ''))
            if not start_text and equals(get_prop(agent, 'state'), 'working'):
                start_text = to_text(get_prop(agent, 'since', ''))
            started = parse_time(start_text) if start_text else None
            if started is not None:
                elapsed = ps_compat.to_int(max(0.0, (now - started).total_seconds()))
            tool = get_prop(agent, 'lastTool')
            tool_text = ''
            if _true(tool):
                tool_text = ps_compat.trim('{} {}'.format(to_text(get_prop(tool, 'name', '')),
                                                           to_text(get_prop(tool, 'target', ''))))
            last_run = None
            run = get_prop(agent, 'lastRun')
            if _true(run):
                last_run = {
                    'ticket': get_prop(run, 'ticket'), 'outcome': to_text(get_prop(run, 'outcome', '')),
                    'turns': get_prop(run, 'turns'), 'durationSeconds': get_prop(run, 'durationSeconds'),
                    'costUsd': get_prop(run, 'costUsd'),
                }
            ticket_url = ''
            if _true(ticket) and repo_url:
                ticket_url = '{}/issues/{}'.format(repo_url, to_text(ticket))
            q = queue_by_role.get(name)
            q_state = ''
            q_reason = ''
            q_order = None
            if q:
                q_state, q_reason, q_order = q['state'], q['reason'], q['order']
            state_text = to_text(get_prop(agent, 'state', ''))
            row = {
                'role': name, 'state': state_text, 'activity': to_text(get_prop(agent, 'activity', '')),
                'since': to_text(get_prop(agent, 'since', '')), 'ticket': ticket, 'ticketUrl': ticket_url,
                'phase': to_text(get_prop(agent, 'phase', '')), 'turns': get_prop(agent, 'turns'),
                'maxTurns': get_prop(agent, 'maxTurns'),
                'elapsedSeconds': elapsed, 'lastTool': tool_text, 'lastRun': last_run,
                'queueState': q_state, 'queueReason': q_reason, 'queueOrder': q_order,
            }
            row.update(get_agent_run_info(status, name, run, dir, last_runs))
            rows.append((get_agent_sort_rank(state_text, q_state), 9999 if q_order is None else q_order, row))
    for role in list(queue_by_role.keys()):
        if role in seen:
            continue
        seen[role] = True
        q = queue_by_role[role]
        row = {
            'role': role, 'state': 'idle', 'activity': q['reason'], 'since': to_text(last_runs.get(role)),
            'ticket': None, 'ticketUrl': '', 'phase': '', 'turns': None, 'maxTurns': None,
            'elapsedSeconds': None, 'lastTool': '', 'lastRun': None,
            'queueState': q['state'], 'queueReason': q['reason'], 'queueOrder': q['order'],
        }
        row.update(get_agent_run_info(status, role, None, dir, last_runs))
        rows.append((get_agent_sort_rank('idle', q['state']), q['order'], row))
    # An agent that ran (counters.json) but has no entry in status.json nor in the queue is
    # idle, not missing.
    for role in list(last_runs.keys()):
        if role in seen:
            continue
        row = {
            'role': role, 'state': 'idle', 'activity': 'last run', 'since': to_text(last_runs[role]),
            'ticket': None, 'ticketUrl': '', 'phase': '', 'turns': None, 'maxTurns': None,
            'elapsedSeconds': None, 'lastTool': '', 'lastRun': None,
            'queueState': '', 'queueReason': '', 'queueOrder': None,
        }
        row.update(get_agent_run_info(status, role, None, dir, last_runs))
        rows.append((get_agent_sort_rank('idle', ''), 9999, row))
    # Every periodic agent has a row, so that its run can be asked for. Only these rows have
    # 'requested'.
    listed = {row['role'].lower() for _, _, row in rows}
    for role in scheduler.PERIODIC_ORDER:
        if role in listed:
            continue
        row = {
            'role': role, 'state': 'never run', 'activity': '', 'since': '', 'ticket': None, 'ticketUrl': '',
            'phase': '', 'turns': None, 'maxTurns': None, 'elapsedSeconds': None, 'lastTool': '', 'lastRun': None,
            'queueState': '', 'queueReason': '', 'queueOrder': None,
        }
        row.update(get_agent_run_info(status, role, None, dir, last_runs))
        rows.append((get_agent_sort_rank('never run', ''), 9999, row))
    requested = request_agent.get_requested_agents(dir)
    for _, _, row in rows:
        if row['role'].lower() in scheduler.PERIODIC_ORDER:
            row['requested'] = row['role'].lower() in requested
    # Python's sort is stable: rows of the same rank and order keep the order above.
    return [row for _, _, row in sorted(rows, key=lambda item: (item[0], item[1]))]


def read_last_run_times(dir):
    """Role name -> lastRunAt (ISO text) of each agent of counters.json that has run."""
    times = Table()
    try:
        doc = from_json(read_shared_text(kit.project_path(dir, 'state', 'counters.json')))
        agents = _member(doc, 'agents')
        for name, value in (agents.items() if isinstance(agents, dict) else []):
            at = _member(_member(value, 'cursor'), 'lastRunAt')
            # Only agents that exist: counters.json may keep an old name (auditor).
            exists = os.path.exists(os.path.join(kit.PLUGIN_ROOT, 'agents', name + '.md'))
            if _true(at) and exists:
                times[name] = date_time_offset(at)
    except Exception:
        pass
    return times


def get_log_tail(dir, log_lines=LOG_LINES):
    path = kit.project_path(dir, 'state', 'runner.log')
    try:
        if not os.path.isfile(path):
            return []
        return [line for line in re.split('\r?\n', read_shared_text(path)) if line][-log_lines:]
    except Exception:
        return []


# ---------------------------------------------------------------- GitHub

def invoke_gh_list(arguments, project_dir='.'):
    """gh in the project folder. Raises on failure."""
    text = gh_lib.gh_text(arguments, cwd=project_dir)
    if not text:
        return []
    return as_array(from_json(text))


def get_open_issues(project_dir='.'):
    """The open issues, without pull requests, as the REST API gives them (with their author
    association): what the tray and the dashboard both read. Raises on failure."""
    return [issue for issue in gh_lib.read_list(
                ['api', '--paginate', 'repos/{owner}/{repo}/issues?state=open&per_page=100', '--jq', '@json'],
                project_dir, from_json)
            if _true(issue) and get_prop(issue, 'pull_request') is None]


_DEPENDS_ON = re.compile(ps_compat.regex(r'^\s*Depends on #(\d+)'), re.IGNORECASE | re.MULTILINE)


def _label_names(issue):
    """@($issue.labels | ForEach-Object { [string]$_.name }): an issue without labels gives
    one empty name."""
    return [to_text(_member(label, 'name')) for label in as_array(_member(issue, 'labels'))]


def _real_label_names(item):
    return [to_text(_member(label, 'name')) for label in as_array(get_prop(item, 'labels', [])) if _true(label)]


def _open_dependencies(body, open_numbers):
    numbers = [ps_compat.to_int(number) for number in _DEPENDS_ON.findall(body)]
    return ps_compat.unique([number for number in numbers if number in open_numbers])


def get_triage_cards(issues, config):
    """The cards of the Triage tab, one per ticket of triage_rule.get_to_triage: the tray
    counts the same ones."""
    issues = as_array(issues)
    open_numbers = [ps_compat.to_int(_member(issue, 'number')) for issue in issues]
    cards = []
    for issue in triage_rule.get_to_triage(issues):
        labels = _label_names(issue)
        status = _first((label for label in labels if _starts(label, 'status:')), '')
        body = ps_compat.trim(to_text(get_prop(issue, 'body', '')))
        lines = [line for line in re.split('\r?\n', body) if ps_compat.trim(line)]
        lane = runner_merge.get_merge_lane(labels, [label for label in labels if _starts(label, 'merge:')],
                                           get_opt(config, 'autoMerge', None))
        association = to_text(get_prop(issue, 'author_association', get_prop(issue, 'authorAssociation', '')))
        # null, not '', without such a label: [string] of an empty pipeline is null.
        type = _first((label for label in labels if _starts(label, 'type:')), None)
        priority = _first((label for label in labels if _starts(label, 'priority:')), None)
        deps = _open_dependencies(body, open_numbers)
        author = get_prop(get_prop(issue, 'user'), 'login', get_prop(get_prop(issue, 'author'), 'login', ''))
        url = to_text(get_prop(issue, 'html_url', get_prop(issue, 'url', '')))
        cards.append({
            'number': _member(issue, 'number'), 'title': to_text(_member(issue, 'title')), 'url': url, 'status': status,
            'author': to_text(author), 'trusted': association.lower() in TRUSTED_ASSOCIATIONS,
            'type': type, 'priority': priority, 'lane': lane['lane'], 'laneReason': lane['reason'],
            'bodyHead': '\n'.join(lines[:4]), 'bodyMore': len(lines) > 4,
            'body': utf16_cut(body, 4000) if utf16_length(body) > 4000 else body,
            'dependsOn': deps, 'toSplit': equals(status, 'status:accepted'),
        })
    return cards


def read_label_colors():
    colors = {}
    try:
        path = os.path.join(kit.PLUGIN_ROOT, 'config', 'labels.json')
        if not os.path.isfile(path):
            return colors
        items = from_json(read_shared_text(path))
        for entry in as_array(items):
            if _true(entry) and _true(_member(entry, 'name')) and _true(_member(entry, 'color')):
                colors[to_text(_member(entry, 'name'))] = '#' + to_text(_member(entry, 'color')).lstrip('#')
    except Exception:
        pass
    return colors


def get_label_categories(label_names):
    """The first label of each group, without its prefix: {type, priority, merge, floor,
    scope}."""
    found = {'type': '', 'priority': '', 'merge': '', 'floor': '', 'scope': ''}
    for name in as_array(label_names):
        text = to_text(name)
        for group in found:
            if not found[group] and _starts(text, group + ':'):
                found[group] = text[len(group) + 1:]
                break
    return found


def get_pr_status(pr, ticket_status_by_number):
    """The ticket of a PR and whether it is to present: {ticket, to_present, reason}."""
    if _true(get_prop(pr, 'isCrossRepository', False)):
        return {'ticket': None, 'to_present': False, 'reason': 'no ticket'}
    # The first linked issue in review, else the first open one, else the first one.
    nums = list(pr_issue.get_pr_issue_numbers(pr))
    open = [number for number in nums if number in ticket_status_by_number]
    in_review = [number for number in open if equals(ticket_status_by_number[number], 'status:in-review')]
    ticket = _first(in_review + open + nums)
    if ticket is None or ticket not in ticket_status_by_number:
        return {'ticket': ticket, 'to_present': False, 'reason': 'no ticket'}
    pr_labels = _real_label_names(pr)
    if _contains(pr_labels, 'merge:when-green'):
        return {'ticket': ticket, 'to_present': False, 'reason': 'merge:when-green'}
    if _contains(pr_labels, 'review:claude-pending'):
        return {'ticket': ticket, 'to_present': False, 'reason': 'waiting for Claude review'}
    status = to_text(ticket_status_by_number[ticket])
    if status.lower() == 'status:in-review':
        return {'ticket': ticket, 'to_present': True, 'reason': 'to present'}
    short = re.sub('^status:', '', status, flags=re.IGNORECASE)
    if not short:
        short = 'no status'
    return {'ticket': ticket, 'to_present': False, 'reason': short}


_BLOCKED_CAUSES = (
    ('permission|denied|allowlist', 'permission denied'),
    ('worktree|already checked out|already used by worktree', 'worktree'),
    ('security', 'security review'),
    ('conflict', 'merge conflicts'),
    ('review check|transcript failed', 'review check'),
    ('implementer reported|implementer.*blocked', 'implementer blocked'),
    ('failed|error|exit code', 'internal error'),
)


def get_blocked_cause(text):
    """Why a ticket is blocked, from the reason or the last comment: {cause, detail}."""
    trimmed = ps_compat.trim(to_text(text))
    if not trimmed:
        return {'cause': '', 'detail': ''}
    lines = [line for line in (ps_compat.trim(line) for line in re.split('\r?\n', trimmed)) if line][:3]
    detail = '\n'.join(lines)
    if utf16_length(detail) > 300:
        detail = utf16_cut(detail, 297) + '...'
    cause = 'blocked'
    for pattern, name in _BLOCKED_CAUSES:
        if re.search(pattern, trimmed, re.IGNORECASE):
            cause = name
            break
    return {'cause': cause, 'detail': detail}


def get_last_issue_comment(issue_number, project_dir='.'):
    try:
        return gh_lib.gh_text(['api', 'repos/{{owner}}/{{repo}}/issues/{}/comments'.format(issue_number),
                               '--jq', '.[-1].body // ""'], cwd=project_dir)
    except Exception:
        return ''


PRIORITY_RANKS = {'high': 0, 'normal': 1, 'low': 2}
QUEUE_STATUS_RANKS = {'status:in-progress': 0, 'status:in-review': 1, 'status:ready': 2,
                      'status:accepted': 4, 'status:blocked': 5}


def build_ticket_rows(issues, blocked_map):
    """The rows of the Tickets tab, in three sections: triage, queue, frozen."""
    issues = as_array(issues)
    open_numbers = [ps_compat.to_int(_member(issue, 'number')) for issue in issues]
    min_milestone = None
    for issue in issues:
        ms_num = get_prop(get_prop(issue, 'milestone'), 'number')
        if ms_num is not None:
            if min_milestone is None or ps_compat.to_int(ms_num) < min_milestone:
                min_milestone = ps_compat.to_int(ms_num)
    items = []
    for issue in issues:
        labels = [to_text(_member(label, 'name')) for label in as_array(_member(issue, 'labels')) if _true(label)]
        status = _first((label for label in labels if _starts(label, 'status:')), '')
        cats = get_label_categories(labels)
        url = to_text(get_prop(issue, 'html_url', get_prop(issue, 'url', '')))
        body = to_text(get_prop(issue, 'body', ''))
        deps = _open_dependencies(body, open_numbers)
        ms = get_prop(issue, 'milestone')
        ms_title = to_text(get_prop(ms, 'title', ''))
        ms_num = get_prop(ms, 'number')
        created_at = to_text(get_prop(issue, 'created_at', get_prop(issue, 'createdAt', '')))

        is_frozen = equals(status, 'status:icebox')
        if not is_frozen and min_milestone is not None:
            if ((ms_num is not None and ps_compat.to_int(ms_num) > min_milestone)
                    or re.search('future|later|backlog', ms_title, re.IGNORECASE)):
                is_frozen = True
        if is_frozen:
            section = 'frozen'
            sec_rank = 2
            within_rank = 999999
            if ms_num is not None:
                within_rank = ps_compat.to_int(ms_num)
        elif is_in(status, ('status:discuss', 'status:proposed')):
            section = 'triage'
            sec_rank = 0
            within_rank = 0 if equals(status, 'status:discuss') else 1
        else:
            section = 'queue'
            sec_rank = 1
            within_rank = 6
            if equals(status, 'status:ready') and deps:
                within_rank = 3
            elif status.lower() in QUEUE_STATUS_RANKS:
                within_rank = QUEUE_STATUS_RANKS[status.lower()]
        prio_rank = PRIORITY_RANKS.get(cats['priority'].lower(), 1)
        waiting_text = ''
        if equals(status, 'status:ready') and deps:
            waiting_text = 'waiting ' + ', '.join('#{}'.format(number) for number in deps)
        num = ps_compat.to_int(_member(issue, 'number'))
        bc = ''
        bd = ''
        if blocked_map and num in blocked_map:
            bc = blocked_map[num]['cause']
            bd = blocked_map[num]['detail']
        row = {
            'number': _member(issue, 'number'), 'title': to_text(_member(issue, 'title')), 'url': url, 'status': status,
            'section': section, 'waitingText': waiting_text, 'dependsOn': deps,
            'createdAt': created_at, 'milestone': ms_title, 'milestoneNumber': ms_num,
            'type': cats['type'], 'priority': cats['priority'], 'merge': cats['merge'], 'floor': cats['floor'],
            'labels': labels, 'blockedCause': bc, 'blockedDetail': bd,
        }
        created_key = created_at if created_at else '9999'
        items.append(((sec_rank, within_rank, prio_rank, _sort_text(created_key), num), row))
    return [row for _, row in sorted(items, key=lambda item: item[0])]


PR_FIELDS = ('number,title,url,headRefName,headRefOid,baseRefName,createdAt,mergeable,statusCheckRollup,'
             'labels,body,closingIssuesReferences,isCrossRepository,author')


def get_github_data(project_dir='.'):
    """Open PRs and tickets. "PRs to present" are the PRs of status:in-review tickets, the
    triage cards those of triage_rule.get_to_triage."""
    result = {'github': {'ok': True, 'error': ''}, 'prs': None, 'present': None, 'tickets': None,
              'ticketSections': None, 'triage': None, 'yourTurn': None}
    try:
        issues = get_open_issues(project_dir)
        pulls = gh_lib.read_list(['pr', 'list', '--state', 'open', '--limit', '100', '--json', PR_FIELDS],
                                 project_dir, from_json)
    except Exception as error:
        result['github']['ok'] = False
        result['github']['error'] = str(error)
        return result
    reasons = {}
    for item in as_array(get_prop(read_status(project_dir), 'needsHuman', [])):
        if _true(item):
            reasons[ps_compat.to_int(_member(item, 'number'))] = to_text(_member(item, 'reason'))
    blocked_map = {}
    blocked_fetched = 0
    for issue in issues:
        labels = [_member(label, 'name') for label in as_array(_member(issue, 'labels'))]
        if not _contains(labels, 'status:blocked'):
            continue
        num = ps_compat.to_int(_member(issue, 'number'))
        body_text = ''
        if reasons.get(num):
            body_text = reasons[num]
        elif blocked_fetched < 10:
            blocked_fetched += 1
            body_text = get_last_issue_comment(num, project_dir)
        blocked_map[num] = get_blocked_cause(body_text)
    tickets = build_ticket_rows(issues, blocked_map)
    ticket_status_by_number = {}
    ticket_labels_by_number = {}
    for issue in issues:
        ticket_labels_by_number[ps_compat.to_int(_member(issue, 'number'))] = [
            to_text(_member(label, 'name')) for label in as_array(_member(issue, 'labels')) if _true(label)]
    for ticket in tickets:
        ticket_status_by_number[ps_compat.to_int(ticket['number'])] = to_text(ticket['status'])
    selected = [ps_compat.to_int(_member(pull, 'number')) for pull in auto_lane_filter.get_prs_to_present(project_dir, pulls, issues)]
    prs = []
    for pull in pulls:
        st = get_pr_status(pull, ticket_status_by_number)
        # A PR is presented as in the your-turn counts (auto_lane_filter.py), unless it waits for the Claude review.
        to_present = ps_compat.to_int(_member(pull, 'number')) in selected and st['reason'].lower() != 'waiting for claude review'
        reason = 'to present' if to_present else ('handled by the runner' if st['to_present'] else st['reason'])
        st = {'ticket': st['ticket'], 'to_present': to_present, 'reason': reason}
        pr_labels = _real_label_names(pull)
        t_labels = []
        if st['ticket'] is not None and ps_compat.to_int(st['ticket']) in ticket_labels_by_number:
            t_labels = ticket_labels_by_number[ps_compat.to_int(st['ticket'])]
        all_labels = ps_compat.unique([label for label in pr_labels + t_labels if label])
        cats = get_label_categories(all_labels)
        prs.append({
            'number': _member(pull, 'number'), 'title': to_text(_member(pull, 'title')), 'url': to_text(_member(pull, 'url')),
            'ticket': st['ticket'], 'toPresent': st['to_present'], 'reason': st['reason'],
            'type': cats['type'], 'priority': cats['priority'], 'merge': cats['merge'], 'floor': cats['floor'],
            'labels': all_labels,
            'presentation': get_stored_presentation(st['ticket'], to_text(get_prop(pull, 'headRefOid', '')), project_dir),
        })
    result['prs'] = prs
    # The Present tab: the PRs to present, oldest first, each with what the user decides on.
    not_merged = get_not_merged_reasons(project_dir)
    try:
        config = read_project_config(project_dir)
    except Exception:
        config = None
    present = []
    for pr in sorted(pulls, key=lambda pull: _sort_text(to_text(_member(pull, 'createdAt')))):
        card = _first(row for row in prs if row['number'] == _member(pr, 'number'))
        if not card or not card['toPresent']:
            continue
        head = to_text(get_prop(pr, 'headRefOid', ''))
        merge_labels = [label for label in card['labels'] if _starts(label, 'merge:')]
        lane = runner_merge.get_merge_lane(card['labels'], merge_labels, get_opt(config, 'autoMerge', None),
                                           _starts(to_text(get_prop(pr, 'baseRefName', '')), 'proto/'))
        # The runner never merges or reviews another branch; the stored verdict is by issue.
        runner_branch = kit.ticket_branch_number(to_text(get_prop(pr, 'headRefName', ''))) is not None
        if not runner_branch:
            lane = {'lane': 'present', 'reason': 'not a tgma/issue-<n> branch'}
        # gh pr list has no author association: the REST API has it. A failed read is
        # untrusted. A tgma/issue-<n> name proves nothing about the author (a bot or app may
        # use it too).
        association = ''
        try:
            answer = invoke_gh_list(['api', 'repos/{{owner}}/{{repo}}/pulls/{}'.format(ps_compat.to_int(_member(pr, 'number'))),
                                     '--jq', '{association: .author_association}'], project_dir)
            association = to_text(_member(_first(answer), 'association'))
        except Exception:
            pass
        if association.lower() not in TRUSTED_ASSOCIATIONS:
            # Nothing the author wrote on the card: the user reviews it by hand.
            present.append({
                'number': _member(pr, 'number'), 'url': to_text(_member(pr, 'url')), 'head': head, 'untrusted': True,
                'author': to_text(get_prop(get_prop(pr, 'author'), 'login', '')),
            })
            continue
        ticket_url = ''
        ticket_issue = _first(issue for issue in issues
                              if ps_compat.to_int(_member(issue, 'number')) == ps_compat.to_int(card['ticket']))
        if _true(ticket_issue):
            ticket_url = to_text(get_prop(ticket_issue, 'html_url', get_prop(ticket_issue, 'url', '')))
        presentation = card['presentation']
        number = ps_compat.to_int(_member(pr, 'number'))
        present.append({
            'number': _member(pr, 'number'), 'title': to_text(_member(pr, 'title')), 'url': to_text(_member(pr, 'url')),
            'head': head, 'ticket': card['ticket'], 'ticketUrl': ticket_url,
            'createdAt': to_text(get_prop(pr, 'createdAt', '')),
            'base': to_text(get_prop(pr, 'baseRefName', '')), 'type': card['type'], 'lane': lane['lane'],
            'laneReason': not_merged[number] if number in not_merged else to_text(lane['reason']),
            'ci': get_ci_summary(get_prop(pr, 'statusCheckRollup', [])),
            'mergeable': to_text(get_prop(pr, 'mergeable', 'UNKNOWN')),
            'reviewer': get_stored_verdict(card['ticket'] if runner_branch else None, head, project_dir),
            'presentation': presentation,
            'sensitive': list(presentation['sensitive']) if presentation else [],
        })
    result['present'] = present
    result['tickets'] = tickets
    result['ticketSections'] = {
        'triage': len([ticket for ticket in tickets if ticket['section'] == 'triage']),
        'queue': len([ticket for ticket in tickets if ticket['section'] == 'queue']),
        'frozen': len([ticket for ticket in tickets if ticket['section'] == 'frozen']),
    }
    result['triage'] = get_triage_cards(issues, config)
    result['yourTurn'] = {'blocked': len([ticket for ticket in tickets if equals(ticket['status'], 'status:blocked')])}
    return result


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
    name = project_registry.find_runner_schedule_name(project_dir)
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
    """The buttons: pause, resume, run now, set-ready, and interactive CLI command
    resolution. Returns {ok, message} (and the command for interactive)."""
    name = name.lower()
    if name == 'interactive':
        return resolve_interactive_command(project_dir, skill, number)
    if name == 'set-ready':
        num = _positive_number(to_text(number))
        if num is None:
            return {'ok': False, 'message': "Invalid ticket number '{}': expected a positive integer.".format(number)}
        try:
            view_doc = from_json(gh_lib.gh_text(['issue', 'view', str(num), '--json', 'labels'], cwd=project_dir))
            names = [to_text(_member(label, 'name')) for label in as_array(_member(view_doc, 'labels'))]
            to_remove = ps_compat.unique([label for label in names
                                          if (_starts(label, 'status:') and not equals(label, 'status:ready'))
                                          or equals(label, 'needs:human')])
            edit_args = ['issue', 'edit', str(num), '--add-label', 'status:ready']
            for label in to_remove:
                edit_args += ['--remove-label', label]
            gh_lib.gh_text(edit_args, cwd=project_dir)
            return {'ok': True, 'message': 'Moved #{} to status:ready.'.format(num)}
        except Exception as error:
            return {'ok': False, 'message': str(error)}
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


def get_dashboard_data(project_dir, no_github=False):
    """The whole document, as a dict in the order of its keys. 'project_dir' is the
    selected project, already resolved (resolve_project_dir)."""
    paths = [project_registry.convert_to_registry_path(path) for path in project_registry.read_tgma_registry()]
    if not [path for path in paths if project_registry.test_same_path(path, project_dir)]:
        paths.append(project_dir)
    projects = [get_project_row(path) for path in paths]
    doc = {
        'generatedAt': runner_status.format_local_time(),
        'selected': project_dir,
        'projects': projects,
        'agents': get_agent_rows(read_status(project_dir), get_web_url(project_dir), kit.utc_now(),
                                 read_last_run_times(project_dir), project_dir),
        'log': get_log_tail(project_dir),
        'github': None,
        'labelColors': read_label_colors(),
        'prs': None,
        'present': None,
        'tickets': None,
        'ticketSections': None,
        'triage': None,
        'yourTurn': None,
    }
    if not no_github:
        doc.update(get_github_data(project_dir))
    return doc


def dashboard_data(project_dir, no_github=False, action='', skill='', number=''):
    """The line that the command prints: the outcome of the action, or the document."""
    project_dir = resolve_project_dir(project_dir)
    if action:
        try:
            outcome = invoke_dashboard_action(action, project_dir, skill, number)
        except (Exception, subprocess.TimeoutExpired) as error:
            outcome = {'ok': False, 'message': str(error)}
        return to_json(outcome, 4)
    return to_json(get_dashboard_data(project_dir, no_github), 8)


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description='The data layer of the tgma dashboard: one JSON document.')
    parser.add_argument('--project-dir', required=True)
    parser.add_argument('--no-github', action='store_true')
    parser.add_argument('--action', default='', choices=('',) + ACTIONS)
    parser.add_argument('--skill', default='')
    parser.add_argument('--number', default='')
    options = parser.parse_args(argv)
    try:
        text = dashboard_data(options.project_dir, options.no_github, options.action, options.skill, options.number)
        print(text)
        # The document is printed either way; the exit code says that GitHub could not be read.
        github = json.loads(text).get('github')
    except Exception as error:
        print(str(error), file=sys.stderr)
        return 1
    return 1 if github and not github['ok'] else 0


if __name__ == '__main__':
    sys.exit(main())
