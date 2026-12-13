"""The `## Generated assets` block of a PR description: the generator an implementer commits
and declares (part 1: parsing and validation; the runner does not run it yet).
Used by sensitive_changes.py, and by design_docs.py for the sensitive paths.

  ## Generated assets
  Command: `python tools/make_icons.py`
  Outputs:
  - assets/icons/a.png
  - assets/sounds/            (a trailing / declares a folder)
"""
import kit
import ps_compat
import toolchain_files

import os
import re

# The only file extensions a generator may output (binary assets).
GENERATED_ASSET_EXTENSIONS = ['.png', '.jpg', '.jpeg', '.webp', '.gif', '.ico', '.ogg', '.wav', '.mp3',
                              '.ttf', '.otf', '.woff2']

SENSITIVE_PATHS_FILE = os.path.join(kit.PLUGIN_ROOT, 'config', 'sensitive-paths.json')


def test_sensitive_path(path, patterns):
    """True if the changed path is a listed file, is inside a listed folder, or replaces a
    parent of either (a symlink or a submodule). Case is ignored, as Windows does."""
    path = ps_compat.to_text(path)
    for pattern in patterns:
        pattern = ps_compat.to_text(pattern)
        is_folder = pattern.endswith('/**')
        target = pattern
        if is_folder:
            target = pattern[:-3]
        if '*' in target:
            raise kit.KitError('Unsupported sensitive path pattern: {}'.format(pattern))
        if ps_compat.equals_ignore_case(path, target):
            return True
        if is_folder and ps_compat.starts_with_ignore_case(path, target + '/'):
            return True
        if ps_compat.starts_with_ignore_case(target, path + '/'):
            return True
    return False


_UNSUPPORTED_ENTRY = re.compile(r'[*?]|^([A-Za-z]:|$)|(^|/)(\.{1,2})?(/|$)', re.IGNORECASE)


def get_configured_path(json):
    """The paths a project adds with sensitivePaths in a config, in the format of the shared
    list. A plain path also covers what is under it, in case it is a folder. An entry that
    could never match is an error, never ignored."""
    entries = ps_compat.get_property(ps_compat.parse_json(json), 'sensitivePaths')
    paths = []
    for entry in ps_compat.as_list(entries):
        if entry is None:
            continue
        path = re.sub(r'^(\./)+', '', ps_compat.to_text(entry).replace('\\', '/'))
        target = re.sub(r'/\*\*$', '', path)
        if not isinstance(entry, str) or _UNSUPPORTED_ENTRY.search(target):
            raise kit.KitError("Unsupported sensitivePaths entry in .tgma/config.json: '{}'. Use an exact "
                               "file, or a folder followed by /**.".format(ps_compat.to_text(entry)))
        paths.append(path)
        if path.lower() == target.lower():
            paths.append(path + '/**')
    return paths


def get_sensitive_pattern(config_json='', root=''):
    """The sensitive paths: the shared list, plus the files of the toolchain and the
    sensitivePaths of a config (JSON text) when given."""
    shared = ps_compat.parse_json(ps_compat.read_all_text(SENSITIVE_PATHS_FILE))
    patterns = kit.with_old_folder([item for item in ps_compat.as_list(ps_compat.get_property(shared, 'paths'))
                                    if ps_compat.is_true(item)])
    if config_json:
        patterns.extend(toolchain_files.get_toolchain_file(config_json, root))
        patterns.extend(get_configured_path(config_json))
    return patterns


def _extension(path):
    """[IO.Path]::GetExtension: from the last dot of the file name, '' without one or when
    the name ends with it."""
    separators = '/\\' if os.name == 'nt' else '/'
    for index in range(len(path) - 1, -1, -1):
        if path[index] == '.':
            return path[index:] if index != len(path) - 1 else ''
        if path[index] in separators:
            break
    return ''


def get_disallowed_output(paths, patterns):
    """The paths that a generator may not output: not an asset extension (a folder, ending
    in /, has no extension to check), or under a sensitive path."""
    found = []
    for path in paths:
        path = ps_compat.to_text(path)
        folder = path.endswith('/')
        bad = not folder and _extension(path).lower() not in GENERATED_ASSET_EXTENSIONS
        if bad or test_sensitive_path(path.rstrip('/'), patterns):
            found.append(path)
    return found


# Caps of a declaration: what is read from it goes into the security review's prompt.
# The script path is part of the command, so its length is capped with it.
GENERATED_MAX_LENGTH = 200  # characters of the command, and of each output path
GENERATED_MAX_OUTPUTS = 50

