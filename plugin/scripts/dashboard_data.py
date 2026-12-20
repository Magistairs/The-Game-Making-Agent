"""The data layer of the tgma tray and settings window: the actions on the runner, and the
helpers that the tray reads status.json and the open issues with. It changes nothing except
in invoke_dashboard_action.

Ported from PowerShell. A time copied from status.json or from gh stays the ISO text it was.
"""
import kit

import datetime
import os
import re
import shutil

import gh_lib
import memory_dirs
import pause_flag
import project_registry
import ps_compat
import run_stats_lib

ON_WINDOWS = os.name == 'nt'


# ---------------------------------------------------------------- values as PowerShell had them

def to_text(value):
    """[string]$value for a value read from JSON."""
    if isinstance(value, float):
        text = repr(value)
        if text.endswith('.0'):
            return text[:-2]
        return text.upper()
    if isinstance(value, (list, tuple)):
        return ' '.join(to_text(item) for item in value)
    if isinstance(value, dict):
        return '@{' + '; '.join('{}={}'.format(key, to_text(item)) for key, item in value.items()) + '}'
    return ps_compat.to_text(value)


class Table(dict):
    """A PowerShell hashtable: a text key is found whatever its case, and keeps the
    spelling it was first set with. (PowerShell lists the keys in no fixed order; here
    they come in the order they were set.)"""

    def _key(self, key):
        if dict.__contains__(self, key) or not isinstance(key, str):
            return key
        lowered = key.lower()
        for known in dict.keys(self):
            if isinstance(known, str) and known.lower() == lowered:
                return known
        return key

    def __contains__(self, key):
        return dict.__contains__(self, self._key(key))

    def __getitem__(self, key):
        return dict.__getitem__(self, self._key(key))

    def __setitem__(self, key, value):
        dict.__setitem__(self, self._key(key), value)

    def get(self, key, default=None):
        return dict.get(self, self._key(key), default)


def _true(value):
    """Whether PowerShell takes the value for true."""
    return ps_compat.is_true(value)


def as_array(value):
    """@($value): an array stays, and anything else is one element, null too."""
    return list(value) if isinstance(value, (list, tuple)) else [value]


def _member(data, name):
    """$data.name."""
    return ps_compat.get_property(data, name)


def equals(value, text):
    """$value -eq 'text' for a text: the case is ignored, and only a text is equal."""
    return isinstance(value, str) and value.lower() == text.lower()


def _first(values, default=None):
    for value in values:
        return value
    return default


def utf16_length(text):
    """text.Length: .NET counts UTF-16 units."""
    return len(ps_compat.utf16(text))


def utf16_cut(text, count):
    """text.Substring(0, count), counted in UTF-16 units. Half a character that the cut
    leaves is replaced."""
    units = ps_compat.utf16(text)
    if units is text:
        return text[:count]
    data = b''.join(ord(unit).to_bytes(2, 'little') for unit in units[:count])
    return data.decode('utf-16-le', errors='replace')


def local_minute(moment):
    """yyyy-MM-dd HH:mm in local time."""
    return moment.astimezone().strftime('%Y-%m-%d %H:%M')


# ---------------------------------------------------------------- files

def read_shared_text(path):
    return ps_compat.read_all_text(path)


def get_prop(object, name, default=None):
    if not isinstance(object, dict):
        return default
    value = ps_compat.get_member(object, name)
    return default if value is None else value


def get_opt(object, name, default=None):
    return get_prop(object, name, default)


def read_project_config(dir):
    path = kit.config_path(dir)
    if not os.path.isfile(path):
        return None
    try:
        return ps_compat.parse_json(read_shared_text(path))
    except Exception as error:
        raise kit.KitError('Could not read .tgma/config.json: {}'.format(error))


# ---------------------------------------------------------------- interactive command

def find_cli_executable(name):
    return shutil.which(name)


def is_rooted(path):
    """[IO.Path]::IsPathRooted."""
    if ON_WINDOWS:
        return path[:1] in ('\\', '/') or path[1:2] == ':'
    return path.startswith('/')


def resolve_interactive_plugin_dir(dir, path):
    if is_rooted(path):
        return path
    return os.path.abspath(os.path.join(dir, path))


