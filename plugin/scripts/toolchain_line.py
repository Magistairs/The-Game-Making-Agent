"""A toolchain line (toolchain.install, .build, .test, .testChanged, .headless, .capture,
.serve, .play, .balance and .metrics, and telemetry.report, of .tgma/config.json) is one
program and its arguments. The kit starts that program itself, without a shell, so a line does
the same on Windows and on Linux and no
shell has to be installed to read it.

How a line is read (split):
- Spaces and tabs separate the words.
- Double quotes and single quotes group words into one: "not functional", 'a b'. Inside
  one kind of quote the other kind is an ordinary character. A quoted part and what touches
  it make one word (--name="a b" is the word --name=a b); "" is an empty word.
- There is no escape character. A backslash is an ordinary character (tools\\test.py), and
  so is a doubled quote: "a""b" is the word ab. A word that needs a double quote goes in
  single quotes and the other way round; one that needs both is written as two quoted parts
  side by side.
- Nothing is expanded: no variable, no wildcard (* reaches the program as written), no ~.
- Refused (kit.KitError), because only a shell gives them a meaning: a pipe, &&, ||, ;, &,
  a redirection (< or >), a backtick, a variable ($name, ${name}, %name%), $(...), a
  variable set before the program (CI=1 npm test), a quote that is never closed, a second
  line, an empty line. Inside single quotes every character is passed as written. Inside
  double quotes too, but for a backtick and a variable, which stay refused there: a shell
  would replace them.

How the program is found (get_command):
- python3, python and py start the Python that runs the kit (sys.executable).
- A name without a folder is looked up on PATH (npm finds npm.cmd on Windows).
- A name with a folder (./tools/test.py) is a file, relative to the project folder.
- A .py file is started with the Python that runs the kit.
- A .ps1 file is started with PowerShell (pwsh, else Windows PowerShell) when one is
  installed. This form is kept for the projects that have such a script; it is not the one
  to choose for a new line, as it needs PowerShell on every machine.

Limits on Windows: a .cmd or .bat program (npm, npx) is run by cmd.exe, which reads its
arguments again, so an argument that holds & | < > ^ % or a double quote may not reach the
program as written. A timeout stops the processes that 'taskkill /T' finds from the first
one: a process whose parent already ended is missed.
"""
import os
import re
import shutil
import signal
import subprocess
import sys

import kit

# First words that mean 'the Python that runs the kit'.
_PYTHON = ('python3', 'python', 'py')
# The version switch of the Windows launcher (py -3, py -3.12, py -3.12-64).
_PY_VERSION = re.compile(r'^-[23](\.\d+)?(-(32|64))?$')
_VARIABLE = re.compile(r'\$[A-Za-z_({]|%[A-Za-z_][A-Za-z0-9_]*%')
_ASSIGNMENT = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*=')
_POWERSHELL_NAMES = ('pwsh', 'powershell')


def _refuse(line, reason):
    return kit.KitError(
        "Toolchain line '{}' is refused: it has {}. A toolchain line is one program and its arguments, which "
        'the kit starts without a shell. Put the logic in a script and name that script in the line (a character '
        'meant for the program itself goes in single quotes).'.format(line, reason))


