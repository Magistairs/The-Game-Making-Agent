"""The process plugins a project enables (art, audio...), for the permissions of an implementer run.

Unattended sessions load the plugins enabled in the project's `.claude/settings.json`, so
their skills are there, but the run's rules would still refuse their files and scripts. For
each such plugin other than the kit, this module finds its install folder (in
`<Claude folder>/plugins/installed_plugins.json`) and the scripts its skills name as
`${CLAUDE_PLUGIN_ROOT}/<path>` or `${CLAUDE_SKILL_DIR}/<path>`, or that the plugin lists in
its `runnable-scripts.json`, and turns them into permission rules: the folder is readable, and each script runs as one plain command
(`python3 <script> ...`, `node <script> ...`).

Usage: python3 process_plugins.py --project-dir . [--json | --user-only | --summary]

--summary    Only plugin IDs, their hook events and diagnostics. An installed plugin need not
             have scripts. Use the full listing to check the exact command when necessary.

--user-only  Prints instead one line per plugin enabled at user scope only, which unattended
             runs do not load (see docs/runner.md), with the command that installs it at
             project scope; nothing when there is none.
"""
import argparse
import os
import re
import sys

import kit

# A script a skill names: the variable, then a path inside the plugin, up to a quote or a space.
_SCRIPT = re.compile(r'\$\{?(CLAUDE_PLUGIN_ROOT|CLAUDE_SKILL_DIR)\}?/([^\s"\'`<>|;&()$]+\.(?:py|js|mjs|cjs))(?![\w.])')
# The file, at the root of a plugin, that lists its runnable scripts. Its name and its key are
# generic on purpose: a plugin must not have to name the kit.
DECLARATION = 'runnable-scripts.json'
_DECLARED = re.compile(r'[A-Za-z0-9_./+-]+\.(?:py|js|mjs|cjs)')
# The programs that run a script, by extension. On Windows the skills say python.
INTERPRETERS = {'.py': ('python3', 'python'), '.js': ('node',), '.mjs': ('node',), '.cjs': ('node',)}
_SKIPPED_FOLDERS = ('node_modules', '.git')
# The name of a hook event, and how many of them one plugin can list.
_EVENT = re.compile(r'[A-Za-z]{1,40}')
_MAX_EVENTS = 50
# Scopes, best first, for a plugin installed several times. A project or local entry
# counts only for this project.
_SCOPES = ('project', 'local', 'user')
# Entries of the Claude folder denied to the read tools whether or not they exist when the
# settings are written: credentials, transcripts, prompt history and the user's settings.
SENSITIVE_NAMES = ('.credentials.json', 'projects', 'history.jsonl', 'settings.json', 'settings.local.json',
                   'session-env', 'shell-snapshots', 'todos', 'file-history')


def same_path(first, second):
    if not first or not second:
        return False
    return os.path.normcase(os.path.realpath(first)) == os.path.normcase(os.path.realpath(second))


def is_inside(path, folder):
    """True when 'path' is 'folder' or under it (real paths, case ignored on Windows)."""
    try:
        path = os.path.normcase(os.path.realpath(path))
        folder = os.path.normcase(os.path.realpath(folder))
        return os.path.commonpath([path, folder]) == folder
    except ValueError:  # another drive, or a null character
        return False


def enabled_plugins(folder, name='settings.json'):
    """`enabledPlugins` ({'name@marketplace': enabled}) of <folder>/<name>, {} when there is none."""
    settings = kit.read_json(os.path.join(folder, name), {})
    plugins = settings.get('enabledPlugins') if isinstance(settings, dict) else None
    return plugins if isinstance(plugins, dict) else {}


def get_user_only_plugins(root):
    """The ids enabled in the user settings that the project and local settings of 'root' do
    not name. A plugin they set to false was turned off on purpose. The kit itself is left
    out: the runner passes it with --plugin-dir."""
    claude_dir = kit.claude_folder()
    user = enabled_plugins(claude_dir) if claude_dir else {}
    project = os.path.join(root, '.claude')
    named = set(enabled_plugins(project)) | set(enabled_plugins(project, 'settings.local.json'))
    return sorted(plugin for plugin, enabled in user.items()
                  if enabled and plugin not in named and plugin.split('@')[0] not in kit.names())


def get_lines(root, compact=False):
    """Keep copyable commands for onboarding and --print. Avoid repeating them on each hook."""
    plugins = get_user_only_plugins(root)
    if compact and plugins:
        return ['- User-only plugins (interactive only): {}. For background use, enable trusted '
                'plugins at project scope and commit .claude/settings.json.'.format(', '.join(plugins))]
    return [('- Plugin {0} is enabled only at user scope: unattended runs do not load it. To add it to '
             'the project, run `claude plugin install {0} --scope project` in the project folder, then '
             'merge the change of .claude/settings.json.').format(plugin)
            for plugin in plugins]


