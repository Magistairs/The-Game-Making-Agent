"""Code and test health of the base branch. No Claude call, a few seconds.

Counts, in the committed tree of a git ref (default origin/<baseBranch>): lines of code,
lines of tests, their ratio (tests / code), the number of test files, and the duration of
the last passing toolchain.test run of the runner when known
(.tgma/state/test-duration.json; a measure of another command is stale and ignored). It also
gives the change since the gardener's last run, for its trigger: the record taken at or
before counters.json -> agents.gardener.cursor.lastRunAt (or the oldest record if the
gardener never ran), compared with the current numbers.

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


def invoke_git_out(project_dir, git_args):
    return kit.run(['git', '-C', project_dir] + list(git_args))


def _object(value):
    """A JSON object read from a state file, empty when the value is anything else."""
    return value if isinstance(value, dict) else {}


def full_suite_command(config):
    """toolchain.test of a config, '' without one."""
    return str(_object(_object(config).get('toolchain')).get('test') or '').strip()


def measures_suite(record, key, config):
    """True when record[key], the command a duration was measured with, is the current
    toolchain.test. Any other duration is stale: it is of a suite that is no longer run."""
    command = full_suite_command(config)
    return bool(command) and _object(record).get(key) == command


def _whole_seconds(moment):
    return kit.format_time(moment.replace(microsecond=0))


def health_metrics(project_dir, ref=None, append=False):
    """Measures the ref and returns the JSON line. Raises KitError when git cannot."""
    config = _object(kit.read_json(kit.config_path(project_dir)))
    state_dir = kit.state_dir(project_dir)
    base = config.get('baseBranch') or 'main'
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
        if os.path.splitext(path)[1].lower() in NON_CODE_EXTENSIONS:
            continue
        if path_glob.test_glob(test_regexes, path):
            test_files += 1
            test_lines += count
        else:
            code_lines += count
    ratio = 0.0
    if code_lines > 0:
        ratio = round(test_lines / code_lines, 4)

    duration = _object(kit.read_json(os.path.join(state_dir, 'test-duration.json')))
    test_seconds = duration.get('seconds') if measures_suite(duration, 'command', config) else None

    record = {
        'time': _whole_seconds(kit.utc_now()),
        'ref': ref,
        'sha': sha.lines[0] if sha.lines else None,
        'codeLines': code_lines,
        'testLines': test_lines,
        'testFiles': test_files,
        'ratio': ratio,
        'testSeconds': test_seconds,
        'testCommand': None if test_seconds is None else full_suite_command(config),
    }

    # The change since the gardener's last run.
    health_file = os.path.join(state_dir, 'health.jsonl')
    previous = []
    if os.path.isfile(health_file):
        for row in re.split(r'\r\n|\n|\r', (kit.read_text(health_file) or '').lstrip('﻿')):
            if not row.strip():
                continue
            try:
                previous.append(_object(json.loads(row)))
            except ValueError:
                pass
    last_run = None
    counters = _object(kit.read_json(os.path.join(state_dir, 'counters.json')))
    gardener = _object(_object(counters.get('agents')).get('gardener'))
    stamp = _object(gardener.get('cursor')).get('lastRunAt')
    if stamp:
        last_run = kit.parse_time(stamp)
    baseline = None
    for row in previous:
        at = kit.parse_time(row.get('time'))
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
    if baseline:
        old_ratio = float(baseline.get('ratio') or 0)
        old_seconds = baseline.get('testSeconds') if measures_suite(baseline, 'testCommand', config) else None
        ratio_growth = None
        if old_ratio > 0:
            ratio_growth = round((ratio - old_ratio) / old_ratio, 4)
        seconds_growth = None
        if old_seconds is not None and test_seconds is not None and float(old_seconds) > 0:
            seconds_growth = round((float(test_seconds) - float(old_seconds)) / float(old_seconds), 4)
        since = {
            'baselineTime': baseline.get('time'),
            'gardenerRanAt': None,
            'codeLines': code_lines - int(round(baseline.get('codeLines') or 0)),
            'testLines': test_lines - int(round(baseline.get('testLines') or 0)),
            'ratioChange': round(ratio - old_ratio, 4),
            'ratioGrowth': ratio_growth,
            'secondsChange': None,
            'secondsGrowth': seconds_growth,
        }
        if last_run is not None:
            since['gardenerRanAt'] = _whole_seconds(last_run)
        if old_seconds is not None and test_seconds is not None:
            since['secondsChange'] = round(float(test_seconds) - float(old_seconds), 1)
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
