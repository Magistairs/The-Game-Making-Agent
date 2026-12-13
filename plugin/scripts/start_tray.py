"""Starts the tgma tray icon (tray.py) in the background, if it is not already running. On
Linux the icon needs python3 with gi (python3-gi) and a desktop that shows
StatusNotifierItem icons; on Windows it needs nothing beyond Python.

--project-dir DIR  Root of the project's main checkout.
--at-logon         Also create a shortcut in the user's Startup folder (on Linux, a .desktop
                   file in ~/.config/autostart), so that the tray starts at logon. The
                   onboarding does so.
--remove-at-logon  Only remove that logon entry: a running tray is left alone.
--if-at-logon      Linux only: do nothing unless the logon entry of --at-logon exists, and
                   say nothing unless the tray was started. The runner uses it at each
                   start, to bring back a tray that exited or was never shown.
--print            Say what would be done, without starting, creating or removing anything.
"""
import kit
import ps_compat

import base64
import os
import re
import shutil
import subprocess
import sys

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


# ---------------------------------------------------------------- logon entries

def get_logon_entry_paths(folder):
    """Linux: the .desktop files that start the tray of 'folder' at logon: the one under the
    kit's name, then the one written before the rename."""
    config_home = os.environ.get('XDG_CONFIG_HOME')
    if not config_home:
        config_home = os.path.join(os.environ.get('HOME') or '', '.config')
    leaf = re.sub(r'[^A-Za-z0-9_.-]', '-', os.path.basename(folder))
    return [os.path.join(config_home, 'autostart', '{}-tray-{}.desktop'.format(kit_name, leaf))
            for kit_name in kit.names()]


def get_logon_shortcut_paths(folder):
    """Windows: the shortcuts of the Startup folder that start the tray of 'folder', in the
    same order."""
    leaf = re.split(r'[\\/]', folder)[-1]
    return [os.path.join(get_startup_folder(), '{} Tray - {}.lnk'.format(kit_name.upper(), leaf))
            for kit_name in kit.names()]


def remove_logon_entries(project_dir, print=False):
    """Removes what starts the tray of the project at logon. Returns the lines to show, and
    raises kit.KitError with them when an entry could not be removed."""
    folder = os.path.abspath(project_dir)
    paths = get_logon_shortcut_paths(folder.rstrip('\\/')) if _windows() else get_logon_entry_paths(folder)
    lines = []
    failed = False
    for path in paths:
        if os.path.isfile(path):
            try:
                if not print:
                    os.remove(path)
                lines.append('{} the tray logon entry: {}'.format('Would remove' if print else 'Removed', path))
            except OSError as error:
                failed = True
                lines.append('Could not remove the tray logon entry: {}'.format(error))
    if failed:
        raise kit.KitError('\n'.join(lines))
    return lines


# ---------------------------------------------------------------- Linux

def _remove_old_entries(paths, lines):
    """Removes the logon entries written under the kit's old name, so that one tray starts."""
    for path in paths:
        if os.path.isfile(path):
            try:
                os.remove(path)
                lines.append('Removed the logon entry of the old name: {}'.format(path))
            except OSError:
                pass


def logon_command(script, folder):
    """The Exec line of the logon entry. Desktop entry quoting: each argument in double
    quotes, with " ` $ \\ escaped by a backslash. The file format then doubles every
    backslash."""
    command = ' '.join('"' + re.sub(r'([\\"`$])', r'\\\1', part).replace('%', '%%') + '"'
                       for part in ('python3', script, '--project-dir', folder))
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
    paths = get_logon_entry_paths(folder)
    path = next((found for found in paths if os.path.isfile(found)), paths[0])
    if at_logon:
        path = paths[0]
    if if_at_logon and not os.path.isfile(path):
        return lines
    command = logon_command(script, folder)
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
            _remove_old_entries(paths[1:], lines)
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
    kit.run(['/bin/sh', '-c', start, 'sh', script, folder, log])
    lines.append('Started the tray.')
    return lines


# ---------------------------------------------------------------- Windows

def get_windows_tray_command(script, project_dir):
    """Windows: the program and its arguments (one text, as a shortcut holds them) that
    start the tray script with no console window: pythonw.exe, the Python that has no
    console, when it is next to this Python."""
    python = os.path.join(os.path.dirname(sys.executable), 'pythonw.exe')
    if not os.path.isfile(python):
        python = sys.executable
    return python, '"{}" --project-dir "{}"'.format(script, project_dir)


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
    program, arguments = get_windows_tray_command(get_tray_script(), folder)

    if at_logon:
        # The shortcut under the kit's name; the one written before the rename goes.
        paths = get_logon_shortcut_paths(folder)
        path = paths[0]
        if print:
            lines.append('Would create the logon shortcut: {}'.format(path))
        else:
            new_shortcut(path, program, arguments, folder)
            lines.append('Created the logon shortcut: {}'.format(path))
            _remove_old_entries(paths[1:], lines)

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
    if not _windows():
        return start_linux_tray(project_dir, at_logon, if_at_logon, print)
    return start_windows_tray(project_dir, at_logon, if_at_logon, print)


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
