"""Starts runner.py detached in the background for a project, if it is not already running.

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

import ps_compat
import runner_queue


def get_lock_pid(lock_file):
    """The PID written in the lock file of the runner, or 0."""
    try:
        with open(lock_file, 'r', encoding='utf-8-sig', errors='replace') as stream:
            return int(stream.read().strip())
    except (OSError, ValueError):
        return 0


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

    lock_file = kit.project_path(project_dir, 'state', 'runner.lock')
    if os.path.exists(lock_file):
        lock_pid = get_lock_pid(lock_file)
        if lock_pid > 0 and runner_queue.test_process_alive(lock_pid):
            print('The runner is already running.')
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
