"""Deterministic scan of a ticket's diff for a lowered bar: lint suppressions, skipped or
deleted tests, stubs, leftovers and oversized diffs. No Claude call, no quota.

Reads the diff <base>...<head> of the worktree and lists the blocking findings, each with a
rule, a file, a line and a short reason. Line rules look at added lines of code files
only: .md, .txt and .rst files are exempt, so a document may name a marker. Rules:
  lint-suppression, skipped-test, debug-leftover, stub (added lines),
  deleted-test, leftover-file, large-file, large-diff, dependency-without-lockfile (files).
Limits and paths come from the optional "scan" object of .tgma/config.json in the main
checkout (the one that holds the worktree), so the ticket cannot change them:
  maxDiffLines (800), maxNewFileLines (500), testPaths (default: the usual test folders and file names),
  generated (globs left out of large-diff and large-file), ignorePaths (globs left out
  of every rule). Globs: ** crosses folders, * and ? stay inside one.
Binary files have no hunks: they count for no line rule and add nothing to large-diff.
Renames are detected (git default similarity): a renamed test file is not a deleted-test
while its new path still matches a test path, and its added lines still go through the line
rules. A test file whose type changes (replaced by a symlink or a submodule) is a deleted-test.
The File of a deleted-test is one line, with control characters escaped as \\uXXXX; its Path
is the raw one. dependency-without-lockfile also fires when a dependency changes version.
The Pester skip switch counts in test files only.
Git is read with settings a user config cannot change. The diff is split at line feeds only,
and the line rules read each side of a carriage return. A quoted path is read. Exit code:
0 no finding, 1 findings, 2 when the diff cannot be read, or has no record of a changed file.
Markers are written in pieces in this file, so that the scan of its own PR stays clean.

--worktree: folder of the git worktree to scan.
--base: git ref the diff starts from (merge base with head).
--head: commit to scan (default: HEAD of the worktree).
--as-object: print the findings as a JSON array of objects (Rule, File, Line, Reason)
instead of text lines.
"""
import kit
import path_glob
import ps_compat

import argparse
import os
import re
import sys
import tempfile

DOC_EXTENSIONS = ['.md', '.txt', '.rst']
NON_CODE_EXTENSIONS = DOC_EXTENSIONS + ['.json', '.jsonl', '.lock', '.svg', '.csv', '.log', '.png', '.jpg', '.jpeg', '.gif', '.ico']
LOCKFILE_NAMES = ['package-lock.json', 'yarn.lock', 'pnpm-lock.yaml', 'npm-shrinkwrap.json', 'cargo.lock',
                  'composer.lock', 'poetry.lock', 'gemfile.lock', 'go.sum']
DEPENDENCY_SECTIONS = ['dependencies', 'devDependencies', 'peerDependencies', 'optionalDependencies']


def _rule(rule, reason, test, pattern, test_only=False):
    return {'Rule': rule, 'Reason': reason, 'Test': test, 'TestOnly': test_only,
            'Pattern': re.compile(pattern)}


# Line rules. Patterns are joined from pieces so that this file does not hold a marker.
LINE_RULES = [
    _rule('lint-suppression', 'lint or type check suppressed', False,
          '|'.join(['eslint-dis' + 'able', '@ts-' + 'ignore', '@ts-' + 'nocheck', '@ts-' + 'expect-error',
                    r'#\s*no' + r'qa\b', r'#\s*type:\s*ig' + 'nore', '@warning_' + 'ignore',
                    r'\[Diagnostics\.CodeAnalysis\.Suppress' + 'Message'])),
    _rule('skipped-test', 'test skipped or focused', False,
          '|'.join([r'\.on' + r'ly\(', r'\.sk' + r'ip\(', r'\bx' + r'it\(', r'\bxdes' + r'cribe\(', r'\bit\.to' + r'do\('])),
    # Pester: only in test files, where Select-Object with that switch and 1 is not a skipped test.
    _rule('skipped-test', 'Pester test skipped', False, r'(?i)(?<![-\w])-Sk' + r'ip\b', test_only=True),
    _rule('debug-leftover', 'debugger statement left in', False, r'^\s*debug' + r'ger;\s*$'),
    _rule('debug-leftover', 'merge conflict marker left in', False, '^(' + '<' * 7 + '|' + '>' * 7 + r')(\s|$)'),
    _rule('stub', 'stub that throws "not implemented"', True,
          r'(?i)\b(throw|raise)\b.*\bnot (yet )?implem' + r'ented\W*$'),
]

