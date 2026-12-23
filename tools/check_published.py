"""Checks that no published file needs a file that is not published.

    python3 tools/check_published.py [<folder>]

Only the published files exist in the public repository, where the release-check workflow runs
this. It reports, as 'file:line: what':
- a module that a script imports, a script or file of the plugin that it names from the
  plugin's folder, and a script that it starts with kit.script_command;
- a file that a skill, an agent, a hook or a config file names under the plugin's folder;
- a relative link or picture of a page, and its links to this repository's own files.

A name built while a script runs cannot be seen. Needs Python 3.10+, for the list of the
standard library.
"""
import ast
import os
import posixpath
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = 'plugin/scripts'
# The GTK bindings of the Linux tray come from the system.
SYSTEM_MODULES = {'gi'}
PLUGIN_FOLDERS = {'SCRIPTS_DIR': SCRIPTS, 'PLUGIN_ROOT': 'plugin'}
SCRIPT_STARTERS = {'script_command', 'kit_script_command', 'project_script_command'}
LINK = re.compile(r'\]\(<?([^)\s>]+)|(?:src|href|srcset)="([^"\s]+)')
OWN_URL = re.compile(r'^https://(?:github\.com/Magistairs/The-Game-Making-Agent/(?:blob|tree|raw)'
                     r'|raw\.githubusercontent\.com/Magistairs/The-Game-Making-Agent)/main/')
PLUGIN_PATH = re.compile(r'(?:<(?:kit|plugin)>|\$\{(?:CLAUDE_)?PLUGIN_ROOT(?::-\.)?\}|(?P<skill>\$\{CLAUDE_SKILL_DIR\}))'
                         r'["`]?/(?P<path>[\w./-]+)')
NAMED_SCRIPT = re.compile(r'`(\w+\.py)\b')


def read_files(root):
    """{path: text, or None for a file that is not text}, with '/' in the paths."""
    files = {}
    for folder, folders, names in os.walk(root):
        folders[:] = [name for name in folders if name not in ('.git', '__pycache__')]
        for name in names:
            path = os.path.join(folder, name)
            with open(path, 'rb') as handle:
                content = handle.read()
            files[os.path.relpath(path, root).replace(os.sep, '/')] = (
                None if b'\x00' in content else content.decode('utf-8-sig', 'replace'))
    return files


def constant(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def script_needs(path, text):
    """(line, what, paths) of what a script needs: one of the paths must exist."""
    for node in ast.walk(ast.parse(text, path)):
        modules = []
        if isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules = [node.module]
        for module in modules:
            name = module.split('.')[0]
            if name not in sys.stdlib_module_names and name not in SYSTEM_MODULES:
                yield node.lineno, 'imports ' + name, [posixpath.join(folder, name + '.py')
                                                       for folder in (posixpath.dirname(path), SCRIPTS)]
        if not isinstance(node, ast.Call) or not node.args:
            continue
        called = getattr(node.func, 'attr', getattr(node.func, 'id', ''))
        first = constant(node.args[0])
        if called in SCRIPT_STARTERS and first:
            name = first.replace('-', '_') + '.py'
            yield node.lineno, 'starts ' + name, [posixpath.join(SCRIPTS, name)]
        base = PLUGIN_FOLDERS.get(getattr(node.args[0], 'attr', getattr(node.args[0], 'id', '')))
        parts = [constant(part) for part in node.args[1:]]
        if called == 'join' and base and parts and all(parts):
            target = posixpath.normpath(posixpath.join(base, *parts))
            yield node.lineno, 'names ' + target, [target]


def text_needs(path, text):
    """The same for a page, a skill, an agent, a hook or a config file."""
    fenced = False
    for number, line in enumerate(text.split('\n'), 1):
        if path.startswith('plugin/'):
            for match in PLUGIN_PATH.finditer(line):
                base = posixpath.dirname(path) if match.group('skill') else 'plugin'
                yield number, 'names ' + match.group(), [posixpath.normpath(posixpath.join(base, match.group('path').rstrip('.')))]
            for name in NAMED_SCRIPT.findall(line):
                yield number, 'names ' + name, [posixpath.join(SCRIPTS, name), posixpath.join('plugin/hooks', name),
                                                posixpath.join(posixpath.dirname(path), name)]
        if not path.endswith('.md'):
            continue
        if re.match(r'\s*(```|~~~)', line):
            fenced = not fenced
        if fenced:
            continue
        # A link inside `code` is an example.
        for found in LINK.findall(re.sub(r'(?<!`)`[^`]*`(?!`)(?!\])', '', line)):
            link = re.split('[#?]', found[0] or found[1])[0]
            own = OWN_URL.match(link)
            if own:
                yield number, 'links to ' + link, [link[own.end():].rstrip('/')]
            elif link and not re.match(r'[a-zA-Z][\w+.-]*:', link):
                yield number, 'links to ' + link, [posixpath.normpath(posixpath.join(posixpath.dirname(path), link))]


def find_problems(root):
    files = read_files(root)
    known = set(files)
    for path in files:
        while '/' in path:
            path = path.rpartition('/')[0]
            known.add(path)
    problems = []
    for path, text in sorted(files.items()):
        if text is None or not path.endswith(('.py', '.md', '.json', '.mjs', '.js')):
            continue
        needs = script_needs(path, text) if path.endswith('.py') else text_needs(path, text)
        problems += ['{}:{}: {}, which is not published'.format(path, line, what)
                     for line, what, paths in needs if not known.intersection(paths)]
    return problems


def main(argv):
    problems = find_problems(argv[0] if argv else ROOT)
    for problem in problems:
        print(problem)
    print('{} file(s) needed but not published.'.format(len(problems)))
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