def split(line, prefix=False):
    """The words of a toolchain line: the program, then its arguments (the rules are at the
    top of this file). Raises kit.KitError for a line that is not a program and its
    arguments. With 'prefix', the text is the start of a line (an entry of toolchain.allow):
    it may be empty or end inside a quote."""
    text = str(line or '')
    words = []
    word = None
    quote = ''
    index = 0
    while index < len(text):
        char = text[index]
        if quote != "'" and (char == '`' or _VARIABLE.match(text, index)):
            raise _refuse(text, {'`': 'a backtick', '$': 'a variable or a command ($name, ${name}, $(...))'}.get(
                char, 'a variable (%name%)'))
        if quote:
            if char == quote:
                quote = ''
            else:
                word += char
        elif char in '"\'':
            quote = char
            word = word or ''
        elif char in ' \t':
            if word is not None:
                words.append(word)
            word = None
        elif char in '\r\n':
            if text[index:].strip():
                raise _refuse(text, 'more than one line')
            break
        elif char in '|&;<>':
            two = text[index:index + 2]
            if two in ('&&', '||'):
                raise _refuse(text, "a '{}'".format(two))
            raise _refuse(text, {'|': 'a pipe (|)', ';': "a ';'", '&': "a '&'"}.get(char, 'a redirection (< or >)'))
        else:
            word = (word or '') + char
        index += 1
    if quote and not prefix:
        raise _refuse(text, 'a quote that is never closed')
    if word is not None:
        words.append(word)
    if not words and not prefix:
        raise kit.KitError('A toolchain line is empty: it must name one program and its arguments.')
    if words and _ASSIGNMENT.match(words[0]) and (text.lstrip()[:1] not in '"\''):
        raise _refuse(text, 'a variable set before the program ({})'.format(words[0]))
    return words


def _which(name, path=None):
    """shutil.which. On Windows a name without an extension is first tried with each
    extension of PATHEXT, so that 'npm' is npm.cmd and never the extensionless shell script
    beside it."""
    if os.name == 'nt' and not os.path.splitext(name)[1]:
        for extension in [item for item in os.environ.get('PATHEXT', '.COM;.EXE;.BAT;.CMD').split(';') if item]:
            found = shutil.which(name + extension, path=path)
            if found:
                return found
    return shutil.which(name, path=path)


def test_python(word):
    """True for a first word that starts the Python that runs the kit."""
    name = str(word or '').lower()
    return (name[:-4] if name.endswith('.exe') else name) in _PYTHON


def test_powershell(word):
    """True for a first word that needs PowerShell: a .ps1 script, or pwsh or powershell
    itself."""
    name = str(word or '').lower()
    return name.endswith('.ps1') or (name[:-4] if name.endswith('.exe') else name) in _POWERSHELL_NAMES


def find_program(word, work_dir='', path=None):
    """The file that the first word of a line starts, or None: the Python that runs the kit
    for python3, python and py, a file under 'work_dir' for a word with a folder, else a
    program of PATH ('path', by default the PATH of this process)."""
    word = str(word or '')
    if not word:
        return None
    if test_python(word):
        return sys.executable or _which(word, path)
    if '/' not in word and '\\' not in word:
        return _which(word, path)
    # A backslash separates folders on every system, so that one line fits both.
    file = word if os.name == 'nt' else word.replace('\\', '/')
    file = os.path.normpath(os.path.join(work_dir or os.getcwd(), file))
    if os.path.isfile(file):
        return file
    # On Windows, ./tools/build also names tools/build.cmd or .exe.
    return _which(file) if os.name == 'nt' else None


def find_powershell(path=None):
    """pwsh, else Windows PowerShell on Windows, else None."""
    return _which('pwsh', path) or (_which('powershell.exe', path) if os.name == 'nt' else None)


def get_command(line, work_dir='', env=None):
    """The argument list that starts a toolchain line in the project folder 'work_dir':
    the full path of the program (see the top of this file), then the arguments. 'env' is
    the environment the program will get, whose PATH is searched; by default the one of this
    process. Raises kit.KitError for a refused line and for a program that is not found."""
    words = split(line)
    word, rest = words[0], words[1:]
    path = env.get('PATH') if env is not None else None
    if test_python(word) and word.lower() in ('py', 'py.exe') and rest and _PY_VERSION.match(rest[0]):
        rest = rest[1:]
    program = find_program(word, work_dir, path)
    if not program:
        where = 'in the project folder' if ('/' in word or '\\' in word) else 'on PATH'
        raise kit.KitError("Toolchain line '{}': the program '{}' was not found {}.".format(line, word, where))
    lower = program.lower()
    if lower.endswith('.py'):
        return [sys.executable, program] + rest
    if lower.endswith('.ps1'):
        shell = find_powershell(path)
        if not shell:
            raise kit.KitError(
                "Toolchain line '{}': '{}' is a PowerShell script and PowerShell (pwsh) is not installed. Install "
                'it, or name a program or a Python script in the line.'.format(line, word))
        policy = ['-ExecutionPolicy', 'Bypass'] if os.name == 'nt' else []
        return [shell, '-NoProfile', '-NonInteractive'] + policy + ['-File', program] + rest
    if os.name != 'nt' and not os.access(program, os.X_OK):
        raise kit.KitError("Toolchain line '{}': '{}' is not executable. Make it executable (chmod +x), or start "
                           'it with its interpreter.'.format(line, word))
    return [program] + rest


