"""Shared by sensitive_changes.py and the runner: the repository files a toolchain command
names."""
import kit
import ps_compat

import os
import re

_ABSOLUTE = re.compile(r'^([A-Za-z]:|/)')
_OPTION = re.compile(ps_compat.regex(r'^-[\w-]+:'))
_WORD_BREAK = re.compile(ps_compat.regex(r'[\s;|&()<>{},="\'`]+'))
_QUOTED = re.compile(r'"([^"]+)"|\'([^\']+)\'')


def convert_to_repo_file(word, root, files_only=False):
    """The files one word of a toolchain command may name, from the repository root. They
    are exact files: a folder matches none of its contents. Nothing for a plain word (no
    slash and no dot, such as 'npm' or 'build'), a wildcard, the root or a path outside it.
    files_only is for deny rules, where a folder would lock all that is in it: a word that
    names a folder of root, or ends with '/', then gives only the script names beside it,
    existing or not (./build runs build.cmd next to a build/ folder, once someone creates
    it)."""
    path = ('' if word is None else str(word)).replace('\\', '/')
    root = '' if root is None else str(root)
    if not re.search(r'[/.]', path):
        return []
    path = _OPTION.sub('', path)
    path = re.sub(r'^res://', '', path, flags=re.IGNORECASE)
    path = re.sub(r'^@', '', path)
    if not path:
        return []
    if _ABSOLUTE.search(path):
        if not ps_compat.starts_with_ignore_case(path + '/', root + '/'):
            return []
        path = './' + path[len(root):]
    parts = []
    for part in path.split('/'):
        if part == '' or part == '.':
            continue
        if part == '..':
            if not parts:
                return []
            parts.pop()
            continue
        # A wildcard (or Go's ./...) names no file.
        if part == '...' or re.search(r'[*?]', part):
            return []
        parts.append(part)
    if not parts:
        return []
    target = '/'.join(parts)
    files = [target]
    # Windows also runs ./gradlew as gradlew.bat, and ./test as test.ps1 (a project's own
    # PowerShell script, which toolchain_line.py still runs).
    if '/' in path:
        files.extend(target + extension for extension in ('.ps1', '.cmd', '.bat', '.exe', '.com'))
    if files_only and (path.endswith('/') or os.path.isdir(os.path.join(str(root), target))):
        return files[1:]
    return files


def get_toolchain_file(json, root, files_only=False):
    """The files named in toolchain.install, .build, .test, .testChanged, .allow, .serve,
    .play and .headless of a config. A word that names no file of the repository matches
    no change. files_only: see convert_to_repo_file."""
    toolchain = ps_compat.get_property(ps_compat.parse_json(json), 'toolchain')
    commands = []
    for name in ('install', 'build', 'test', 'testChanged', 'allow', 'serve', 'play', 'headless'):
        commands.extend(ps_compat.as_list(ps_compat.get_property(toolchain, name)))
    files = []
    for command in commands:
        if not ps_compat.is_true(command):
            continue
        command = ps_compat.to_text(command)
        words = _WORD_BREAK.split(command)
        # A quoted path may contain spaces.
        for quoted in _QUOTED.finditer(command):
            words.append((quoted.group(1) or '') + (quoted.group(2) or ''))
        for word in words:
            files.extend(convert_to_repo_file(word, root, files_only))
    return files