_HUNK = re.compile(r'^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@', re.IGNORECASE)
_SAME_PATH = re.compile(r'^diff --git a/(.+) b/\1$', re.IGNORECASE)
_TWO_PATHS = re.compile(r'^diff --git a/.+ b/(.+)$', re.IGNORECASE)
# A path git quotes (one that holds a quote, a backslash or a control character): C escapes.
_QUOTED = re.compile(r'"((?:[^"\\]|\\.)*)"')
_ESCAPES = {'a': 7, 'b': 8, 't': 9, 'n': 10, 'v': 11, 'f': 12, 'r': 13, '"': 34, '\\': 92}
_CONTROL = re.compile('[\x00-\x1f\x7f-\x9f  ]')


def read_json_file(path):
    if not os.path.isfile(path):
        return None
    with open(path, 'r', encoding='utf-8', errors='replace', newline='') as handle:
        return ps_compat.parse_json(handle.read())


def get_prop(data, name, default):
    """The member, or the default when it is missing or null. As a PowerShell function
    returns it: an empty array is nothing (None), an array of one value is that value."""
    value = ps_compat.get_member(data, name)
    if value is None:
        value = default
    if isinstance(value, list) and len(value) < 2:
        return value[0] if value else None
    return value


def get_prop_list(data, name, default):
    """@(Get-Prop ...): the values of the member, or of the default when it is missing or null."""
    value = ps_compat.get_member(data, name)
    return ps_compat.as_list(default if value is None else value)


def invoke_git(worktree, git_args):
    """Runs git on the worktree with settings a user config cannot change: (exit code, lines)."""
    result = kit.run(['git', '-C', worktree, '-c', 'core.quotePath=false', '-c', 'diff.noprefix=false',
                      '-c', 'diff.mnemonicPrefix=false'] + list(git_args))
    return result.code, ps_compat.output_lines(result.out)


def read_git_diff(worktree, diff_args):
    """The output of `git diff <diff_args>`, as written: git writes it to a file read as bytes,
    so that a carriage return inside a line stays in it (a text pipe turns it into a line end)."""
    with tempfile.TemporaryDirectory() as folder:
        output = os.path.join(folder, 'diff')
        invoke_git_checked(worktree, ['diff'] + list(diff_args) + ['--output=' + output])
        with open(output, 'rb') as handle:
            return handle.read().decode('utf-8', errors='replace')


def unquote_path(text):
    """A path as git writes it in a diff: as is, or between quotes with C escapes."""
    found = _QUOTED.fullmatch(text)
    if not found:
        return text
    data = bytearray()
    body = found.group(1)
    i = 0
    while i < len(body):
        char = body[i]
        if char != '\\':
            data += char.encode('utf-8')
            i += 1
        elif re.match('[0-7]{3}', body[i + 1:i + 4]):
            data.append(int(body[i + 1:i + 4], 8) & 0xff)
            i += 4
        else:
            data.append(_ESCAPES.get(body[i + 1], ord(body[i + 1])))
            i += 2
    return data.decode('utf-8', errors='replace')


def _header_path(line):
    """The new path of a `diff --git` header, or None when it cannot be read."""
    rest = line[len('diff --git '):]
    if '"' not in rest:
        # Same path on both sides, or a rename whose paths the "rename from/to" lines give.
        found = _SAME_PATH.search(line) or _TWO_PATHS.search(line)
        return found.group(1) if found else None
    # A quoted side cannot hold ' "b/' (its quotes are escaped), and a side as is holds no quote.
    start = rest.find(' "b/')
    if start >= 0:
        new = unquote_path(rest[start + 1:])
    else:
        found = _QUOTED.match(rest)
        if not found or not rest[found.end():].startswith(' b/'):
            return None
        new = rest[found.end() + 1:]
    return new[2:] if new.startswith('b/') else None


def invoke_git_checked(worktree, git_args):
    code, lines = invoke_git(worktree, git_args)
    if code != 0:
        raise RuntimeError('git {} failed with exit code {}.'.format(' '.join(git_args), code))
    return lines


def get_main_checkout(worktree):
    """The main checkout holds the config the ticket cannot change: it owns the common git dir."""
    common = ps_compat.trim((invoke_git_checked(worktree, ['rev-parse', '--git-common-dir']) or [''])[0])
    if not os.path.isabs(common):
        common = os.path.join(worktree, common)
    common = os.path.abspath(common).rstrip('\\/')
    if os.path.basename(common).lower() == '.git':
        return os.path.dirname(common)
    return worktree


def format_path_line(path):
    """A path for logs, comments and dialogs: a newline in a name must not start a new line there."""
    return _CONTROL.sub(lambda found: '\\u{:04x}'.format(ord(found.group(0))), path)


def _line_number(text):
    # [int] of .NET: ASCII digits, 32 bits.
    if not text.isascii() or int(text) > 2147483647:
        raise ValueError('Cannot convert value "{}" to type "System.Int32".'.format(text))
    return int(text)