def get_agy_interactive_quota(exe, dir, timeout_ms=10000):
    """The agy quota of its default model group (Gemini), from 'agy usage --json': a local
    call that runs no model turn. Returns {exhausted, reset}; unknown (agy fails, times out
    or prints something else) counts as not exhausted."""
    result = {'exhausted': False, 'reset': None}
    try:
        done = kit.run([exe, 'usage', '--json'], cwd=dir, timeout=timeout_ms / 1000)
        if done.code != 0:
            return result
        doc = ps_compat.parse_json(done.out)
        now = kit.utc_now()
        for group in as_array(_member(_member(_member(doc, 'command'), 'data'), 'groups')):
            if to_text(_member(group, 'name')).lower() != 'gemini models':
                continue
            for bucket in as_array(_member(group, 'buckets')):
                fraction = _member(bucket, 'remaining_fraction')
                if _true(_member(bucket, 'disabled')) or fraction is None or to_double(fraction) > 0:
                    continue
                reset_time = to_text(_member(bucket, 'reset_time'))
                # A time without zone is UTC here. One with a zone does not parse with a 'Z' added.
                reset = kit.parse_time(reset_time + 'Z') or kit.parse_time(reset_time)
                if reset is not None and reset > now:
                    if not result['exhausted'] or reset > result['reset']:
                        result['reset'] = reset
                    result['exhausted'] = True
    except Exception:
        pass
    return result


def to_double(value):
    """[double]$value."""
    if value is None:
        return 0.0
    if isinstance(value, (bool, int, float)):
        return float(value)
    if isinstance(value, str):
        text = ps_compat.trim(value)
        return float(text) if text else 0.0
    raise ValueError('Cannot convert value "{}" to type "System.Double".'.format(to_text(value)))


def get_claude_quota_reset(dir):
    """The Claude subscription reset the runners saved (quota-reset.txt of the registered
    projects and of dir), ignoring one older than the last successful Claude run; nothing
    when Claude has quota as far as tgma knows."""
    last_ok = None
    ok_file = os.path.join(os.path.dirname(project_registry.get_tgma_registry_path()), 'claude-last-ok.txt')
    try:
        if os.path.isfile(ok_file):
            last_ok = kit.parse_time(ps_compat.read_all_text(ok_file))
    except Exception:
        pass
    latest = None
    now = kit.utc_now()
    for project in ps_compat.unique([dir] + list(project_registry.read_tgma_registry())):
        file = kit.project_path(project, 'state', 'quota-reset.txt')
        try:
            if not os.path.isfile(file):
                continue
            written = datetime.datetime.fromtimestamp(os.stat(file).st_mtime, datetime.timezone.utc)
            if last_ok is not None and last_ok > written + datetime.timedelta(seconds=2):
                continue
            reset = kit.parse_time(ps_compat.read_all_text(file))
            if reset is not None and reset > now:
                if latest is None or reset > latest:
                    latest = reset
        except Exception:
            pass
    return latest


def format_quota_reset(reset):
    return local_minute(reset)


def _positive_number(text):
    """The number of a text made of ASCII digits only, when it is a positive 32-bit integer;
    else None. Anything else (a sign, a space, a second line) is refused: the number ends up
    on a command line."""
    if not re.match(r'\A[0-9]+\Z', text):
        return None
    number = int(text)
    if number <= 0 or number > 2147483647:
        return None
    return number


# The skills a session can start with, and what follows the slash. 'ambition' has no skill of its
# own: the decide skill discusses it and opens the PR (.tgma/config.json is tracked).
INTERACTIVE_PROMPTS = {
    '': '', 'present': 'present', 'pr-review': 'pr-review', 'triage': 'triage', 'decide': 'decide', 'tech': 'tech',
    'phase': 'phase', 'release': 'release',
    'ambition': 'decide Discuss changing the designer ambition (the ambition key of .tgma/config.json: '
                'essential, beneficial or optional) with me, then open the PR that sets it.',
}


# Fixed interactive prompts. Only the validated numeric issue identifier is interpolated.
TICKET_PROMPTS = {
    'unblock': 'Read GitHub issue #{} and its trusted conversation, investigate what blocks it, and work with me to unblock it.',
    'session-ticket': 'Read GitHub issue #{} and its trusted conversation, and complete the work that requires an interactive session.',
}


