"""macOS: the user's launchd jobs of the kit, one file each in ~/Library/LaunchAgents. The
runner's schedule (register_runner.py) and the tray's start at login (start_tray.py) are such
jobs; project_registry.py reads the first one.

launchd loads every file of that folder when the user logs in, runs the jobs as that user, in
their desktop session, and unloads them at logout: git, gh and claude find the user's own
sign-ins, the Keychain included.
"""
import kit

import os
import plistlib
import time

# launchctl can refuse a job for a moment after the one of the same label was removed.
LOAD_TRIES = 50
LOAD_WAIT_SECONDS = 0.5


def agents_folder():
    return os.path.join(kit.user_home(), 'Library', 'LaunchAgents')


def job_path(label):
    return os.path.join(agents_folder(), label + '.plist')


def domain():
    """The launchd domain of the user's desktop session."""
    return 'gui/{}'.format(os.getuid())


def _launchctl(*arguments):
    return kit.run(['launchctl'] + list(arguments))


def write_job(label, command, folder, interval_seconds=0, environment=None, log=None):
    """Writes the job file: 'command' is started in 'folder' when the job is loaded (so at
    each login), then every 'interval_seconds' when given. 'log' gets its output. Returns
    the path of the file."""
    job = {
        'Label': label,
        'ProgramArguments': list(command),
        'WorkingDirectory': folder,
        # A job has only the PATH of the system, without Homebrew.
        'EnvironmentVariables': dict({'PATH': os.environ.get('PATH') or ''}, **(environment or {})),
        'RunAtLoad': True,
        # Else macOS slows its CPU and disk use, and those of what it starts.
        'ProcessType': 'Interactive',
    }
    if interval_seconds:
        job['StartInterval'] = interval_seconds
    if log:
        os.makedirs(os.path.dirname(log), exist_ok=True)
        job['StandardOutPath'] = job['StandardErrorPath'] = log
    path = job_path(label)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'wb') as stream:
        plistlib.dump(job, stream, sort_keys=False)
    os.chmod(path, 0o644)  # launchd refuses a file that the group can write
    return path


def read_job(label):
    """The job file as a dict, or None when there is none. Raises kit.KitError when it cannot
    be read."""
    try:
        with open(job_path(label), 'rb') as stream:
            job = plistlib.load(stream)
    except FileNotFoundError:
        return None
    except Exception as error:
        raise kit.KitError('{} could not be read: {}'.format(job_path(label), error))
    return job if isinstance(job, dict) else {}


def is_loaded(label):
    """Whether launchd holds the job now. A job turned off in System Settings (Login Items) is
    not."""
    done = _launchctl('print', '{}/{}'.format(domain(), label))
    if done.code == kit.NOT_FOUND:
        raise kit.KitError('launchctl was not found.')
    return done.code == 0


def turn_on(label):
    """Undoes a job turned off by the user. It does not load it."""
    _launchctl('enable', '{}/{}'.format(domain(), label))


def unload(label):
    if is_loaded(label):
        _launchctl('bootout', '{}/{}'.format(domain(), label))


def load(label):
    """Loads the job file, in place of the job of that label, which starts it."""
    unload(label)
    turn_on(label)
    for left in reversed(range(LOAD_TRIES)):
        done = _launchctl('bootstrap', domain(), job_path(label))
        if done.code == 0:
            return
        if left:
            time.sleep(LOAD_WAIT_SECONDS)
    raise kit.KitError('launchctl bootstrap {} failed with exit code {}: {}'.format(
        domain(), done.code, (done.err or done.out).strip()))


def remove_job(label):
    """Unloads the job and removes its file. Returns whether there was one."""
    unload(label)
    try:
        os.remove(job_path(label))
    except FileNotFoundError:
        return False
    return True
