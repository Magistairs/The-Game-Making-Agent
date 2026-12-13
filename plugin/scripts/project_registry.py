"""The per-user registry of tgma projects, and what the runner does in each.

The registry is ~/.tgma/projects.json (%USERPROFILE%\\.tgma on Windows): {"projects": [paths]},
plus "profiles": {path: folder} for the projects onboarded under a custom CLAUDE_CONFIG_DIR.
It holds paths only, no secrets. Projects are found through it, never by scanning the disk.
TGMA_REGISTRY_DIR replaces the folder (used by the tests).
"""
import kit

import base64
import datetime
import fnmatch
import json
import os
import re

import pause_flag


def _windows():
    return os.name == 'nt'


def _leaf(path):
    """The last part of a path, as Split-Path -Leaf gives it."""
    return re.split(r'[\\/]', str(path).rstrip('\\/'))[-1]


def _lines(text):
    """The lines of a file as PowerShell's Get-Content gives them."""
    lines = re.split(r'\r\n|\n|\r', text or '')
    if lines and lines[-1] == '':
        lines.pop()
    return lines


def get_tgma_registry_path():
    folder = kit.getenv('REGISTRY_DIR')
    if not folder:
        user_home = os.environ.get('USERPROFILE')
        if not user_home:
            user_home = os.environ.get('HOME') or ''
        folder = os.path.join(user_home, kit.folder_name(user_home))
    return os.path.join(folder, 'projects.json')


def convert_to_registry_path(path):
    full = os.path.abspath(path)
    if not _windows() and full.startswith('//'):
        full = '/' + full.lstrip('/')
    root = os.path.splitdrive(full)[0] + os.sep
    if len(full) > len(root):
        full = full.rstrip('\\/')
    return full


def _read_document():
    """The registry file as a dict, empty when the file is missing or invalid."""
    path = get_tgma_registry_path()
    try:
        if not os.path.isfile(path):
            return {}
        doc = json.loads(kit.read_text(path) or '')
        return doc if isinstance(doc, dict) else {}
    except Exception:
        return {}


def read_tgma_registry():
    """The registered paths, or nothing when the file is missing or invalid."""
    projects = _read_document().get('projects')
    if not isinstance(projects, list):
        projects = [projects]
    return [entry for entry in projects if isinstance(entry, str) and entry]


def _read_profiles():
    profiles = _read_document().get('profiles')
    if not isinstance(profiles, dict):
        return {}
    return {path: folder for path, folder in profiles.items() if isinstance(folder, str) and folder}


def write_tgma_registry(paths, profiles=None):
    """Writes the registry; without 'profiles', those on file are kept. A profile of a path
    that is not registered is dropped."""
    if profiles is None:
        profiles = _read_profiles()
    doc = {'projects': list(paths)}
    kept = {key: folder for key, folder in profiles.items()
            if [path for path in paths if test_same_path(path, key)]}
    if kept:
        doc['profiles'] = kept
    kit.write_text_atomic(get_tgma_registry_path(), kit.to_json(doc, None))


def test_same_path(a, b):
    if _windows():
        return a.lower() == b.lower()
    return a == b


def add_tgma_project(project_dir):
    """Adds the project folder (once). Returns true when the registry changed."""
    folder = convert_to_registry_path(project_dir)
    paths = read_tgma_registry()
    if [path for path in paths if test_same_path(path, folder)]:
        return False
    write_tgma_registry(paths + [folder])
    return True


def remove_tgma_project(project_dir):
    """Removes the project folder. Returns true when the registry changed."""
    folder = convert_to_registry_path(project_dir)
    paths = read_tgma_registry()
    kept = [path for path in paths if not test_same_path(path, folder)]
    if len(kept) == len(paths):
        return False
    write_tgma_registry(kept)
    return True


def get_project_profile(project_dir):
    """The CLAUDE_CONFIG_DIR recorded for the project, or None."""
    folder = convert_to_registry_path(project_dir)
    for path, profile in _read_profiles().items():
        if test_same_path(path, folder):
            return profile
    return None


