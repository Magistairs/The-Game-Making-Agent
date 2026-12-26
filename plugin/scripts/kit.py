"""Shared base of the kit's Python scripts: the Python version check, running commands
(gh, git) without a shell, the project config, JSON state files and timestamps.

Standard library only. Every kit script imports this module first, so the version check
below runs before anything else. Keep this file parseable by Python 3.6, or an old
interpreter reports a syntax error instead of the message.
"""
import sys

MIN_PYTHON = (3, 9)


def python_too_old(version=None):
    """The message for an interpreter older than MIN_PYTHON, or '' when it is recent enough."""
    version = tuple((version or sys.version_info)[:3])
    if version >= MIN_PYTHON:
        return ''
    return ('tgma needs Python {}.{} or newer, and this is Python {}. Install a newer '
            'Python 3 (Windows: "winget install Python.Python.3.13" or the Microsoft '
            'Store; macOS: "brew install python"; Linux: the distribution package).'
            ).format(MIN_PYTHON[0], MIN_PYTHON[1], '.'.join(str(part) for part in version))


if python_too_old():
    sys.exit(python_too_old())

import datetime
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import time

import gh_cache

SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
PLUGIN_ROOT = os.path.dirname(SCRIPTS_DIR)


class KitError(Exception):
    """An error whose message is meant for the user or the log, without a traceback."""


class CommandError(KitError):
    """A command that exited with a non-zero code. 'result' holds its Result."""

    def __init__(self, message, result):
        super().__init__(message)
        self.result = result


class Result:
    """What a command returned: exit code, stdout and stderr as text."""

    def __init__(self, argv, code, out, err):
        self.argv = list(argv)
        self.code = code
        self.out = out
        self.err = err

    @property
    def ok(self):
        return self.code == 0

    @property
    def lines(self):
        """The stdout lines, without line ends (ps_compat.output_lines: a form feed or a
        Unicode line separator does not cut a line)."""
        import ps_compat  # noqa: E402  (ps_compat imports kit)
        return ps_compat.output_lines(self.out)

    @property
    def text(self):
        """The stdout as one trimmed text."""
        return self.out.strip()

    def __repr__(self):
        return 'Result(code={}, argv={!r})'.format(self.code, self.argv)


# Exit code of a command that is not installed, as a shell reports it.
NOT_FOUND = 127
# A gh or git call that hangs (a stalled connection) would freeze the runner, whose timer
# cannot start the next run meanwhile. Unless the caller gives a timeout, they get these, in
# seconds (git: a fetch or a push of a large branch), and passing one gives a failed Result
# with code TIMED_OUT that reads as a transient error.
GH_TIMEOUT = 120
GIT_TIMEOUT = 600
TIMED_OUT = 124
# gh and git fail at once on a credential problem instead of asking on a terminal nobody sees.
NO_PROMPT = {'GIT_TERMINAL_PROMPT': '0', 'GH_PROMPT_DISABLED': '1'}
# The one limit of every `gh pr list` / `gh issue list` call: gh defaults to 30 and a literal
# below the real count silently drops items. A test refuses a literal `--limit` in the scripts.
GH_LIST_LIMIT = '1000'
# The limit of a list read only to know whether it holds anything.
GH_EXISTS_LIMIT = '1'


def _windows_program(name):
    """The file that a bare program name starts on Windows, found on PATH alone. CreateProcess
    looks in the current folder first, where a file of the project could take the place of gh
    or git. Like it, only '.exe' is added to a name. None (the name is used as it is) for a
    name with a folder and on other systems. Raises FileNotFoundError when PATH has no such file."""
    if os.name != 'nt' or re.search(r'[\\/:]', name):
        return None
    file = name if os.path.splitext(name)[1] else name + '.exe'
    for folder in os.environ.get('PATH', '').split(os.pathsep):
        folder = folder.strip('"')
        if os.path.isabs(folder) and not same_path(folder, os.getcwd()):
            found = shutil.which(os.path.join(folder, file))
            if found:
                return found
    raise FileNotFoundError(name)


