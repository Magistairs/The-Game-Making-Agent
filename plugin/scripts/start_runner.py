"""Starts runner.py detached in the background for a project, if it is not already running,
paused or disabled, its timer or task is not off, and its schedule does not start the runner of
another install of the plugin (another version, perhaps with another Claude profile).

  --project-dir           Root of the project's main checkout.
  --max-tickets           Optional maximum number of tickets to run before exiting (0 means
                          no limit).
  --ignore-user-activity  Pass --ignore-user-activity to runner.py so it starts immediately
                          during an interactive session.
  --print                 Say what would be done, without starting anything.
"""
import kit

import argparse
import os
import subprocess
import sys

import pause_flag
import project_registry
import ps_compat
import register_runner


def get_lock_pid(lock_file):
    """The PID written in the lock file of the runner, or 0."""
    try:
        with open(lock_file, 'r', encoding='utf-8-sig', errors='replace') as stream:
            return int(stream.read().strip())
    except (OSError, ValueError):
        return 0


def is_running(project_dir):
    """Whether the process named in the runner's lock file is alive."""
    lock_file = kit.project_path(project_dir, 'state', 'runner.lock')
    if not os.path.exists(lock_file):
        return False
    lock_pid = get_lock_pid(lock_file)
    return lock_pid > 0 and kit.process_alive(lock_pid)


def is_timer_off(schedule):
    """Whether the schedule exists but was stopped or disabled in the OS."""
    return schedule['registered'] and not schedule['active']


def _same_path(first, second):
    return os.path.normcase(os.path.realpath(first)) == os.path.normcase(os.path.realpath(second))


def get_other_runner(project_dir):
    """The runner script that the project's schedule starts, when it exists and is not the one
    of this install, else ''. A schedule that cannot be read, or of another folder, gives ''."""
    try:
        schedule = register_runner.get_schedule(project_dir)
    except Exception:
        return ''
    if not schedule or (schedule['project'] and not _same_path(schedule['project'], project_dir)):
        return ''
    if not os.path.isfile(schedule['runner']) or _same_path(schedule['runner'], os.path.join(kit.SCRIPTS_DIR, 'runner.py')):
        return ''
    return schedule['runner']


def get_runner_state(project_dir):
    """'running', 'idle (next pass HH:MM)', 'timer off' or 'not registered', for the present
    and triage briefs. The lock says whether it runs (also when started by hand), the OS
    scheduler the rest."""
    project_dir = os.path.abspath(project_dir)
    if is_running(project_dir):
        return 'running'
    schedule = project_registry.get_runner_schedule(project_dir)
    if not schedule['registered']:
        return 'not registered'
    if is_timer_off(schedule):
        return 'timer off'
    moment = schedule['next']
    if not moment and schedule.get('every'):
        return 'idle (next pass within {} minutes)'.format(schedule['every'])
    return 'idle (next pass {})'.format(moment.astimezone().strftime('%H:%M') if moment else 'unknown')


def start_detached(command, log):
    """Starts the command in its own session, so that it outlives this process and the
    terminal, with its output in 'log'."""
    with open(log, 'wb') as stream:
        subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.STDOUT,
                         start_new_session=True)


def start_hidden(command_line, work_dir):
    """Windows: starts the command line without a window, in the folder."""
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = subprocess.SW_HIDE
    subprocess.Popen(command_line, cwd=work_dir, startupinfo=startup)


def start(project_dir, max_tickets=0, ignore_user_activity=False, print_only=False):
    """Starts the runner of the project, or says what would be started. 'project_dir' is
    absolute."""
    # A trailing backslash would escape the closing quote of the argument on Windows.
    if os.name == 'nt' and len(project_dir) > 3:
        project_dir = project_dir.rstrip('\\')

    if is_running(project_dir):
        print('The runner is already running.')
        return
    # runner.py would exit at once: say so instead of "Started".
    if pause_flag.test_pause_flag(kit.project_path(project_dir, 'state', 'pause')):
        print('The runner is paused: not started.')
        return
    if kit.disabled_markers(kit.project_path(project_dir, 'state')):
        print('The project is disabled: runner not started.')
        return
    # The human stopped the schedule: a start would override that.
    schedule = project_registry.get_runner_schedule(project_dir)
    if is_timer_off(schedule):
        print("The runner's timer is off: not started.")
        return
    other = get_other_runner(project_dir) if schedule['registered'] else ''
    if other:
        print('The schedule of this project starts the runner of another install of the plugin ({}): not started. '
              'It starts by itself at its next pass.'.format(other))
        return

    runner_path = os.path.join(kit.SCRIPTS_DIR, 'runner.py')

    if os.name != 'nt':
        command = [sys.executable, runner_path, '--project-dir', project_dir]
        if max_tickets > 0:
            command += ['--max-tickets', str(max_tickets)]
        if ignore_user_activity:
            command.append('--ignore-user-activity')
        if print_only:
            print('Would start the runner: ' + ' '.join(command))
            return
        state_dir = kit.state_dir(project_dir)
        os.makedirs(state_dir, exist_ok=True)
        start_detached(command, os.path.join(state_dir, 'runner-start.log'))
        print('Started the runner.')
        return

    # Through conhost.exe: python.exe opens a console, and Windows Terminal can keep its
    # window open.
    conhost = os.path.join(os.environ.get('SystemRoot') or '', 'System32', 'conhost.exe')
    arguments = '--headless "{}" "{}" --project-dir "{}"'.format(sys.executable, runner_path, project_dir)
    if max_tickets > 0:
        arguments += ' --max-tickets {}'.format(max_tickets)
    if ignore_user_activity:
        arguments += ' --ignore-user-activity'
    if print_only:
        print('Would start the runner: {} {}'.format(conhost, arguments))
        return
    start_hidden('"{}" {}'.format(conhost, arguments), project_dir)
    print('Started the runner.')


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description='Starts the tgma runner of a project in the background.')
    parser.add_argument('--project-dir', required=True)
    parser.add_argument('--max-tickets', type=int, default=0)
    parser.add_argument('--ignore-user-activity', action='store_true')
    parser.add_argument('--print', action='store_true', dest='print_only')
    options = parser.parse_args(argv)
    try:
        start(ps_compat.resolve_path(options.project_dir), options.max_tickets, options.ignore_user_activity,
              options.print_only)
    except FileNotFoundError as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
