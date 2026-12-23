"""The interactive Claude sessions and merged PRs of other projects that a project's improver
reads. Used by improver_inputs.py and agent_counters.py.

The watched projects are the test beds of the project's registry,
<project>/.tgma/state/testbeds.json (docs/testbeds.md), plus its optional 'workspaces':
folders whose own sessions are watched (not those of the projects inside them).

- The kit's own repository (kit.is_kit_repository) reads every
  interactive session of the watched projects.
- A project that ships a plugin (a marketplace without the kit, a .claude-plugin/plugin.json
  at its root or in its pluginDir) reads only the sessions that use one of its plugins: a
  Skill call or a slash command named <plugin>:<skill>, or a read of a SKILL.md under the
  repository or under a folder named after the plugin. With 'watchedSessions' set to 'all'
  (.tgma/config.json) it reads whole sessions and runs instead, to find the needs that no
  skill covers yet.
- Any other project reads whole sessions, as for its own.

Each watched folder counts from max(cursor, its entry's startDate); a workspace has no
startDate.

A project that ships a plugin also reads the runner's bad runs of its test beds that use one
of its plugins, by the same rule, or all of them with 'watchedSessions' 'all'
(get_watched_runs in improver_inputs.py).

The merged PRs of the test beds count too when they change a file that matches a glob of
'watchedPrPaths' (.tgma/config.json): get_watched_prs.

The sessions started from the parent folder of registered projects belong to the kit's own
improver alone (get_parent_folders): such a folder is no workspace for any project, unless no
enabled checkout of the kit's repository is registered.
"""
import kit

import json
import os
import re

import gh_lib
import memory_dirs
import path_glob
import project_registry

_I = re.IGNORECASE


def _own_plugins(project_dir):
    """The plugin names the project ships, lowercase: its marketplace, the plugin.json of
    its root and the one of its 'pluginDir' (.tgma/config.json)."""
    names = kit.marketplace_plugins(project_dir)
    config = kit.read_json(os.path.join(project_dir, '.tgma', 'config.json'), None)
    plugin_dir = config.get('pluginDir') if isinstance(config, dict) else None
    folders = [project_dir] + ([os.path.join(project_dir, plugin_dir)] if isinstance(plugin_dir, str) and plugin_dir.strip() else [])
    for folder in folders:
        doc = kit.read_json(os.path.join(folder, '.claude-plugin', 'plugin.json'), None)
        name = doc.get('name') if isinstance(doc, dict) else None
        if isinstance(name, str) and name.strip() and name.strip().lower() not in names:
            names.append(name.strip().lower())
    return names


def watches_all(project_dir):
    """True when 'watchedSessions' (.tgma/config.json) is 'all': whole test-bed sessions and
    runs count, not only those that use the project's plugins. 'plugin' is the default."""
    return kit.read_config(project_dir).get('watchedSessions') == 'all'


def plugin_filter(project_dir):
    """None: every watched session counts (the kit's own repository, a project that ships no
    plugin, or 'watchedSessions' set to 'all'). A list of plugin names: only the sessions
    that use one of them."""
    if kit.is_kit_repository(project_dir) or watches_all(project_dir):
        return None
    return _own_plugins(project_dir) or None


def _folder_key(path):
    return re.sub(r'[^A-Za-z0-9]', '-', path).lower()


