"""Stops the runner of a project at once and leaves it paused.

Sets the pause flag without an end time, then ends every pass of this project's runner with
the processes it started. A timed pause is replaced, so the runner never starts again by
itself; an existing pause without an end is kept. The tickets are taken again once the pause
is lifted, as after any killed run. Deleting the flag resumes. Only the human and the tray
run it: an agent or a skill pauses with pause_runner.py, for a limited time. See
docs/runner/pause-and-quota.md (Stop at once).

Example:
    python3 plugin/scripts/stop_runner.py --project-dir . --by human --reason 'going away'
"""
import kit

import argparse
import os
import re
import signal
import subprocess
import sys
import time

import pause_flag
import ps_compat
import runner
import runner_health
import runner_state
import runner_status
import start_runner

_LOCK_NAME = re.compile(r'^runner(-lane-\d+|-maintenance-\d+)?\.lock$')
# How long an ended pass may take to release its lock.
RELEASE_SECONDS = 10
LIST_ATTEMPTS = 3
# The error of a start time: ages are whole seconds, and a listing takes a moment on Windows.
START_MARGIN_SECONDS = 5


def get_passes(state_dir):
    """The PIDs of the live passes of the project with this state folder: the main run and its
    lanes. Each holds its lock file while it lives, so a PID left in a file by a dead run is
    never used."""
    pids = []
    for name in sorted(os.listdir(state_dir)) if os.path.isdir(state_dir) else []:
        if not _LOCK_NAME.match(name):
            continue
        path = os.path.join(state_dir, name)
        try:
            os.close(runner.open_run_lock(path))
        except runner.LockHeld:
            pids.append(start_runner.get_lock_pid(path))
    return pids


def _signal(pid, number):
    try:
        os.kill(pid, number)
    except OSError:
        pass  # it ended meanwhile; a pass that lives on still holds its lock


def _list_processes():
    """Every process: [(pid, parent pid, start time on the monotonic clock)]. Raises
    kit.KitError when the list cannot be read."""
    for _attempt in range(LIST_ATTEMPTS):
        try:
            processes = runner_health.list_processes()
        except subprocess.TimeoutExpired:
            continue
        if processes:
            now = time.monotonic()
            return [(process['pid'], process['ppid'], now - process['elapsed']) for process in processes]
    raise kit.KitError('the process list could not be read, so an agent may still run')


def end_processes(roots):
    """Ends these processes and all those they started. A parent never sees its child end: a
    pass would take that for a failed run and block the ticket. So each one is held as soon as
    it is found, parents first, until no new child appears: stopped (SIGSTOP), then killed.
    On Windows it is ended at once, as its children still name it as their parent. Raises
    kit.KitError when the processes cannot be listed."""
    windows = os.name == 'nt'
    processes = _list_processes()
    # PID to start time, parents first.
    tree = {pid: started for pid, _parent, started in processes if pid in roots}
    held = 0
    try:
        while True:
            queue = list(tree)
            for parent in queue:
                for pid, of, started in processes:
                    # An older "child" belonged to an earlier process with the same PID (Windows).
                    if (of == parent and pid not in tree and pid != os.getpid()
                            and started >= tree[parent] - START_MARGIN_SECONDS):
                        tree[pid] = started
                        queue.append(pid)
            if held == len(tree):
                break
            for pid in list(tree)[held:]:
                _signal(pid, signal.SIGTERM if windows else signal.SIGSTOP)
            held = len(tree)
            processes = _list_processes()
    finally:
        if not windows:
            for pid in tree:
                _signal(pid, signal.SIGKILL)


def _set_status(activity):
    """status.json as a paused runner leaves it: a role that worked would show as an error."""
    doc = kit.read_json(runner_state.STATUS_FILE)
    if not isinstance(doc, dict):
        return
    agents = doc.get('agents')
    for entry in agents.values() if isinstance(agents, dict) else []:
        if isinstance(entry, dict) and entry.get('state') == 'working':
            last_run = entry.get('lastRun')
            entry.clear()
            entry.update(state='paused', activity=activity, since=runner_status.format_local_time())
            if last_run:
                entry['lastRun'] = last_run
    doc.update(updatedAt=runner_status.format_local_time(), paused=True, laneReasons={})
    runner_status.write_atomic_file(runner_state.STATUS_FILE, kit.to_json(doc))


def stop_runner(project_dir, by, reason=''):
    """Pauses the project, ends its runs, and logs (and prints) one line. Returns the exit
    code: 1 when a run or an agent may still be alive."""
    runner_state.configure(project_dir)
    # The pause first: the scheduled task starts nothing new. A timed one is overwritten in place,
    # so the flag is never missing, and a half-written one reads as a pause without an end.
    flag = pause_flag.get_pause_flag(runner_state.PAUSE_FILE)
    if not flag or flag['left'] is not None:
        pause_flag.set_pause_flag(runner_state.PAUSE_FILE, by, reason, indefinite=True, replaces=flag)
    passes = get_passes(runner_state.STATE_DIR)
    left = []
    problem = ''
    if passes:
        try:
            end_processes(passes)
        except kit.KitError as error:
            problem = ' Warning: {}.'.format(error)
        deadline = time.monotonic() + RELEASE_SECONDS
        left = get_passes(runner_state.STATE_DIR)
        while left and time.monotonic() < deadline:
            time.sleep(0.1)
            left = get_passes(runner_state.STATE_DIR)
    who = '{}{}{}'.format(runner_status.STOP_ACTIVITY, by, ' ({})'.format(reason) if reason else '')
    # Before the status, which is for display only: its failure must not take this line away.
    runner_status.write_log('{}: {} run(s) ended{}.{}'.format(
        who, len(passes) - len(left), ', {} still running'.format(len(left)) if left else '', problem))
    if not left:
        _set_status(who)
    return 1 if left or problem else 0


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--project-dir', required=True)
    parser.add_argument('--by', required=True)
    parser.add_argument('--reason', default='')
    options = parser.parse_args(argv)
    try:
        return stop_runner(ps_compat.resolve_path(options.project_dir), options.by, options.reason)
    except (kit.KitError, FileNotFoundError) as error:
        print(error, file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