def read_diff(lines):
    """Parses the unified diff (-U0), split at line feeds only, into one record per file. An
    added line keeps a carriage return it holds: the line rules read each side of it."""
    files = []
    file = None
    in_hunk = False
    new_line = 0
    for line in lines:
        if line.startswith('diff --git '):
            in_hunk = False
            file = None
            path = _header_path(line)
            if path is not None:
                file = {'Path': path, 'Status': 'M', 'Added': 0, 'Removed': 0, 'Text': []}
                files.append(file)
            continue
        if file is None:
            continue
        if not in_hunk:
            if line.startswith('new file mode'):
                file['Status'] = 'A'
            elif line.startswith('deleted file mode'):
                file['Status'] = 'D'
            elif line.startswith('rename to '):
                file['Path'] = unquote_path(line[10:])
            else:
                found = _HUNK.search(line)
                if found:
                    in_hunk = True
                    new_line = _line_number(found.group(1))
            continue
        found = _HUNK.search(line)
        if found:
            new_line = _line_number(found.group(1))
            continue
        if line.startswith('+'):
            file['Added'] += 1
            file['Text'].append({'Line': new_line, 'Text': line[1:]})
            new_line += 1
        elif line.startswith('-'):
            file['Removed'] += 1
    return files


def _members(value):
    """The properties PowerShell lists for a parsed JSON value: the keys of an object, and
    the .NET properties of a text or an array."""
    if isinstance(value, dict):
        return list(value.items())
    if isinstance(value, str):
        return [('Length', len(ps_compat.utf16(value)))]
    if isinstance(value, list):
        return [('Count', len(value)), ('Length', len(value)), ('LongLength', len(value)), ('Rank', 1),
                ('SyncRoot', value), ('IsReadOnly', False), ('IsFixedSize', True), ('IsSynchronized', False)]
    return []


def get_dependency(json):
    """Dependencies (section/name = spec) of a package.json text; empty when it cannot be
    read. The names are looked up without regard to case, as in a PowerShell hashtable: the
    key is in lower case, the value is (name as written, spec)."""
    found = {}
    if not json:
        return found
    try:
        manifest = ps_compat.parse_json(json)
    except ValueError:
        return found
    for section in DEPENDENCY_SECTIONS:
        entries = get_prop(manifest, section, None)
        if entries is None:
            continue
        for name, value in _members(entries):
            key = '{}/{}'.format(section, name)
            found[key.lower()] = (key, ps_compat.to_text(value))
    return found


def _extension(path):
    """[IO.Path]::GetExtension(path), in lower case."""
    separators = '\\/' if os.name == 'nt' else '/'
    for index in range(len(path) - 1, -1, -1):
        if path[index] == '.':
            return path[index:].lower() if index != len(path) - 1 else ''
        if path[index] in separators:
            break
    return ''


