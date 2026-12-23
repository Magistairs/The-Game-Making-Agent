"""Starts the tgma tray icon (tray.py) in the background, if it is not already running. On
Linux the icon needs python3 with gi (python3-gi) and a desktop that shows
StatusNotifierItem icons; on Windows and macOS it needs nothing beyond Python.

--project-dir DIR  Root of the project's main checkout.
--at-logon         Also create a shortcut in the user's Startup folder (on Linux, a .desktop
                   file in ~/.config/autostart; on macOS, a launchd job in
                   ~/Library/LaunchAgents), so that the tray starts at logon. The
                   onboarding does so.
--remove-at-logon  Only remove that logon entry: a running tray is left alone.
--if-at-logon      Linux and macOS: do nothing unless the logon entry of --at-logon exists, and
                   say nothing unless the tray was started. The runner uses it at each
                   start, to bring back a tray that exited or was never shown.
--print            Say what would be done, without starting, creating or removing anything.

The tray and its logon entry get the Claude profile recorded for the project
(project_registry.py), if any.
"""
import kit
import ps_compat

import base64
import os
import re
import shutil
import subprocess
import sys

import launchd
import project_registry
import tray_mutex


def _windows():
    return os.name == 'nt'


def _has_command(name):
    return shutil.which(name) is not None


def _resolve(project_dir):
    """The full path of an existing folder, as Resolve-Path gives it."""
    path = os.path.abspath(project_dir)
    if not os.path.exists(path):
        raise kit.KitError("Cannot find path '{}' because it does not exist.".format(path))
    return path


def get_tray_script():
    """The script that shows the tray icon, the same on every system. The only place that
    names it."""
    return os.path.join(kit.SCRIPTS_DIR, 'tray.py')


def get_claude_config_dir(folder):
    """The CLAUDE_CONFIG_DIR recorded for the project, absolute (the tray starts in another
    folder at logon), or None."""
    profile = project_registry.get_project_profile(folder)
    return os.path.abspath(os.path.join(folder, profile)) if profile else None


# ---------------------------------------------------------------- logon entries

def get_logon_entry_path(folder):
    """Linux: the .desktop file that starts the tray of 'folder' at logon."""
    config_home = os.environ.get('XDG_CONFIG_HOME')
    if not config_home:
        config_home = os.path.join(os.environ.get('HOME') or '', '.config')
    leaf = re.sub(r'[^A-Za-z0-9_.-]', '-', os.path.basename(folder))
    return os.path.join(config_home, 'autostart', '{}-tray-{}.desktop'.format(kit.NAME, leaf))


def get_logon_job(folder):
    """macOS: the name of the launchd job that starts the tray of 'folder' at login."""
    return '{}-tray-{}'.format(kit.NAME, re.sub(r'[^A-Za-z0-9_.-]', '-', os.path.basename(folder)))


def get_logon_shortcut_path(folder):
    """Windows: the shortcut of the Startup folder that starts the tray of 'folder'."""
    leaf = re.split(r'[\\/]', folder)[-1]
    return os.path.join(get_startup_folder(), '{} Tray - {}.lnk'.format(kit.NAME.upper(), leaf))


def get_logon_path(project_dir):
    """What starts the tray of the project at logon on this system (it may not exist)."""
    folder = os.path.abspath(project_dir)
    if _windows():
        return get_logon_shortcut_path(folder.rstrip('\\/'))
    return launchd.job_path(get_logon_job(folder)) if kit.on_mac() else get_logon_entry_path(folder)


def test_tray_running(project_dir):
    """True while the tray of the project runs (its mutex on Windows, tray.py --check
    elsewhere)."""
    folder = _resolve(project_dir)
    if _windows():
        return tray_mutex.test_tray_mutex(folder.rstrip('\\') if len(folder) > 3 else folder)
    python = sys.executable if kit.on_mac() else 'python3'
    return kit.run([python, get_tray_script(), '--project-dir', folder, '--check']).code == 0


