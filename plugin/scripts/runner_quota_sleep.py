"""Quota and sign-in failures of a Claude run, the quota reset time, and the sleep and wake
of the machine.

The wait and the Windows parts (keep-awake, the WakeToRun setting of the scheduled task, the wake timers of the power plan) go through
small functions that a test replaces: `_sleep`, `_set_thread_execution_state`,
`_get_scheduled_task`, `_set_wake_to_run` and `_has_battery`.
"""
import base64
import datetime
import math
import os
import re
import subprocess
import time as _time
import zoneinfo

import backends
import cross_review
import kit
import runner
import runner_native
import runner_queue
import runner_state
import runner_status


def _windows():
    return os.name == 'nt'


def _sleep(seconds):
    """The wait of wait_until. Tests replace it."""
    _time.sleep(seconds)


def _powershell(script, **variables):
    """Runs a Windows PowerShell script, its values given as environment variables, and
    returns the kit.Result."""
    encoded = base64.b64encode(script.encode('utf-16-le')).decode('ascii')
    # Windows PowerShell 5.1 is part of Windows: this system call needs nothing installed.
    return kit.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-OutputFormat', 'Text',
                    '-EncodedCommand', encoded], env=dict(os.environ, **variables))


def test_quota_message(text=''):
    return bool(re.search(
        r'(usage limit|rate.?limit|limit reached|hit your .{0,20}limit|limit will reset|resets? at|out of (extra )?usage|quota)',
        str(text or ''), re.IGNORECASE))


def test_auth_failure(text='', json=None):
    """A failed Claude run that is not about the ticket: the sign-in expired, or the API
    failed before any turn was done. It stops the runner and blocks no ticket. 'text' is the
    result and stderr only: the stream output may quote code that mentions OAuth."""
    if re.search(r'(failed to authenticate|oauth|authentication_error|run /login)', str(text or ''), re.IGNORECASE):
        return True
    reason = str(runner_native.get_opt(json, 'terminal_reason', ''))
    return reason.lower() == 'api_error' and runner_native._int(runner_native.get_opt(json, 'num_turns', 0)) <= 1


# ---------------------------------------------------------------- quota reset

_ZONE_TIME_SCRIPT = r'''
$ErrorActionPreference = 'Stop'
$null = [Windows.Globalization.Calendar, Windows.Globalization, ContentType = WindowsRuntime]
$calendar = New-Object Windows.Globalization.Calendar
$calendar.ChangeCalendarSystem('GregorianCalendar')
$calendar.ChangeClock('24HourClock')
$calendar.ChangeTimeZone($env:TGMA_ZONE)
$calendar.SetDateTime([DateTimeOffset]::Parse($env:TGMA_INSTANT, [Globalization.CultureInfo]::InvariantCulture))
'{0:D4}-{1:D2}-{2:D2}T{3:D2}:{4:D2}' -f $calendar.Year, $calendar.Month, $calendar.Day, $calendar.Hour, $calendar.Minute
'''


def _windows_zone_time(instant, zone):
    """convert_to_zone_time through the Windows calendar, which knows the IANA names when
    Python has no time zone data (on Windows, zoneinfo needs the tzdata package)."""
    done = _powershell(_ZONE_TIME_SCRIPT, TGMA_ZONE=zone, TGMA_INSTANT=kit.format_time(instant))
    lines = [line.strip() for line in done.lines if line.strip()]
    if done.code != 0 or not lines:
        raise kit.KitError('Unknown time zone {}.'.format(zone))
    return datetime.datetime.strptime(lines[-1], '%Y-%m-%dT%H:%M')


def convert_to_zone_time(instant=None, zone=''):
    """Clock time, to the minute, of an instant in a zone named as Claude Code prints it
    (IANA, such as Europe/London): a datetime without zone. Raises on an unknown zone."""
    try:
        there = instant.astimezone(zoneinfo.ZoneInfo(zone))
    except zoneinfo.ZoneInfoNotFoundError:
        if not _windows():
            raise
        return _windows_zone_time(instant, zone)
    return there.replace(tzinfo=None, second=0, microsecond=0)