def run(argv, cwd=None, input=None, timeout=None, env=None, check=False, on_line=None):
    """Runs a command from its argument list, never through a shell, and returns a Result.
    A program of the current folder is never started by its bare name (_windows_program).

    Stdout and stderr are captured apart, as UTF-8 text. A command that is not on PATH
    gives code NOT_FOUND, and one that passes 'timeout' seconds is killed and raises
    subprocess.TimeoutExpired. gh and git get NO_PROMPT in their environment; without a
    timeout they get GH_TIMEOUT or GIT_TIMEOUT, and passing it gives code TIMED_OUT instead
    of raising. With check=True, a non-zero exit raises CommandError with
    the command, its code and its stderr. With 'on_line', each line of stdout is also
    passed to that function as it comes, without its line end. A git command that names an
    empty object starts a repair, and is made again if it failed (git_repair).

    Every kit script starts processes through this function: tests replace it.
    """
    argv = [str(part) for part in argv]
    program = re.sub(r'\.exe$', '', os.path.basename(argv[0]), flags=re.I).lower() if argv else ''
    limit = {'gh': GH_TIMEOUT, 'git': GIT_TIMEOUT}.get(program)
    if limit:
        env = dict(os.environ if env is None else env, **NO_PROMPT)
    default_limit = timeout is None and limit is not None
    if default_limit:
        timeout = limit
    cacheable = on_line is None and input is None and gh_cache.is_read(argv)
    if cacheable:
        cached = gh_cache.read_cached(argv, cwd, env)
        if cached is not None:
            return Result(argv, 0, cached[0], cached[1])
    started = time.time()
    changes = not cacheable and gh_cache.is_change(argv)
    try:
        if on_line is not None:
            result = _run_by_line(argv, cwd, input, timeout, env, on_line)
        elif limit:
            result = _run_tree(argv, cwd, input, timeout, env)
        else:
            done = subprocess.run(argv, executable=_windows_program(argv[0]), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), cwd=cwd, input=input,
                                  timeout=timeout, env=env,
                                  stdin=None if input is not None else subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  encoding='utf-8', errors='replace')
            result = Result(argv, done.returncode, done.stdout or '', done.stderr or '')
    except FileNotFoundError:
        result = Result(argv, NOT_FOUND, '', '{} not found on PATH.'.format(argv[0]))
    except subprocess.TimeoutExpired:
        if not default_limit:
            raise
        result = Result(argv, TIMED_OUT, '', '{} timed out after {} s.'.format(program, timeout))
    finally:
        # Even a change that failed or timed out may have reached GitHub.
        if changes:
            gh_cache.forget_reads(cwd)
    if program == 'git' and 'is empty' in result.err:
        import git_repair  # here, as git_repair imports kit
        if git_repair.repair_reported(argv, result.err, cwd) and not result.ok:
            with git_repair.no_repair():
                return run(argv, cwd, input, None if default_limit else timeout, env, check, on_line)
    if cacheable and result.ok:
        gh_cache.store_read(argv, cwd, env, started, result.out, result.err)
    if check and not result.ok:
        # Never stdout: a failed `gh api --paginate` printed the pages it read, text of outside
        # authors that no author check has passed. A caller that needs it reads error.result.
        raise CommandError('{} failed with exit code {}. {}'.format(
            ' '.join(argv), result.code, result.err.strip()).strip(), result)
    return result


def _run_tree(argv, cwd, input, timeout, env):
    """run() for gh and git: a timeout also kills the processes they started. `git fetch`
    waits for a git-remote-https that holds the connection, and on Windows the output pipes."""
    with subprocess.Popen(argv, executable=_windows_program(argv[0]), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), cwd=cwd, env=env,
                          stdin=subprocess.DEVNULL if input is None else subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          encoding='utf-8', errors='replace',
                          # Its own process group: a kill reaches children whose parent ended.
                          start_new_session=os.name != 'nt') as process:
        try:
            out, err = process.communicate(input, timeout=timeout)
        except BaseException:
            import toolchain_line  # here, as toolchain_line imports kit
            toolchain_line.stop_tree(process.pid, group=os.name != 'nt')
            process.kill()
            raise
        return Result(argv, process.returncode, out, err)


