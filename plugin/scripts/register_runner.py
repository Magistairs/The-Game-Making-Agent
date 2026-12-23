"""Registers (or removes) the OS schedule that starts the tgma runner regularly: a Windows
scheduled task, a systemd user timer on Linux, or a launchd job on macOS.

The task runs as the current user, only while they are logged on, so that git, gh and
claude use the user's own credentials. It starts at logon, then every --interval-minutes.
A new start is skipped while a run is still going.
The task is registered without "wake the computer to run" (WakeToRun): the runner turns
it on at the end of a run when work remains, and off otherwise.

On Linux, a service and a timer go to ~/.config/systemd/user. The user's systemd
instance runs while they are logged in, and systemd never starts the service twice at
once. The service gets the PATH of the shell that registers it, so that the runner finds
git, gh and claude: register again after installing a tool somewhere else. A timer does
not wake the machine.

On macOS, a job file goes to ~/Library/LaunchAgents (launchd.py). The job gets the PATH of the
shell that registers it, as on Linux, and does not wake the machine. It starts start_runner.py,
which starts the runner on its own and exits: launchd stops what a job runs when the job is
registered again or removed, and a run at work must go on, as on the other systems.

The Claude Code profile recorded for the project (project_registry.py), else a
CLAUDE_CONFIG_DIR set in the registering shell, goes to the runner too (an Environment line
of the service, an option of the task, a variable of the job), so that its claude calls use that profile.

The schedule starts runner.py with the Python that runs this registration. A schedule
registered by an earlier version starts PowerShell on the former PowerShell runner: registering again
replaces it, under the same name.

One schedule per project: its ticket lanes cover every backend (docs/backends.md#routing).

  --project-dir       Root of the project's main checkout.
  --interval-minutes  How often the runner starts (default: every 15 minutes). Each start
                      exits quickly when there is nothing to do.
  --unregister        Remove the schedule instead of creating it. The project folder may be
                      gone (deleted or moved).
"""
import kit

import argparse
import base64
import os
import re
import sys

import launchd
import project_registry
import ps_compat


def _windows():
    return os.name == 'nt'


def update_project_registry(project_dir, add):
    """Keeps the per-user registry of projects (~/.tgma/projects.json) in step. A failure
    there must not undo the registration."""
    try:
        if add:
            project_registry.add_tgma_project(project_dir)
        else:
            project_registry.remove_tgma_project(project_dir)
    except Exception as error:
        print('WARNING: Could not update {}: {}'.format(project_registry.get_tgma_registry_path(), error), file=sys.stderr)


def get_claude_config_dir(project_dir):
    """The CLAUDE_CONFIG_DIR recorded for the project, else the one of the registering shell,
    absolute (the runner and its agents work in other folders), or None."""
    configured = project_registry.get_project_profile(project_dir) or os.environ.get('CLAUDE_CONFIG_DIR')
    return os.path.abspath(configured) if configured else None


def new_runner_task_action(runner, project_dir, python=None, claude_config_dir=None):
    """What the Windows task starts. The task must show no window, and python.exe opens a
    console: 'conhost.exe --headless' gives it a console that has no window. Only a binary
    signed by Microsoft starts the runner, with no script host (wscript, cscript).

    The price: conhost.exe --headless always exits with 0, so the task's LastTaskResult says
    nothing about the runner. A runner failure is in <project>\\.tgma\\state: a 'Runner error'
    line (or 'runner error' for one ticket) in runner.log, and a 'stopped' state in
    status.json. If Python cannot start runner.py at all (file moved or deleted), nothing is
    written there: only the missing 'Runner started' lines show it."""
    system32 = os.path.join(os.environ.get('SystemRoot') or '', 'System32')
    # A full path: by name alone, a python.exe in the working directory could be run.
    arguments = '--headless "{}" "{}" --project-dir "{}"'.format(python or sys.executable, runner, project_dir)
    if claude_config_dir:
        # A task has no environment of its own: runner.py sets the variable. Trailing
        # backslashes are doubled, else they escape the closing quote.
        arguments += ' --claude-config-dir "{}"'.format(re.sub(r'(\\+)$', r'\1\1', claude_config_dir))
    return {'execute': os.path.join(system32, 'conhost.exe'), 'arguments': arguments, 'working_directory': project_dir}


# ---------------------------------------------------------------- Linux