def remove_logon_entries(project_dir, print=False):
    """Removes what starts the tray of the project at logon. Returns the lines to show, and
    raises kit.KitError with them when an entry could not be removed."""
    path = get_logon_path(project_dir)
    if not os.path.isfile(path):
        return []
    try:
        if not print:
            os.remove(path)
    except OSError as error:
        raise kit.KitError('Could not remove the tray logon entry: {}'.format(error))
    return ['{} the tray logon entry: {}'.format('Would remove' if print else 'Removed', path)]


# ---------------------------------------------------------------- Linux

def logon_command(script, folder, claude_config_dir=None):
    """The Exec line of the logon entry. Desktop entry quoting: each argument in double
    quotes, with " ` $ \\ escaped by a backslash. The file format then doubles every
    backslash."""
    parts = ['python3', script, '--project-dir', folder]
    if claude_config_dir:
        parts += ['--claude-config-dir', claude_config_dir]
    command = ' '.join('"' + re.sub(r'([\\"`$])', r'\\\1', part).replace('%', '%%') + '"' for part in parts)
    return command.replace('\\', '\\\\')


def update_logon_entry(path, command, write=True):
    """A logon entry that an older kit wrote starts tray-linux.py, which is gone: its Exec
    line gets this command and the rest of the file is kept. True when the entry is such an
    old one (changed only when 'write' is set)."""
    try:
        with open(path, encoding='utf-8', newline='') as stream:
            lines = stream.read().split('\n')
    except (OSError, ValueError):
        return False
    old = [index for index, line in enumerate(lines) if line.startswith('Exec=') and 'tray-linux.py' in line]
    if old and write:
        for index in old:
            lines[index] = 'Exec=' + command
        with open(path, 'w', encoding='utf-8', newline='') as stream:
            stream.write('\n'.join(lines))
    return bool(old)


def start_linux_tray(project_dir, at_logon=False, if_at_logon=False, print=False):
    """Linux: tray.py shows the icon. Its --check exits 0 if it runs, 3 if it does not, and
    2 (with the reason) if this desktop cannot show it. Returns the lines to show."""
    lines = []
    folder = _resolve(project_dir)
    script = get_tray_script()
    if not _has_command('python3'):
        return ['The tray needs python3: not started.']
    leaf = os.path.basename(folder)
    path = get_logon_entry_path(folder)
    if if_at_logon and not os.path.isfile(path):
        return lines
    profile = get_claude_config_dir(folder)
    command = logon_command(script, folder, profile)
    if at_logon:
        if print:
            lines.append('Would create the logon entry: {}'.format(path))
        else:
            entry = '\n'.join(['[Desktop Entry]', 'Type=Application', 'Name=tgma tray ({})'.format(leaf),
                               'Exec=' + command, 'NoDisplay=true', 'X-GNOME-Autostart-enabled=true', ''])
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'w', encoding='utf-8', newline='') as stream:
                stream.write(entry)
            lines.append('Created the logon entry: {}'.format(path))
    elif update_logon_entry(path, command, write=not print):
        lines.append('{} the logon entry: {}'.format('Would update' if print else 'Updated', path))
    check = kit.run(['python3', script, '--project-dir', folder, '--check'])
    if check.code == 0:
        if not if_at_logon:
            lines.append('The tray is already running.')
        return lines
    if check.code != 3:
        if not if_at_logon:
            lines.append('The tray cannot start here: {}'.format(' '.join(check.lines + ps_compat.output_lines(check.err))))
        return lines
    if print:
        lines.append('Would start the tray: python3 {} --project-dir {}'.format(script, folder))
        return lines
    # setsid -f detaches it from this session. Its output goes to a log, never to the caller,
    # which would keep a Claude Code hook waiting.
    log = kit.project_path(folder, 'state', 'tray.log')
    os.makedirs(os.path.dirname(log), exist_ok=True)
    start = 'setsid -f python3 "$1" --project-dir "$2" < /dev/null >> "$3" 2>&1'
    if os.environ.get('INVOCATION_ID') and _has_command('systemd-run'):
        # Inside a systemd unit (the runner's service), whose end would kill a setsid child
        # with the unit's other processes: the tray gets a transient scope of its own.
        start = 'systemd-run --user --scope --quiet --collect ' + start
    kit.run(['/bin/sh', '-c', start, 'sh', script, folder, log],
            env=dict(os.environ, CLAUDE_CONFIG_DIR=profile) if profile else None)
    lines.append('Started the tray.')
    return lines


