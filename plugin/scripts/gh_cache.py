"""Fewer GitHub requests: the GitHub API allows 5000 requests an hour for all the runners,
trays and scripts of an account, and loops that read the same answer again each pass empty it.

- A read cache of the gh calls made through kit.run, shared by the processes of a repository.
  Opt-in: only the reads made under cached_reads() are answered from it. Every other read goes
  to GitHub, since other local processes can write its files and it may be late: never use it
  to decide a merge or a trust, to feed a prompt, or to check again before acting.
- remember()/recall(): answers kept in the memory of one process, emptied by any change it makes."""
import contextlib
import functools
import json
import os
import threading
import time

# Short read cache of the gh calls of kit.run. The trays, notification counts and agent counters
# of a repository read the same lists several times a minute: under cached_reads(), a read that
# any process of the repository made less than READ_TTL_SECONDS ago is answered from files in
# its git folder. Any gh change (an edit, a comment, a merge...) and any git push made through
# kit.run empty it. Other changes show up at most READ_TTL_SECONDS late.
READ_TTL_SECONDS = 60
READ_DIR_NAME = 'tgma-gh-cache'
GENERATION_FILE = 'generation'


def _program(argv):
    name = os.path.basename(str(argv[0])) if argv else ''
    return name[:-4].lower() if name.lower().endswith('.exe') else name.lower()


def _git_common_dir(cwd):
    """The git folder shared by every worktree of the repository holding cwd, or ''."""
    folder = os.path.abspath(cwd or os.getcwd())
    while True:
        dot_git = os.path.join(folder, '.git')
        if os.path.isdir(dot_git):
            return dot_git
        if os.path.isfile(dot_git):
            try:
                with open(dot_git, encoding='utf-8') as handle:
                    line = handle.read().strip()
            except OSError:
                return ''
            if not line.startswith('gitdir:'):
                return ''
            git_dir = os.path.normpath(os.path.join(folder, line[len('gitdir:'):].strip()))
            try:
                with open(os.path.join(git_dir, 'commondir'), encoding='utf-8') as handle:
                    return os.path.normpath(os.path.join(git_dir, handle.read().strip()))
            except OSError:
                return git_dir
        parent = os.path.dirname(folder)
        if parent == folder:
            return ''
        folder = parent


def _api_method(args):
    """The HTTP method of a `gh api` call: -X/--method, else POST when it sends fields or a body."""
    method = ''
    sends = False
    for index, arg in enumerate(args):
        if arg in ('-X', '--method') and index + 1 < len(args):
            method = args[index + 1].upper()
        elif arg.startswith('--method='):
            method = arg.split('=', 1)[1].upper()
        elif arg.startswith('-X') and len(arg) > 2:
            method = arg[2:].upper()
        elif arg in ('-f', '-F', '--field', '--raw-field', '--input') or arg.startswith(('--field=', '--raw-field=', '--input=')):
            sends = True
    return method or ('POST' if sends else 'GET')


CACHED_COMMANDS = (('issue', 'list'), ('issue', 'view'), ('pr', 'list'), ('pr', 'view'), ('pr', 'diff'),
                   ('repo', 'view'), ('label', 'list'))
# Reads that are never cached (GitHub changes their answer by itself: checks, runs), nor empty it.
UNCACHED_READS = (('pr', 'checks'), ('pr', 'status'), ('issue', 'status'), ('run', 'list'), ('run', 'view'),
                  ('run', 'watch'), ('release', 'list'), ('release', 'view'), ('search', 'issues'), ('search', 'prs'),
                  ('workflow', 'list'), ('workflow', 'view'))
NEUTRAL = ('auth', 'version', '--version', 'help', 'completion', 'config', 'extension', 'browse')


def _endpoint(args):
    return next((arg for arg in args[1:] if not arg.startswith('-')), '')


def _reads_only(args):
    """True for gh arguments that change nothing on GitHub."""
    if not args or args[0] in NEUTRAL:
        return True
    head = tuple(args[:2])
    if head in CACHED_COMMANDS or head in UNCACHED_READS:
        return '--web' not in args and '-w' not in args or head[1] in ('list', 'view')
    if args[0] != 'api':
        return False
    endpoint = _endpoint(args)
    if endpoint == 'graphql':
        return not any('mutation' in arg for arg in args)
    return endpoint.startswith('rate_limit') or _api_method(args) == 'GET'


def is_read(argv):
    """True for a gh call that only reads and may be answered from the cache."""
    if _program(argv) != 'gh' or len(argv) < 3:
        return False
    args = [str(arg) for arg in argv[1:]]
    if not _reads_only(args):
        return False
    if '--web' in args or '-w' in args:
        return False
    if tuple(args[:2]) in CACHED_COMMANDS:
        return True
    return args[0] == 'api' and not _endpoint(args).startswith('rate_limit') and '-i' not in args and '--include' not in args


