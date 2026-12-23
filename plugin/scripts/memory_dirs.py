"""Finds Claude Code's transcript folders and memory directories of a project.

get_claude_memory_directories returns the folders that hold the memory of a project: the
autoMemoryDirectory setting when one is set (local settings, then user settings; never the
tracked project settings), else the memory/ folder of each given project folder.
"""
import kit

import fnmatch
import json
import os
import re

# The caller's log function, called with one line for a setting that is ignored. None: the
# warning is dropped.
write_log = None


def _windows():
    return os.name == 'nt'


def _is_path_rooted(path):
    """.NET's IsPathRooted."""
    if _windows():
        return path[:1] in ('\\', '/') or (len(path) >= 2 and path[0].isalpha() and path[1] == ':')
    return path.startswith('/')


def _full_path(path):
    """The absolute path as .NET's GetFullPath gives it: a trailing separator is kept."""
    full = os.path.abspath(path)
    if not _windows() and full.startswith('//'):
        full = '/' + full.lstrip('/')
    separators = '\\/' if _windows() else '/'
    if path[-1:] and path[-1] in separators and full[-1:] not in separators:
        full += os.sep
    return full


def _path_root(full):
    if _windows():
        return os.path.splitdrive(full)[0]
    return '/' if full.startswith('/') else ''


def get_claude_home():
    """Claude Code's folder: CLAUDE_CONFIG_DIR when set, else the user's .claude folder
    (USERPROFILE on Windows, HOME elsewhere). Nothing when neither is set."""
    configured = os.environ.get('CLAUDE_CONFIG_DIR')
    if configured:
        return configured
    user_home = os.environ.get('USERPROFILE')
    if not _windows():
        user_home = os.environ.get('HOME')
    if user_home:
        return os.path.join(user_home, '.claude')
    return None


def find_transcript(session_id=''):
    """The transcript of a session: <Claude folder>/projects/<key>/<session id>.jsonl. The id
    is unique, so the key, which Claude Code derives from the worktree path, is not rebuilt."""
    if not re.search(r'^[A-Za-z0-9-]+$', session_id or ''):
        return None
    folder = get_claude_home()
    if not folder:
        raise kit.KitError('The home folder of the user is not known.')
    projects = os.path.join(folder, 'projects')
    try:
        names = sorted(os.listdir(projects))
    except OSError:
        return None
    for name in names:
        # Get-ChildItem lists no hidden folder.
        if os.name != 'nt' and name.startswith('.'):
            continue
        path = os.path.join(projects, name, '{}.jsonl'.format(session_id))
        if os.path.isdir(os.path.join(projects, name)) and os.path.isfile(path):
            return path
    return None


def get_claude_project_key(project_dir):
    """The name, in lower case, of Claude Code's folder of a project: its path, with every
    non-alphanumeric character as '-'."""
    return re.sub(r'[^A-Za-z0-9]', '-', project_dir).lower()


def get_claude_project_folders(project_dir, projects_dir):
    """Claude Code's folders of this project and of its worktrees, in projects_dir (the
    projects/ folder of the .claude folder)."""
    if not os.path.exists(projects_dir):
        return []
    key = get_claude_project_key(project_dir)
    folders = []
    for name in sorted(os.listdir(projects_dir), key=str.lower):
        lowered = name.lower()
        if not os.path.isdir(os.path.join(projects_dir, name)):
            continue
        if (lowered == key or fnmatch.fnmatchcase(lowered, key + '-worktrees-*')
                or fnmatch.fnmatchcase(lowered, key + '--claude-worktrees-*')):
            folders.append(os.path.join(projects_dir, name))
    return folders


def test_runner_worktree_key(key=''):
    """True for the transcript folder of a runner worktree in any project, such as
    D--Projects-sky-hopper-worktrees-issue-3 for D:\\Projects\\sky-hopper.worktrees\\issue-3:
    its sessions are headless."""
    return bool(re.search(
        r'-worktrees-((issue|security|review|final)-\d+|security-sweep|improver|designer-(propose|sync|balance|gate)'
        r'|gardener|playtester)$', str(key or ''), re.IGNORECASE))


def get_user_session_folders(project_dir, projects_dir):
    """get_claude_project_folders without those of the runner's worktrees."""
    return [folder for folder in get_claude_project_folders(project_dir, projects_dir)
            if not test_runner_worktree_key(os.path.basename(folder))]


def get_auto_memory_directory(project_dir, claude_home):
    """The effective autoMemoryDirectory, or nothing. claude_home is Claude Code's folder
    (get_claude_home)."""
    # Never the project's tracked .claude/settings.json: a PR could point it at any folder.
    return _read_auto_memory_directory([os.path.join(project_dir, '.claude', 'settings.local.json'),
                                        os.path.join(claude_home, 'settings.json')])


def is_shared_auto_memory(project_dir, claude_home):
    """True when the effective autoMemoryDirectory comes from the user settings: every
    project then shares it. False when the project's local settings set it, or none is set."""
    if not get_auto_memory_directory(project_dir, claude_home):
        return False
    return not _read_auto_memory_directory([os.path.join(project_dir, '.claude', 'settings.local.json')])


def _read_auto_memory_directory(settings):
    """The autoMemoryDirectory of the first of the settings files that sets a usable one."""
    user_home = kit.user_home()
    for path in settings:
        if not os.path.isfile(path):
            continue
        try:
            doc = json.loads(kit.read_text(path) or '')
        except Exception:
            continue
        directory = None
        if isinstance(doc, dict):
            for name, value in doc.items():
                if name.lower() == 'automemorydirectory':
                    directory = value
                    break
        if not isinstance(directory, str) or not directory.strip():
            continue
        if user_home and re.match(r'~(?=$|[\\/])', directory):
            directory = user_home + directory[1:]
        if not _is_path_rooted(directory):
            if write_log:
                write_log("Warning: autoMemoryDirectory '{}' in {} is not an absolute path, "
                          'so it is ignored.'.format(directory, path))
            continue
        full = _full_path(directory)
        # A filesystem root or the home folder is never a memory folder.
        trimmed = full.rstrip('\\/')
        if (not trimmed or trimmed.lower() == user_home.rstrip('\\/').lower()
                or trimmed.lower() == _path_root(full).rstrip('\\/').lower()):
            continue
        return full
    return None


def get_claude_memory_directories(project_dir, claude_home, project_folders):
    """The memory folders to read: the autoMemoryDirectory alone when set (the memory/
    folders of the projects are then stale), else the memory/ folder of each of
    project_folders (paths)."""
    auto = get_auto_memory_directory(project_dir, claude_home)
    if auto:
        if os.path.isdir(auto):
            return [auto]
        return []
    memories = []
    for folder in project_folders or []:
        memory = os.path.join(folder, 'memory')
        if os.path.isdir(memory):
            memories.append(memory)
    return memories