# ---------------------------------------------------------------- macOS

def start_mac_tray(project_dir, at_logon=False, if_at_logon=False, print=False):
    """macOS: tray.py shows the icon, with the same --check as on Linux. Its login job is only
    written: launchd loads it at the next login, and this start is separate from it. Returns
    the lines to show."""
    lines = []
    folder = _resolve(project_dir)
    label = get_logon_job(folder)
    path = launchd.job_path(label)
    if if_at_logon and not os.path.isfile(path):
        return lines
    profile = get_claude_config_dir(folder)
    environment = {'CLAUDE_CONFIG_DIR': profile} if profile else {}
    command = [sys.executable, get_tray_script(), '--project-dir', folder]
    log = kit.project_path(folder, 'state', 'tray.log')
    if at_logon:
        if print:
            lines.append('Would create the login job: {}'.format(path))
        else:
            launchd.write_job(label, command, folder, environment=environment, log=log)
            launchd.turn_on(label)
            lines.append('Created the login job: {}'.format(path))
    check = kit.run(command + ['--check'])
    if check.code == 0:
        if not if_at_logon:
            lines.append('The tray is already running.')
    elif check.code != 3:
        if not if_at_logon:
            lines.append('The tray cannot start here: {}'.format(' '.join(check.lines + ps_compat.output_lines(check.err))))
    elif print:
        lines.append('Would start the tray: {}'.format(' '.join(command)))
    else:
        os.makedirs(os.path.dirname(log), exist_ok=True)
        start_detached(command, log, dict(os.environ, **environment))
        lines.append('Started the tray.')
    return lines


def start_detached(command, log, env):
    """Starts a program that outlives this one, with its output added to a log: the caller's
    output would keep a Claude Code hook waiting."""
    with open(log, 'ab') as stream:
        subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.STDOUT,
                         env=env, start_new_session=True)


# ---------------------------------------------------------------- Windows

def get_windows_tray_command(script, project_dir, claude_config_dir=None):
    """Windows: the program and its arguments (one text, as a shortcut holds them) that
    start the tray script with no console window: pythonw.exe, the Python that has no
    console, when it is next to this Python."""
    python = os.path.join(os.path.dirname(sys.executable), 'pythonw.exe')
    if not os.path.isfile(python):
        python = sys.executable
    arguments = '"{}" --project-dir "{}"'.format(script, project_dir)
    if claude_config_dir:
        arguments += ' --claude-config-dir "{}"'.format(claude_config_dir)
    return python, arguments


def get_startup_folder():
    """The user's Startup folder (shell:startup)."""
    import ctypes
    buffer = ctypes.create_unicode_buffer(1024)
    # 7 is CSIDL_STARTUP.
    if ctypes.windll.shell32.SHGetFolderPathW(None, 7, None, 0, buffer) != 0 or not buffer.value:
        raise kit.KitError('The Startup folder could not be found.')
    return buffer.value


# Windows Script Host writes the shortcut, through Windows PowerShell, which every Windows
# has. The values come from the environment, so that none is read as code.
_SHORTCUT_SCRIPT = '''$ErrorActionPreference = 'Stop'
$shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut($env:TGMA_SHORTCUT_PATH)
$shortcut.TargetPath = $env:TGMA_SHORTCUT_TARGET
$shortcut.Arguments = $env:TGMA_SHORTCUT_ARGUMENTS
$shortcut.WorkingDirectory = $env:TGMA_SHORTCUT_FOLDER
$shortcut.Save()
'''