# Not a skill: continues the last interactive session (the tray's Resume last Claude session).
RESUME_SESSION = 'resume'


def find_last_interactive_session(dir):
    """The id of the most recently used interactive Claude session of exactly this folder
    (claude resumes a session only from its own folder), or None. A transcript without an
    entrypoint holds no message yet, so nothing says that it is not a headless one."""
    home = memory_dirs.get_claude_home()
    if not home:
        return None
    key = memory_dirs.get_claude_project_key(dir)
    found = []
    for folder in memory_dirs.get_claude_project_folders(dir, os.path.join(home, 'projects')):
        if os.path.basename(folder).lower() != key:
            continue  # a worktree
        for entry in os.scandir(folder):
            id, extension = os.path.splitext(entry.name)
            # The id ends up on a command line. agent-*: subagents, in older versions of claude.
            if extension == '.jsonl' and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]*', id) and not id.startswith('agent-'):
                found.append((entry.stat().st_mtime, id, entry.path))
    for _time, id, path in sorted(found, reverse=True):
        try:
            entrypoint = run_stats_lib.read_session_head(path)[1]
        except OSError:
            continue
        if entrypoint and not entrypoint.lower().startswith('sdk-'):
            return id
    return None


def resolve_interactive_command(dir, skill_name, item_number=''):
    """Resolves interactiveCli from <dir>/.tgma/config.json (auto -> claude, or agy when
    claude is missing or out of quota; explicit agy or claude) and builds an argv command (exe + args array) for
    a skill of INTERACTIVE_PROMPTS, a fixed numbered ticket prompt, RESUME_SESSION (claude only), or a plain session."""
    clean_skill = ps_compat.trim(to_text(skill_name)).lower()
    resume = clean_skill == RESUME_SESSION
    # An empty skill opens a plain session (the tray's Chat with Claude).
    ticket_prompt = TICKET_PROMPTS.get(clean_skill)
    if clean_skill not in INTERACTIVE_PROMPTS and not resume and not ticket_prompt:
        return {'ok': False, 'message': "Unknown interactive skill '{}': expected {} or none.".format(
            skill_name, ', '.join([name for name in INTERACTIVE_PROMPTS if name] + list(TICKET_PROMPTS) + [RESUME_SESSION]))}
    prompt_text = INTERACTIVE_PROMPTS.get(clean_skill)
    clean_number = None
    if item_number is not None and item_number != '':
        clean_number = _positive_number(item_number)
        if clean_number is None:
            return {'ok': False, 'message': "Invalid item number '{}': expected a positive integer.".format(item_number)}
    if ticket_prompt and clean_number is None:
        return {'ok': False, 'message': 'An issue number is required for {}.'.format(clean_skill)}
    try:
        config = read_project_config(dir)
    except Exception as error:
        return {'ok': False, 'message': str(error)}
    configured = ps_compat.trim(to_text(get_opt(config, 'interactiveCli', 'auto'))).lower()
    if configured not in ('auto', 'agy', 'claude'):
        return {'ok': False, 'message': "Invalid interactiveCli '{}' in .tgma/config.json (expected auto, agy or claude).".format(configured)}

    session = None
    if resume:
        if configured == 'agy':
            return {'ok': False, 'message': "interactiveCli is 'agy', and only claude can resume a session."}
        # auto: agy cannot continue a session of claude, even when claude is out of quota.
        configured = 'claude'
        session = find_last_interactive_session(dir)
        if not session:
            return {'ok': False, 'message': 'This project folder has no interactive Claude session to resume.'}

    # auto prefers claude: agy is for images, and for sessions only when claude is missing
    # or out of quota (the reset files the runners keep, checked without any model turn).
    note = ''
    if configured == 'auto':
        claude_exe = find_cli_executable('claude')
        agy_exe = find_cli_executable('agy')
        if not claude_exe and not agy_exe:
            return {'ok': False, 'message': "Neither 'agy' nor 'claude' was found on PATH. Install one or set interactiveCli in .tgma/config.json."}
        claude_reset = get_claude_quota_reset(dir) if claude_exe else None
        if claude_exe and (not claude_reset or not agy_exe):
            cli, exe = 'claude', claude_exe
            if claude_reset:
                note = ' (claude is out of quota until {})'.format(format_quota_reset(claude_reset))
        else:
            cli, exe = 'agy', agy_exe
            if claude_reset:
                agy_quota = get_agy_interactive_quota(agy_exe, dir)
                if agy_quota['exhausted']:
                    return {'ok': False, 'message': 'No quota left: claude until {}, agy until {}.'.format(
                        format_quota_reset(claude_reset), format_quota_reset(agy_quota['reset']))}
                note = ' (claude is out of quota until {})'.format(format_quota_reset(claude_reset))
    else:
        exe = find_cli_executable(configured)
        if not exe:
            return {'ok': False, 'message': "'{}' was not found on PATH (interactiveCli of .tgma/config.json).".format(configured)}
        cli = configured
        # An explicit agy stays on agy, with a note when it is out of quota.
        if cli == 'agy':
            agy_quota = get_agy_interactive_quota(exe, dir)
            if agy_quota['exhausted']:
                note = ' (agy is out of quota until {})'.format(format_quota_reset(agy_quota['reset']))

    cli_args = []
    if cli == 'agy':
        if clean_skill:
            prompt = ticket_prompt.format(clean_number) if ticket_prompt else '/' + prompt_text
            if clean_number is not None and not ticket_prompt:
                prompt = '{} {}'.format(prompt, clean_number)
            cli_args.append('-i')
            cli_args.append(prompt)
    else:
        plugin_dir = ps_compat.trim(to_text(get_opt(config, 'pluginDir', '')))
        if plugin_dir:
            cli_args.append('--plugin-dir')
            cli_args.append(resolve_interactive_plugin_dir(dir, plugin_dir))
        if resume:
            cli_args += ['--resume', session]
        elif clean_skill:
            prompt = ticket_prompt.format(clean_number) if ticket_prompt else '/tgma:' + prompt_text
            if clean_number is not None and not ticket_prompt:
                prompt = '{} {}'.format(prompt, clean_number)
            cli_args.append(prompt)

    return {
        'ok': True,
        'cli': cli,
        'exe': exe,
        'args': cli_args,
        'cwd': dir,
        'message': 'Launching {} with {}{}.'.format(clean_skill or 'a session', cli, note),
    }