def get_watched_folders(project_dir, projects_dir):
    """[{'label', 'path', 'folders', 'start'}]: for each watched project or workspace, its
    Claude transcript folders (runner worktrees left out), its root and its startDate text
    (both None for a workspace). Empty when the project watches nothing or has no registry."""
    # Without a registry nothing else is read: the default costs one missing file.
    registry = kit.read_json(os.path.join(kit.state_dir(project_dir), 'testbeds.json'), None)
    if not isinstance(registry, dict) or not projects_dir or not os.path.isdir(projects_dir):
        return []
    entries = []
    for bed in registry.get('testbeds') or []:
        path = bed.get('path') if isinstance(bed, dict) else None
        if not isinstance(path, str) or not path.strip() or kit.same_path(path, project_dir):
            continue
        start = bed.get('startDate')
        entries.append({'label': os.path.basename(path.rstrip('\\/')),
                        'path': path,
                        'folders': memory_dirs.get_user_session_folders(path, projects_dir),
                        'start': start if isinstance(start, str) else None})
    workspaces = registry.get('workspaces') or []
    # The kit's improver alone reads the parent folders, with their own cursor.
    parents = _parent_keys() if workspaces and _parent_reader() else set()
    for path in workspaces:
        if (not isinstance(path, str) or not path.strip() or kit.same_path(path, project_dir)
                or _folder_key(path) in parents):
            continue
        # Only the folder itself: the projects inside it have folders of their own.
        entries.append({'label': os.path.basename(path.rstrip('\\/')), 'path': None,
                        'folders': _folders_of_keys({_folder_key(path)}, projects_dir), 'start': None})
    return entries


def _folders_of_keys(keys, projects_dir):
    return [os.path.join(projects_dir, name) for name in sorted(os.listdir(projects_dir), key=str.lower)
            if name.lower() in keys and os.path.isdir(os.path.join(projects_dir, name))]


def _is_home_or_above(folder):
    """True for the user's home folder, each of its ancestors and a filesystem root."""
    folder, home = (os.path.normcase(os.path.realpath(path)) for path in (folder, os.path.expanduser('~')))
    return os.path.dirname(folder) == folder or (home + os.sep).startswith(folder + os.sep)


def _parent_keys():
    """The transcript folder names of the parent folders of the registered projects
    (~/.tgma/projects.json). A parent that is a registered project itself has its own improver.
    The home folder and those above it hold private sessions: only 'workspaces' adds them."""
    projects = project_registry.read_tgma_registry()
    parents = {os.path.dirname(path.rstrip('\\/')) for path in projects}
    return {_folder_key(path) for path in parents if not _is_home_or_above(path)} - {_folder_key(path) for path in projects}


def _parent_reader():
    """The one project whose improver reads the parent folders: the first registered checkout of
    the kit's repository that is not disabled. None without any."""
    for path in project_registry.read_tgma_registry():
        if kit.is_kit_repository(path) and not kit.disabled_markers(kit.state_dir(path)):
            return path
    return None


def reads_parent_folders(project_dir):
    reader = _parent_reader()
    return reader is not None and kit.same_path(reader, project_dir)


def get_parent_folders(project_dir, projects_dir):
    """The Claude transcript folders of the parent folders of the registered projects, for the
    project that reads them (reads_parent_folders), without those it already watches."""
    if not os.path.isdir(projects_dir):
        return []
    watched = {folder for entry in get_watched_folders(project_dir, projects_dir) for folder in entry['folders']}
    return [folder for folder in _folders_of_keys(_parent_keys() - {_folder_key(project_dir)}, projects_dir)
            if folder not in watched]


def watched_pr_patterns(project_dir):
    """The globs of 'watchedPrPaths' (.tgma/config.json). Empty when it is not set."""
    globs = kit.read_config(project_dir).get('watchedPrPaths')
    return [glob for glob in globs if isinstance(glob, str) and glob.strip()] if isinstance(globs, list) else []