def new_shortcut(path, target, arguments, folder):
    """Windows: creates the shortcut 'path' that starts 'target' with 'arguments' in
    'folder'."""
    encoded = base64.b64encode(_SHORTCUT_SCRIPT.encode('utf-16-le')).decode('ascii')
    # Windows PowerShell 5.1 is part of Windows: this system call needs nothing installed.
    kit.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
             '-EncodedCommand', encoded], check=True,
            env=dict(os.environ, TGMA_SHORTCUT_PATH=path, TGMA_SHORTCUT_TARGET=target,
                     TGMA_SHORTCUT_ARGUMENTS=arguments, TGMA_SHORTCUT_FOLDER=folder))


def start_hidden(program, arguments, folder):
    """Windows: starts a program in 'folder' without waiting for it, its window hidden, as
    Start-Process -WindowStyle Hidden does. No redirection and no inherited handle: the
    tray must not inherit the caller's output, which would keep a Claude Code hook waiting."""
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = subprocess.SW_HIDE
    subprocess.Popen('"{}" {}'.format(program, arguments), cwd=folder, startupinfo=startup,
                     creationflags=subprocess.CREATE_NEW_CONSOLE, close_fds=True)


def start_windows_tray(project_dir, at_logon=False, if_at_logon=False, print=False):
    """Windows: the tray holds a mutex while it runs. Returns the lines to show."""
    lines = []
    # Windows starts the tray from the Startup folder, after the taskbar: nothing to bring back.
    if if_at_logon:
        return lines
    folder = _resolve(project_dir)
    # A trailing backslash would escape the closing quote of the argument.
    if len(folder) > 3:
        folder = folder.rstrip('\\')
    program, arguments = get_windows_tray_command(get_tray_script(), folder, get_claude_config_dir(folder))

    if at_logon:
        path = get_logon_shortcut_path(folder)
        if print:
            lines.append('Would create the logon shortcut: {}'.format(path))
        else:
            new_shortcut(path, program, arguments, folder)
            lines.append('Created the logon shortcut: {}'.format(path))

    if tray_mutex.test_tray_mutex(folder):
        lines.append('The tray is already running.')
    elif print:
        lines.append('Would start the tray: {} {}'.format(program, arguments))
    else:
        start_hidden(program, arguments, folder)
        lines.append('Started the tray.')
    return lines


def start_tray(project_dir, at_logon=False, if_at_logon=False, print=False):
    """Starts the tray of the project unless it runs. Returns the lines to show, and raises
    kit.KitError or OSError when it cannot be started."""
    if _windows():
        return start_windows_tray(project_dir, at_logon, if_at_logon, print)
    if kit.on_mac():
        return start_mac_tray(project_dir, at_logon, if_at_logon, print)
    return start_linux_tray(project_dir, at_logon, if_at_logon, print)


def main(argv=None):
    import argparse
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--project-dir', required=True)
    logon = parser.add_mutually_exclusive_group()
    logon.add_argument('--at-logon', action='store_true')
    logon.add_argument('--remove-at-logon', action='store_true')
    logon.add_argument('--if-at-logon', action='store_true')
    parser.add_argument('--print', action='store_true')
    options = parser.parse_args(argv)
    try:
        if options.remove_at_logon:
            lines = remove_logon_entries(_resolve(options.project_dir), options.print) or ['No logon entry to remove.']
        else:
            lines = start_tray(options.project_dir, options.at_logon, options.if_at_logon, options.print)
    except (kit.KitError, OSError) as error:
        sys.stderr.write('{}\n'.format(error))
        return 1
    for line in lines:
        sys.stdout.write(line + '\n')
    return 0


if __name__ == '__main__':
    sys.exit(main())
