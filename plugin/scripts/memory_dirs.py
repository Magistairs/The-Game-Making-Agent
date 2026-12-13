"""Finds Claude Code's memory directories. Used by improver.py and improver_inputs.py.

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


def _parent(path):
    """The parent folder, as Split-Path -Parent gives it."""
    trimmed = path.rstrip('\\/')
    index = max(trimmed.rfind('/'), trimmed.rfind('\\'))
    if index < 0:
        return ''
    parent = trimmed[:index]
    if not parent or parent.endswith(':'):
        parent = trimmed[:index + 1]
    return parent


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
    """The user's .claude folder: USERPROFILE on Windows, HOME elsewhere. Nothing when the
    home is not set."""
    user_home = os.environ.get('USERPROFILE')
    if not _windows():
        user_home = os.environ.get('HOME')
    if user_home:
        return os.path.join(user_home, '.claude')
    return None


def get_claude_project_folders(project_dir, projects_dir):
    """Claude Code's folders of this project and of its worktrees, in projects_dir (the
    projects/ folder of the .claude folder). It names them after the path, with every
    non-alphanumeric character as '-'."""
    if not os.path.exists(projects_dir):
        return []
    key = re.sub(r'[^A-Za-z0-9]', '-', project_dir).lower()
    folders = []
    for name in sorted(os.listdir(projects_dir), key=str.lower):
        lowered = name.lower()
        if not os.path.isdir(os.path.join(projects_dir, name)):
            continue
        if (lowered == key or fnmatch.fnmatchcase(lowered, key + '-worktrees-*')
                or fnmatch.fnmatchcase(lowered, key + '--claude-worktrees-*')):
            folders.append(os.path.join(projects_dir, name))
    return folders


def get_auto_memory_directory(project_dir, claude_home):
    """The effective autoMemoryDirectory, or nothing. claude_home is the user's .claude
    folder."""
    # Never the project's tracked .claude/settings.json: a PR could point it at any folder.
    settings = [os.path.join(project_dir, '.claude', 'settings.local.json'),
                os.path.join(claude_home, 'settings.json')]
    user_home = _parent(claude_home)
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
        if re.match(r'~(?=$|[\\/])', directory):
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