def get_finding(worktree, base, head='HEAD'):
    """The findings of the diff base...head, each a dict with Rule, File, Line and Reason
    (and Path, the raw path, for a deleted-test). Raises when the diff cannot be read."""
    main_root = get_main_checkout(worktree)
    config = read_json_file(kit.config_path(main_root))
    scan = get_prop(config, 'scan', None)
    max_diff = ps_compat.to_int(get_prop(scan, 'maxDiffLines', 800))
    max_new_file = ps_compat.to_int(get_prop(scan, 'maxNewFileLines', 500))
    test_regexes = path_glob.project_test_regexes(config)
    generated_regexes = [path_glob.convert_to_glob_regex(ps_compat.to_text(glob))
                         for glob in get_prop_list(scan, 'generated', [])]
    ignore_regexes = [path_glob.convert_to_glob_regex(ps_compat.to_text(glob))
                      for glob in get_prop_list(scan, 'ignorePaths', [])]

    merge_base = ps_compat.trim((invoke_git_checked(worktree, ['merge-base', base, head]) or [''])[0])
    if not merge_base:
        raise RuntimeError("No merge base between '{}' and {}.".format(base, head))
    # --ignore-submodules=none in both calls: each file of the status has its record in the diff.
    diff = read_git_diff(worktree, ['--no-color', '--no-ext-diff', '--no-textconv', '--ignore-submodules=none',
                                    '-M', '-U0', '{}...{}'.format(base, head)])
    parsed = read_diff(diff.split('\n'))
    status = read_git_diff(worktree, ['--no-ext-diff', '--ignore-submodules=none',
                                      '--name-status', '-z', '-M', '{}...{}'.format(base, head)])
    fields = [field for field in status.split('\0') if field]
    files =[file for file in parsed if not path_glob.test_glob(ignore_regexes, file['Path'])]
    changed = set(file['Path'].lower() for file in files)

    findings = []

    def add_finding(rule, file, line, reason):
        findings.append({'Rule': rule, 'File': file, 'Line': line, 'Reason': reason})

    # Deleted tests come from --name-status -z, which gives the raw paths.
    def add_deleted_test(path, reason):
        add_finding('deleted-test', format_path_line(path), 0, reason)
        findings[-1]['Path'] = path

    # --ignore-submodules=none: a setting must not hide a test replaced by a submodule.
    parsed_paths = set(file['Path'] for file in parsed)
    i = 0
    while i + 1 < len(fields):
        kind = fields[i][0].upper()
        source = target = fields[i + 1]
        # A rename has two paths.
        if kind == 'R':
            target = fields[i + 2] if i + 2 < len(fields) else ''
            i += 1
        i += 2
        # A file the diff headers do not name would escape every rule.
        if target not in parsed_paths:
            raise RuntimeError('the diff has no record of {}.'.format(format_path_line(target)))
        if path_glob.test_glob(ignore_regexes, target) or not path_glob.test_glob(test_regexes, source):
            continue
        if kind == 'D':
            add_deleted_test(source, 'test file deleted')
        elif kind == 'T':
            add_deleted_test(source, 'test file replaced by another file type (symlink or submodule)')
        elif kind == 'R' and not path_glob.test_glob(test_regexes, target):
            add_deleted_test(source, 'test file moved to {}, which is not a test path'.format(format_path_line(target)))

    diff_total = 0
    for file in files:
        path = file['Path']
        name = path.split('/')[-1]
        ext = _extension(path)
        is_test = path_glob.test_glob(test_regexes, path)
        is_generated = path_glob.test_glob(generated_regexes, path) or name.lower() in LOCKFILE_NAMES or ext == '.lock'
        if not is_generated:
            diff_total += file['Added'] + file['Removed']

        if file['Status'] == 'A':
            if ext in ('.orig', '.rej', '.bak'):
                add_finding('leftover-file', path, 0, 'leftover {} file added'.format(ext))
            if ext not in NON_CODE_EXTENSIONS and not is_generated and file['Added'] > max_new_file:
                add_finding('large-file', path, 0, 'new code file of {} lines (limit {})'.format(file['Added'], max_new_file))
        if ext not in DOC_EXTENSIONS:
            for added in file['Text']:
                for rule in LINE_RULES:
                    if rule['Test'] and is_test:
                        continue
                    if rule['TestOnly'] and not is_test:
                        continue
                    # Each side of a carriage return, which an editor may show as a line end.
                    if any(rule['Pattern'].search(part) for part in added['Text'].split('\r')):
                        add_finding(rule['Rule'], path, added['Line'], rule['Reason'])
        if name.lower() == 'package.json' and file['Status'] != 'D':
            folder = '/'.join(path.split('/')[:-1])
            lock = '{}/package-lock.json'.format(folder) if folder else 'package-lock.json'
            tracked = len(invoke_git_checked(worktree, ['ls-tree', '--name-only', head, '--', lock])) > 0
            if tracked and lock.lower() not in changed:
                before = get_dependency('\n'.join(invoke_git(worktree, ['show', '{}:{}'.format(merge_base, path)])[1]))
                after = get_dependency('\n'.join(invoke_git_checked(worktree, ['show', '{}:{}'.format(head, path)])))
                # Compared as PowerShell compares two texts: case ignored.
                gained = [written for key, (written, spec) in after.items()
                          if key not in before or before[key][1].lower() != spec.lower()]
                if gained:
                    add_finding('dependency-without-lockfile', path, 0,
                                'dependency added or changed ({}) but {} is not in the diff'.format(
                                    re.sub('^[^/]+/', '', gained[0]), lock))
    if diff_total > max_diff:
        add_finding('large-diff', '(diff)', 0, '{} added and removed lines (limit {})'.format(diff_total, max_diff))
    return findings


def scan(worktree, base, head='HEAD'):
    """What the command does, for a caller in Python: (exit code, findings). When the diff
    cannot be read, the reason goes to stderr and the code is 2."""
    try:
        findings = get_finding(worktree, base, head)
    except Exception as error:
        sys.stderr.write('diff-scan: cannot read the diff: {}\n'.format(error))
        return 2, []
    return (1 if findings else 0), findings


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description="Deterministic scan of a ticket's diff for a lowered bar.")
    parser.add_argument('--worktree', required=True)
    parser.add_argument('--base', required=True)
    parser.add_argument('--head', default='HEAD')
    parser.add_argument('--as-object', action='store_true')
    arguments = parser.parse_args(argv)
    code, findings = scan(arguments.worktree, arguments.base, arguments.head)
    if code == 2:
        return 2
    if arguments.as_object:
        print(kit.to_json(findings))
    else:
        for finding in findings:
            print('{}:{}: {}: {}'.format(finding['File'], finding['Line'], finding['Rule'], finding['Reason']))
    return code


if __name__ == '__main__':
    sys.exit(main())