def set_project_profile(project_dir, config_dir):
    """Records the CLAUDE_CONFIG_DIR of a registered project, as given; empty or None
    records that it has none."""
    folder = convert_to_registry_path(project_dir)
    profiles = {path: profile for path, profile in _read_profiles().items()
                if not test_same_path(path, folder)}
    if config_dir:
        profiles[folder] = config_dir
    write_tgma_registry(read_tgma_registry(), profiles)


# ---------------------------------------------------------------- runner state

def get_runner_schedule_names(project_dir):
    """The names of the runner's schedule, under the kit's name then under its old one (a
    project registered before the rename). Same names as in register_runner.py."""
    leaf = _leaf(project_dir)
    if _windows():
        return ['{} Runner - {}'.format(name.upper(), leaf) for name in kit.names()]
    unit = re.sub(r'[^A-Za-z0-9_.-]', '-', leaf)
    return ['{}-runner-{}.timer'.format(name, unit) for name in kit.names()]


def get_runner_schedule_name(project_dir):
    """The name the kit registers the runner's schedule under."""
    return get_runner_schedule_names(project_dir)[0]


def find_runner_schedule_name(project_dir):
    """The name of the registered schedule: under the old name when only that one is
    registered, else the kit's."""
    names = get_runner_schedule_names(project_dir)
    for name in names[1:]:
        if not get_runner_schedule(project_dir, [names[0]])['registered'] and get_runner_schedule(project_dir, [name])['registered']:
            return name
    return names[0]


def _local(naive):
    """A naive local time as an aware one."""
    return naive.astimezone()


def convert_from_systemd_list_timers(lines, unit):
    for line in lines or []:
        if not line or (unit and not fnmatch.fnmatchcase(line.lower(), '*{}*'.format(unit.lower()))):
            continue
        match = re.search(r'(?:[A-Za-z]{3}\s+)?(\d{4})-(\d{2})-(\d{2})\s+(\d{2}):(\d{2})(?::(\d{2}))?', line)
        if match:
            try:
                return _local(datetime.datetime(*[int(part or 0) for part in match.groups()]))
            except (ValueError, OverflowError, OSError):
                pass
    return None


# What the Windows task scheduler knows of one task, through Windows PowerShell, which
# every Windows has: its state, then its next run when it has one.
_TASK_QUERY = '''$ErrorActionPreference = 'Stop'
$task = Get-ScheduledTask -TaskName ([WildcardPattern]::Escape($env:TGMA_TASK_NAME)) | Select-Object -First 1
if (-not $task) { exit 0 }
'State=' + [string]$task.State
$info = $task | Get-ScheduledTaskInfo
'Info=ok'
if ($info.NextRunTime -and $info.NextRunTime.Year -gt 1999) { 'Next=' + $info.NextRunTime.ToString('yyyy-MM-dd HH:mm:ss') }
'''


def _windows_schedule(name, result):
    # The name is a wildcard pattern: a folder such as game[1] must still match.
    encoded = base64.b64encode(_TASK_QUERY.encode('utf-16-le')).decode('ascii')
    # Windows PowerShell 5.1 is part of Windows: this system call needs nothing installed.
    done = kit.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-OutputFormat', 'Text',
                    '-EncodedCommand', encoded], env=dict(os.environ, TGMA_TASK_NAME=name))
    values = dict(line.split('=', 1) for line in done.lines if '=' in line)
    if 'State' not in values:
        return
    result['registered'] = True
    result['active'] = values['State'].lower() != 'disabled'
    if 'Info' not in values:
        raise kit.KitError('The scheduled task could not be read.')
    if values.get('Next'):
        result['next'] = _local(datetime.datetime.strptime(values['Next'], '%Y-%m-%d %H:%M:%S'))


