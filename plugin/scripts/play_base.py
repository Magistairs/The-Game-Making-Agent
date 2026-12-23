"""Plays the latest base branch of a project: the Play and Stop entries of the tray menu.

Fetches baseBranch from origin, fast-forwards the main checkout to it, runs toolchain.install
there and starts the game in the background, then prints the localhost URL the game prints, if
any. It starts nothing when the main checkout is on another branch, has uncommitted tracked
changes or cannot fast-forward: it never stashes, resets or switches branch. Never a branch of
a PR (preview_pr.py does that). The command is toolchain.play (after toolchain.build), else
toolchain.serve, else 'npm run dev' when package.json defines a dev script. The commands come
from the main checkout's .tgma/config.json and start without a shell (toolchain_line.py).
While the game runs, another start only prints its URL again. The pid and the URL are in
.tgma/state/previews/play.json, with the logs next to it.

Node is found without the PATH of the user's shell: see add_tool_folders.

  --project-dir  The project's main checkout.
  --stop         Stop the game.
"""
import kit

import argparse
import glob
import os
import re
import shutil
import sys
import time

import preview_pr
import ps_compat
import runner_environment
import runner_secrets
import toolchain_line

URL_TIMEOUT_SECONDS = 60  # how long to wait for the URL
# Only an address of this machine is opened: an install banner may print other ones.
_LOCAL_URL = re.compile(r'https?://(?:localhost|127(?:\.\d+){3}|\[::1\])(?![\w.-])(?::\d+)?(?:/[^\s\'"<>)]*)?',
                        re.IGNORECASE)
_ANSI_COLOR = re.compile(r'\x1b\[[0-9;]*m')

TEXTS = {
    'play': 'Play', 'starting': 'Play - starting...', 'running': 'Play - running',
    'stop': 'Stop the game',
    'play_tip': 'Start the latest merged version and open it in the browser',
    'running_tip': 'Open the running game again',
    'stop_tip': 'Stop the game started by Play',
    'no_command': 'This project has no play command: set toolchain.play or toolchain.serve in .tgma/config.json.',
    'busy': 'The game is already starting or running.',
    'fetch': 'The latest version of {branch} could not be downloaded: {detail}',
    'branch': 'Play did not start: the project folder is on {current}, not on {branch}.',
    'dirty': 'Play did not start: the project folder has uncommitted changes.',
    'forward': 'Play did not start: {branch} cannot fast-forward to origin/{branch}: {detail}',
    'missing': "The program '{program}' was not found. Install it (npm comes with Node.js), then try again.",
    'step': "The game could not be prepared: '{line}' failed. See {log}.",
    'exited': 'The game stopped at once (exit code {code}). See {log}.',
    'no_url': 'The game printed no localhost address within {seconds} seconds. See {log}.',
    'failed': 'The game could not be started: {detail}',
}


def state_file(project_dir):
    return kit.project_path(project_dir, 'state', 'previews', 'play.json')


def get_launch(project_dir):
    """(the command that starts the game, whether it is toolchain.play), or ('', False)."""
    toolchain = kit.read_config(project_dir).get('toolchain')
    for key in ('play', 'serve'):
        line = toolchain.get(key) if isinstance(toolchain, dict) else None
        if isinstance(line, str) and line.strip():
            return line, key == 'play'
    package = kit.read_json(os.path.join(project_dir, 'package.json'))
    scripts = package.get('scripts') if isinstance(package, dict) else None
    if isinstance(scripts, dict) and scripts.get('dev'):
        return 'npm run dev', False
    return '', False


def get_running(project_dir):
    """The content of the state file while its process runs, else None: {'Pid', 'Url' (''
    when the game printed none), 'Starting'}."""
    return preview_pr.live_state(state_file(project_dir))


def _write_state(project_dir, pid, url='', starting=False):
    kit.write_json_atomic(state_file(project_dir), {'Pid': pid, 'Url': url, 'Starting': starting})


def _forget(project_dir):
    if os.path.exists(state_file(project_dir)):
        os.remove(state_file(project_dir))


def _update_checkout(project_dir, branch):
    """Fast-forwards the main checkout to the head of 'branch' on origin, or raises."""
    current = kit.git(['symbolic-ref', '--quiet', '--short', 'HEAD'], cwd=project_dir, check=False).text
    if current != branch:
        raise kit.KitError(TEXTS['branch'].format(current=current or 'a detached commit', branch=branch))
    if kit.git(['status', '--porcelain', '--untracked-files=no'], cwd=project_dir).text:
        raise kit.KitError(TEXTS['dirty'])
    remote = 'refs/remotes/origin/' + branch
    fetched = kit.git(['fetch', '--quiet', '--no-recurse-submodules', 'origin', '+refs/heads/{}:{}'.format(branch, remote)],
                      cwd=project_dir, check=False)
    if not fetched.ok:
        raise kit.KitError(TEXTS['fetch'].format(branch=branch, detail=' '.join(fetched.err.split())))
    merged = kit.git(['merge', '--quiet', '--ff-only', '--no-autostash', remote], cwd=project_dir, check=False)
    if not merged.ok:
        detail = ' '.join(word for line in merged.err.splitlines() if not line.startswith('hint:') for word in line.split())
        raise kit.KitError(TEXTS['forward'].format(branch=branch, detail=detail))