def _run_by_line(argv, cwd, input, timeout, env, on_line):
    """run() for a command whose stdout is read line by line while it runs. Stdin and
    stderr go through temporary files, so that no pipe fills up while stdout is read."""
    with tempfile.TemporaryFile() as errors, tempfile.TemporaryFile() as feed:
        stdin = subprocess.DEVNULL
        if input is not None:
            feed.write(input.encode('utf-8'))
            feed.seek(0)
            stdin = feed
        process = subprocess.Popen(argv, executable=_windows_program(argv[0]), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), cwd=cwd, env=env,
                                   stdin=stdin, stdout=subprocess.PIPE, stderr=errors, encoding='utf-8', errors='replace')
        expired = []
        timer = None
        if timeout is not None:
            def stop():
                expired.append(True)
                process.kill()
            timer = threading.Timer(timeout, stop)
            timer.daemon = True
            timer.start()
        lines = []
        try:
            for line in process.stdout:
                lines.append(line)
                on_line(line[:-1] if line.endswith('\n') else line)
            code = process.wait()
        except BaseException:
            process.kill()
            process.wait()
            raise
        finally:
            if timer:
                timer.cancel()
            process.stdout.close()
        if expired:
            raise subprocess.TimeoutExpired(argv, timeout, output=''.join(lines))
        errors.seek(0)
        err = re.sub(r'\r\n?', '\n', errors.read().decode('utf-8', errors='replace'))
        return Result(argv, code, ''.join(lines), err)


def git(arguments, cwd=None, check=True, timeout=None):
    """Runs git in 'cwd' and returns its Result. Raises CommandError when git fails."""
    return run(['git'] + list(arguments), cwd=cwd, check=check, timeout=timeout)


def marketplace_plugins(project_dir):
    """The plugin names of the project's .claude-plugin/marketplace.json, lowercase."""
    doc = read_json(os.path.join(project_dir, '.claude-plugin', 'marketplace.json'))
    plugins = doc.get('plugins') if isinstance(doc, dict) else None
    names = [plugin.get('name') for plugin in plugins if isinstance(plugin, dict)] if isinstance(plugins, list) else []
    return [name.strip().lower() for name in names if isinstance(name, str) and name.strip()]


def is_kit_repository(project_dir):
    """True when 'project_dir' is the kit's own repository: its marketplace file lists the kit
    (another plugin's repository has such a file too). The remote URL says nothing: the
    development repository differs from the public one."""
    return bool(project_dir) and NAME in marketplace_plugins(project_dir)


def kit_issue_repository(project_dir=None):
    """The repository where kit issues are tracked, as https://github.com/<owner>/<name>, or ''.
    When the project is the kit's own repository, its GitHub origin, or '': never the public
    one. Else, when the kit runs from a git checkout of its own repository whose origin is on
    GitHub, that origin: the development repository. Otherwise (an installed plugin), the
    `repository` of plugin.json."""
    own = is_kit_repository(project_dir)
    root = project_dir if own else os.path.dirname(PLUGIN_ROOT)
    if own or (os.path.exists(os.path.join(root, '.git')) and is_kit_repository(root)):
        try:
            origin = git(['remote', 'get-url', 'origin'], cwd=root, check=False, timeout=10)
            match = re.search(r'github\.com[:/]([A-Za-z0-9._-]+/[A-Za-z0-9._-]+?)(\.git)?/?$', origin.out.strip(), re.IGNORECASE)
            if origin.code == 0 and match:
                return 'https://github.com/' + match.group(1)
        except Exception:
            pass
    if own:
        return ''
    try:
        manifest = json.loads(read_text(os.path.join(PLUGIN_ROOT, '.claude-plugin', 'plugin.json'), ''))
        repository = manifest.get('repository') if isinstance(manifest, dict) else ''
        return repository.strip() if isinstance(repository, str) else ''
    except ValueError:
        return ''


def script_command(name, *arguments):
    """The argument list that runs the kit script 'name' (such as 'usage_log') with the
    interpreter of the current process."""
    if not name.endswith('.py'):
        name += '.py'
    return [sys.executable, os.path.join(SCRIPTS_DIR, name)] + [str(a) for a in arguments]


def python_text(windows=None):
    """How a command line read by a human or a model starts Python: 'python3', or on
    Windows 'py -3' when python3 is not found."""
    if windows is None:
        windows = os.name == 'nt'
    if windows and not shutil.which('python3'):
        return 'py -3'
    return 'python3'


def script_command_text(name, *arguments, windows=None):
    """The command line, as text, that a human or a model types to run the kit script
    'name' (such as 'register_runner'): python3 "<kit>/scripts/register_runner.py" and
    the arguments, each one quoted when it holds a space or is empty."""
    if not name.endswith('.py'):
        name += '.py'
    words = ['"{}"'.format(os.path.join(SCRIPTS_DIR, name))]
    for argument in arguments:
        argument = str(argument)
        words.append('"{}"'.format(argument) if not argument or re.search(r'\s', argument) else argument)
    return ' '.join([python_text(windows)] + words)


