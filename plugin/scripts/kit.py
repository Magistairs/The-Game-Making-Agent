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


def run(argv, cwd=None, input=None, timeout=None, env=None, check=False, on_line=None):
    """Runs a command from its argument list, never through a shell, and returns a Result.

    Stdout and stderr are captured apart, as UTF-8 text. A command that is not on PATH
    gives code NOT_FOUND, and one that passes 'timeout' seconds is killed and raises
    subprocess.TimeoutExpired. With check=True, a non-zero exit raises CommandError with
    the command, its code and its stderr. With 'on_line', each line of stdout is also
    passed to that function as it comes, without its line end.

    Every kit script starts processes through this function: tests replace it.
    """
    argv = [str(part) for part in argv]
    try:
        if on_line is not None:
            result = _run_by_line(argv, cwd, input, timeout, env, on_line)
        else:
            done = subprocess.run(argv, cwd=cwd, input=input, timeout=timeout, env=env,
                                  stdin=None if input is not None else subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  encoding='utf-8', errors='replace')
            result = Result(argv, done.returncode, done.stdout or '', done.stderr or '')
    except FileNotFoundError:
        result = Result(argv, NOT_FOUND, '', '{} not found on PATH.'.format(argv[0]))
    if check and not result.ok:
        detail = (result.err.strip() + ' ' + ' '.join(result.lines)).strip()
        raise CommandError('{} failed with exit code {}. {}'.format(
            ' '.join(argv), result.code, detail).strip(), result)
    return result


def _run_by_line(argv, cwd, input, timeout, env, on_line):
    """run() for a command whose stdout is read line by line while it runs. Stdin and
    stderr go through temporary files, so that no pipe fills up while stdout is read."""
    with tempfile.TemporaryFile() as errors, tempfile.TemporaryFile() as feed:
        stdin = subprocess.DEVNULL
        if input is not None:
            feed.write(input.encode('utf-8'))
            feed.seek(0)
            stdin = feed
        process = subprocess.Popen(argv, cwd=cwd, env=env, stdin=stdin, stdout=subprocess.PIPE,
                                   stderr=errors, encoding='utf-8', errors='replace')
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


def kit_issue_repository():
    """The repository where kit issues are tracked, as https://github.com/<owner>/<name>, or ''.
    When the kit runs from a git checkout of its own repository (the parent of the plugin
    folder holds .git and .claude-plugin/marketplace.json) whose origin is on GitHub, that
    origin: the development repository, which can differ from the public one. Otherwise (an
    installed plugin), the `repository` of plugin.json."""
    root = os.path.dirname(PLUGIN_ROOT)
    if os.path.exists(os.path.join(root, '.git')) and os.path.isfile(os.path.join(root, '.claude-plugin', 'marketplace.json')):
        try:
            origin = git(['remote', 'get-url', 'origin'], cwd=root, check=False, timeout=10)
            match = re.search(r'github\.com[:/]([A-Za-z0-9._-]+/[A-Za-z0-9._-]+?)(\.git)?/?$', origin.out.strip(), re.IGNORECASE)
            if origin.code == 0 and match:
                return 'https://github.com/' + match.group(1)
        except Exception:
            pass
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


# --- Name --------------------------------------------------------------------------------
# The kit's name, and the one it had before #1172. What the kit writes carries NAME. What it
# reads also accepts OLD_NAME, so a project or a machine set up under the old name keeps
# working until it is migrated (#1173: python3 <kit>/scripts/migrate_tgma.py). Every other
# file takes the names below from here, and never writes the old name as a literal:
# OLD_NAME is built in two parts so that the leftover-name test leaves it as it is.
# Functions read NAME and OLD_NAME when called, so a test may change them.

NAME = 'tgma'
OLD_NAME = 'g' + 'ma'
MIGRATE_SCRIPT = 'migrate_tgma'


def names():
    """NAME, then OLD_NAME when it differs: the names a reader accepts, the new one first."""
    return [NAME] if OLD_NAME == NAME else [NAME, OLD_NAME]


# The marketplace the kit is published in.
MARKETPLACE = 'game-making-agent'


def names_pattern():
    """A regular expression group matching NAME or OLD_NAME in any case, to put in a pattern
    that reads text the kit wrote (a comment marker, a status line, a check name)."""
    return '(?i:{})'.format('|'.join(re.escape(name) for name in names()))


def name_regex(pattern):
    """'pattern' with each '{name}' replaced by names_pattern(): a regular expression for
    text the kit wrote under its name or its old one."""
    return pattern.replace('{name}', names_pattern())


def with_old_names(text):
    """[text] plus, when the kit was renamed, 'text' with its name written under the old one
    in each case form ('<!-- x:designer -->' with x the name). To find a marker the kit wrote
    before the rename."""
    found = [text]
    if OLD_NAME != NAME:
        old = text
        for new_form, old_form in ((NAME.upper(), OLD_NAME.upper()), (NAME.capitalize(), OLD_NAME.capitalize()),
                                   (NAME, OLD_NAME)):
            old = old.replace(new_form, old_form)
        if old != text:
            found.append(old)
    return found


