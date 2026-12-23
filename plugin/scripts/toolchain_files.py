"""Shared by sensitive_changes.py, present_action.py and the runner: the repository files a
toolchain command names, and the tgma/test failure that a change to one of them gives."""
import kit
import ps_compat

import os
import re

_ABSOLUTE = re.compile(r'^([A-Za-z]:|/)')
_OPTION = re.compile(r'^-[\w-]+:')
_WORD_BREAK = re.compile(r'[\s;|&()<>{},="\'`]+')
_QUOTED = re.compile(r'"([^"]+)"|\'([^\']+)\'')
# The keys of 'toolchain' that hold command lines.
TOOLCHAIN_COMMANDS = ('install', 'build', 'test', 'testChanged', 'allow', 'serve', 'play', 'headless', 'capture', 'balance', 'metrics')

# Manifests and lockfiles: what an install reads.
MANIFEST = re.compile(
    r'(^|/)(package(-lock)?\.json|npm-shrinkwrap\.json|packages\.lock\.json|[^/]*\.lock(file)?|[^/]*-lock\.(json|ya?ml)'
    r'|bun\.lockb|\.pnpmfile\.c?js|pnpm-workspace\.yaml|\.yarnrc(\.yml)?|\.npmrc|Packages/manifest\.json'
    r'|(requirements|constraints)[^/]*\.(txt|in)|requirements/[^/]+\.(txt|in)|pyproject\.toml|setup\.(py|cfg)|Pipfile'
    r'|environment\.ya?ml|go\.(mod|sum)|Cargo\.toml|Gemfile|composer\.json|pubspec\.yaml|Podfile|mix\.exs|pom\.xml'
    r'|(build|settings)\.gradle(\.kts)?|libs\.versions\.toml|packages\.config|Directory\.Packages\.props'
    r'|[^/]*\.(cs|fs)proj|[^/]*\.gemspec|Package\.(swift|resolved)|go\.work|vcpkg\.json|conanfile\.(txt|py)'
    r'|deno\.jsonc?|bunfig\.toml|NuGet\.config|Directory\.Build\.(props|targets)|binding\.gyp'
    r'|gradle/wrapper/gradle-wrapper\.properties|\.yarn/(releases|plugins)/.+|pip\.conf|uv\.toml'
    r'|\.cargo/config(\.toml)?)$', re.IGNORECASE)

# The tgma/test failure of a branch that changes a toolchain file: no test ran.
TOOLCHAIN_MARKER = 'Not tested: toolchain file changed ({}), human review needed'
_MARKER = re.compile(r'\A{}\Z'.format('(.+)'.join(re.escape(part) for part in TOOLCHAIN_MARKER.split('{}'))))


def is_failed_test(check):
    """True for a tgma/test check or commit status in failure."""
    return (kit.is_check(ps_compat.to_text(ps_compat.get_member(check, 'context')), 'test')
            and ps_compat.to_text(ps_compat.get_member(check, 'state')).upper() == 'FAILURE')


def test_marker_names(marker, path):
    """True if 'marker' (get_marker_file, a comma list of the changed toolchain files) names
    'path'. A list too long for the status ends with '...': its last name may be cut short."""
    marker, path = marker.lower(), path.lower()
    names = [name.strip() for name in marker.split(', ')]
    if names and names[-1].endswith('...'):
        cut = names.pop()[:-3]
        if cut and path.startswith(cut):
            return True
    return path in names


def get_marker_file(statuses):
    """The files TOOLCHAIN_MARKER names (a comma list), when the newest tgma/test of a head's commit statuses
    (newest first, from the REST API, which holds the descriptions) is that failure, else ''."""
    newest = next((status for status in ps_compat.as_list(statuses)
                   if kit.is_check(ps_compat.to_text(ps_compat.get_member(status, 'context')), 'test')), None)
    marker = _MARKER.search(ps_compat.to_text(ps_compat.get_member(newest, 'description')))
    return marker.group(1) if marker and is_failed_test(newest) else ''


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


def get_toolchain_command(json):
    """The command lines of toolchain.install, .build, .test, .testChanged, .allow, .serve,
    .play, .headless, .capture, .balance and .metrics, and of telemetry.report, of a config."""
    config = ps_compat.parse_json(json)
    toolchain = ps_compat.get_property(config, 'toolchain')
    commands = []
    for name in TOOLCHAIN_COMMANDS:
        commands.extend(ps_compat.as_list(ps_compat.get_property(toolchain, name)))
    commands.extend(ps_compat.as_list(ps_compat.get_property(ps_compat.get_property(config, 'telemetry'), 'report')))
    return [ps_compat.to_text(command) for command in commands if ps_compat.is_true(command)]


def get_toolchain_file(json, root, files_only=False):
    """The files named in the command lines of get_toolchain_command. A word that names no
    file of the repository matches no change. files_only: see convert_to_repo_file."""
    files = []
    for command in get_toolchain_command(json):
        words = _WORD_BREAK.split(command)
        # A quoted path may contain spaces.
        for quoted in _QUOTED.finditer(command):
            words.append((quoted.group(1) or '') + (quoted.group(2) or ''))
        for word in words:
            files.extend(convert_to_repo_file(word, root, files_only))
    return files