def _descendants(pid):
    """The pids of the processes started by 'pid', directly or not (outside Windows)."""
    parents = {}
    if os.path.isdir('/proc/self'):
        for name in os.listdir('/proc'):
            if not name.isdigit():
                continue
            try:
                with open('/proc/{}/stat'.format(name), encoding='utf-8', errors='replace') as stream:
                    # pid (name) state ppid: the name may hold spaces and brackets.
                    parents[int(name)] = int(stream.read().rsplit(')', 1)[1].split()[1])
            except (OSError, ValueError, IndexError):
                continue
    else:
        for row in kit.run(['ps', '-A', '-o', 'pid=,ppid=']).lines:
            parts = row.split()
            if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                parents[int(parts[0])] = int(parts[1])
    tree = [pid]
    for parent in tree:
        tree.extend(child for child, of in parents.items() if of == parent and child not in tree)
    return tree[1:]


def stop_tree(pid, group=False):
    """Kills a process and those it started. Outside Windows: its descendants, found by
    their parent, and with 'group' its whole process group (a process started by run leads
    one), which also holds the children whose parent already ended. On Windows:
    'taskkill /T /F', which follows the parent of each process only."""
    if os.name == 'nt':
        kit.run(['taskkill', '/T', '/F', '/PID', str(pid)])
        return
    tree = [pid] + _descendants(pid)
    if group:
        try:
            os.killpg(pid, signal.SIGKILL)
        except OSError:
            pass
    for process in tree:
        try:
            os.kill(process, signal.SIGKILL)
        except OSError:
            pass


def run(line, work_dir, log_path, timeout_seconds=None, env=None):
    """Starts a toolchain line in 'work_dir' and waits for its end: what it prints (stdout
    and stderr, in order) goes to the file 'log_path', it reads no input, and it gets 'env'
    (by default the environment of this process). Past 'timeout_seconds' the program and
    the processes it started are killed (stop_tree). Returns {'timed_out', 'code'}: the exit
    code, or None after a timeout. Raises kit.KitError, the log left empty, for a refused
    line and for a program that is not found or cannot start."""
    with open(log_path, 'wb'):
        argv = get_command(line, work_dir, env)
    try:
        return run_command(argv, work_dir, log_path, timeout_seconds, env)
    except OSError as error:
        raise kit.KitError("Toolchain line '{}' could not start: {}".format(line, error))


def run_command(argv, work_dir, log_path, timeout_seconds=None, env=None):
    """run for a command given as its argument list. Raises OSError when it cannot start."""
    with open(log_path, 'wb') as log:
        options = {'creationflags': getattr(subprocess, 'CREATE_NO_WINDOW', 0)} if os.name == 'nt' else {
            # The program leads its own session and process group, so a timeout reaches all of it.
            'start_new_session': True}
        process = subprocess.Popen(argv, cwd=work_dir or None, env=env, stdin=subprocess.DEVNULL, stdout=log,
                                   stderr=subprocess.STDOUT, **options)
    try:
        return {'timed_out': False, 'code': process.wait(timeout=timeout_seconds)}
    except subprocess.TimeoutExpired:
        pass
    stop_tree(process.pid, group=True)
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass
    return {'timed_out': True, 'code': None}
