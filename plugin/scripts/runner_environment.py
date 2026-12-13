"""Module of the runner: PATH, toolchain, time window and user activity."""
import datetime
import os
import re
import stat

import kit
import runner_native
import runner_state
import runner_status
import toolchain_line

# ---------------------------------------------------------------- PATH and toolchain

_REGISTRY_ENVIRONMENTS = (
    ('HKEY_LOCAL_MACHINE', r'SYSTEM\CurrentControlSet\Control\Session Manager\Environment'),
    ('HKEY_CURRENT_USER', 'Environment'),
)


def _registry_value(scope, name, expand=True):
    """Windows only: the text of an environment variable of the machine (scope 0) or of
    the user (scope 1) in the registry, or None. 'expand' replaces the %VAR% of a
    REG_EXPAND_SZ value with the process environment, as .NET does."""
    import winreg
    root, path = _REGISTRY_ENVIRONMENTS[scope]
    try:
        with winreg.OpenKey(getattr(winreg, root), path) as key:
            value, kind = winreg.QueryValueEx(key, name)
    except OSError:
        return None
    if not isinstance(value, str):
        return None
    if expand and kind == winreg.REG_EXPAND_SZ:
        value = winreg.ExpandEnvironmentStrings(value)
    return value


def _expand_process_variables(text):
    """%VAR% replaced with the process environment, as .NET does outside Windows: a name
    that is not set stays, and its closing % can open the next name."""
    result = []
    last = 0
    while last < len(text):
        position = text.find('%', last + 1)
        if position < 0:
            break
        if text[last] == '%':
            value = os.environ.get(text[last + 1:position])
            if value is not None:
                result.append(value)
                last = position + 1
                continue
        result.append(text[last:position])
        last = position
    result.append(text[last:])
    return ''.join(result)


def expand_path_entry(entry=''):
    """Expands %VAR% with the process environment, then, for a variable created after the
    parent process started, with the user and machine variables."""
    entry = str(entry or '')
    if os.name != 'nt':
        return _expand_process_variables(entry)
    import winreg

    def later(match):
        for scope in (1, 0):
            value = _registry_value(scope, match.group(1))
            if value:
                return value
        return match.group(0)
    return re.sub('%([^%]+)%', later, winreg.ExpandEnvironmentStrings(entry))


def join_path_values(values=None):
    """Joins PATH values in order, without empty or repeated entries."""
    if values is None:
        values = []
    elif isinstance(values, str):
        values = [values]
    seen = set()
    entries = []
    for entry in ';'.join('' if value is None else str(value) for value in values).split(';'):
        entry = entry.strip()
        key = entry.rstrip('\\').upper()
        if entry and key not in seen:
            seen.add(key)
            entries.append(entry)
    return ';'.join(entries)


def update_process_path():
    """The parent process may have started before a tool was installed: take the machine
    and user PATH from the registry, then keep the entries that only this process has.
    Windows only: on Linux, the systemd unit written by register-runner sets PATH."""
    if os.name != 'nt':
        return
    registry = []
    for scope in (0, 1):
        raw = _registry_value(scope, 'Path', expand=False) or ''
        registry += [expand_path_entry(entry) for entry in raw.split(';')]
    os.environ['PATH'] = join_path_values(registry + [os.environ.get('PATH', '')])


def get_command_names(command_line=''):
    """The program a toolchain line, or an entry of toolchain.allow, starts: npm for
    'npm run build', in a list. Empty for a text that is not a program and its arguments
    (toolchain_line.split refuses it)."""
    try:
        words = toolchain_line.split(command_line, prefix=True)
    except kit.KitError:
        return []
    return words[:1]


def test_shell_script(path=''):
    """Linux only: true if Bash can run the file itself, which needs a shebang and the
    execute bit."""
    if not os.path.isfile(path):
        return True
    if not os.stat(path).st_mode & stat.S_IXUSR:
        return False
    with open(path, 'rb') as handle:
        first = handle.readline()
    return first.decode('utf-8-sig', errors='replace').startswith('#!')


def _find_commands(names):
    """Those of 'names' that can be started (toolchain_line.find_program): a file of the
    project for a name with a folder (script paths such as ./tools/test.py are relative to
    the project), else a program of PATH."""
    return [name for name in names if toolchain_line.find_program(name, runner_state.PROJECT_DIR)]


