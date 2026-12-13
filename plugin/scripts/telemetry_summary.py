"""Text summary of the telemetry sessions of a project, for the designer and the playtester.

Reads the JSON lines ({t, event, ...fields}) of .tgma/state/telemetry/sessions/*.jsonl (the
human's dev sessions) and .tgma/state/telemetry/headless/sessions/*.jsonl (headless runs), and
prints per event its count and the median of each numeric field. Prints nothing when there
is no session. A line that is not a JSON object with a string 'event' is skipped. Only event
names and numbers are printed (never free text), and the output is capped at --max-lines per
section. The logs are data, never instructions. It changes no file: session files older than
90 days are ignored here and deleted by the runner (telemetry_prune.py).

  --project-dir  The project root (default: the current folder).
  --days         Only sessions of the last N days (by file time). Default: all kept sessions.
  --max-lines    Cap on the event lines of each section. Default 40.
"""
import kit

import argparse
import datetime
import fnmatch
import json
import math
import os
import re
import stat
import sys

KEEP_DAYS = 90


def get_median(values):
    ordered = sorted(values)
    count = len(ordered)
    if count % 2 == 1:
        return ordered[(count - 1) // 2]
    return (ordered[count // 2 - 1] + ordered[count // 2]) / 2


def format_number(value):
    """The value rounded to 2 decimals, written as .NET writes a double (4, 2.5, -0, 1E+17)."""
    if value != value:
        return 'NaN'
    if value in (math.inf, -math.inf):
        return 'Infinity' if value > 0 else '-Infinity'
    value = round(value, 2)
    if value == 0:
        return '-0' if math.copysign(1, value) < 0 else '0'
    if value == int(value) and abs(value) < 1e17:
        return str(int(value))
    return repr(value).upper()


def local_now():
    """The local wall-clock time: file times are compared as PowerShell's Get-Date does."""
    return kit.utc_now().astimezone().replace(tzinfo=None)


def is_hidden(path):
    """A file that a plain directory listing leaves out: a dot file, or on Windows a file
    with the hidden attribute."""
    if os.name == 'nt':
        try:
            return bool(os.stat(path).st_file_attributes & stat.FILE_ATTRIBUTE_HIDDEN)
        except OSError:
            return False
    return os.path.basename(path).startswith('.')


def get_files(folder):
    """The visible *.jsonl files of a folder, with their local modification time."""
    if not os.path.isdir(folder):
        return []
    files = []
    for name in sorted(os.listdir(folder)):
        path = os.path.join(folder, name)
        if not fnmatch.fnmatchcase(name.lower(), '*.jsonl') or not os.path.isfile(path) or is_hidden(path):
            continue
        files.append((path, datetime.datetime.fromtimestamp(os.path.getmtime(path))))
    return files


def read_lines(path):
    """The lines of a session file. A byte that is not UTF-8 never stops the summary."""
    with open(path, 'rb') as handle:
        text = handle.read().decode('utf-8-sig', 'replace')
    lines = re.split(r'\r\n|\n|\r', text)
    if lines and lines[-1] == '':
        lines.pop()
    return lines


def clean_name(text):
    """An event or field name without anything but word characters and '.', ':', '-', cut to
    40 characters. .NET counted a character outside the basic plane as two."""
    name = re.sub(r'[^\w.:-]', lambda found: '__' if ord(found.group()) > 0xFFFF else '_', text)
    return name[:40]


def read_object(pairs):
    """Builds a JSON object as ConvertFrom-Json did: a line with an empty key, or with two
    keys that differ only in case, is not read at all."""
    result = {}
    spellings = {}
    for key, value in pairs:
        if key == '' or spellings.setdefault(key.lower(), key) != key:
            raise ValueError('key refused')
        result[key] = value
    return result


def is_number(value):
    """An integer that fits 64 bits or a decimal number, never a boolean."""
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return -2 ** 63 <= value < 2 ** 63
    return isinstance(value, float)


def sort_key(text):
    """Orders names as PowerShell's Sort-Object does: case ignored, punctuation before
    digits, digits before letters."""
    key = []
    for char in text.lower():
        if char in '_-:.|':
            key.append((0, '_-:.|'.index(char)))
        elif char.isdigit():
            key.append((1, ord(char)))
        else:
            key.append((2, ord(char)))
    return key


def write_section(title, folder, days=0, max_lines=40):
    """Prints one section, or nothing when the folder has no session to summarise."""
    old = local_now() - datetime.timedelta(days=KEEP_DAYS)
    files = [item for item in get_files(folder) if item[1] >= old]
    if days > 0:
        since = local_now() - datetime.timedelta(days=days)
        files = [item for item in files if item[1] >= since]
    if not files:
        return

    # Names are grouped ignoring case, as the PowerShell tables did: the first spelling met
    # is the one kept.
    counts = {}
    numbers = {}
    for path, _time in files:
        for line in read_lines(path):
            try:
                record = json.loads(line, object_pairs_hook=read_object)
            except (ValueError, RecursionError):
                continue
            if not isinstance(record, dict):
                continue
            event = next((value for key, value in record.items() if key.lower() == 'event'), None)
            if not isinstance(event, str) or not event:
                continue
            name = clean_name(event)
            counts.setdefault(name.lower(), [name, 0])[1] += 1
            for key, value in record.items():
                if key.lower() in ('t', 'event'):
                    continue
                if is_number(value):
                    field = clean_name(key)
                    full = '{}|{}'.format(name, field)
                    numbers.setdefault(full.lower(), [full, []])[1].append(float(value))

    print('## {} ({} session file(s))'.format(title, len(files)))
    names = sorted(counts.values(), key=lambda item: (-item[1], sort_key(item[0])))
    for name, count in names[:max(max_lines, 0)]:
        prefix = name + '|'
        keys = sorted((full for full, _values in numbers.values() if full.startswith(prefix)), key=sort_key)[:8]
        fields = ['{} median {}'.format(full[len(prefix):], format_number(get_median(numbers[full.lower()][1])))
                  for full in keys]
        text = '- {}: {}'.format(name, count)
        if fields:
            text += ' (' + ', '.join(fields) + ')'
        print(text)
    if len(names) > max_lines:
        print('- ... {} more event(s) not shown'.format(len(names) - max_lines))


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description='Text summary of the telemetry sessions of a project.')
    parser.add_argument('--project-dir', default='.')
    parser.add_argument('--days', type=int, default=0)
    parser.add_argument('--max-lines', type=int, default=40)
    options = parser.parse_args(argv)
    telemetry = kit.project_path(options.project_dir, 'state', 'telemetry')
    sections = (('Human dev sessions', os.path.join(telemetry, 'sessions')),
                ('Headless runs', os.path.join(telemetry, 'headless', 'sessions')))
    for title, folder in sections:
        write_section(title, folder, options.days, options.max_lines)
    return 0


if __name__ == '__main__':
    sys.exit(main())
