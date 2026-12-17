"""One-off: fills .tgma/state/run-stats.jsonl from the run logs and the Claude transcripts
still on disk. No Claude call. Idempotent: a run or a session already in the ledger is kept.

    python3 run_stats_backfill.py --project-dir <dir> [--claude-dir <dir>]

--project-dir: root of the project's main checkout.
--claude-dir: folder of the Claude Code projects (transcripts).
"""
import kit

import argparse
import datetime
import os
import re
import sys

import memory_dirs
import ps_compat
import run_stats_lib

_LOG_NAME = re.compile(r'^\d{8}-\d{6}-(.+)\.json$', re.IGNORECASE)


def _run_logs(folder):
    """The run logs of a folder (<date>-<time>-<slug>.json), by name. Hidden files are left
    out."""
    found = []
    for entry in os.scandir(folder):
        hidden = bool(getattr(entry.stat(), 'st_file_attributes', 0) & 2) if os.name == 'nt' else entry.name.startswith('.')
        if not hidden and entry.is_file() and _LOG_NAME.search(entry.name):
            found.append(entry.path)
    return sorted(found, key=lambda path: ps_compat.sort_key(os.path.basename(path)))


def invoke_run_stats_backfill(project_dir, claude_dir):
    """Writes the runs and the sessions that the ledger does not have. Returns 'runs' and
    'sessions' (how many were read) and 'path' (the ledger)."""
    project_dir = ps_compat.resolve_path(project_dir).rstrip('\\/')
    project = run_stats_lib.get_project_name(project_dir)

    roles = None
    config_path = kit.config_path(project_dir)
    if os.path.isfile(config_path):
        roles = run_stats_lib.get_stat_field(ps_compat.parse_json(ps_compat.read_all_text(config_path)), 'roles')

    runs = 0
    logs = kit.project_path(project_dir, 'state', 'logs')
    if os.path.isdir(logs):
        for path in _run_logs(logs):
            base = os.path.splitext(os.path.basename(path))[0]
            role, issue = run_stats_lib.get_run_stat_role(re.sub(r'^\d{8}-\d{6}-', '', base))
            settings = (run_stats_lib.get_sweep_role(roles) if base.endswith('-security-sweep')
                        else run_stats_lib.get_stat_field(roles, role))
            effort = ps_compat.to_text(run_stats_lib.get_stat_field(settings, 'effort'))
            changed = datetime.datetime.fromtimestamp(os.stat(path).st_mtime_ns // 1000000000, datetime.timezone.utc)
            meta = {
                'id': base, 'time': changed.strftime('%Y-%m-%dT%H:%M:%SZ'), 'project': project, 'role': role,
                'issue': int(issue) if issue else None, 'backend': '', 'effort': effort, 'outcome': 'unknown',
                'durationSeconds': None,
            }
            run_stats_lib.set_run_stat(project_dir, run_stats_lib.new_run_stat_record(path, meta), keep_existing=True)
            runs += 1
    sessions = run_stats_lib.add_session_stats(project_dir, claude_dir, keep_existing=True)
    return {'runs': runs, 'sessions': sessions, 'path': run_stats_lib.get_run_stats_path(project_dir)}


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description='Fills the stats ledger from the run logs and transcripts on disk.')
    parser.add_argument('--project-dir', required=True)
    parser.add_argument('--claude-dir')
    options = parser.parse_args(argv)
    try:
        claude_dir = options.claude_dir
        if not claude_dir:
            home = memory_dirs.get_claude_home()
            if not home:
                raise kit.KitError('The home folder is not set: give --claude-dir.')
            claude_dir = os.path.join(home, 'projects')
        result = invoke_run_stats_backfill(options.project_dir, claude_dir)
    except (kit.KitError, OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    print('run-stats backfill: {} run log(s), {} session(s) read. Ledger: {}'.format(
        result['runs'], result['sessions'], result['path']))
    return 0


if __name__ == '__main__':
    sys.exit(main())