def install_folder(plugin_id, project_dir, installed):
    """The folder of one install of the plugin: this project's project or local entry first,
    then the user's; '' when none exists on disk."""
    entries = installed.get(plugin_id) if isinstance(installed, dict) else None
    if not isinstance(entries, list):
        return ''
    candidates = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        folder = entry.get('installPath')
        scope = entry.get('scope')
        if not isinstance(folder, str) or not os.path.isdir(folder) or scope not in _SCOPES:
            continue
        if scope != 'user' and not same_path(entry.get('projectPath'), project_dir):
            continue
        candidates.append((_SCOPES.index(scope), folder))
    return min(candidates)[1] if candidates else ''


def plugin_name(folder):
    """The name in a plugin's .claude-plugin/plugin.json ('' when unreadable)."""
    manifest = kit.read_json(os.path.join(folder, '.claude-plugin', 'plugin.json'), {})
    name = manifest.get('name') if isinstance(manifest, dict) else None
    return name if isinstance(name, str) else ''


def find_plugins(project_dir, claude_dir, kit_dir):
    """(plugins, warnings): plugins is a list of (id, install folder) for every plugin the
    settings of the project's main checkout enable, the kit left out. Never the ticket
    branch's settings: the implementer can edit them before anyone reviews them. A plugin
    that is not installed gives a warning instead."""
    plugins, warnings = [], []
    enabled = enabled_plugins(os.path.join(project_dir, '.claude'))
    ids = sorted(plugin for plugin, value in enabled.items() if value is True)
    if not ids:
        return plugins, warnings
    kit_name = plugin_name(kit_dir) if kit_dir else ''
    if kit_name:
        ids = [key for key in ids if key.split('@')[0] != kit_name]
        if not ids:
            return plugins, warnings
    registry = kit.read_json(os.path.join(claude_dir, 'plugins', 'installed_plugins.json'), {}) if claude_dir else {}
    installed = registry.get('plugins') if isinstance(registry, dict) else None
    for plugin_id in ids:
        folder = install_folder(plugin_id, project_dir, installed)
        if not folder:
            warnings.append(
                "Warning: the plugin '{0}' is enabled in .claude/settings.json but not installed for this "
                'project in {1}, so the implementer cannot use it. Install it from the project folder: '
                'claude plugin install {0} --scope project'.format(plugin_id, claude_dir or 'the Claude folder'))
            continue
        if kit_dir and same_path(folder, kit_dir):
            continue
        plugins.append((plugin_id, folder))
    return plugins, warnings


def manual_only(text):
    """Respect a skill's explicit opt-out from unattended invocation."""
    header, separator, body = text.lstrip('\ufeff').partition('\n')
    if header.strip() != '---' or not separator:
        return False
    for line in body.splitlines():
        if line.strip() == '---':
            break
        if re.fullmatch(r'disable-model-invocation:\s*true\s*(?:#.*)?', line, re.IGNORECASE):
            return True
    return False


def skill_description(path):
    """The description in the frontmatter of a SKILL.md, on one line ('' when there is none)."""
    front = re.match(r'(?s)\ufeff?---\r?\n(.*?)\n---', kit.read_text(path, ''))
    # With its indented lines, for a description on several lines.
    found = re.search(r'(?m)^description:[ \t]*(?:[>|][+-]?[ \t]*\r?$)?(.*(?:\n[ \t]+.*)*)', front.group(1)) if front else None
    return ' '.join(found.group(1).split()) if found else ''


def guide_lines(guidance):
    """The prompt lines that list the skills of guidance_files: '<name> <path> : <description>' each."""
    return ''.join('\n{} {} : {}'.format(name, entry.replace('\\', '/'), skill_description(entry))
                   for name, entry, _ in guidance)


_MAX_GUIDANCE_DEPTH = 4


def _collect_guidance_md(skill_dir, plugin_folder, depth=0):
    """Collect safe Markdown files under a skill directory up to _MAX_GUIDANCE_DEPTH."""
    found = []
    if depth > _MAX_GUIDANCE_DEPTH:
        return found
    for leaf in sorted(os.listdir(skill_dir)):
        guide = os.path.join(skill_dir, leaf)
        if kit.is_link(guide) or not is_inside(guide, plugin_folder):
            continue
        if os.path.isdir(guide):
            if (depth < _MAX_GUIDANCE_DEPTH and leaf not in _SKIPPED_FOLDERS
                    and not leaf.startswith('.') and re.fullmatch(r'[A-Za-z0-9_-]+', leaf)):
                found.extend(_collect_guidance_md(guide, plugin_folder, depth + 1))
        elif re.fullmatch(r'[A-Za-z0-9_-]+\.md', leaf) and os.path.isfile(guide):
            found.append(guide)
    return found