_GENERATOR_COMMAND = re.compile(r'^(python3?|node) (?:\./)?([A-Za-z0-9_][A-Za-z0-9_./-]*)$')
_OUTSIDE = re.compile(r'(^|/)\.\.?(/|$)|(^|/)\.git(/|$)', re.IGNORECASE)
_REFUSED_SCRIPT = re.compile(r'(^|/)\.\.?(/|$)|(^|/)\.git(/|$)|/$', re.IGNORECASE)


def get_generator_script(command):
    """The script path of a command that is an interpreter plus one repository script path
    (`python tools/make_icons.py`), else ''. Inline code (`-c`, `-e`), options, further
    arguments, absolute paths and `..` are refused."""
    match = _GENERATOR_COMMAND.search(command)
    if not match:
        return ''
    script = match.group(2)
    if _REFUSED_SCRIPT.search(script):
        return ''
    return script


_BLOCK = re.compile(r'^##[ \t]+Generated assets[ \t]*\r?\n(.*?)(?=^##[ \t]|^<!--|^Closes #|\Z)',
                    re.MULTILINE | re.DOTALL)
_NONE = re.compile(r'\ANone\.?\Z', re.IGNORECASE)
_COMMAND_LINE = re.compile(ps_compat.regex(r'^\s*Command:\s*(.+?)\s*$'), re.IGNORECASE)
_OUTPUT_LINE = re.compile(ps_compat.regex(r'^\s*[-*]\s+(.+?)\s*$'))
_OUTPUT_NOTE = re.compile(ps_compat.regex(r'\s+\(.*\)$'))
_SAFE_PATH = re.compile(r'\A[A-Za-z0-9_.][A-Za-z0-9_./-]*\Z')


def _length(text):
    """The length PowerShell counts: UTF-16 units."""
    return len(ps_compat.utf16(text))


def get_generated_assets(text, patterns=None):
    """None if the text has no such block, or one that only says `None` (an iteration that
    dropped the generator). Else a dict with Command, Paths, Script and Error ('' if the
    block is usable). A path must stay inside the repository and out of .git, be an asset
    file and not be a sensitive path (the shared list, or 'patterns' with the config
    additions). Agents read what is printed from here, so a refused command or a path
    outside the safe character set is dropped, never repeated."""
    if patterns is None:
        patterns = get_sensitive_pattern()
    match = _BLOCK.search(ps_compat.to_text(text))
    if not match or _NONE.search(ps_compat.trim(match.group(1))):
        return None
    command = ''
    paths = []
    for line in re.split('\r?\n', match.group(1)):
        found = _COMMAND_LINE.search(line)
        if found:
            command = found.group(1).strip('` ')
            continue
        found = _OUTPUT_LINE.search(line)
        if found:
            paths.append(_OUTPUT_NOTE.sub('', found.group(1)).strip('` '))
    error = ''
    script = ''
    if (_length(command) > GENERATED_MAX_LENGTH or len(paths) > GENERATED_MAX_OUTPUTS
            or any(_length(path) > GENERATED_MAX_LENGTH for path in paths)):
        error = ('the block is too big: at most {} outputs, and {} characters for the command and for '
                 'each path').format(GENERATED_MAX_OUTPUTS, GENERATED_MAX_LENGTH)
        return {'Command': '', 'Paths': [], 'Script': '', 'Error': error}
    if not command:
        error = 'the block has no `Command:` line'
    elif not get_generator_script(command):
        error = ('the command must be an interpreter (python, python3 or node) and one relative '
                 'script path of the repository, nothing else (no `-c`, no option, no argument)')
        command = ''
    else:
        script = get_generator_script(command)
    if any(not _SAFE_PATH.search(path) for path in paths):
        if not error:
            error = 'an output path must be relative and use only letters, digits, `_`, `.`, `-` and `/`'
        paths = []
    if not error:
        outside = [path for path in paths if _OUTSIDE.search(path)]
        bad = get_disallowed_output(paths, patterns)
        if not paths:
            error = 'the block lists no output path'
        elif outside:
            error = 'an output path is not inside the repository: ' + ', '.join(outside)
        elif bad:
            error = ('an output must be an asset file (' + ', '.join(GENERATED_ASSET_EXTENSIONS)
                     + ') outside the sensitive paths: ' + ', '.join(bad))
    return {'Command': command, 'Paths': paths, 'Script': script, 'Error': error}