def convert_from_zone_time(clock=None, zone=''):
    """The instant at which the clocks of a zone show 'clock'."""
    instant = clock.replace(tzinfo=datetime.timezone.utc)
    # The second pass corrects an offset that changes between the two instants (DST).
    for _ in (1, 2):
        instant = instant + (clock - convert_to_zone_time(instant, zone))
    return instant


_QUOTA_MESSAGE = re.compile(
    r"^\s*You(?:'ve hit your [^\r\n]{1,60}?|'re out of usage credits) \S{1,3} resets (?P<time>[^(\r\n]{1,30}?)"
    r" \((?P<zone>[A-Za-z0-9_+/-]+)\)", re.IGNORECASE | re.MULTILINE)
# "10:10pm" or "5pm" within 24 hours, else "Dec 3, 5pm" or "Jan 2, 2027, 5:30pm".
_QUOTA_TIME = re.compile(
    r'^(?:(?P<month>[a-z]{3}) (?P<day>[0-9]{1,2})(?:, (?P<year>[0-9]{4}))?(?:,| at) )?'
    r'(?P<hour>1[0-2]|[1-9])(?::(?P<minute>[0-5][0-9]))? ?(?P<half>[ap]m)$', re.IGNORECASE)
_MONTHS = ('jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec')


def get_quota_reset(text='', now=None):
    """The reset time in Claude's quota message, in local time, or None if it cannot be
    read. The messages are quoted in docs/runner.md. The separator is matched loosely,
    because it is not ASCII. 'now' is the current time by default."""
    now = now or kit.utc_now()
    message = _QUOTA_MESSAGE.search(str(text or ''))
    if not message:
        return None
    zone = message.group('zone')
    parts = _QUOTA_TIME.search(message.group('time'))
    if not parts:
        return None
    try:
        hour = int(parts.group('hour')) % 12
        if parts.group('half').lower() == 'pm':
            hour += 12
        today = convert_to_zone_time(now, zone).replace(hour=0, minute=0)
        date = today
        if parts.group('month'):
            name = parts.group('month').lower()
            month = _MONTHS.index(name) + 1 if name in _MONTHS else 0
            year = int(parts.group('year')) if parts.group('year') else today.year
            date = datetime.datetime(year, month, int(parts.group('day')))
        clock = date + datetime.timedelta(hours=hour, minutes=int(parts.group('minute') or 0))
        reset = convert_from_zone_time(clock, zone)
        # A time a few minutes old is a reset that has just happened.
        oldest = now - datetime.timedelta(minutes=5)
        if reset < oldest and not parts.group('month'):
            reset = convert_from_zone_time(clock + datetime.timedelta(days=1), zone)
        if reset < oldest:
            return None
        return reset.astimezone()
    except Exception:
        return None


def save_quota_reset(reset=None):
    """Saves the reset time, with its offset. Without one, forgets the saved one."""
    file = runner_state.QUOTA_FILE
    if reset:
        if reset.tzinfo is None:
            reset = reset.astimezone()
        runner_status.write_utf8_file(file, runner_status._round_trip(reset))
    elif os.path.exists(file):
        os.remove(file)


def read_quota_reset():
    """The saved reset time, past or future, or None."""
    file = runner_state.QUOTA_FILE
    if not os.path.exists(file):
        return None
    with open(file, encoding='utf-8-sig') as stream:
        return kit.parse_time(stream.read())


def _format_resume(resume):
    """The date is added when the time alone would be ambiguous."""
    local = resume.astimezone()
    at = local.strftime('%H:%M')
    if (local - kit.utc_now()).total_seconds() / 3600 >= 24:
        at += ' on ' + local.strftime('%Y-%m-%d')
    return at


def format_quota_reason(resume=None):
    """Why a lane is free when no backend can work (runner_status.set_lane_reason)."""
    if resume and resume > kit.utc_now():
        return 'backend quota reached until {}'.format(_format_resume(resume))
    return 'backend quota reached'


def set_quota_status(resume=None):
    """The paused status shown from a quota hit until the runner works again."""
    at = _format_resume(resume)
    runner_status.set_lane_reason(format_quota_reason(resume))
    runner_status.set_agent_status(runner_state.SLOT['role'], 'paused', 'Quota reached: resumes at {}'.format(at))