def _systemd_schedule(name, result):
    done = kit.run(['systemctl', '--user', 'show', name,
                    '--property=LoadState,ActiveState,NextElapseUSecRealtime', '--timestamp=unix'])
    lines = [line.lower() for line in done.lines]
    if done.code != 0 or 'loadstate=loaded' not in lines:
        return
    result['registered'] = True
    result['active'] = 'activestate=active' in lines
    for line in done.lines:
        match = re.match(r'NextElapseUSecRealtime=@(\d+)$', line, re.IGNORECASE)
        if match:
            seconds = int(match.group(1))
            if seconds > 0:
                result['next'] = datetime.datetime.fromtimestamp(seconds).astimezone()
            break
    if not result['next'] and result['active']:
        timers = kit.run(['systemctl', '--user', 'list-timers', '--all', '--no-pager', '--no-legend', name])
        if timers.code == 0:
            result['next'] = convert_from_systemd_list_timers(timers.lines, name)


def get_runner_schedule(project_dir, names=None):
    """The OS schedule of the runner: registered, active (the timer or task is enabled) and
    next (an aware local datetime or None). The first registered one of 'names' (default:
    the kit's name, then the old one)."""
    result = {'registered': False, 'active': False, 'next': None}
    for name in names or get_runner_schedule_names(project_dir):
        result = {'registered': False, 'active': False, 'next': None}
        try:
            if _windows():
                _windows_schedule(name, result)
            else:
                _systemd_schedule(name, result)
        except Exception:
            result['registered'] = False
        if result['registered']:
            break
    return result


def get_last_run(log_path):
    """When the runner last started and how that run ended, from runner.log: the outcome is
    the last "PR opened", "blocked"... line after the last "Runner started" line."""
    result = {'at': '', 'outcome': ''}
    try:
        if not os.path.isfile(log_path):
            return result
        with open(log_path, 'rb') as handle:
            lines = _lines(handle.read().decode('utf-8-sig', errors='replace'))[-400:]
    except Exception:
        return result
    start = -1
    for index in range(len(lines) - 1, -1, -1):
        if re.search(r'^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d (\[[a-z0-9-]+\] )?Runner started', lines[index], re.IGNORECASE):
            start = index
            break
    if start < 0:
        return result
    result['at'] = lines[start][:19]
    pattern = r'(?:PR opened|iteration pushed|blocked|run failed|quota reached|Runner error|unresolved conflicts)'
    outcome = ''
    for line in lines[start + 1:]:
        if re.search(pattern, line, re.IGNORECASE):
            outcome = re.sub(r'^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d ', '', line).strip()
    if not outcome:
        outcome = 'nothing to report'
    result['outcome'] = outcome
    return result


def get_project_info(project_dir):
    """One project: its folder, and what the runner does there."""
    exists = os.path.isfile(kit.config_path(project_dir))
    schedule = get_runner_schedule(project_dir)
    last = get_last_run(kit.project_path(project_dir, 'state', 'runner.log'))
    flag = kit.project_path(project_dir, 'state', 'pause')
    return {
        'name': _leaf(project_dir),
        'path': project_dir,
        'exists': exists,
        'registered': schedule['registered'],
        'active': schedule['active'],
        'paused': pause_flag.test_pause_flag(flag),
        'pause_text': pause_flag.format_pause_text(pause_flag.get_pause_flag(flag)),
        'last_run': last['at'],
        'last_outcome': last['outcome'],
        'next': schedule['next'],
    }


def format_project_line(info):
    """The menu text of a project, such as "greenwood-defense: no runner" or
    "The-Game-Making-Agent: paused, next 19:48"."""
    if not info.get('exists'):
        return '{}: folder missing'.format(info.get('name'))
    if not info.get('registered'):
        return '{}: no runner'.format(info.get('name'))
    state = 'runner on'
    if not info.get('active'):
        state = 'timer off'
    elif info.get('paused'):
        state = 'paused'
    text = '{}: {}'.format(info.get('name'), state)
    if info.get('next') and info.get('active'):
        moment = info['next']
        if moment.tzinfo is not None:
            moment = moment.astimezone()
        form = '%H:%M'
        if moment.date() != kit.utc_now().astimezone().date():
            form = '%Y-%m-%d %H:%M'
        text += ', next ' + moment.strftime(form)
    return text


def get_all_project_info():
    return [get_project_info(folder) for folder in read_tgma_registry()]