def get_watched_prs(project_dir, since):
    """The PRs merged into the base branch of each test bed after 'since' (an aware datetime)
    and after its startDate, with a changed file that matches 'watchedPrPaths'. Returns them
    ('repo', 'number', 'title', 'time', 'files': the matching paths) and one message per
    repository that could not be read. One gh call per repository, none without the setting.
    The title of a PR from a fork is hidden: its author may be a stranger."""
    regexes = [path_glob.convert_to_glob_regex(glob) for glob in watched_pr_patterns(project_dir)]
    registry = kit.read_json(os.path.join(kit.state_dir(project_dir), 'testbeds.json'), None) if regexes else None
    prs = []
    errors = []
    seen = set()
    for bed in (registry.get('testbeds') or []) if isinstance(registry, dict) else []:
        path, repo = (bed.get('path'), bed.get('repo')) if isinstance(bed, dict) else (None, None)
        if (not isinstance(path, str) or not path.strip() or kit.same_path(path, project_dir)
                or not isinstance(repo, str) or not repo.strip() or repo.strip().lower() in seen):
            continue
        repo = repo.strip()
        seen.add(repo.lower())
        after = max(since, kit.parse_time(bed.get('startDate')) or since)
        base = kit.read_config(path).get('baseBranch') or 'main'
        try:
            found = gh_lib.gh_json([
                'pr', 'list', '--repo', repo, '--state', 'merged', '--base', base,
                '--search', 'merged:>=' + after.strftime('%Y-%m-%dT%H:%M:%SZ'), '--limit', kit.GH_LIST_LIMIT,
                '--json', 'number,title,mergedAt,isCrossRepository,files'], cwd=project_dir)
            for pr in found:
                time = kit.parse_time(pr['mergedAt'])
                files = [file['path'] for file in pr['files'] or [] if path_glob.test_glob(regexes, file['path'])]
                if files and time and time > after:
                    title = '(title hidden: external author)' if pr['isCrossRepository'] else pr['title']
                    prs.append({'repo': repo, 'number': pr['number'], 'title': title, 'time': time, 'files': files})
        except Exception as error:
            errors.append('could not read the merged PRs of {}: {}'.format(repo, error))
    return prs, errors


def _command_names(text):
    return re.findall(r'<command-name>/?([A-Za-z0-9_.-]+):', text, _I) + re.findall(
        r'^\s*/([A-Za-z0-9_.-]+):', text, _I | re.MULTILINE)


def uses_plugin(path, plugins, project_dir):
    """True if the Claude transcript uses one of the plugins (lowercase names): a Skill call
    or slash command named <plugin>:..., or a Read of a SKILL.md under project_dir or under
    a folder named after the plugin. The skill list Claude Code injects does not count."""
    if not plugins:
        return False
    try:
        handle = open(path, 'r', encoding='utf-8-sig', errors='replace')
    except OSError:
        return False
    with handle:
        for line in handle:
            lowered = line.lower()
            if not line.startswith('{') or not ('skill.md' in lowered or any(name in lowered for name in plugins)):
                continue
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event_uses_plugin(event, plugins, project_dir):
                return True
    return False


def event_uses_plugin(event, plugins, project_dir):
    """True if one parsed transcript event invokes one of the plugins (see uses_plugin)."""
    if not isinstance(event, dict):
        return False
    root = os.path.normcase(os.path.abspath(project_dir)).replace('\\', '/').rstrip('/') + '/'
    message = event.get('message')
    content = message.get('content') if isinstance(message, dict) else None
    blocks = [{'type': 'text', 'text': content}] if isinstance(content, str) else content
    for block in blocks if isinstance(blocks, list) else []:
        if not isinstance(block, dict):
            continue
        if event.get('type') == 'user' and block.get('type') == 'text':
            if any(name.lower() in plugins for name in _command_names(str(block.get('text') or ''))):
                return True
        if event.get('type') != 'assistant' or block.get('type') != 'tool_use':
            continue
        tool = str(block.get('name') or '').lower()
        arguments = block.get('input') if isinstance(block.get('input'), dict) else {}
        if tool == 'skill':
            skill = str(arguments.get('skill') or '').lower()
            if skill.split(':', 1)[0] in plugins and ':' in skill:
                return True
        elif tool == 'read':
            file = str(arguments.get('file_path') or '')
            if not re.search(r'[\\/]SKILL\.md$', file, _I):
                continue
            normal = os.path.normcase(file).replace('\\', '/')
            parts = [part.lower() for part in normal.split('/')]
            if normal.startswith(root) or any(name in parts for name in plugins):
                return True
    return False


def session_counts(path, project_dir, plugins):
    """True if a watched transcript counts for the project: always when 'plugins' is None
    (the kit's own repository), else only when it uses one of them."""
    return plugins is None or uses_plugin(path, plugins, project_dir)