def has_marker(text, marker):
    """True when 'text' holds 'marker' under the kit's name or its old one."""
    text = str(text or '')
    return any(form in text for form in with_old_names(marker))


def starts_with_marker(text, marker):
    """True when 'text' starts with 'marker' under the kit's name or its old one."""
    text = str(text or '')
    return any(text.startswith(form) for form in with_old_names(marker))


def folder_name(parent, prefix='.'):
    """prefix + NAME, or prefix + OLD_NAME when 'parent' has only that one (a project or a
    user folder not migrated yet). 'parent' may be None or ''. prefix '' names a folder of
    the kit in a system folder (the user's config or local data folder)."""
    new = prefix + NAME
    old = prefix + OLD_NAME
    if parent and not os.path.isdir(os.path.join(parent, new)) and os.path.isdir(os.path.join(parent, old)):
        return old
    return new


def project_folder_name(project_dir):
    """'.tgma', or the old folder's name when it holds config.json and the new one does not
    (a project not migrated). A stray new folder (state written there, a half-done
    migration) does not hide the config of a project not migrated."""
    new = '.' + NAME
    old = '.' + OLD_NAME
    if (project_dir and os.path.isfile(os.path.join(project_dir, old, 'config.json'))
            and not os.path.isfile(os.path.join(project_dir, new, 'config.json'))):
        return old
    return new


def project_folder(project_dir):
    """The project's kit folder: <project>/.tgma, or the old one in a project not migrated
    (project_folder_name)."""
    return os.path.join(project_dir, project_folder_name(project_dir))


def project_path(project_dir, *parts):
    """A path inside the project's kit folder, such as project_path(p, 'state', 'pause')."""
    return os.path.join(project_folder(project_dir), *parts)


def project_relative(project_dir, *parts):
    """The same path relative to the project, with '/' separators, for a prompt, a log line
    or a git path: '.tgma/state/logs/x.json' (or the old folder in a project not migrated)."""
    return '/'.join([project_folder_name(project_dir)] + [part for part in parts if part])


def for_project(text, project_dir):
    """'text' (a prompt or a permission rule that names paths under '.tgma/') for this
    project: in a project not migrated, those paths name the old folder instead."""
    actual = project_folder_name(project_dir)
    if actual == '.' + NAME:
        return text
    return re.sub(r'(?<![\w.])' + re.escape('.' + NAME) + r'(?=[/\\])', actual, text)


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
    """Case-insensitive path comparison on Windows."""
    a, b = os.path.normpath(a), os.path.normpath(b)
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
    """The user's kit folder: ~/.tgma, or the old one when only it exists. '' when the home
    folder is unknown."""
    home = user_home() if home is None else home
    if not home:
        return ''
    return os.path.join(home, folder_name(home))


def with_old_folder(paths):
    """A list of project paths (such as sensitive-paths.json) with, after each one under
    '.tgma/', the same path under the old folder: a project not migrated has its files there."""
    out = []
    prefix = '.' + NAME + '/'
    for path in paths:
        out.append(path)
        if OLD_NAME != NAME and isinstance(path, str) and path.lower().startswith(prefix):
            out.append('.' + OLD_NAME + '/' + path[len(prefix):])
    return out


def folder_pattern():
    """A regular expression matching the project's kit folder name, '.tgma' or the old one."""
    return r'\.' + names_pattern()


def user_rule_paths(*parts):
    """A user file as a permission rule names it, under both folders, the new one first:
    ['~/.tgma/secrets.json', <the same under the old folder>]. A deny rule must cover
    both while a machine is not migrated."""
    return ['~/.{}/{}'.format(name, '/'.join(parts)) for name in names()]


def old_name_in_use(project_dir=None, home=None):
    """The old folders still in use, as paths: the project's and the user's, when they
    exist without the new one. Empty when the names are the same."""
    if OLD_NAME == NAME:
        return []
    found = []
    if project_dir and project_folder_name(project_dir) != '.' + NAME:
        found.append(project_folder(project_dir))
    home = user_home() if home is None else home
    if home and folder_name(home) != '.' + NAME:
        found.append(user_folder(home))
    return found


def merge_folder(old, new):
    """Moves what is in the folder 'old' into the folder 'new' and removes 'old' when it ends
    up empty. Returns the counts {'moved', 'same', 'beside', 'left'} and the error texts.

    The rule: nothing in 'new' is ever overwritten. An entry missing from 'new' is moved as a
    whole (a folder by one rename). A folder in both is merged the same way. A file in both:
    when the bytes are the same the old copy is deleted, else the old one is kept beside the
    new one as '<name>.from-<old name>' (left in place when that name is taken too). An entry
    that cannot be moved (a file open on Windows) stays in 'old'."""
    counts = {'moved': 0, 'same': 0, 'beside': 0, 'left': 0}
    errors = []
    _merge_into(old, new, counts, errors)
    try:
        os.rmdir(old)
    except OSError:
        pass
    return counts, errors


