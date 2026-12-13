"""Code and test health of the base branch. No Claude call, a few seconds.

Counts, in the committed tree of a git ref (default origin/<baseBranch>): lines of code,
lines of tests, their ratio (tests / code), the number of test files, and the duration of
the last toolchain.test run when known (.tgma/state/test-duration.json, written by the
runner). It also gives the change since the gardener's last run, for its trigger: the
record taken at or before counters.json -> agents.gardener.cursor.lastRunAt (or the oldest
record if the gardener never ran), compared with the current numbers.

A test file matches scan.testPaths of .tgma/config.json, or by default the usual test
folders and file names (path_glob.py). Binary files are skipped. Documents and data (.md,
.txt, .json, .lock, images ...) count neither as code nor as tests.

Prints one JSON line. With --append it also appends that line to .tgma/state/health.jsonl.
See docs/runner.md (Health metrics).

--project-dir  The project root (default: the current folder).
--ref          The git ref to measure (default: origin/<baseBranch>, falling back to the
               base branch).
--append       Appends the line to .tgma/state/health.jsonl.
"""
import kit
import path_glob

import argparse
import json
import os
import re
import sys

NON_CODE_EXTENSIONS = ['.md', '.txt', '.json', '.jsonl', '.lock', '.svg', '.csv', '.log', '.png',
                       '.jpg', '.jpeg', '.gif', '.ico']


def read_json_file(path):
    if not os.path.isfile(path):
        return None
    try:
        return json.loads((kit.read_text(path) or '').lstrip('﻿'))
    except Exception:
        return None


def get_prop(obj, name, default):
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key.lower() == name.lower() and value is not None:
                return value
    return default


def invoke_git_out(project_dir, git_args):
    return kit.run(['git', '-C', project_dir] + list(git_args))


def _truthy(value):
    """What PowerShell takes as true."""
    if isinstance(value, dict):
        return True
    if isinstance(value, list):
        return _truthy(value[0]) if len(value) == 1 else bool(value)
    return bool(value)


def _extension(path):
    """.NET's GetExtension: from the last dot of the file name, nothing for a final dot."""
    name = path.rsplit('/', 1)[-1]
    dot = name.rfind('.')
    if dot < 0 or dot == len(name) - 1:
        return ''
    return name[dot:]


def _round(value, digits):
    """.NET's Math.Round: the scaled value is rounded, half to even."""
    power = 10.0 ** digits
    return round(value * power) / power


def _int(value):
    """PowerShell's [int]: half to even."""
    if isinstance(value, int):
        return int(value)
    return int(round(float(value)))


def _whole_seconds(moment):
    return kit.format_time(moment.replace(microsecond=0))