def get_runner_unit_name(project_dir):
    """Same name as in project_registry.py."""
    leaf = re.sub(r'[^A-Za-z0-9_.-]', '-', project_registry._leaf(project_dir))
    return '{}-runner-{}'.format(kit.NAME, leaf)


def convert_to_systemd_word(value):
    """A quoted word for a unit file. systemd reads %x as a specifier, and in ExecStart, $X
    as a variable: both are doubled."""
    return '"' + value.replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%').replace('$', '$$') + '"'


def new_runner_systemd_units(runner, project_dir, interval_minutes, python, path, claude_config_dir=None):
    """The service and timer units, as text. Same schedule and time limit as the Windows
    task."""
    words = [python, runner, '--project-dir', project_dir]
    what = 'tgma runner'
    described = project_dir.replace('%', '%%')
    environment = ['PATH={}'.format(path)]
    if claude_config_dir:
        environment.append('CLAUDE_CONFIG_DIR={}'.format(claude_config_dir))
    service = '\n'.join([
        '[Unit]',
        'Description={} for {}'.format(what, described),
        '',
        '[Service]',
        'Type=oneshot',
        'WorkingDirectory={}'.format(described),
        *['Environment={}'.format(convert_to_systemd_word(variable)) for variable in environment],
        'ExecStart={}'.format(' '.join(convert_to_systemd_word(word) for word in words)),
        # Long, because one run can span several 5-hour quota windows.
        'TimeoutStartSec=7d',
        '',
    ])
    timer = '\n'.join([
        '[Unit]',
        'Description=Starts the {} for {} every {} minutes'.format(what, described, interval_minutes),
        '',
        '[Timer]',
        'OnActiveSec=1min',
        'OnUnitActiveSec={}min'.format(interval_minutes),
        '',
        '[Install]',
        'WantedBy=timers.target',
        '',
    ])
    return {'service': service, 'timer': timer}


def invoke_systemctl(arguments):
    done = kit.run(['systemctl', '--user'] + list(arguments))
    for text in (done.out, done.err):
        if text.strip():
            print(text.rstrip('\r\n'))
    if done.code != 0:
        raise kit.KitError('systemctl --user {} failed with exit code {}.'.format(' '.join(arguments), done.code))


def get_systemd_user_folder():
    config_home = os.environ.get('XDG_CONFIG_HOME')
    if not config_home:
        config_home = os.path.join(os.environ.get('HOME') or '', '.config')
    return os.path.join(config_home, 'systemd', 'user')


def remove_runner_timer(unit):
    folder = get_systemd_user_folder()
    timer_path = os.path.join(folder, '{}.timer'.format(unit))
    if os.path.exists(timer_path):
        invoke_systemctl(['disable', '--now', '{}.timer'.format(unit)])
    for path in (os.path.join(folder, '{}.service'.format(unit)), timer_path):
        try:
            os.remove(path)
        except OSError:
            pass
    print("Removed systemd user timer '{}'.".format(unit))


def register_runner_timer(project_dir, interval_minutes=15):
    unit = get_runner_unit_name(project_dir)
    folder = get_systemd_user_folder()
    units = new_runner_systemd_units(os.path.join(kit.SCRIPTS_DIR, 'runner.py'), project_dir, interval_minutes,
                                     sys.executable, os.environ.get('PATH') or '', get_claude_config_dir(project_dir))
    os.makedirs(folder, exist_ok=True)
    for extension, text in (('service', units['service']), ('timer', units['timer'])):
        with open(os.path.join(folder, '{}.{}'.format(unit, extension)), 'w', encoding='utf-8', newline='') as stream:
            stream.write(text)
    invoke_systemctl(['daemon-reload'])
    invoke_systemctl(['enable', '--now', '{}.timer'.format(unit)])
    print("Registered systemd user timer '{}' (every {} minutes).".format(unit, interval_minutes))


# ---------------------------------------------------------------- macOS

def register_runner_job(project_dir, interval_minutes=15):
    label = get_runner_unit_name(project_dir)
    profile = get_claude_config_dir(project_dir)
    launchd.write_job(label, [sys.executable, os.path.join(kit.SCRIPTS_DIR, 'start_runner.py'), '--project-dir', project_dir],
                      project_dir, interval_minutes * 60, {'CLAUDE_CONFIG_DIR': profile} if profile else None)
    launchd.load(label)
    print("Registered launchd job '{}' (at login and every {} minutes).".format(label, interval_minutes))