def _same_bytes(a, b):
    try:
        if os.path.getsize(a) != os.path.getsize(b):
            return False
        with open(a, 'rb') as first, open(b, 'rb') as second:
            return first.read() == second.read()
    except OSError:
        return False


def _merge_into(old, new, counts, errors):
    os.makedirs(new, exist_ok=True)
    for name in sorted(os.listdir(old)):
        source = os.path.join(old, name)
        target = os.path.join(new, name)
        try:
            if not os.path.lexists(target):
                try:
                    os.rename(source, target)
                    counts['moved'] += 1
                    continue
                except OSError:
                    if not os.path.isdir(source) or os.path.islink(source):
                        raise
                # A folder that cannot move whole (a file open in it): its entries, one by one.
            if os.path.isdir(source) and not os.path.islink(source) and (os.path.isdir(target) or not os.path.lexists(target)):
                _merge_into(source, target, counts, errors)
                try:
                    os.rmdir(source)
                except OSError:
                    pass
            elif os.path.isfile(source) and os.path.isfile(target) and _same_bytes(source, target):
                os.remove(source)
                counts['same'] += 1
            else:
                beside = '{}.from-{}'.format(target, OLD_NAME)
                if os.path.lexists(beside):
                    counts['left'] += 1
                else:
                    os.rename(source, beside)
                    counts['beside'] += 1
        except OSError as error:
            counts['left'] += 1
            errors.append('{}: {}'.format(source, error))


def adopt_old_state(project_dir):
    """Moves the untracked files (state, logs) left in the project's old kit folder into the
    new one, once the checkout has the new folder (a migration PR was merged): the pause flag,
    counters and holds are kept. Does nothing while git still tracks a file under the old
    folder (a project not migrated) or when there is nothing to move. See merge_folder for
    the rule when both folders have a file. Never raises. Returns one line saying what was
    moved, or '' when nothing was done."""
    try:
        if OLD_NAME == NAME or not project_dir:
            return ''
        old = os.path.join(project_dir, '.' + OLD_NAME)
        new = os.path.join(project_dir, '.' + NAME)
        if not (os.path.isdir(new) and os.path.isdir(old)) or os.path.islink(old):
            return ''
        tracked = run(['git', 'ls-files', '-z', '--', '.' + OLD_NAME], cwd=project_dir)
        if not tracked.ok or tracked.out.strip('\0'):
            return ''
        counts, errors = merge_folder(old, new)
        if not any(counts.values()):
            return ''
        line = 'Moved the files left in .{} to .{}: {} moved, {} identical dropped, {} kept beside as *.from-{}'.format(
            OLD_NAME, NAME, counts['moved'], counts['same'], counts['beside'], OLD_NAME)
        if counts['left']:
            line += ', {} left in .{} ({})'.format(counts['left'], OLD_NAME, '; '.join(errors[:3]) or 'name taken')
        return line + '.'
    except Exception as error:
        return 'Could not move the files left in .{} to .{}: {}'.format(OLD_NAME, NAME, error)


def env_name(name):
    """The environment variable the kit writes: 'UNATTENDED' -> 'TGMA_UNATTENDED'."""
    return NAME.upper() + '_' + name


def getenv(name, default=None):
    """The environment variable NAME_<name>, else the old OLD_NAME_<name> (a hook or a
    service set up under the old name still sets it), else 'default'. An empty value counts
    as unset."""
    for prefix in names():
        value = os.environ.get(prefix.upper() + '_' + name)
        if value:
            return value
    return default


def ticket_branch(number):
    """The branch of a ticket's work: 'tgma/issue-<n>'."""
    return '{}/issue-{}'.format(NAME, int(number))


def ticket_branches(number):
    """The branches a ticket's work may be on, the new name first: an open PR made under the
    old name is still found."""
    return ['{}/issue-{}'.format(name, int(number)) for name in names()]


def ticket_branch_number(branch):
    """The ticket number of a ticket branch under either name ('tgma/issue-<n>'), any
    case; None for another branch."""
    match = re.match(r'^{}/issue-([0-9]{{1,9}})$'.format(names_pattern()), str(branch or ''), re.IGNORECASE)
    return int(match.group(1)) if match else None


def check_name(short):
    """The commit status the kit posts: 'test' -> 'tgma/test'."""
    return '{}/{}'.format(NAME, short)


def is_check(context, short):
    """True when a commit status context is the kit's 'short' check, under either name."""
    return str(context or '').lower() in ['{}/{}'.format(name, short).lower() for name in names()]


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
    if offset and offset.upper() == 'Z':
        zone = datetime.timezone.utc
    elif offset:
        sign = -1 if offset[0] == '-' else 1
        digits = offset[1:].replace(':', '')
        zone = datetime.timezone(sign * datetime.timedelta(hours=int(digits[:2]), minutes=int(digits[2:])))
    try:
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
