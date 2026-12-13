"""Launches the build of a pull request or of a prototype branch so that the human can play it
before the verdict. The only way the review skill runs that code.

Checks the head out in a scratch worktree next to the project (../<project folder>.pr-<n>
or .proto-<slug>), runs toolchain.install there and starts the game in the background.
The command is toolchain.serve, else 'npm run dev' when package.json defines a dev script:
the script then prints the first URL the command prints. Without either, it runs
toolchain.build, then toolchain.play (else --command-file). The toolchain commands come from
the main checkout's .tgma/config.json, never from the one of the worktree. Each is a program
and its arguments, started without a shell (toolchain_line.py).
The pid, worktree and URL go to .tgma/state/previews/<pr-<n>|proto-<slug>>.json. A server
listens on localhost only: the script adds no --host. To reach it from a phone or a VM, pass
--expose (see docs/runner.md, "Preview a PR"). --stop stops it and removes the worktree and
the state file.
Before any fetch or command, a pull request from another repository (a fork), or whose
author is not an OWNER, MEMBER or COLLABORATOR, is refused, naming the author. A head that
changes a sensitive path is refused unless --allow-sensitive is given: only after the human
accepted those changes in this session. A head other than --head is refused too.
It fails on any failure.

  --pr               Pull request number.
  --branch           Prototype branch (proto/<slug>) of origin, instead of a pull request.
  --project-dir      The project's main checkout.
  --check            Only with --branch: run install, toolchain.build, .test and .headless,
                     print each result and the tested commit and remove the worktree; fails
                     after both if one failed. Starts no game.
  --command-file     File holding the start command of the main checkout's README: no shell
                     line quotes it. Used only without toolchain.serve, a dev script and
                     toolchain.play. The files it names are sensitive paths, like those of
                     toolchain.play.
  --stop             Stop the game and remove its worktree and state file.
  --print            Print what would run (worktree, install and start command, state file)
                     and change nothing.
  --head             Full sha of the commit that was reviewed: refuses when the fetched head
                     differs.
  --allow-sensitive  Allow a head with sensitive changes (the human accepted them). Requires
                     --head.
  --expose           Append '-- --host' to the serve command so that it listens on the
                     network (phone, VM). Prints a warning: the server has no authentication.
                     Only when the human asks for it. The session is then logged in the
                     scratch worktree, which --stop removes, not in the project's telemetry.
  --timeout-seconds  How long to wait for the URL. Default 60.
"""
import kit
import ps_compat
import sensitive_changes
import toolchain_line

import argparse
import os
import re
import signal
import subprocess
import sys
import time

_ANSI_COLOR = re.compile(r'\x1b\[[0-9;]*m')
_URL = re.compile(ps_compat.regex(r'https?://[^\s\'"<>]+'))


def test_windows():
    return os.sep == '\\'


def invoke_shell(line, dir):
    """Runs a line of the toolchain contract in a folder, as the runner does: the program
    is started without a shell (toolchain_line.get_command, which refuses a line that is not
    a program and its arguments). Gives the lines it prints, then raises when it failed."""
    result = kit.run(toolchain_line.get_command(line, dir), cwd=dir)
    if result.err:
        sys.stderr.write(result.err if result.err.endswith('\n') else result.err + '\n')
    for text in ps_compat.output_lines(result.out):
        yield text
    if result.code != 0:
        raise kit.KitError("'{}' failed with exit code {}.".format(line, result.code))


def start_process(argv, cwd, env, log, err, hidden):
    """Starts a command that outlives this script, its output in the files 'log' and 'err'.
    Returns the process (subprocess.Popen). kit.run waits for the end of a command, so this
    one start does not go through it: a test replaces this function instead."""
    with open(log, 'wb') as out_file, open(err, 'wb') as err_file:
        if test_windows():
            # A server's console stays hidden, a game's window does not.
            startup = subprocess.STARTUPINFO()
            startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startup.wShowWindow = 0 if hidden else 1
            return subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=out_file,
                                    stderr=err_file, startupinfo=startup,
                                    creationflags=subprocess.CREATE_NEW_CONSOLE)
        # The command leads its own session and process group, so stop_preview can kill the whole tree.
        return subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=out_file,
                                stderr=err_file, start_new_session=True)


