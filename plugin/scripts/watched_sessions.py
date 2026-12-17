"""The interactive Claude sessions of other projects that a project's improver reads. Used
by improver_inputs.py and agent_counters.py.

The watched projects are the test beds of the project's registry,
<project>/.tgma/state/testbeds.json (docs/testbeds.md), plus its optional 'workspaces':
folders whose own sessions are watched (not those of the projects inside them).

- The kit's own repository (kit.is_kit_repository) reads every
  interactive session of the watched projects.
- A project that ships a plugin (a marketplace without the kit, a .claude-plugin/plugin.json
  at its root or in its pluginDir) reads only the sessions that use one of its plugins: a
  Skill call or a slash command named <plugin>:<skill>, or a read of a SKILL.md under the
  repository or under a folder named after the plugin.
- Any other project reads whole sessions, as for its own.

Each watched folder counts from max(cursor, its entry's startDate); a workspace has no
startDate.
"""
import kit

import json
import os
import re

import memory_dirs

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


def plugin_filter(project_dir):
    """None: every watched session counts (the kit's own repository, or a project that
    ships no plugin). A list of plugin names: only the sessions that use one of them."""
    if kit.is_kit_repository(project_dir):
        return None
    return _own_plugins(project_dir) or None


def _folder_key(path):
    return re.sub(r'[^A-Za-z0-9]', '-', path).lower()


def get_watched_folders(project_dir, projects_dir):
    """[{'label', 'folders', 'start'}]: for each watched project or workspace, its Claude
    transcript folders (runner worktrees left out) and its startDate text (None for a
    workspace). Empty when the project watches nothing or has no registry."""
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
                        'folders': memory_dirs.get_user_session_folders(path, projects_dir),
                        'start': start if isinstance(start, str) else None})
    for path in registry.get('workspaces') or []:
        if not isinstance(path, str) or not path.strip() or kit.same_path(path, project_dir):
            continue
        key = _folder_key(path)
        # Only the folder itself: the projects inside it have folders of their own.
        folders = [os.path.join(projects_dir, name) for name in sorted(os.listdir(projects_dir), key=str.lower)
                   if name.lower() == key and os.path.isdir(os.path.join(projects_dir, name))]
        entries.append({'label': os.path.basename(path.rstrip('\\/')), 'folders': folders, 'start': None})
    return entries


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