def wait_until(time=None, watch_claude_quota=False, watch_scripts=False):
    """Waits until the given time, or until the pause flag appears. Reads the clock at each
    step, so that time spent asleep counts. With 'watch_claude_quota', also ends when the
    Claude quota reset is gone (file deleted, or a newer successful run in any project):
    returns True then. With 'watch_scripts', also ends when the runner scripts changed."""
    while not runner_status.test_paused():
        if watch_scripts and runner.test_scripts_changed():
            break
        left = (time - kit.utc_now()).total_seconds()
        if left <= 0:
            break
        _sleep(int(math.ceil(min(left, 30))))
        if watch_claude_quota and not test_claude_quota_pending():
            return True
    return False


def test_claude_quota_pending():
    """True while a future Claude subscription reset is saved and no newer success cleared
    it."""
    claude = [backend for backend in runner_native._list(backends.get_backends())
              if str(runner_native.get_opt(backend, 'kind', '')).lower() == 'subscription'][:1]
    if not claude:
        return True
    reset = backends.read_backend_reset(claude[0])
    return bool(reset and reset > kit.utc_now())


# ---------------------------------------------------------------- sleep and wake

_ES_CONTINUOUS = 2147483648                # ES_CONTINUOUS
_ES_KEEP_AWAKE = 2147483649                # ES_CONTINUOUS | ES_SYSTEM_REQUIRED


def _set_thread_execution_state(flags):
    """SetThreadExecutionState of kernel32: the earlier state, 0 when Windows refuses."""
    import ctypes
    call = ctypes.windll.kernel32.SetThreadExecutionState
    call.argtypes = [ctypes.c_uint]
    call.restype = ctypes.c_uint
    return call(flags)