def is_change(argv):
    """True for a call that may change what a read answers: a gh call that does not only read,
    and git push (a pull request's head and diff)."""
    program = _program(argv)
    args = [str(arg) for arg in argv[1:]]
    if program == 'git':
        return 'push' in args[:3]
    return program == 'gh' and not _reads_only(args)


def _read_dir(cwd):
    common = _git_common_dir(cwd)
    return os.path.join(common, READ_DIR_NAME) if common else ''


def _generation(folder):
    try:
        with open(os.path.join(folder, GENERATION_FILE), encoding='utf-8') as handle:
            return float(handle.read().strip() or 0)
    except (OSError, ValueError):
        return 0.0


def _entry_path(folder, argv, env):
    import hashlib
    key = json.dumps([[str(arg) for arg in argv], (env or os.environ).get('GH_REPO', '')])
    return os.path.join(folder, hashlib.sha256(key.encode('utf-8')).hexdigest() + '.json')


def _write_json(path, data):
    temp = '{}.{}.tmp'.format(path, os.getpid())
    with open(temp, 'w', encoding='utf-8') as handle:
        json.dump(data, handle)
    os.replace(temp, path)


_LOCAL = threading.local()
_MEMORY = {}


@contextlib.contextmanager
def reads_from_cache(allowed):
    """Whether the gh reads of this thread may be answered from the shared cache, inside the
    block."""
    before = getattr(_LOCAL, 'cached', False)
    _LOCAL.cached = allowed
    try:
        yield
    finally:
        _LOCAL.cached = before


def _with_reads(function, allowed):
    @functools.wraps(function)
    def wrapper(*args, **kwargs):
        with reads_from_cache(allowed):
            return function(*args, **kwargs)
    return wrapper


def cached_reads(function):
    """Decorator for what only displays or counts: the gh reads of the function and of what it
    calls may be answered from the shared cache."""
    return _with_reads(function, True)


def fresh_reads(function):
    """Decorator for a trust decision that a cached_reads() caller can reach: its reads go to
    GitHub."""
    return _with_reads(function, False)


def recall(key, ttl_seconds):
    """A value this process kept with remember() less than ttl_seconds ago, or None."""
    entry = _MEMORY.get(key)
    if entry is None or time.time() - entry[0] > ttl_seconds:
        return None
    return entry[1]


def remember(key, value):
    _MEMORY[key] = (time.time(), value)


def read_cached(argv, cwd, env):
    """The cached (out, err) of a read made less than READ_TTL_SECONDS ago and after the last
    change of the repository, or None. Always None outside cached_reads."""
    if not getattr(_LOCAL, 'cached', False):
        return None
    folder = _read_dir(cwd)
    if not folder:
        return None
    try:
        with open(_entry_path(folder, argv, env), encoding='utf-8') as handle:
            entry = json.load(handle)
        started = float(entry['started'])
        # A start in the future would never expire.
        if not 0 <= time.time() - started <= READ_TTL_SECONDS or started <= _generation(folder):
            return None
        return str(entry['out']), str(entry['err'])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def store_read(argv, cwd, env, started, out, err):
    """Keeps the answer of a read that started at 'started' (time.time()). Never raises."""
    folder = _read_dir(cwd)
    if not folder:
        return
    try:
        os.makedirs(folder, exist_ok=True)
        _write_json(_entry_path(folder, argv, env), {'started': started, 'out': out, 'err': err})
        if int(started * 1000) % 50 == 0:
            _prune(folder)
    except OSError:
        pass


def _prune(folder):
    """Removes expired answers: reads whose arguments change each time (a search by date) would
    pile up between two changes."""
    for name in os.listdir(folder):
        path = os.path.join(folder, name)
        try:
            if name.endswith('.json') and time.time() - os.path.getmtime(path) > READ_TTL_SECONDS:
                os.remove(path)
        except OSError:
            pass


def forget_reads(cwd):
    """Empties the read cache of the repository holding cwd, after a change. A read that started
    before now is not kept either (store_read then read_cached compare with the generation).
    Also empties what this process remembered."""
    _MEMORY.clear()
    folder = _read_dir(cwd)
    if not folder:
        return
    try:
        os.makedirs(folder, exist_ok=True)
        _write_json(os.path.join(folder, GENERATION_FILE), time.time())
        for name in os.listdir(folder):
            if name.endswith('.json'):
                try:
                    os.remove(os.path.join(folder, name))
                except OSError:
                    pass
    except OSError:
        pass