def utf8_stdio():
    """Makes stdout and stderr UTF-8 whatever the console code page (Windows). Call it
    first in the main() of a script that prints text the user reads."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding='utf-8', errors='replace')
        except (AttributeError, ValueError):
            pass


def parse_int32(text):
    """[int]::TryParse: the signed 32-bit integer of a text (a sign and spaces around it are
    allowed), or None."""
    if not re.fullmatch(r'\s*[+-]?[0-9]+\s*', text):
        return None
    number = int(text)
    return number if -2 ** 31 <= number < 2 ** 31 else None


def _windows_process_alive(id):
    import ctypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    kernel.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    # PROCESS_QUERY_LIMITED_INFORMATION
    handle = kernel.OpenProcess(0x1000, 0, id)
    if not handle:
        # Access denied: the process is there, and belongs to someone else.
        return ctypes.get_last_error() == 5
    try:
        code = ctypes.c_ulong()
        if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)):
            return True
        # STILL_ACTIVE
        return code.value == 259
    finally:
        kernel.CloseHandle(handle)


def process_alive(id):
    """Whether a process has this id (a number or its text). False for anything else."""
    try:
        id = int(id)
    except (TypeError, ValueError):
        return False
    if id <= 0:
        return False
    if os.name == 'nt':
        return _windows_process_alive(id)
    try:
        os.kill(id, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except (OSError, OverflowError):
        return False
    return True


# --- Files -------------------------------------------------------------------------------

def is_link(path):
    """True for a symbolic link, a junction, or a file with more than one hard link: what
    PowerShell gives a LinkType. False for a path that does not exist."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
        return True
    return not stat.S_ISDIR(info.st_mode) and info.st_nlink > 1


def is_hidden(path):
    """True for a file or folder that a plain listing leaves out: a dot name on every system
    (git and Claude Code write them on Windows too), or the hidden attribute on Windows."""
    if os.path.basename(path).startswith('.'):
        return True
    try:
        return bool(getattr(os.lstat(path), 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_HIDDEN)
    except OSError:
        return False


def read_text(path, default=None):
    """The text of a UTF-8 file (a byte order mark is dropped), or 'default' when the file
    is missing or unreadable."""
    try:
        with open(path, 'r', encoding='utf-8-sig', newline='') as handle:
            return handle.read()
    except (OSError, UnicodeError):
        return default


def write_text_atomic(path, text):
    """Writes a UTF-8 file (no byte order mark) so that a reader sees the old content or
    the new one, never a partial file. Creates the folder when needed. The file keeps its
    permissions, and a new file gets the usual ones (the temporary file is private)."""
    path = os.path.abspath(path)
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=folder, prefix='.' + os.path.basename(path) + '.')
    try:
        with os.fdopen(handle, 'w', encoding='utf-8', newline='') as stream:
            stream.write(text)
        if os.name != 'nt':
            try:
                mode = os.stat(path).st_mode & 0o777
            except OSError:
                mask = os.umask(0)
                os.umask(mask)
                mode = 0o666 & ~mask
            os.chmod(temporary, mode)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def read_json(path, default=None):
    """The parsed content of a JSON file, or 'default' when the file is missing, empty or
    not valid JSON. Files written by PowerShell (byte order mark) are read too."""
    text = read_text(path)
    if text is None or not text.strip():
        return default
    try:
        return json.loads(text)
    except ValueError:
        return default


def to_json(data, indent=2):
    """JSON text as the kit writes it: UTF-8 characters kept, 'indent' spaces (None for one
    line), keys in insertion order."""
    if indent is None:
        return json.dumps(data, ensure_ascii=False, separators=(',', ':'))
    return json.dumps(data, ensure_ascii=False, indent=indent)


def write_json_atomic(path, data, indent=2):
    """Writes 'data' as a JSON file, atomically (see write_text_atomic)."""
    write_text_atomic(path, to_json(data, indent) + '\n')


# --- Batches -----------------------------------------------------------------------------

def number_list(text):
    """'7' or '7,8' as a list of numbers: the argparse type of an option that takes several
    (action='extend')."""
    return [int(part) for part in text.split(',')]


def batch_heading(name, index, count):
    """The line that starts the section of one item of a batch, or None for a single item."""
    return '===== {} ({} of {}) ====='.format(name, index + 1, count) if count > 1 else None


