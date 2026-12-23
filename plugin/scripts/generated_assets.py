"""The `## Generated assets` block of a PR description: the generator an implementer commits
and declares: parsing, validation, and the record that the runner ran it (runner_generate.py).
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

import hashlib
import os
import re

# The only file extensions a generator may output (binary assets).
GENERATED_ASSET_EXTENSIONS = ['.png', '.jpg', '.jpeg', '.webp', '.gif', '.ico', '.ogg', '.wav', '.mp3',
                              '.ttf', '.otf', '.woff2']

SENSITIVE_PATHS_FILE = os.path.join(kit.PLUGIN_ROOT, 'config', 'sensitive-paths.json')


def _match_name(name, wanted):
    """One name of a path against one of a pattern, where * stands for any characters. The
    parts between the * are found in order, with no backtracking (no regex): a pull request
    writes both names and patterns, and must not be able to stall the check."""
    if '*' not in wanted:
        return ps_compat.equals_ignore_case(name, wanted)
    head, *middle, tail = wanted.split('*')
    end = len(name) - len(tail)
    if (end < len(head) or not ps_compat.starts_with_ignore_case(name, head)
            or not ps_compat.equals_ignore_case(name[end:], tail)):
        return False
    position = len(head)
    for part in middle:
        found = next((start for start in range(position, end - len(part) + 1)
                      if ps_compat.equals_ignore_case(name[start:start + len(part)], part)), None)
        if found is None:
            return False
        position = found + len(part)
    return True


def match_path(path, target, is_folder):
    """True if the path is the target, replaces a parent of it (a symlink or a submodule)
    or, for a folder target, is inside it. Case is ignored, as Windows does."""
    names = path.split('/')
    wanted = target.split('/')
    if len(names) > len(wanted) and not is_folder:
        return False
    return all(_match_name(name, want) for name, want in zip(names, wanted))


def test_sensitive_path(path, patterns):
    """True if the changed path matches a listed file or folder (see match_path). A * is
    accepted in the last name of a pattern only, and then what is under a matching folder
    counts too: autoMerge.excludedPaths reaches this without an added /**."""
    path = ps_compat.to_text(path)
    for pattern in patterns:
        pattern = ps_compat.to_text(pattern)
        is_folder = pattern.endswith('/**')
        target = pattern
        if is_folder:
            target = pattern[:-3]
        if '*' in target.rpartition('/')[0] or '**' in target:
            raise kit.KitError('Unsupported sensitive path pattern: {}'.format(pattern))
        if match_path(path, target, is_folder or '*' in target):
            return True
    return False


_UNSUPPORTED_ENTRY = re.compile(r'\?|\*\*|\*.*/|^([A-Za-z]:|$)|(^|/)(\.{1,2})?(/|$)', re.IGNORECASE)


def check_excluded_pattern(pattern):
    """Raises on an excludedPaths entry of autoMerge whose * form sensitivePaths refuses. Such
    an entry is read as it is, so it could match no path and let a pull request merge."""
    text = ps_compat.to_text(pattern)
    target = re.sub(r'/\*\*$', '', text)
    if '*' in target and (not isinstance(pattern, str) or target != text or '\\' in target
                          or _UNSUPPORTED_ENTRY.search(target)):
        raise kit.KitError('Unsupported sensitive path pattern: {}'.format(text))


def get_configured_path(json):
    """The paths a project adds with sensitivePaths in a config, in the format of the shared
    list, where the last name may hold a *. A plain path also covers what is under it, in
    case it is a folder. An entry that could never match is an error, never ignored."""
    entries = ps_compat.get_property(ps_compat.parse_json(json), 'sensitivePaths')
    paths = []
    for entry in ps_compat.as_list(entries):
        if entry is None:
            continue
        path = re.sub(r'^(\./)+', '', ps_compat.to_text(entry).replace('\\', '/'))
        target = re.sub(r'/\*\*$', '', path)
        # A * names files: it cannot come before /**.
        if not isinstance(entry, str) or _UNSUPPORTED_ENTRY.search(target) or ('*' in target and path != target):
            raise kit.KitError("Unsupported sensitivePaths entry in .tgma/config.json: '{}'. Use an exact "
                               "file, a folder followed by /**, or a * in the last name (vite.config.*)."
                               .format(ps_compat.to_text(entry)))
        paths.append(path)
        if path.lower() == target.lower():
            paths.append(path + '/**')
    return paths


def get_sensitive_pattern(config_json='', root=''):
    """The sensitive paths: the shared list, plus the files of the toolchain and the
    sensitivePaths of a config (JSON text) when given."""
    shared = ps_compat.parse_json(ps_compat.read_all_text(SENSITIVE_PATHS_FILE))
    patterns = [item for item in ps_compat.as_list(ps_compat.get_property(shared, 'paths'))
                if ps_compat.is_true(item)]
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
# An empty segment (//) is refused too: git and the interpreter ignore it, but the sensitive
# path comparison would not.
_OUTSIDE = re.compile(r'(^|/)\.\.?(/|$)|(^|/)\.git(/|$)|^/|//', re.IGNORECASE)
_REFUSED_SCRIPT = re.compile(r'(^|/)\.\.?(/|$)|(^|/)\.git(/|$)|/$|//', re.IGNORECASE)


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
_COMMAND_LINE = re.compile(r'^\s*Command:\s*(.+?)\s*$', re.IGNORECASE)
_OUTPUT_LINE = re.compile(r'^\s*[-*]\s+(.+?)\s*$')
_OUTPUT_NOTE = re.compile(r'\s+\(.*\)$')
_SAFE_PATH = re.compile(r'\A[A-Za-z0-9_.][A-Za-z0-9_./-]*\Z')