def guidance_files(project_dir, kit_dir):
    """Read-only agents get Markdown guides only, never the plugin's script permissions.
    Use conventional skills/<name>/SKILL.md folders, with adjacent or nested Markdown
    reference files. Skip links, hidden folders and names that could change a permission glob.
    """
    plugins, _ = find_plugins(project_dir, kit.claude_folder(), kit_dir)
    for key, folder in plugins:
        name = key.split('@')[0]
        if not re.fullmatch(r'[a-z0-9_-]+', name) or plugin_name(folder) != name:
            continue
        root = os.path.join(folder, 'skills')
        if not os.path.isdir(root) or kit.is_link(root) or re.search(r'[?*\[\](){}!\r\n]', folder):
            continue
        try:
            for skill in sorted(os.listdir(root)):
                path = os.path.join(root, skill)
                entry = os.path.join(path, 'SKILL.md')
                if (not re.fullmatch(r'[a-z0-9_-]+', skill) or kit.is_link(path)
                        or not os.path.isfile(entry) or kit.is_link(entry)):
                    continue
                if manual_only(kit.read_text(entry, '')):
                    continue
                files = _collect_guidance_md(path, folder)
                if entry in files:
                    yield '{}:{}'.format(name, skill), entry, files
        except OSError:
            continue  # An optional plugin can disappear during an update.


def _skill_files(folder):
    for root, folders, files in os.walk(folder):
        folders[:] = sorted(name for name in folders if name not in _SKIPPED_FOLDERS)
        if 'SKILL.md' in files:
            yield os.path.join(root, 'SKILL.md')


def script_paths(folder):
    """The scripts the plugin's skills name, as absolute paths in the forms a session may
    write them: [(path as ${CLAUDE_PLUGIN_ROOT}/<path> expands, normalised path), ...].
    A script outside the plugin folder or missing is left out."""
    found = {}
    for skill in _skill_files(folder):
        text = kit.read_text(skill, '')
        if manual_only(text):
            continue
        for match in _SCRIPT.finditer(text):
            base = folder if match.group(1) == 'CLAUDE_PLUGIN_ROOT' else os.path.dirname(skill)
            written = base.rstrip('\\/') + '/' + match.group(2)
            path = os.path.normpath(written)
            if not os.path.isfile(path) or not is_inside(path, folder):
                continue
            found[written, path] = None
    return list(found)


def declared_paths(folder):
    """(paths, warnings): the scripts the plugin lists in DECLARATION, in the form of
    script_paths. An entry that cannot be allowed gives a warning with the reason instead."""
    found, warnings = [], []
    file = os.path.join(folder, DECLARATION)
    if not os.path.lexists(file):
        return found, warnings
    document = kit.read_json(file)
    names = document.get('scripts') if isinstance(document, dict) else None
    if not isinstance(names, list):
        return found, ["Warning: '{}' is not a JSON object with a \"scripts\" list, so the implementer gets no "
                       'script from it.'.format(file)]
    for name in names:
        path = ''
        if not isinstance(name, str) or not _DECLARED.fullmatch(name):
            reason = ('an entry is the path of one .py, .js, .mjs or .cjs file, with only letters, digits and '
                      "'/', '.', '_', '-' or '+' (no '*')")
        else:
            path = os.path.normpath(os.path.join(folder, name))
            if os.path.isabs(name) or not is_inside(path, folder):
                reason = 'it is not relative to the plugin folder or leaves it'
            elif not os.path.isfile(path):
                reason = 'the plugin has no such file'
            else:
                found.append((folder.rstrip('\\/') + '/' + name, path))
                continue
        warnings.append('Warning: the script {!r} of {} is not allowed to the implementer: {}.'.format(name, file, reason))
    return found, warnings