def stop_preview(root, worktree, state_file):
    if os.path.exists(state_file):
        state = ps_compat.parse_json(ps_compat.read_all_text(state_file))
        pid = ps_compat.to_text(ps_compat.get_property(state, 'Pid'))
        if test_windows():
            kit.run(['taskkill.exe', '/PID', pid, '/T', '/F'])
        else:
            # The command leads its own process group (setsid): kill the whole group, grandchildren included.
            kit.run(['kill', '-TERM', '--', '-' + pid])
            try:
                if int(pid) > 0:
                    os.kill(int(pid), signal.SIGKILL)
            except (ValueError, OSError):
                pass
        os.remove(state_file)
    if os.path.exists(worktree):
        sensitive_changes.invoke_checked('git', ['-C', root, 'worktree', 'remove', '--force', worktree])


def _write_state(state_file, process, worktree, url):
    kit.write_json_atomic(state_file, {'Pid': process.pid, 'Worktree': worktree, 'Url': url})


def _same(text, other):
    """PowerShell's -eq of two texts: the case is ignored."""
    return ps_compat.equals_ignore_case(text, other)


def preview_pr(pr=None, branch='', check=False, project_dir='.', command_file='', stop=False, print=False,
               head='', allow_sensitive=False, expose=False, timeout_seconds=60):
    """Does what the command does, and gives the lines it prints one by one. Raises on any
    failure (kit.KitError for a refusal)."""
    if branch:
        if not sensitive_changes.BRANCH_PATTERN.search(branch):
            raise kit.KitError('Cannot validate argument on parameter \'Branch\'. The argument "{}" does not '
                               'match the "^proto/[A-Za-z0-9][A-Za-z0-9._-]*$" pattern.'.format(branch))
    elif pr is None:
        raise kit.KitError('A pull request number or a prototype branch is needed.')
    elif check:
        raise kit.KitError('--check needs --branch.')

    root = ps_compat.trim(' '.join(sensitive_changes.invoke_checked('git', ['rev-parse', '--show-toplevel'],
                                                                    cwd=project_dir)))
    if branch:
        name = branch.replace('/', '-')
        label = branch
        target = {'branch': branch}
    else:
        name = 'pr-{}'.format(pr)
        label = 'PR #{}'.format(pr)
        target = {'pr': pr}
    worktree = os.path.join(os.path.dirname(root), '{}.{}'.format(os.path.basename(root), name))
    if test_windows():
        worktree = os.path.normpath(worktree)
    state_dir = kit.project_path(root, 'state', 'previews')
    state_file = os.path.join(state_dir, name + '.json')

    if stop:
        if print:
            yield 'Would remove: {}'.format(worktree)
            yield 'Would remove: {}'.format(state_file)
            return
        stop_preview(root, worktree, state_file)
        yield 'Preview of {} removed.'.format(label)
        return

    config_file = kit.config_path(root)
    if not os.path.exists(config_file):
        raise kit.KitError('No .tgma/config.json in the project.')
    toolchain = ps_compat.get_property(ps_compat.parse_json(ps_compat.read_all_text(config_file)), 'toolchain')

    def command(key):
        """The command of the toolchain contract, '' when there is none."""
        value = ps_compat.get_property(toolchain, key)
        return ps_compat.to_text(value) if ps_compat.is_true(value) else ''

    serve = command('serve')
    if not serve:
        # Default for a web project: its dev script.
        package = os.path.join(root, 'package.json')
        if os.path.exists(package):
            scripts = ps_compat.get_property(ps_compat.parse_json(ps_compat.read_all_text(package)), 'scripts')
            if ps_compat.is_true(ps_compat.get_property(scripts, 'dev')):
                serve = 'npm run dev'
    start = serve
    if not start:
        start = ps_compat.to_text(ps_compat.get_property(toolchain, 'play'))
    if not start and command_file and not check:
        target['command_file'] = ps_compat.resolve_path(command_file)
        start = ps_compat.trim(ps_compat.read_all_text(target['command_file']))
    if not start and not check:
        raise kit.KitError('No launch command: set toolchain.serve or toolchain.play in .tgma/config.json, or '
                           "pass --command-file with the one of the main checkout's README.")
    if expose:
        if not serve:
            raise kit.KitError('--expose needs a serve command (toolchain.serve or a dev script).')
        # The '--' makes npm pass --host on to the dev server.
        start += ' -- --host'
    build = ''
    if check or not serve:
        build = ps_compat.to_text(ps_compat.get_property(toolchain, 'build'))
    install = command('install')

    if print:
        yield 'Worktree: {}'.format(worktree)
        if install:
            yield 'Install: {}'.format(install)
        if build:
            yield 'Build: {}'.format(build)
        if check:
            if command('test'):
                yield 'Test: {}'.format(command('test'))
            if command('headless'):
                yield 'Headless: {}'.format(command('headless'))
        elif serve:
            yield 'Preview: {}'.format(start)
        else:
            yield 'Play: {}'.format(start)
        yield 'State: {}'.format(state_file)
        return

    # Never fetch or run the pull request of a fork or of an untrusted author.
    if not branch:
        info = ps_compat.parse_json('\n'.join(sensitive_changes.invoke_checked(
            'gh', ['api', 'repos/{owner}/{repo}/pulls/' + str(pr)], cwd=root)))

        def repository(side):
            repo = ps_compat.get_property(ps_compat.get_property(info, side), 'repo')
            return ps_compat.to_text(ps_compat.get_property(repo, 'full_name'))

        origin = repository('head')
        author = ps_compat.to_text(ps_compat.get_property(ps_compat.get_property(info, 'user'), 'login'))
        association = ps_compat.to_text(ps_compat.get_property(info, 'author_association'))
        if not origin or not _same(origin, repository('base')):
            raise kit.KitError('{} comes from another repository (a fork), author {}: not launched.'.format(
                label, author))
        if not any(_same(trusted, association) for trusted in ('OWNER', 'MEMBER', 'COLLABORATOR')):
            raise kit.KitError('{} has an untrusted author {} ({}): not launched.'.format(label, author, association))

    # Never build or run sensitive changes before the human accepted them.
    sensitive = sensitive_changes.get_sensitive_changes(project_dir=root, **target)
    found = ps_compat.to_text(sensitive['Head'])
    # The human's review and acceptance cover one commit only.
    if (head or allow_sensitive) and not _same(found, head):
        raise kit.KitError("{} is at {}, not the reviewed commit '{}' (--head): not launched. Review it "
                           'again.'.format(label, found, head))
    files = ps_compat.as_list(sensitive['Files'])
    if files and not allow_sensitive:
        raise kit.KitError('{} changes sensitive paths ({}): not built. Run again with --allow-sensitive once the '
                           'human accepted them.'.format(label, ', '.join(files)))

    # A line that is not a program and its arguments is refused before anything is built.
    for line in (install, build, '' if check else start):
        if line:
            toolchain_line.split(line)

    stop_preview(root, worktree, state_file)
    sensitive_changes.invoke_checked('git', ['-C', root, 'worktree', 'add', '--detach', worktree, found])
    url = None
    try:
        if install:
            yield from invoke_shell(install, worktree)
        if build:
            yield from invoke_shell(build, worktree)
        if check:
            failed = []
            for step in ('test', 'headless'):
                line = ps_compat.to_text(ps_compat.get_property(toolchain, step))
                if not line:
                    continue
                try:
                    yield from invoke_shell(line, worktree)
                    yield 'toolchain.{}: passed'.format(step)
                except Exception as error:
                    yield 'toolchain.{}: failed ({})'.format(step, error)
                    failed.append('toolchain.' + step)
            stop_preview(root, worktree, state_file)
            yield 'Tested commit: {}'.format(found)
            if failed:
                raise kit.KitError('The check of {} failed: {}.'.format(label, ', '.join(failed)))
            return

        os.makedirs(state_dir, exist_ok=True)
        log = os.path.join(state_dir, name + '.log')
        err = os.path.join(state_dir, name + '.err.log')
        if expose:
            yield ('WARNING: EXPOSED: the dev server listens on the network, has no authentication and serves the '
                   'pull request code. Use it only on a network you trust, and stop it when done.')
        # The human's play session is logged in the project's state folder, not in the scratch worktree.
        # Not with --expose: anyone on the network could then write into the logs the agents summarise.
        # The variable stays set, as a command may default an unset one to the project's folder.
        environment = dict(os.environ)
        # The old name too: the game's own code reads the variable, and a game made before the
        # rename reads the old one.
        for name in kit.names():
            environment[name.upper() + '_TELEMETRY_DIR'] = kit.project_path(worktree if expose else root, 'state', 'telemetry')
        # The game is started like the other toolchain lines: the program itself, without a shell.
        process = start_process(toolchain_line.get_command(start, worktree, environment),
                                worktree, environment, log, err, bool(serve))
        _write_state(state_file, process, worktree, None)

        if serve:
            deadline = time.monotonic() + timeout_seconds
            while not url and time.monotonic() < deadline:
                time.sleep(0.5)
                text = ''
                for file in (log, err):
                    if os.path.exists(file):
                        text += ps_compat.read_all_text(file)
                match = _URL.search(_ANSI_COLOR.sub('', text))
                if match:
                    url = match.group(0)
                elif process.poll() is not None:
                    raise kit.KitError('The preview command exited with code {} before printing a URL. See {} and '
                                       '{}.'.format(process.returncode, log, err))
            if not url:
                raise kit.KitError('The preview command printed no URL within {} seconds. See {} and {}.'.format(
                    timeout_seconds, log, err))
            _write_state(state_file, process, worktree, url)
        else:
            # A game that fails to start does so at once. The logs stay in the state folder.
            try:
                code = process.wait(3)
            except subprocess.TimeoutExpired:
                code = 0
            if code != 0:
                raise kit.KitError('The play command exited with code {}. See {} and {}.'.format(code, log, err))
    except Exception:
        stop_preview(root, worktree, state_file)
        raise

    if url:
        yield 'Preview of {} ({}): {}'.format(label, found, url)
    else:
        yield 'Started {} ({}): {}'.format(label, found, start)
    yield 'Worktree: {}'.format(worktree)
    again = '--branch {}'.format(branch) if branch else '--pr {}'.format(pr)
    yield 'Stop it with: preview_pr.py {} --stop'.format(again)


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description='Launches the build of a pull request or of a prototype branch.')
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument('--pr', type=int)
    target.add_argument('--branch')
    parser.add_argument('--check', action='store_true')
    parser.add_argument('--project-dir', default='.')
    parser.add_argument('--command-file', default='')
    parser.add_argument('--stop', action='store_true')
    parser.add_argument('--print', action='store_true')
    parser.add_argument('--head', default='')
    parser.add_argument('--allow-sensitive', action='store_true')
    parser.add_argument('--expose', action='store_true')
    parser.add_argument('--timeout-seconds', type=int, default=60)
    arguments = parser.parse_args(argv)
    try:
        if arguments.branch is not None and not arguments.branch:
            raise kit.KitError('Cannot validate argument on parameter \'Branch\'. The argument "" does not '
                               'match the "^proto/[A-Za-z0-9][A-Za-z0-9._-]*$" pattern.')
        for line in preview_pr(pr=arguments.pr, branch=arguments.branch or '', check=arguments.check,
                               project_dir=arguments.project_dir, command_file=arguments.command_file,
                               stop=arguments.stop, print=arguments.print, head=arguments.head,
                               allow_sensitive=arguments.allow_sensitive, expose=arguments.expose,
                               timeout_seconds=arguments.timeout_seconds):
            sys.stdout.write(line + '\n')
            sys.stdout.flush()
    except Exception as error:
        sys.stderr.write('{}\n'.format(error))
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