def _start_caffeinate():
    """macOS: no idle sleep while this process runs. The screen still turns off."""
    return subprocess.Popen(['caffeinate', '-i', '-w', str(os.getpid())], stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


_caffeinate = None


def _keep_mac_awake(on):
    global _caffeinate
    if on and _caffeinate is None:
        _caffeinate = _start_caffeinate()
    elif not on and _caffeinate is not None:
        _caffeinate.terminate()
        _caffeinate.wait()
        _caffeinate = None


def set_keep_awake(on=False):
    """While on, Windows does not go to sleep when idle. ES_DISPLAY_REQUIRED is left out on
    purpose: the screen still turns off and the session can lock. The state belongs to the
    calling thread (the one that runs the whole runner) and ends with the process.
    On macOS, caffeinate does the same. On Linux, the runner does not keep the machine awake
    (see docs/runner.md)."""
    if not _windows() and not kit.on_mac():
        return
    try:
        if kit.on_mac():
            _keep_mac_awake(on)
            return
        flags = _ES_KEEP_AWAKE if on else _ES_CONTINUOUS
        if _set_thread_execution_state(flags) == 0:
            runner_status.write_log('Warning: Windows refused to change the keep-awake state.')
    except Exception as error:
        runner_status.write_log('Warning: could not change the keep-awake state: {}'.format(error))


def test_work_remains():
    """True if a later run has something to do."""
    # A quota pause with a known reset, on any backend: a later start goes on with the work.
    if backends.test_backend_reset_pending() or runner_queue.test_tool_hold_pending():
        return True
    # A ready issue with an open dependency, or from an untrusted author, is not work, and
    # neither is one that risks a conflict. Read only: the end of a run (paused for the user,
    # outside the window, error) blocks nothing.
    if runner_queue.get_next_issue(read_only=True):
        return True
    accepted = runner_native._list(runner_native.invoke_gh_json(
        ['pr', 'list', '--state', 'open', '--label', 'merge:when-green', '--limit', kit.GH_EXISTS_LIMIT, '--json', 'number']))
    if accepted:
        return True
    pending = runner_native._list(runner_native.invoke_gh_json(
        ['pr', 'list', '--state', 'open', '--label', cross_review.CROSS_REVIEW_LABEL, '--limit', kit.GH_EXISTS_LIMIT, '--json', 'number']))
    return len(pending) > 0


_GET_TASK_SCRIPT = r'''
$task = Get-ScheduledTask -TaskName $env:TGMA_TASK_NAME -ErrorAction SilentlyContinue | Select-Object -First 1
if ($task) {
    'Path=' + $task.TaskPath
    'Wake=' + [bool]$task.Settings.WakeToRun
}
'''

_SET_TASK_SCRIPT = r'''
$ErrorActionPreference = 'Stop'
$task = Get-ScheduledTask -TaskName $env:TGMA_TASK_NAME -TaskPath $env:TGMA_TASK_PATH | Select-Object -First 1
$task.Settings.WakeToRun = ($env:TGMA_TASK_WAKE -eq '1')
Set-ScheduledTask -TaskName $env:TGMA_TASK_NAME -TaskPath $task.TaskPath -Settings $task.Settings | Out-Null
'''


def _get_scheduled_task(name):
    """The scheduled task of that name: {'task_path', 'wake_to_run'}, or None without one."""
    done = _powershell(_GET_TASK_SCRIPT, TGMA_TASK_NAME=name)
    values = dict(line.split('=', 1) for line in done.lines if '=' in line)
    if 'Path' not in values:
        return None
    return {'task_path': values['Path'].strip(), 'wake_to_run': values.get('Wake', '').strip().lower() == 'true'}


def _set_wake_to_run(name, task_path, wake):
    done = _powershell(_SET_TASK_SCRIPT, TGMA_TASK_NAME=name, TGMA_TASK_PATH=task_path, TGMA_TASK_WAKE='1' if wake else '0')
    if done.code != 0:
        raise kit.KitError((done.err + done.out).strip() or 'Set-ScheduledTask failed (exit code {}).'.format(done.code))


def update_wake_to_run():
    """Lets the scheduled task wake the PC only when work remains. Does nothing without a
    task. If GitHub cannot be reached, the setting stays as it was. Windows only: a systemd
    timer does not wake the machine."""
    if not _windows():
        return
    try:
        # Same name as in register_runner.py.
        name = '{} Runner - {}'.format(kit.NAME.upper(), os.path.basename(runner_state.PROJECT_DIR))
        task = _get_scheduled_task(name)
        if not task:
            return
        # A paused runner has nothing to wake the PC for.
        wake = bool(not runner_status.test_paused() and test_work_remains())
        if runner_state.DRY_RUN:
            runner_status.write_log('Dry run: would set WakeToRun to {}.'.format(wake))
            return
        if bool(task['wake_to_run']) == wake:
            return
        _set_wake_to_run(name, task['task_path'], wake)
        runner_status.write_log('WakeToRun set to {}.'.format(wake))
    except Exception as error:
        runner_status.write_log('Warning: could not update WakeToRun: {}'.format(error))


def _has_battery():
    """True if the machine has a battery (Win32_Battery)."""
    done = _powershell('@(Get-CimInstance -ClassName Win32_Battery -ErrorAction SilentlyContinue).Count')
    return done.out.strip() not in ('', '0')


def test_wake_timers():
    """Warns once if the power plan keeps scheduled tasks from waking the PC, and again only
    after the timers were enabled in between. Reads the power plan, never changes it.
    Windows only."""
    if not _windows():
        return
    try:
        res = runner_native.invoke_native('powercfg', ['/query', 'SCHEME_CURRENT', 'SUB_SLEEP', 'RTCWAKE'], allow_fail=True)
        # The labels are translated: the last two hex numbers are the current values, plugged
        # in then on battery. 1 is "Enable"; 2 ("Important only") does not cover our task.
        values = [int(value, 16) for value in re.findall(r'0x[0-9a-fA-F]{8}', res.out)]
        if res.code != 0 or len(values) < 2:
            return
        disabled = []
        if values[-2] != 1:
            disabled.append('plugged in')
        if values[-1] != 1 and _has_battery():
            disabled.append('on battery')
        marker = os.path.join(runner_state.STATE_DIR, 'wake-timers-warned')
        if not disabled:
            if os.path.exists(marker):
                os.remove(marker)
            return
        if os.path.exists(marker):
            return
        runner_status.write_log(
            'Warning: Windows wake timers are not enabled ({}), so the runner cannot wake the PC. To enable them: '
            'Control Panel > Power Options > Change plan settings > Change advanced power settings > Sleep > '
            'Allow wake timers > Enable.'.format(', '.join(disabled)))
        runner_status.write_utf8_file(marker, '')
    except Exception as error:
        runner_status.write_log('Warning: could not check the wake timers: {}'.format(error))