def health_metrics(project_dir, ref=None, append=False):
    """Measures the ref and returns the JSON line. Raises KitError when git cannot."""
    config = read_json_file(kit.config_path(project_dir))
    state_dir = kit.state_dir(project_dir)
    base = str(get_prop(config, 'baseBranch', 'main'))
    test_regexes = path_glob.project_test_regexes(config)

    if not ref:
        ref = 'origin/' + base
        if invoke_git_out(project_dir, ['rev-parse', '--verify', '--quiet', ref + '^{commit}']).code != 0:
            ref = base
    sha = invoke_git_out(project_dir, ['rev-parse', '--verify', ref + '^{commit}'])
    if sha.code != 0:
        raise kit.KitError("Cannot resolve git ref '{}'.".format(ref))

    # git grep -c '' counts the lines of every text file of the tree in one process.
    counted = invoke_git_out(project_dir, ['-c', 'core.quotepath=off', 'grep', '-I', '-c', '', ref, '--'])
    if counted.code > 1:
        raise kit.KitError("git grep failed for '{}'.".format(ref))
    code_lines = 0
    test_lines = 0
    test_files = 0
    prefix = ref + ':'
    for text in counted.lines:
        if not text.startswith(prefix):
            continue
        text = text[len(prefix):]
        cut = text.rfind(':')
        if cut < 1:
            continue
        path = text[:cut]
        try:
            count = int(text[cut + 1:])
        except ValueError:
            continue
        if _extension(path).lower() in NON_CODE_EXTENSIONS:
            continue
        if path_glob.test_glob(test_regexes, path):
            test_files += 1
            test_lines += count
        else:
            code_lines += count
    ratio = 0.0
    if code_lines > 0:
        ratio = _round(test_lines / code_lines, 4)

    test_seconds = None
    duration = read_json_file(os.path.join(state_dir, 'test-duration.json'))
    if _truthy(duration):
        test_seconds = get_prop(duration, 'seconds', None)

    record = {
        'time': _whole_seconds(kit.utc_now()),
        'ref': ref,
        'sha': sha.lines[0] if sha.lines else None,
        'codeLines': code_lines,
        'testLines': test_lines,
        'testFiles': test_files,
        'ratio': ratio,
        'testSeconds': test_seconds,
    }

    # The change since the gardener's last run.
    health_file = os.path.join(state_dir, 'health.jsonl')
    previous = []
    if os.path.isfile(health_file):
        for row in re.split(r'\r\n|\n|\r', (kit.read_text(health_file) or '').lstrip('﻿')):
            if not row.strip():
                continue
            try:
                previous.append(json.loads(row))
            except ValueError:
                pass
    last_run = None
    counters = read_json_file(os.path.join(state_dir, 'counters.json'))
    gardener = get_prop(get_prop(counters, 'agents', None), 'gardener', None)
    stamp = get_prop(get_prop(gardener, 'cursor', None), 'lastRunAt', None)
    if _truthy(stamp):
        last_run = kit.parse_time(stamp)
    baseline = None
    for row in previous:
        at = kit.parse_time(get_prop(row, 'time', ''))
        if at is None:
            continue
        if last_run is None:
            if baseline is None:
                baseline = row
            continue
        if at <= last_run:
            baseline = row
    if baseline is None and previous:
        baseline = previous[0]

    since = None
    if _truthy(baseline):
        old_ratio = float(get_prop(baseline, 'ratio', 0))
        old_seconds = get_prop(baseline, 'testSeconds', None)
        ratio_growth = None
        if old_ratio > 0:
            ratio_growth = _round((ratio - old_ratio) / old_ratio, 4)
        seconds_growth = None
        if old_seconds is not None and test_seconds is not None and float(old_seconds) > 0:
            seconds_growth = _round((float(test_seconds) - float(old_seconds)) / float(old_seconds), 4)
        since = {
            'baselineTime': get_prop(baseline, 'time', None),
            'gardenerRanAt': None,
            'codeLines': code_lines - _int(get_prop(baseline, 'codeLines', 0)),
            'testLines': test_lines - _int(get_prop(baseline, 'testLines', 0)),
            'ratioChange': _round(ratio - old_ratio, 4),
            'ratioGrowth': ratio_growth,
            'secondsChange': None,
            'secondsGrowth': seconds_growth,
        }
        if last_run is not None:
            since['gardenerRanAt'] = _whole_seconds(last_run)
        if old_seconds is not None and test_seconds is not None:
            since['secondsChange'] = _round(float(test_seconds) - float(old_seconds), 1)
    record['sinceGardener'] = since

    line = kit.to_json(record, None)
    if append:
        os.makedirs(state_dir, exist_ok=True)
        with open(health_file, 'a', encoding='utf-8', newline='') as handle:
            handle.write(line + '\n')
    return line


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--project-dir', default=os.getcwd())
    parser.add_argument('--ref')
    parser.add_argument('--append', action='store_true')
    options = parser.parse_args(argv)
    try:
        print(health_metrics(options.project_dir, options.ref, options.append))
    except kit.KitError as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
