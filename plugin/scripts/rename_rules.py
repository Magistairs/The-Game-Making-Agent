"""The line rules that rename the kit's old name (kit.OLD_NAME) to its name (kit.NAME) in a
text: used by migrate_tgma.py (a project's files) and by the leftover-name test (the kit's
own files). A library only: it changes no file.

Rules for a match of the old name (any case) not preceded by a letter or a digit:
- followed by nothing alphanumeric: renamed ('<name>/issue-1', '<NAME>_UNATTENDED').
- lower case followed by an upper-case letter: renamed (camelCase, '<name>Test').
- followed by lower-case letters: renamed when the whole word is a known markdown anchor
  (ANCHORS), left when it is a known other word (WORDS), else undecided.
- after a '\\n', '\\r', '\\A', '\\b' or '\\B' escape: as if nothing preceded it.
It never touches the new name, a word that only contains the old name, or a base64 run such
as a hash. Mixed case, or a digit glued to the name, is left undecided.
"""
import kit

import re

OLD = kit.OLD_NAME
NEW = kit.NAME
FORMS = {OLD: NEW, OLD.capitalize(): NEW.capitalize(), OLD.upper(): NEW.upper()}
# Markdown anchors made from a heading that names the old name.
ANCHORS = {OLD + 'test', OLD + 'state', OLD + 'configjson'}
WORDS = {OLD + 'il'}
ESCAPES = 'nrAbB'

_FIND = re.compile(r'(?<![A-Za-z0-9])' + OLD, re.IGNORECASE)
_ESCAPED = re.compile(r'\\[' + ESCAPES + ']' + OLD, re.IGNORECASE)
_BASE64_RUN = re.compile(r'[A-Za-z0-9+/=]{40,}')


def decide(line, start):
    """What to do with the old name at 'start' of 'line': 'rename', 'keep' or 'undecided'."""
    found = line[start:start + len(OLD)]
    if found not in FORMS:
        return 'undecided'
    for run in _BASE64_RUN.finditer(line):
        if run.start() <= start < run.end() and any(c.isdigit() for c in run.group(0)):
            return 'keep'
    after = line[start + len(OLD):]
    if not after or not after[0].isalnum():
        return 'rename'
    if after[0].isdigit():
        return 'undecided'
    if after[0].isupper():
        return 'rename' if found == OLD else 'undecided'
    word = found + re.match(r'[a-z]*', after).group(0)
    if word.lower() in WORDS:
        return 'keep'
    if found == OLD and word in ANCHORS and not after[len(word) - len(OLD):][:1].isalnum():
        return 'rename'
    return 'undecided'


def rename_line(line, keep_lines=()):
    """('line' renamed, the number of changes, True when something was left undecided). A
    line that holds one of 'keep_lines' is left as it is."""
    if any(keep in line for keep in keep_lines):
        return line, 0, False
    starts = {match.start() for match in _FIND.finditer(line)}
    starts |= {match.start() + 2 for match in _ESCAPED.finditer(line)}
    undecided = False
    out, last, count = [], 0, 0
    for start in sorted(starts):
        verdict = decide(line, start)
        if verdict == 'undecided':
            undecided = True
        if verdict != 'rename':
            continue
        out.append(line[last:start])
        out.append(FORMS[line[start:start + len(OLD)]])
        last = start + len(OLD)
        count += 1
    out.append(line[last:])
    return ''.join(out), count, undecided


def rename_text(text, keep_lines=()):
    """(new text, number of changes, undecided [(line number, line)]) for a whole text."""
    out, total, undecided = [], 0, []
    for number, line in enumerate(text.splitlines(True), 1):
        new, count, unsure = rename_line(line, keep_lines)
        out.append(new)
        total += count
        if unsure:
            undecided.append((number, line.rstrip('\r\n')))
    return ''.join(out), total, undecided


def rename_path(path):
    """The path ('/' separators) with each of its parts renamed, and True when a part was
    left undecided."""
    parts, unsure = [], False
    for part in path.split('/'):
        new, _count, part_unsure = rename_line(part)
        parts.append(new)
        unsure = unsure or part_unsure
    return '/'.join(parts), unsure


def read_text_file(full):
    """The text of a file, or None when it is binary, unreadable or not UTF-8."""
    try:
        with open(full, 'rb') as handle:
            data = handle.read()
    except OSError:
        return None
    if b'\0' in data:
        return None
    try:
        return data.decode('utf-8')
    except UnicodeDecodeError:
        return None