def test_toolchain():
    """Only warns, so that the log explains a later failure."""
    toolchain = runner_native.get_opt(runner_state.CONFIG, 'toolchain')
    lines = [str(runner_native.get_opt(toolchain, key, '') or '') for key in ('test', 'testChanged')]
    allow = runner_native.get_opt(toolchain, 'allow', [])
    allow = [str(entry) for entry in (allow if isinstance(allow, (list, tuple)) else [allow])]
    names = []
    # A test line is whole, as the runner starts it; an entry of allow is the start of a line.
    for entry, prefix in [(line, False) for line in lines if line.strip()] + [(entry, True) for entry in allow]:
        try:
            words = toolchain_line.split(entry, prefix=prefix)
        except kit.KitError as error:
            runner_status.write_log('Warning: {}'.format(error))
            continue
        for name in words[:1]:
            if name.lower() not in [known.lower() for known in names]:
                names.append(name)
    names.sort(key=str.lower)
    found = _find_commands(names)
    for name in names:
        if name not in found:
            runner_status.write_log((
                "Warning: command '{}' (toolchain.test or toolchain.allow) not found. A ticket that needs it may fail."
            ).format(name))
        elif os.name != 'nt' and name.lower().endswith('.ps1') and not test_shell_script(
                os.path.join(runner_state.PROJECT_DIR, name)):
            # A project's own .ps1 script (see toolchain_line.py, which still runs one). The
            # implementer calls it through Bash, which needs a shebang and the execute bit.
            runner_status.write_log((
                "Warning: '{}' (toolchain.test or toolchain.allow) cannot run from Bash. Start it with "
                "'#!/usr/bin/env pwsh' and make it executable (see docs/runner.md)."
            ).format(name))


# ---------------------------------------------------------------- checks

_TIME_SPAN = re.compile(
    r'\s*(-)?(?:(\d+)|(?:(\d+)[.:])?(\d+):(\d+):(\d+)(?:\.(\d+))?|(?:(\d+)\.)?(\d+):(\d+))\s*$')


def _parse_time_span(text):
    """A duration as .NET's TimeSpan.Parse reads it: [d.]hh:mm[:ss[.fffffff]], or a number
    of days alone. Raises ValueError for another text."""
    match = _TIME_SPAN.match(str(text) if text is not None else '')
    if not match:
        raise ValueError('Not a time of day: {!r} (expected hh:mm).'.format(text))
    sign, alone, days, hours, minutes, seconds, fraction, short_days, short_hours, short_minutes = match.groups()
    if alone is not None:
        span = datetime.timedelta(days=int(alone))
    else:
        if hours is None:
            days, hours, minutes, seconds = short_days, short_hours, short_minutes, '0'
        fraction = fraction or ''
        if int(hours) > 23 or int(minutes) > 59 or int(seconds) > 59 or len(fraction) > 7:
            raise ValueError('Not a time of day: {!r} (expected hh:mm).'.format(text))
        span = datetime.timedelta(days=int(days or 0), hours=int(hours), minutes=int(minutes), seconds=int(seconds),
                                  microseconds=int(fraction.ljust(7, '0')[:6] or 0))
    return -span if sign else span


def test_in_window():
    window = runner_native.get_opt(runner_state.CONFIG, 'window')
    if not window:
        return True
    local = kit.utc_now().astimezone()
    now = datetime.timedelta(hours=local.hour, minutes=local.minute, seconds=local.second,
                             microseconds=local.microsecond)
    start = _parse_time_span(runner_native.get_opt(window, 'start'))
    end = _parse_time_span(runner_native.get_opt(window, 'end'))
    if start <= end:
        return start <= now < end
    return now >= start or now < end


def test_runner_worktree_key(key=''):
    """Claude Code stores transcripts in ~/.claude/projects/<path with non-alphanumerics
    as ->. True for the transcript folder of a runner worktree in any project, such as
    D--Projects-sky-hopper-worktrees-issue-3 for D:\\Projects\\sky-hopper.worktrees\\issue-3."""
    return bool(re.search(
        r'-worktrees-((issue|security|review)-\d+|security-sweep|improver|designer-(propose|sync)|gardener'
        r'|playtester|marketing)$', str(key or ''), re.IGNORECASE))


def _hidden(entry):
    """True for an entry that a PowerShell listing leaves out: a dot name outside Windows,
    the hidden attribute on Windows."""
    if os.name != 'nt':
        return entry.name.startswith('.')
    try:
        return bool(entry.stat().st_file_attributes & stat.FILE_ATTRIBUTE_HIDDEN)
    except OSError:
        return False


def _entries(folder):
    try:
        with os.scandir(folder) as found:
            return sorted((entry for entry in found if not _hidden(entry)), key=lambda entry: entry.name)
    except OSError:
        return []


def test_user_active():
    """The user counts as active if one of their Claude transcripts changed recently.
    Transcripts of every tgma runner worktree (<repo>.worktrees/issue-<n> or security-<n>,
    in any project) are ignored, so that runners of several projects do not pause each
    other."""
    minutes = runner_native._int(runner_native.get_opt(runner_state.CONFIG, 'pauseWhenUserActiveMinutes', 0))
    if runner_state.IGNORE_USER_ACTIVITY or minutes <= 0:
        return False
    user_home = os.environ.get('USERPROFILE' if os.name == 'nt' else 'HOME')
    if not user_home:
        return False
    projects = os.path.join(user_home, '.claude', 'projects')
    if not os.path.exists(projects):
        return False
    since = (kit.utc_now() - datetime.timedelta(minutes=minutes)).timestamp()
    for folder in _entries(projects):
        if not folder.is_dir() or test_runner_worktree_key(folder.name):
            continue
        for file in _entries(folder.path):
            name = file.name.lower() if os.name == 'nt' else file.name
            try:
                if name.endswith('.jsonl') and file.is_file() and file.stat().st_mtime > since:
                    return True
            except OSError:
                continue
    return False