def remove_runner_job(label):
    if launchd.remove_job(label):
        print("Removed launchd job '{}'.".format(label))


# ---------------------------------------------------------------- Windows

# The task scheduler is reached through Windows PowerShell, which every Windows has. The
# values come in TGMA_TASK_* environment variables, never in the script text.

# The task's triggers (every interval without end, and when the user logs on) and settings
# (no new start while a run is still going, so both triggers firing together start one
# runner; the runner lock covers the rest). The time limit is long because one run can span
# several 5-hour quota windows. -Force replaces a task of the same name.
_TASK_REGISTER = '''$ErrorActionPreference = 'Stop'
$action = New-ScheduledTaskAction -Execute $env:TGMA_TASK_EXECUTE -Argument $env:TGMA_TASK_ARGUMENTS -WorkingDirectory $env:TGMA_TASK_DIR
$trigger = @(
    New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes ([int]$env:TGMA_TASK_INTERVAL))
    New-ScheduledTaskTrigger -AtLogOn -User $env:TGMA_TASK_USER
)
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Days 7) -WakeToRun:$false
$principal = New-ScheduledTaskPrincipal -UserId $env:TGMA_TASK_USER -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName $env:TGMA_TASK_NAME -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Description $env:TGMA_TASK_DESCRIPTION -Force | Out-Null
'''

_TASK_REMOVE = '''$ErrorActionPreference = 'Stop'
if (-not (Get-ScheduledTask -TaskName ([WildcardPattern]::Escape($env:TGMA_TASK_NAME)) -ErrorAction SilentlyContinue)) { exit 0 }
Unregister-ScheduledTask -TaskName $env:TGMA_TASK_NAME -Confirm:$false
'removed'
'''


def invoke_task_script(script, values=None):
    """Runs a script of the task scheduler and returns its output lines. 'values' are its
    TGMA_TASK_* variables. Raises kit.KitError when it fails."""
    encoded = base64.b64encode(script.encode('utf-16-le')).decode('ascii')
    # Windows PowerShell 5.1 is part of Windows: this system call needs nothing installed.
    done = kit.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-OutputFormat', 'Text', '-EncodedCommand', encoded],
                   env=dict(os.environ, **(values or {})))
    if done.code != 0:
        raise kit.KitError('The task scheduler command failed with exit code {}. {}'.format(done.code, done.err.strip()).strip())
    return done.lines


def register_runner_task(project_dir, interval_minutes=15):
    task_name = project_registry.get_runner_schedule_name(project_dir)
    action = new_runner_task_action(os.path.join(kit.SCRIPTS_DIR, 'runner.py'), project_dir,
                                    claude_config_dir=get_claude_config_dir(project_dir))
    user = '{}\\{}'.format(os.environ.get('USERDOMAIN') or '', os.environ.get('USERNAME') or '')
    invoke_task_script(_TASK_REGISTER, {
        'TGMA_TASK_NAME': task_name,
        'TGMA_TASK_EXECUTE': action['execute'],
        'TGMA_TASK_ARGUMENTS': action['arguments'],
        'TGMA_TASK_DIR': action['working_directory'],
        'TGMA_TASK_INTERVAL': str(interval_minutes),
        'TGMA_TASK_USER': user,
        'TGMA_TASK_DESCRIPTION': 'Runs the tgma runner for {} at logon and every {} minutes.'.format(project_dir, interval_minutes),
    })
    print("Registered scheduled task '{}' (at logon and every {} minutes).".format(task_name, interval_minutes))


# The output is UTF-8, as kit.run reads it: a path may hold an accent.
_TASK_READ = '''$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false
$task = Get-ScheduledTask -TaskName ([WildcardPattern]::Escape($env:TGMA_TASK_NAME)) -ErrorAction SilentlyContinue
if (-not $task) { exit 0 }
foreach ($action in $task.Actions) { 'Arguments=' + $action.Arguments }
foreach ($trigger in $task.Triggers) { if ($trigger.Repetition.Interval) { 'Interval=' + $trigger.Repetition.Interval } }
'''