def _batch_problem(item, key, actions, fields):
    """Why an item of a batch file is refused before anything runs, or ''. Types are strict: the
    text "false" must not read as a confirmation."""
    if not isinstance(item, dict):
        return 'Each item of the batch must be a JSON object.'
    types = dict(fields, **{key: int, 'action': str})
    unknown = sorted(set(item) - set(types))
    if unknown:
        return 'Unknown key: {}. Expected: {}.'.format(', '.join(unknown), ', '.join(types))
    wrong = [name for name in types if (name in item or name in (key, 'action')) and type(item.get(name)) is not types[name]]
    if wrong:
        return 'Missing or of the wrong type: {}.'.format(', '.join('{} ({})'.format(name, types[name].__name__) for name in wrong))
    if item['action'].lower() not in actions:
        return "Unknown action '{}': expected {}.".format(item['action'], ', '.join(actions))
    return ''


def run_batch(path, key, actions, fields, action):
    """The answers of a batch file, a JSON array of objects that hold 'key' (the number),
    'action' (one of 'actions') and any of 'fields' ({name: type}). Each object goes to
    'action(item)', which returns an answer { ok, message, ... }. An item that is refused or
    fails gives ok false and the next ones still run."""
    items = read_json(path)
    if not isinstance(items, list):
        return [{key: None, 'ok': False, 'message': "'{}' is not a readable JSON array: nothing was done.".format(path)}]
    answers = []
    for item in items:
        problem = _batch_problem(item, key, actions, fields)
        try:
            answer = {'ok': False, 'message': problem} if problem else action(item)
        except Exception as error:
            answer = {'ok': False, 'message': str(error)}
        answers.append(dict({key: item.get(key) if isinstance(item, dict) else None}, **answer))
    return answers


# --- Name --------------------------------------------------------------------------------
# The kit's name: what it writes and reads.

NAME = 'tgma'


def names():
    """The names of the kit (tools/test.py asks for them)."""
    return [NAME]


# The marketplace the kit is published in.
MARKETPLACE = 'game-making-agent'
# The GitHub repository `claude plugin marketplace add` gets that marketplace from.
MARKETPLACE_REPOSITORY = 'Magistairs/The-Game-Making-Agent'


def has_marker(text, marker):
    """True when 'text' (which may be None) holds 'marker'."""
    return marker in str(text or '')


def starts_with_marker(text, marker):
    """True when 'text' (which may be None) starts with 'marker'."""
    return str(text or '').startswith(marker)


def project_folder(project_dir):
    """The project's kit folder: <project>/.tgma."""
    return os.path.join(project_dir, '.' + NAME)


def project_path(project_dir, *parts):
    """A path inside the project's kit folder, such as project_path(p, 'state', 'pause')."""
    return os.path.join(project_folder(project_dir), *parts)


def on_mac():
    return sys.platform == 'darwin'


def user_home():
    """The user's home folder: USERPROFILE on Windows, HOME elsewhere ('' when unset)."""
    if os.name == 'nt':
        return os.environ.get('USERPROFILE') or os.environ.get('HOME') or ''
    return os.environ.get('HOME') or ''


def claude_folder(home=None):
    """The active Claude Code profile folder: CLAUDE_CONFIG_DIR, else ~/.claude ('' when the
    home folder is unknown)."""
    folder = os.environ.get('CLAUDE_CONFIG_DIR')
    if folder:
        return folder
    home = user_home() if home is None else home
    return os.path.join(home, '.claude') if home else ''


def installed_plugins_path(home=None):
    """Claude Code's list of installed plugins, per scope and project, in the active profile
    ('' when the profile folder is unknown)."""
    folder = claude_folder(home)
    return os.path.join(folder, 'plugins', 'installed_plugins.json') if folder else ''


def same_path(a, b):
    """True for the same absolute path (links are not resolved). Windows ignores the case."""
    a, b = os.path.abspath(a), os.path.abspath(b)
    return a.lower() == b.lower() if os.name == 'nt' else a == b


def plugin_entries(document, name):
    """The entries of the plugin 'name' of MARKETPLACE in the installed_plugins.json document."""
    if not isinstance(document, dict):
        return []
    plugins = document.get('plugins')
    if not isinstance(plugins, dict):
        return []
    entries = plugins.get('{}@{}'.format(name, MARKETPLACE))
    if not isinstance(entries, list):
        return []
    return [entry for entry in entries if isinstance(entry, dict)]


def user_folder(home=None):
    """The user's kit folder: ~/.tgma. '' when the home folder is unknown."""
    home = user_home() if home is None else home
    if not home:
        return ''
    return os.path.join(home, '.' + NAME)