def script_commands(folder, summary=False):
    """(commands, warnings): the plain commands that run the plugin's scripts (named by its
    skills or declared), without their arguments, such as 'python3 /x/plugin/scripts/a.py' and
    'python3 "/x/plugin/scripts/a.py"'.
    The command guard splits a rule on spaces, so a path with a space gets a warning instead."""
    commands = {}
    declared, warnings = declared_paths(folder)
    for written, path in dict.fromkeys(script_paths(folder) + declared):
        forms = list(dict.fromkeys([written, path, path.replace('\\', '/')]))
        if any(' ' in form for form in forms):
            warnings.append("Warning: the plugin script '{}' has a space in its path, so the implementer "
                            'cannot run it. Install Claude Code in a folder without spaces.'.format(path))
            continue
        if summary:
            continue
        for program in INTERPRETERS[os.path.splitext(path)[1].lower()]:
            for form in forms:
                for text in (form, '"{}"'.format(form)):
                    command = '{} {}'.format(program, text)
                    commands[command] = None
    return list(commands), warnings


def hook_events(folder):
    """The sorted hook events a plugin declares: in hooks/hooks.json, which Claude Code always
    loads, and in what the `hooks` entry of its manifest adds (a path, a list or an inline object).
    Agents read these names, written by a third party: only plain event names are kept, at most
    _MAX_EVENTS, and no file outside the plugin is read."""
    manifest = kit.read_json(os.path.join(folder, '.claude-plugin', 'plugin.json'), {})
    declared = manifest.get('hooks') if isinstance(manifest, dict) else None
    events = set()
    for item in ['hooks/hooks.json'] + (declared if isinstance(declared, list) else [declared]):
        if isinstance(item, str):
            path = os.path.join(folder, item)
            item = kit.read_json(path) if is_inside(path, folder) else None
        if isinstance(item, dict):
            hooks = item.get('hooks', item)
            if isinstance(hooks, dict):
                # An event holds a list, unlike the other keys of a hooks file (its description).
                events.update(event for event, matchers in hooks.items()
                              if isinstance(matchers, list) and _EVENT.fullmatch(event))
    return sorted(events)[:_MAX_EVENTS]


def read_denies(protected, allowed, to_scope):
    """The paths to deny to the read tools inside the 'protected' folder (the Claude folder):
    the whole folder ('protected' as given, a rule path) when no 'allowed' folder is inside
    it, else each entry beside the path that leads down to one, so that the allowed
    folders stay readable and nothing else is, plus SENSITIVE_NAMES even when they do not
    exist yet. When a folder on the way cannot be listed, the whole folder stays denied.
    'to_scope' turns a path into a rule path ending in '/**'."""
    rule, folder = protected
    inside = [path for path in allowed if folder and os.path.isdir(folder) and is_inside(path, folder)]
    if not inside:
        return [rule]
    folder = os.path.realpath(folder)
    kept = {}  # folder -> the names of its entries on the way to an allowed folder
    for path in inside:
        relative = os.path.relpath(os.path.realpath(path), folder)
        if relative == '.':
            return []
        current = folder
        for name in relative.split(os.sep):
            kept.setdefault(current, set()).add(name)
            current = os.path.join(current, name)
    denies = []
    for current in sorted(kept):
        try:
            names = set(os.listdir(current))
        except OSError:
            return [rule]
        if current == folder:
            names.update(SENSITIVE_NAMES)
        for name in sorted(names):
            if name in kept[current]:
                continue
            scope = to_scope(os.path.join(current, name))
            denies += [scope[:-3], scope]
            if current == folder and name == '.credentials.json':
                denies.append(scope[:-3] + '*')  # a copy or a temporary file beside it
    return denies


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description='The process plugins a project enables and the scripts an '
                                                 'implementer may run from them.')
    parser.add_argument('--project-dir', default='.')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--summary', action='store_true')
    mode.add_argument('--json', action='store_true')
    mode.add_argument('--user-only', action='store_true')
    args = parser.parse_args(argv)
    project = os.path.abspath(args.project_dir)
    if args.user_only:
        for line in get_lines(project):
            print(line)
        return 0
    plugins, warnings = find_plugins(project, kit.claude_folder(), kit.PLUGIN_ROOT)
    result = []
    for plugin_id, folder in plugins:
        commands, more = script_commands(folder, summary=args.summary)
        warnings += more
        result.append({'id': plugin_id, 'folder': folder, 'commands': commands, 'hooks': hook_events(folder)})
    if args.json:
        print(kit.to_json({'plugins': result, 'warnings': warnings}))
        return 0
    for warning in warnings:
        print(warning)
    for plugin in result:
        print(plugin['id'] if args.summary else '{} ({})'.format(plugin['id'], plugin['folder']))
        if plugin['hooks']:
            print('  hooks: ' + ', '.join(plugin['hooks']))
        for command in plugin['commands']:
            print('  ' + command)
    if not result and not warnings:
        print('No process plugin is enabled in .claude/settings.json.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