def add_tool_folders():
    """Makes node and npm reachable when PATH lacks them: a tray started at logon does not get
    the PATH that the user's shell profile sets. Windows: the PATH of the registry. Then, on
    every system, the folders where the installers and version managers of Node put it (the
    newest version of nvm)."""
    runner_environment.update_process_path()
    if shutil.which('node'):
        return
    home = kit.user_home()
    if os.name == 'nt':
        local = os.environ.get('LOCALAPPDATA') or ''
        folders = [os.path.join(os.environ.get('ProgramFiles') or r'C:\Program Files', 'nodejs'),
                   os.path.join(local, 'Programs', 'nodejs'), os.path.join(local, 'Volta', 'bin'),
                   os.path.join(os.environ.get('APPDATA') or '', 'fnm', 'aliases', 'default'),
                   os.path.join(home, 'scoop', 'apps', 'nodejs', 'current')]
        program = 'node.exe'
    else:
        def version(folder):
            return [int(number) for number in re.findall(r'\d+', os.path.basename(os.path.dirname(folder)))]
        nvm = os.environ.get('NVM_DIR') or os.path.join(home, '.nvm')
        data = os.environ.get('XDG_DATA_HOME') or os.path.join(home, '.local', 'share')
        folders = sorted(glob.glob(os.path.join(glob.escape(nvm), 'versions', 'node', 'v*', 'bin')), key=version, reverse=True)
        folders += [os.path.join(home, '.volta', 'bin'), os.path.join(data, 'fnm', 'aliases', 'default', 'bin'),
                    os.path.join(data, 'mise', 'shims'), os.path.join(home, '.asdf', 'shims'), os.path.join(home, 'n', 'bin'),
                    os.path.join(home, '.local', 'bin'), '/usr/local/bin', '/opt/homebrew/bin', '/snap/bin']
        program = 'node'
    for folder in folders:
        if os.path.isabs(folder) and os.path.isfile(os.path.join(folder, program)):
            os.environ['PATH'] = os.pathsep.join(part for part in (os.environ.get('PATH'), folder) if part)
            return


def _check_program(line, work_dir):
    word = toolchain_line.split(line)[0]
    if not toolchain_line.find_program(word, work_dir):
        raise kit.KitError(TEXTS['missing'].format(program=word))


def _wait_for_url(process, logs, needed):
    """The localhost URL the game prints, or '' for one that prints none (a game with its own
    window), which is an error when the URL is 'needed'."""
    deadline = time.monotonic() + URL_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        code = process.poll()
        text = '\n'.join(ps_compat.read_all_text(log) for log in logs)
        match = _LOCAL_URL.search(_ANSI_COLOR.sub('', text))
        if match and not code:
            return match.group(0)
        if code is not None:
            if code or needed:
                raise kit.KitError(TEXTS['exited'].format(code=code, log=' / '.join(logs)))
            return ''
        time.sleep(0.5)
    if needed:
        raise kit.KitError(TEXTS['no_url'].format(seconds=URL_TIMEOUT_SECONDS, log=' / '.join(logs)))
    return ''


def play(project_dir):
    """Starts the game, unless it runs already. Returns its URL, '' for a game that prints
    none. Raises kit.KitError with a message for the user."""
    start, is_play = get_launch(project_dir)
    if not start:
        raise kit.KitError(TEXTS['no_command'])
    running = get_running(project_dir)
    if running:
        if running.get('Url'):
            return running['Url']
        raise kit.KitError(TEXTS['busy'])
    # As for a PR preview: the game does not inherit the runner's secrets.
    runner_secrets.hide_secrets(project_dir)
    config = kit.read_config(project_dir)
    folder = os.path.dirname(state_file(project_dir))
    process = None
    _forget(project_dir)
    # Before the new state file, which would make the old .play folder look in use.
    preview_pr.remove_legacy_folders(project_dir)
    # From here a second click, and Stop, find this process.
    _write_state(project_dir, os.getpid(), starting=True)
    try:
        add_tool_folders()
        _update_checkout(project_dir, config.get('baseBranch') or 'main')
        # The update may have changed the commands.
        config = kit.read_config(project_dir)
        start, is_play = get_launch(project_dir)
        if not start:
            raise kit.KitError(TEXTS['no_command'])
        for key in ('install', 'build') if is_play else ('install',):
            line = config['toolchain'].get(key) if isinstance(config.get('toolchain'), dict) else None
            if not line:
                continue
            _check_program(line, project_dir)
            log = os.path.join(folder, 'play.{}.log'.format(key))
            if toolchain_line.run(line, project_dir, log)['code'] != 0:
                raise kit.KitError(TEXTS['step'].format(line=line, log=log))
        _check_program(start, project_dir)
        environment = dict(os.environ)
        # The human's play session is logged in the project, as for a PR preview.
        environment[kit.env_name('TELEMETRY_DIR')] = kit.project_path(project_dir, 'state', 'telemetry')
        logs = [os.path.join(folder, 'play.log'), os.path.join(folder, 'play.err.log')]
        process = preview_pr.start_process(toolchain_line.get_command(start, project_dir, environment), project_dir, environment,
                                           logs[0], logs[1], not is_play)
        _write_state(project_dir, process.pid, starting=True)
        url = _wait_for_url(process, logs, not is_play)
        _write_state(project_dir, process.pid, url)
        return url
    except Exception as error:
        if process:
            toolchain_line.stop_tree(process.pid, group=True)
        _forget(project_dir)
        if isinstance(error, kit.KitError) and not isinstance(error, kit.CommandError):
            raise
        raise kit.KitError(TEXTS['failed'].format(detail=error))


def stop(project_dir):
    """Stops the game, or its start."""
    running = get_running(project_dir)
    if running:
        toolchain_line.stop_tree(running['Pid'], group=True)
    _forget(project_dir)


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description='Plays the latest base branch of a project.')
    parser.add_argument('--project-dir', required=True)
    parser.add_argument('--stop', action='store_true')
    options = parser.parse_args(argv)
    try:
        project_dir = ps_compat.resolve_path(options.project_dir)
        if options.stop:
            stop(project_dir)
            return 0
        url = play(project_dir)
        if url:
            print(url)
    except Exception as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