def env_name(name):
    """The environment variable the kit writes: 'UNATTENDED' -> 'TGMA_UNATTENDED'."""
    return NAME.upper() + '_' + name


def getenv(name, default=None):
    """The environment variable TGMA_<name>, else 'default'. An empty value counts as
    unset."""
    return os.environ.get(env_name(name)) or default


def ticket_branch(number):
    """The branch of a ticket's work: 'tgma/issue-<n>'."""
    return '{}/issue-{}'.format(NAME, int(number))


def ticket_branch_number(branch):
    """The ticket number of a ticket branch ('tgma/issue-<n>'), any case; None for another
    branch."""
    match = re.match(r'^{}/issue-([0-9]{{1,9}})$'.format(NAME), str(branch or ''), re.IGNORECASE)
    return int(match.group(1)) if match else None


def updatable_branch(branch, base):
    """Keep release and dependency automation branches out of session updates."""
    return bool(branch and branch != base and not branch.startswith(
        ('release/', 'release-', 'dependabot/', 'renovate/')))


def check_name(short):
    """The commit status the kit posts: 'test' -> 'tgma/test'."""
    return '{}/{}'.format(NAME, short)


def is_check(context, short):
    """True when a commit status context is the kit's 'short' check, in any case."""
    return str(context or '').lower() == check_name(short).lower()


# --- Project -----------------------------------------------------------------------------

def config_path(project_dir):
    return project_path(project_dir, 'config.json')


def state_dir(project_dir):
    return project_path(project_dir, 'state')


def disabled_file(project_dir):
    """The file that marks a project as disabled (disable_project.py)."""
    return os.path.join(state_dir(project_dir), 'disabled.json')


def disabled_markers(state):
    """The files of the state folder 'state' that mark its project as disabled: disabled.json,
    or the archived.json an earlier version of the kit wrote."""
    paths = [os.path.join(state, name) for name in ('disabled.json', 'archived.json')]
    return [path for path in paths if os.path.isfile(path)]


def read_config(project_dir, strict=False):
    """The project's .tgma/config.json as a dict, or {} when it is missing or invalid.
    With strict=True, a missing or invalid file raises KitError instead."""
    path = config_path(project_dir)
    config = read_json(path)
    if isinstance(config, dict):
        return config
    if strict:
        reason = 'is missing' if not os.path.isfile(path) else 'is not a valid JSON object'
        raise KitError('{} {}.'.format(path, reason))
    return {}


# --- Time --------------------------------------------------------------------------------

def utc_now():
    """The current time, aware, in UTC. Tests replace it."""
    return datetime.datetime.now(datetime.timezone.utc)


_TIME = re.compile(r'^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2})(?:[.,](\d+))?)?)?'
                   r'\s*(Z|[+-]\d{2}:?\d{2})?$', re.IGNORECASE)


def parse_time(text):
    """An aware UTC datetime from an ISO 8601 timestamp, or None when 'text' is not one.

    Reads what the PowerShell scripts wrote during the migration: .NET round-trip
    timestamps have seven fraction digits and a 'Z', which datetime.fromisoformat refuses
    before Python 3.11. As [DateTimeOffset]::Parse does, a timestamp without offset is
    local time, and a date alone is midnight.
    """
    match = _TIME.match(str(text or '').strip())
    if not match:
        return None
    year, month, day, hour, minute, second, fraction, offset = match.groups()
    micro = int(((fraction or '') + '000000')[:6])
    zone = None
    try:
        if offset and offset.upper() == 'Z':
            zone = datetime.timezone.utc
        elif offset:
            sign = -1 if offset[0] == '-' else 1
            digits = offset[1:].replace(':', '')
            zone = datetime.timezone(sign * datetime.timedelta(hours=int(digits[:2]), minutes=int(digits[2:])))
        value = datetime.datetime(int(year), int(month), int(day), int(hour or 0),
                                  int(minute or 0), int(second or 0), micro, zone)
        return value.astimezone(datetime.timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None


def format_time(value=None):
    """An ISO 8601 UTC timestamp with a 'Z', such as 2026-12-10T10:00:00.123456Z, which
    parse_time and PowerShell's [DateTimeOffset]::Parse both read. Defaults to now."""
    value = (value or utc_now()).astimezone(datetime.timezone.utc)
    text = value.strftime('%Y-%m-%dT%H:%M:%S')
    if value.microsecond:
        text += '.{:06d}'.format(value.microsecond)
    return text + 'Z'