def get_schedule(project_dir):
    """{'runner': the runner script the project's registered schedule starts, 'interval': its
    minutes, 'project': the folder it runs, or None when it does not say}, or None when the
    project has no schedule. The schedule is found by name, which folders of the same last part
    share. Raises kit.KitError when it cannot be read."""
    if _windows():
        text = '\n'.join(invoke_task_script(_TASK_READ, {'TGMA_TASK_NAME': project_registry.get_runner_schedule_name(project_dir)}))
        if not text.strip():
            return None
        command = re.search(r'^Arguments=(.*)$', text, re.MULTILINE)
        words = re.findall(r'"([^"]*)"', command.group(1)) if command else []
        folder = re.search(r'--project-dir "([^"]*)"', command.group(1)) if command else None
        project = folder.group(1) if folder else None
        # Such as PT15M, PT1H or P1D.
        match = re.search(r'^Interval=P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?)?\s*$', text, re.MULTILINE)
        days, hours, minutes = [int(part or 0) for part in match.groups()] if match else (0, 0, 0)
        interval = (days * 24 + hours) * 60 + minutes
    elif kit.on_mac():
        job = launchd.read_job(get_runner_unit_name(project_dir))
        if job is None:
            return None
        # The job starts the runner through the start_runner.py next to it.
        words = [re.sub(r'(?<=[\\/])start_runner\.py$', 'runner.py', str(word)) for word in job.get('ProgramArguments') or []]
        interval = int(job.get('StartInterval') or 0) // 60
    else:
        unit = os.path.join(get_systemd_user_folder(), get_runner_unit_name(project_dir))
        if not os.path.isfile(unit + '.timer'):
            return None
        command = re.search(r'^ExecStart=(.*)$', kit.read_text(unit + '.service', ''), re.MULTILINE)
        # The reverse of convert_to_systemd_word.
        words = [re.sub(r'\\(.)|%(%)|\$(\$)', lambda part: part.group(1) or part.group(2) or part.group(3), word)
                 for word in re.findall(r'"((?:[^"\\]|\\.)*)"', command.group(1))] if command else []
        match = re.search(r'^OnUnitActiveSec=(\d+)min\s*$', kit.read_text(unit + '.timer', ''), re.MULTILINE)
        interval = int(match.group(1)) if match else 0
    # Any extension: an earlier version of the kit had another one than .py.
    runners = [word for word in words if re.search(r'[\\/]runner\.\w+$', word)]
    if not runners or not interval:
        raise kit.KitError('the runner schedule of {} could not be read'.format(project_dir))
    if not _windows():
        project = words[words.index('--project-dir') + 1] if '--project-dir' in words[:-1] else None
    return {'runner': runners[0], 'interval': interval, 'project': project}


def remove_runner_task(task_name):
    if 'removed' in invoke_task_script(_TASK_REMOVE, {'TGMA_TASK_NAME': task_name}):
        print("Removed scheduled task '{}'.".format(task_name))


# ---------------------------------------------------------------- main

def register(project_dir, interval_minutes=15, unregister=False):
    """Registers the schedule of a project, or removes it. 'project_dir' is absolute."""
    on_windows = _windows()
    if unregister:
        if on_windows:
            remove_runner_task(project_registry.get_runner_schedule_name(project_dir))
        elif kit.on_mac():
            remove_runner_job(get_runner_unit_name(project_dir))
        else:
            remove_runner_timer(get_runner_unit_name(project_dir))
            invoke_systemctl(['daemon-reload'])
        update_project_registry(project_dir, False)
        return

    if on_windows:
        register_runner_task(project_dir, interval_minutes)
    elif kit.on_mac():
        register_runner_job(project_dir, interval_minutes)
    else:
        register_runner_timer(project_dir, interval_minutes)
    update_project_registry(project_dir, True)
    # A disabled project (disable_project.py) is enabled again.
    for path in kit.disabled_markers(kit.state_dir(project_dir)):
        os.remove(path)
    print('Remove it with: python3 register_runner.py --project-dir "{}" --unregister'.format(project_dir))


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description='Registers or removes the OS schedule that starts the tgma runner.')
    parser.add_argument('--project-dir', required=True)
    parser.add_argument('--interval-minutes', type=int, default=15)
    parser.add_argument('--unregister', action='store_true')
    options = parser.parse_args(argv)
    try:
        # The schedule of a folder that is gone must still be removable: its name needs the
        # path text only.
        resolve = os.path.abspath if options.unregister else ps_compat.resolve_path
        register(resolve(options.project_dir), options.interval_minutes, options.unregister)
    except (FileNotFoundError, kit.KitError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