# ---------------------------------------------------------------- projects and agents

_REMOTE = re.compile(
    r'^(?:(?:https?|ssh|git)://(?:[^/@]+@)?|[\w.-]+@)(?P<host>[\w-]+(?:\.[\w-]+)+)(?::\d+)?[:/]+'
    r'(?P<owner>[\w.-]+)/(?P<repo>[\w.-]+?)(?:\.git)?/?$', re.IGNORECASE)


def convert_to_web_url(remote):
    """Web address of the repository behind a remote, or '' when it is not one."""
    match = _REMOTE.search(ps_compat.trim(to_text(remote)))
    if not match:
        return ''
    host_name = re.sub(r'^ssh\.github\.com$', 'github.com', match.group('host'), flags=re.IGNORECASE)
    return 'https://{}/{}/{}'.format(host_name, match.group('owner'), match.group('repo'))


def get_web_url(dir):
    """Web address of the repository behind the "origin" remote, or ''."""
    try:
        done = kit.run(['git', '-C', dir, 'remote', 'get-url', 'origin'])
        if done.code != 0:
            return ''
        return convert_to_web_url(_first(ps_compat.output_lines(done.out), ''))
    except Exception:
        return ''


def _windows_process_alive(id):
    import ctypes
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    # PROCESS_QUERY_LIMITED_INFORMATION. A process of another user that refuses it exists.
    handle = kernel32.OpenProcess(0x1000, 0, id)
    if not handle:
        return ctypes.get_last_error() == 5
    try:
        code = ctypes.c_uint32()
        # STILL_ACTIVE.
        return bool(kernel32.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259
    finally:
        kernel32.CloseHandle(handle)


def process_exists(id):
    """Whether a process has this id, as Get-Process -Id tells."""
    if id <= 0:
        return False
    if ON_WINDOWS:
        return _windows_process_alive(id)
    try:
        os.kill(id, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except (OverflowError, OSError):
        return False
    return True


QUEUE_RANKS = {'next': 1, 'queued': 2, 'waiting': 3, 'idle': 4, 'unknown': 5}


def get_queue_by_role(status):
    """The best queue entry of each role, as a Table: role -> {state, reason, order, step,
    rank}."""
    by_role = Table()
    if not _true(status) or get_prop(status, 'queue') is None:
        return by_role
    for entry in as_array(_member(status, 'queue')):
        if not _true(entry):
            continue
        step = to_text(get_prop(entry, 'step', ''))
        role = to_text(get_prop(entry, 'agent', ''))
        if not role:
            lowered = step.lower()
            if lowered == 'merge':
                role = 'merge'
            elif lowered == 'security':
                role = 'security'
            elif lowered in ('designer-propose', 'designer-ux'):
                role = 'designer'
            elif lowered in ('iteration', 'bug', 'ticket'):
                role = 'implementer'
            else:
                continue
        q_state = to_text(get_prop(entry, 'state', ''))
        rank = QUEUE_RANKS.get(q_state.lower(), 6)
        order = 9999
        raw_order = get_prop(entry, 'order')
        if raw_order is not None:
            order = ps_compat.to_int(raw_order)
        take = False
        if role not in by_role:
            take = True
        else:
            prev = by_role[role]
            if rank < prev['rank'] or (rank == prev['rank'] and order < prev['order']):
                take = True
        if take:
            by_role[role] = {'state': q_state, 'reason': to_text(get_prop(entry, 'reason', '')),
                             'order': order, 'step': step, 'rank': rank}
    return by_role


# ---------------------------------------------------------------- GitHub

def get_open_issues(project_dir='.'):
    """The open issues, without pull requests, as the REST API gives them (with their author
    association): what the tray reads. Raises on failure."""
    return [issue for issue in gh_lib.read_list(
                ['api', '--paginate', 'repos/{owner}/{repo}/issues?state=open&per_page=100', '--jq', '@json'],
                project_dir, ps_compat.parse_json)
            if _true(issue) and get_prop(issue, 'pull_request') is None]


# ---------------------------------------------------------------- actions

def kit_script_command(name, project_dir):
    """The command of a kit script that takes the project folder: <name>.py (its dashes as
    underscores) with the interpreter of this process."""
    return kit.script_command(name.replace('-', '_'), '--project-dir', project_dir)


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


def invoke_dashboard_action(name, project_dir='.', skill='', number=''):
    """The actions of the tray and the window: pause, resume, drain, stop-draining, and
    interactive CLI command resolution. Returns {ok, message} (and the command for interactive)."""
    name = name.lower()
    if name == 'interactive':
        return resolve_interactive_command(project_dir, skill, number)
    flag = kit.project_path(project_dir, 'state', 'pause')
    if name == 'pause':
        os.makedirs(os.path.dirname(flag), exist_ok=True)
        # The human's pause is indefinite: an empty flag. An expired one is replaced.
        if not pause_flag.test_pause_flag(flag):
            with open(flag, 'w', encoding='utf-8', newline=''):
                pass
        return {'ok': True, 'message': 'Paused.'}
    if name == 'resume':
        _remove(flag)
        return {'ok': True, 'message': 'Resumed.'}
    drain = kit.project_path(project_dir, 'state', 'drain')
    if name == 'drain':
        os.makedirs(os.path.dirname(drain), exist_ok=True)
        with open(drain, 'w', encoding='utf-8', newline=''):
            pass
        return {'ok': True, 'message': 'Draining: the runner finishes its open PRs, starts nothing new, then pauses.'}
    if name == 'stop-draining':
        _remove(drain)
        return {'ok': True, 'message': 'Drain stopped.'}
    return {'ok': False, 'message': "Unknown action '{}'.".format(name)}


def resolve_project_dir(project_dir):
    """The project folder as the registry writes it. FileNotFoundError when it is missing."""
    return project_registry.convert_to_registry_path(ps_compat.resolve_path(project_dir))