def test_safe_output(path):
    """True for a path inside the repository, out of .git, with only safe characters."""
    return bool(_SAFE_PATH.search(path)) and not _OUTSIDE.search(path)


def get_generated_file(project_dir, pr):
    """The record that the runner ran the generator of a PR: 'declaration' and 'script' (what
    it ran, see test_generated) and 'head' (the commit that holds the outputs)."""
    return kit.project_path(project_dir, 'state', 'generated', 'pr-{}.json'.format(pr))


def test_generated(project_dir, pr, head, generator):
    """True if 'head' holds the outputs of this declaration and script, made by the runner.
    'generator' is the Generator of sensitive_changes.get_sensitive_changes."""
    record = kit.read_json(get_generated_file(project_dir, pr))
    if (not isinstance(record, dict) or record.get('declaration') != generator.get('Hash')
            or record.get('script') != generator.get('ScriptId')):
        return False
    return kit.run(['git', 'merge-base', '--is-ancestor', record.get('head') or '', head], cwd=project_dir).code == 0


# The description of the pending tgma/test of a ticket PR head whose tests or build fail while its
# declared generator did not run yet: they may only miss its files. No test passed, so such a head
# is never green nor merged as it is, but no test runs either: what reads the checks tells it from
# a test in progress with split_pending. The runner tests it again once no generator is pending.
PENDING_STATUS = 'Not tested: generated assets pending'


def test_pending_status(statuses):
    """True if the newest tgma/test of a head's commit statuses (newest first, from the REST
    API, which holds the descriptions) is PENDING_STATUS."""
    newest = next((status for status in ps_compat.as_list(statuses)
                   if kit.is_check(ps_compat.to_text(ps_compat.get_member(status, 'context')), 'test')), None)
    return ps_compat.to_text(ps_compat.get_member(newest, 'description')) == PENDING_STATUS


def split_pending(rollup, read_statuses):
    """(the checks of a PR's statusCheckRollup, whether tgma/test is at PENDING_STATUS): that
    tgma/test is then left out of the checks, since no test is running. read_statuses: gives the
    commit statuses of the head (the rollup has no descriptions), called only for a pending
    tgma/test."""
    checks = [check for check in ps_compat.as_list(rollup) if check]
    tests = [check for check in checks if kit.is_check(ps_compat.to_text(ps_compat.get_member(check, 'context')), 'test')]
    if (not any(ps_compat.same_text(ps_compat.get_member(check, 'state'), 'PENDING') for check in tests)
            or not test_pending_status(read_statuses())):
        return checks, False
    return [check for check in checks if check not in tests], True


def test_pending(project_dir, pr, head, body, config_json):
    """True if the PR description 'body' declares a usable generator that did not run yet for
    the commit 'head'. 'pr' is 0 before the pull request exists. Raises when git cannot tell."""
    generator = get_generated_assets(body, get_sensitive_pattern(config_json, project_dir))
    if not generator or generator['Error']:
        return False
    entry = kit.run(['git', 'ls-tree', head, '--', ':(literal)' + generator['Script']], cwd=project_dir, check=True).out.split()
    # A regular file, as sensitive_changes.py asks for.
    if not entry or entry[0] not in ('100644', '100755'):
        return False
    return not test_generated(project_dir, pr, head, {'Hash': get_declaration_hash(body), 'ScriptId': entry[2]})


def _length(text):
    """The length PowerShell counts: UTF-16 units."""
    return len(ps_compat.utf16(text))


def get_declaration_hash(text):
    """The hash of the `## Generated assets` block of a PR description, '' when it declares
    nothing. It reads the block alone, never the sensitive paths, so that every caller gets
    the same hash for the same body: a security verdict is valid for one declaration."""
    match = _BLOCK.search(ps_compat.to_text(text))
    if not match or _NONE.search(ps_compat.trim(match.group(1))):
        return ''
    block = ps_compat.trim(match.group(1).replace('\r\n', '\n'))
    return hashlib.sha256(block.encode('utf-8', 'replace')).hexdigest()


def set_declaration_block(body, message):
    """The PR description 'body' with the `## Generated assets` block of 'message', the final
    message of an iteration: the gates read the description alone. A message without a block
    keeps the old one; a block that says `None` drops the declaration."""
    new = _BLOCK.search(ps_compat.to_text(message))
    if not new:
        return body
    block = new.group(0).strip() + '\n\n'
    old = _BLOCK.search(body)
    if old:
        return body[:old.start()] + block + body[old.end():]
    # Before what ends a block, or the next lines of the description would be read as its own.
    end = re.search(r'^(<!--|Closes #)', body, re.MULTILINE)
    if end:
        return body[:end.start()] + block + body[end.start():]
    return body.rstrip() + '\n\n' + block


def get_generated_assets(text, patterns=None):
    """None if the text has no such block, or one that only says `None` (an iteration that
    dropped the generator). Else a dict with Command, Paths, Script and Error ('' if the
    block is usable). The script must not be a sensitive path. A path must stay inside the
    repository and out of .git, be an asset file and not be a sensitive path (the shared list, or 'patterns' with the config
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
        if test_sensitive_path(script, patterns):
            error = 'the generator script must not be under a sensitive path: ' + script
            command = script = ''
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
